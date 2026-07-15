# insider_registry.py — Insider-window registry for MNPI checks (GAP-1)
#
# v4 Build 3 GAP-1: a registry of insider windows (periods during which
# insiders have material non-public information) for known securities.
# The compliance_agent's ``_check_insider_timeline`` consults this registry
# to flag synthesis that references securities currently in an insider window.
#
# Design:
#   - Zero-dep stdlib (yaml is parsed manually for the simple schema; falls
#     back to a JSON file if the YAML loader is unavailable).
#   - The registry is a list of insider-window records, each with:
#       ticker, window_start, window_end, reason, source
#   - Lookup is by ticker + date — returns the active window(s) if any.
#   - The registry file lives at ``src/config/insider_registry.yaml`` and is
#     human-editable (the compliance officer maintains it).
#
# MNPI semantics:
#   - If a source's ``disclosed:`` date falls within an insider window for
#     that ticker, the source may be leaking material non-public info.
#   - If the synthesis references a ticker currently in an insider window,
#     the compliance officer is warned (WARNING, not block — the block
#     happens via the ``disclosed > ingested`` MNPI check in compliance_agent).

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any


@dataclass
class InsiderWindow:
    """A single insider-window record."""
    ticker: str
    window_start: date
    window_end: date
    reason: str = ""
    source: str = ""

    def contains(self, d: date) -> bool:
        """True iff ``d`` falls within [window_start, window_end] (inclusive)."""
        return self.window_start <= d <= self.window_end

    def is_active(self, today: date | None = None) -> bool:
        """True iff the window is currently active (today within the window)."""
        today = today or datetime.now().date()
        return self.contains(today)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticker": self.ticker,
            "window_start": self.window_start.isoformat(),
            "window_end": self.window_end.isoformat(),
            "reason": self.reason,
            "source": self.source,
        }


class InsiderRegistry:
    """In-memory registry of insider windows.

    Loads from a YAML or JSON config file on construction. The file is
    human-editable; the compliance officer maintains it.
    """

    def __init__(self, config_path: str | Path | None = None) -> None:
        if config_path is None:
            config_path = (
                Path(__file__).resolve().parent.parent / "config" / "insider_registry.yaml"
            )
        self.config_path = Path(config_path)
        self._windows: list[InsiderWindow] = []
        self._load()

    def _load(self) -> None:
        """Load the registry from the config file.

        Tries YAML first (via a minimal hand-parser for the simple schema),
        falls back to JSON. If the file doesn't exist, starts empty.
        """
        if not self.config_path.exists():
            self._windows = []
            return
        try:
            content = self.config_path.read_text(encoding="utf-8")
        except OSError:
            self._windows = []
            return
        # Try JSON first (most reliable), then YAML
        records: list[dict[str, Any]] = []
        if self.config_path.suffix.lower() == ".json":
            import json
            try:
                data = json.loads(content)
                if isinstance(data, dict):
                    records = data.get("windows", [])
                elif isinstance(data, list):
                    records = data
            except (json.JSONDecodeError, ValueError):
                pass
        else:
            # Minimal YAML parser for the simple `- ticker: ...` schema.
            records = self._parse_simple_yaml(content)
        self._windows = [self._record_to_window(r) for r in records
                         if self._record_to_window(r) is not None]

    @staticmethod
    def _parse_simple_yaml(content: str) -> list[dict[str, str]]:
        """Parse a minimal YAML list-of-dicts for the insider-registry schema.

        Handles the common shape:
            windows:
              - ticker: AAPL
                window_start: 2026-03-01
                window_end: 2026-03-31
                reason: "pre-earnings quiet period"
                source: "compliance_officer"
        """
        records: list[dict[str, str]] = []
        current: dict[str, str] | None = None
        in_windows = False
        for line in content.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped == "windows:":
                in_windows = True
                continue
            if not in_windows:
                continue
            if stripped.startswith("- "):
                # New record
                if current is not None:
                    records.append(current)
                current = {}
                rest = stripped[2:].strip()
                if rest:
                    key, _, val = rest.partition(":")
                    current[key.strip()] = val.strip().strip('"').strip("'")
            elif ":" in stripped and current is not None:
                key, _, val = stripped.partition(":")
                current[key.strip()] = val.strip().strip('"').strip("'")
        if current is not None:
            records.append(current)
        return records

    @staticmethod
    def _record_to_window(r: dict[str, str]) -> InsiderWindow | None:
        """Convert a raw dict record into an InsiderWindow, or None if invalid."""
        ticker = r.get("ticker", "").strip()
        if not ticker:
            return None
        try:
            ws = datetime.strptime(r.get("window_start", ""), "%Y-%m-%d").date()
            we = datetime.strptime(r.get("window_end", ""), "%Y-%m-%d").date()
        except (ValueError, TypeError):
            return None
        return InsiderWindow(
            ticker=ticker.upper(),
            window_start=ws,
            window_end=we,
            reason=r.get("reason", ""),
            source=r.get("source", ""),
        )

    # ── Public API ────────────────────────────────────────────────────────

    def windows_for(self, ticker: str) -> list[InsiderWindow]:
        """Return all insider windows for ``ticker`` (case-insensitive)."""
        t = ticker.upper()
        return [w for w in self._windows if w.ticker == t]

    def active_windows(
        self, ticker: str, today: date | None = None,
    ) -> list[InsiderWindow]:
        """Return insider windows for ``ticker`` that are currently active."""
        today = today or datetime.now().date()
        return [w for w in self.windows_for(ticker) if w.contains(today)]

    def is_in_insider_window(
        self, ticker: str, d: date | None = None,
    ) -> bool:
        """True iff ``ticker`` has an insider window containing date ``d``.

        ``d`` defaults to today.
        """
        d = d or datetime.now().date()
        return any(w.contains(d) for w in self.windows_for(ticker))

    def flag_sources(
        self,
        sources: list[dict[str, Any]],
        today: date | None = None,
    ) -> list[dict[str, Any]]:
        """Flag sources whose ticker + disclosed date fall in an insider window.

        Each source dict should have ``ticker`` and ``disclosed`` (YYYY-MM-DD).
        Returns a list of flag dicts with ``source``, ``ticker``, ``window``,
        and ``reason`` for each flagged source.
        """
        today = today or datetime.now().date()
        flags: list[dict[str, Any]] = []
        for src in sources:
            ticker = src.get("ticker", "")
            disclosed_str = src.get("disclosed")
            if not ticker or not disclosed_str:
                continue
            try:
                d = datetime.strptime(disclosed_str, "%Y-%m-%d").date()
            except (ValueError, TypeError):
                continue
            for w in self.windows_for(ticker):
                if w.contains(d):
                    flags.append({
                        "source": src.get("path", src.get("source", "unknown")),
                        "ticker": ticker,
                        "window": w.to_dict(),
                        "reason": (f"{ticker} disclosed {disclosed_str} during "
                                   f"insider window ({w.window_start} to "
                                   f"{w.window_end}): {w.reason}"),
                    })
        return flags

    def all_windows(self) -> list[InsiderWindow]:
        """Return all registered insider windows (for admin/audit)."""
        return list(self._windows)

    def __len__(self) -> int:
        return len(self._windows)
