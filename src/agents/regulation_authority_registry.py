# regulation_authority_registry.py — Regulatory-authority registry (GAP-2)
#
# v4 Build 4 GAP-2: a registry of regulatory authorities and their citation
# freshness requirements. The compliance_agent's ``_check_regulation_freshness``
# consults this registry to determine per-authority review cadences.
#
# Design:
#   - Zero-dep stdlib (same minimal-YAML parser as insider_registry).
#   - The registry is a list of authority records, each with:
#       name:              the authority name (CSRC, SEC, 证监会, etc.)
#       citation_patterns: regex patterns that match citations to this authority
#       review_cadence_days: how often citations need review (default 365)
#       block_on_stale:   whether stale citations block (True) or warn (False)
#   - Lookup is by citation text — returns the authority + cadence if matched.
#   - The registry file lives at ``src/config/regulation_authority_registry.yaml``
#     and is human-editable (the compliance officer maintains it).
#
# Freshness semantics:
#   - When a synthesis cites a regulation, the compliance agent checks each
#     cited wiki_ref's ``last_reviewed:`` date against the authority's cadence.
#   - If the source lacks ``last_reviewed:`` OR is older than the cadence,
#     the citation is flagged. Stale + block_on_stale=True → block; else warn.

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any


@dataclass
class RegulationAuthority:
    """A single regulatory-authority record."""
    name: str
    citation_patterns: list[re.Pattern] = field(default_factory=list)
    review_cadence_days: int = 365
    block_on_stale: bool = True
    description: str = ""

    def matches(self, text: str) -> list[str]:
        """Return all citation matches for this authority in ``text``."""
        matches: list[str] = []
        for pattern in self.citation_patterns:
            for m in pattern.finditer(text):
                cite = m.group(0)
                if cite not in matches:
                    matches.append(cite)
        return matches

    def is_stale(
        self, last_reviewed: date | None, today: date | None = None,
    ) -> bool:
        """True iff the source is stale per this authority's cadence.

        A source is stale if:
          - ``last_reviewed`` is None (never reviewed), OR
          - ``last_reviewed`` is older than ``review_cadence_days`` from today.
        """
        today = today or datetime.now().date()
        if last_reviewed is None:
            return True
        return (today - last_reviewed).days > self.review_cadence_days

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "citation_patterns": [p.pattern for p in self.citation_patterns],
            "review_cadence_days": self.review_cadence_days,
            "block_on_stale": self.block_on_stale,
            "description": self.description,
        }


class RegulationAuthorityRegistry:
    """In-memory registry of regulatory authorities.

    Loads from a YAML config file on construction. The file is human-editable;
    the compliance officer maintains it.
    """

    def __init__(self, config_path: str | Path | None = None) -> None:
        if config_path is None:
            config_path = (
                Path(__file__).resolve().parent.parent / "config"
                / "regulation_authority_registry.yaml"
            )
        self.config_path = Path(config_path)
        self._authorities: list[RegulationAuthority] = []
        self._load()

    def _load(self) -> None:
        """Load the registry from the config file."""
        if not self.config_path.exists():
            self._authorities = self._defaults()
            return
        try:
            content = self.config_path.read_text(encoding="utf-8")
        except OSError:
            self._authorities = self._defaults()
            return
        records = self._parse_simple_yaml(content)
        self._authorities = [
            self._record_to_authority(r) for r in records
            if self._record_to_authority(r) is not None
        ]
        if not self._authorities:
            self._authorities = self._defaults()

    @staticmethod
    def _defaults() -> list[RegulationAuthority]:
        """Built-in defaults matching the shipped regulation_authority_registry.yaml.

        These mirror the YAML config's cadences (CSRC=180d, SEC=365d) so that
        a missing/empty config file does not silently relax freshness policy.
        Update both this method and the YAML when cadences change.
        """
        return [
            RegulationAuthority(
                name="CSRC",
                citation_patterns=[
                    re.compile(r"《[^》]+法》"),
                    re.compile(r"《[^》]+条例》"),
                    re.compile(r"《[^》]+办法》"),
                    re.compile(r"证监会公告"),
                    re.compile(r"CSRC"),
                    re.compile(r"第\d+条"),
                ],
                # Aligned with src/config/regulation_authority_registry.yaml
                # (was 365; the v4 Build 4 config tightened CSRC to 180d).
                review_cadence_days=180,
                block_on_stale=True,
                description="China Securities Regulatory Commission regulations",
            ),
            RegulationAuthority(
                name="SEC",
                citation_patterns=[
                    re.compile(r"SEC Rule \d+"),
                ],
                review_cadence_days=365,
                block_on_stale=True,
                description="U.S. Securities and Exchange Commission rules",
            ),
        ]

    @staticmethod
    def _parse_simple_yaml(content: str) -> list[dict[str, str]]:
        """Parse a minimal YAML list-of-dicts for the authority-registry schema."""
        records: list[dict[str, str]] = []
        current: dict[str, str] | None = None
        in_authorities = False
        for line in content.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped == "authorities:":
                in_authorities = True
                continue
            if not in_authorities:
                continue
            if stripped.startswith("- "):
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
    def _record_to_authority(r: dict[str, str]) -> RegulationAuthority | None:
        """Convert a raw dict record into a RegulationAuthority, or None."""
        name = r.get("name", "").strip()
        if not name:
            return None
        patterns_str = r.get("citation_patterns", "")
        # Patterns are comma-separated regex strings
        patterns: list[re.Pattern] = []
        for p in patterns_str.split(","):
            p = p.strip().strip('"').strip("'")
            if p:
                try:
                    patterns.append(re.compile(p))
                except re.error:
                    continue
        cadence_str = r.get("review_cadence_days", "365")
        try:
            cadence = int(cadence_str)
        except (ValueError, TypeError):
            cadence = 365
        block_str = r.get("block_on_stale", "true").lower().strip()
        block = block_str in ("true", "yes", "1", "block")
        return RegulationAuthority(
            name=name,
            citation_patterns=patterns,
            review_cadence_days=cadence,
            block_on_stale=block,
            description=r.get("description", ""),
        )

    # ── Public API ────────────────────────────────────────────────────────

    def find_authority_for_citation(
        self, text: str,
    ) -> list[tuple[RegulationAuthority, list[str]]]:
        """Find authorities whose patterns match citations in ``text``.

        Returns a list of (authority, citations) tuples for each authority
        that has at least one match in ``text``.
        """
        results: list[tuple[RegulationAuthority, list[str]]] = []
        for auth in self._authorities:
            matches = auth.matches(text)
            if matches:
                results.append((auth, matches))
        return results

    def all_citations(self, text: str) -> list[str]:
        """Return all regulation citations found in ``text`` (deduplicated)."""
        seen: list[str] = []
        for auth in self._authorities:
            for cite in auth.matches(text):
                if cite not in seen:
                    seen.append(cite)
        return seen

    def cadence_for_authority(self, name: str) -> int | None:
        """Return the review cadence (days) for authority ``name``, or None."""
        for auth in self._authorities:
            if auth.name.lower() == name.lower():
                return auth.review_cadence_days
        return None

    def all_authorities(self) -> list[RegulationAuthority]:
        """Return all registered authorities (for admin/audit)."""
        return list(self._authorities)

    def __len__(self) -> int:
        return len(self._authorities)
