# ingest.py — Main ingest orchestrator (extends the prototype)
#
# This is the Build 1 entry point. It wires together:
#   compliance_gate  — PII interception / masking (zero leakage tolerance)
#   dedup            — SHA256 incremental dedup against cache/hashes.json
#   adapters         — yfinance (hard numbers), exa (transcripts), rss (news)
#   raw/ writer      — immutable source files with AGENTS.md frontmatter
#
# It EXTENDS the prototype (deps/llm-wiki-finance-prototype/ingest.py) rather
# than reinventing it. The prototype's 7-step hybrid flow is preserved; this
# module adds the compliance + dedup layers the prototype lacks and normalizes
# raw/ output to the AGENTS.md markdown-with-frontmatter contract that Builder
# B's compilation expects.
#
# Contract boundary with Builder B (Build Module 2):
#   - We WRITE to raw/ (after compliance gate + dedup). raw/ is immutable.
#   - Builder B READs from raw/ for compilation.
#   - Our compliance audit log (logs/compliance_audit.jsonl) is consumed by
#     Builder B's compliance Lint.
#   - See src/INTEGRATION_CONTRACT.md for the exact schemas.

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from datetime import datetime, timezone
from typing import Any

from .compliance_gate import ComplianceGate
from .dedup import DedupCache

log = logging.getLogger("finwiki.ingest")


def _slugify(text: str) -> str:
    """AGENTS.md slug rules: lowercase, hyphens, no special chars, max 60 chars."""
    s = re.sub(r"[^\w\s-]", "", text.lower()).strip()
    s = re.sub(r"[\s_-]+", "-", s).strip("-")
    return s[:60]


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ─────────────────────────────────────────────────────────────────────────────
# Raw source frontmatter (AGENTS.md contract — Builder B reads this)
# ─────────────────────────────────────────────────────────────────────────────

def build_raw_frontmatter(
    title: str,
    source: str,
    type_: str,
    summary: str,
    tags: list[str],
    extra: dict[str, Any] | None = None,
    disclosed: str | None = None,
) -> str:
    """Build the YAML frontmatter block for a raw source file.

    ``type_`` must be one of: articles | papers | repos | notes | data
    (per AGENTS.md). Financial transcripts -> articles; yfinance numbers ->
    data; analyst notes -> notes.

    ``disclosed`` (v4 B-3 fix): the YYYY-MM-DD date the issuer formally
    disclosed the document on a public channel (cninfo announcement date,
    exchange interim filing date). For non-disclosed sources (transcripts
    via Exa, RSS news, inbox notes) pass ``None`` — the function falls back
    to ``disclosed = ingested`` per INTEGRATION_CONTRACT.md §1.2.
    """
    ingested = _today()
    # v4 B-3: disclosed defaults to ingested when no upstream disclosure date.
    disclosed_str = disclosed or ingested
    lines = ["---"]
    lines.append(f'title: "{title}"')
    lines.append(f'source: "{source}"')
    lines.append(f"type: {type_}")
    lines.append(f"ingested: {ingested}")
    lines.append(f"disclosed: {disclosed_str}")
    lines.append(f"tags: [{', '.join(tags)}]")
    lines.append(f'summary: "{summary}"')
    if extra:
        for k, v in extra.items():
            lines.append(f"{k}: {json.dumps(v, ensure_ascii=False) if not isinstance(v, str) else v}")
    lines.append("---")
    return "\n".join(lines) + "\n"


# ─────────────────────────────────────────────────────────────────────────────
# IngestOrchestrator
# ─────────────────────────────────────────────────────────────────────────────

class IngestOrchestrator:
    """Owns the compliance gate, dedup cache, and raw/ writer.

    The scheduler calls the ``run_*_job`` methods; the watchdog monitor calls
    ``run_inbox_file``. Each path funnels through ``_ingest_candidate`` which
    enforces: compliance gate -> dedup -> raw/ write -> log append.
    """

    def __init__(
        self,
        wiki_root: str = ".",
        sources_config: str = "src/config/sources.yaml",
        compliance_rules_path: str = "src/config/compliance_rules.yaml",
    ) -> None:
        self.wiki_root = os.path.abspath(wiki_root)
        self.raw_dir = os.path.join(self.wiki_root, "raw")
        self.cache_dir = os.path.join(self.wiki_root, "cache")
        self.logs_dir = os.path.join(self.wiki_root, "logs")
        os.makedirs(self.raw_dir, exist_ok=True)
        os.makedirs(self.cache_dir, exist_ok=True)
        os.makedirs(self.logs_dir, exist_ok=True)

        self.gate = ComplianceGate(
            audit_log_path=os.path.join(self.logs_dir, "compliance_audit.jsonl"),
        )
        self.dedup = DedupCache(
            cache_path=os.path.join(self.cache_dir, "hashes.json"),
        )
        self.sources_config = sources_config
        self._sources = None

    # ── public job callbacks (wired by the scheduler) ───────────────────

    def run_yfinance_job(self, tickers: list[str] | None = None) -> list[str]:
        """Daily hard-numbers pull. Returns list of raw/ paths written."""
        from .adapters.yfinance_adapter import YFinanceAdapter, resolve_ticker
        yfa = YFinanceAdapter()
        tickers = tickers or self._config().get("yfinance", {}).get("tickers", [])
        written: list[str] = []
        for company in tickers:
            ticker = resolve_ticker(company) if not company.isupper() else company
            try:
                data = yfa.fetch(ticker)
            except Exception as e:  # noqa: BLE001
                log.warning("yfinance fetch failed for %s: %s", ticker, e)
                continue
            body = json.dumps(data, ensure_ascii=False, indent=2, default=str)
            title = f"{data.get('company_name', ticker)} hard numbers"
            slug = _slugify(f"{ticker}-hard-numbers-{_today()}")
            path = self._ingest_candidate(
                text=body, title=title, source=f"yfinance:{ticker}",
                type_="data", tags=["hard-numbers", "yfinance", ticker.lower()],
                summary=f"Verified financials for {ticker} from SEC filings via yfinance.",
                slug=slug, origin="yfinance",
            )
            if path:
                written.append(path)
        return written

    def run_exa_job(self, companies: list[str] | None = None) -> list[str]:
        """Weekly transcript harvest. Returns list of raw/ paths written."""
        from .adapters.exa_adapter import ExaAdapter
        exa = ExaAdapter()
        companies = companies or self._config().get("exa", {}).get("companies", [])
        written: list[str] = []
        for company in companies:
            try:
                cand = exa.search_transcript(company, "latest")
            except Exception as e:  # noqa: BLE001
                log.warning("exa transcript fetch failed for %s: %s", company, e)
                continue
            text = cand.get("text", "")
            if not text:
                continue
            title = cand.get("title", f"{company} earnings transcript")
            slug = _slugify(f"{company}-transcript-{_today()}")
            path = self._ingest_candidate(
                text=text, title=title, source=cand.get("url", "exa"),
                type_="articles", tags=["transcript", "exa", _slugify(company)],
                summary=f"Earnings call transcript for {company} via Exa.",
                slug=slug, origin="exa",
            )
            if path:
                written.append(path)
        return written

    def run_rss_job(self, feed_urls: list[str] | None = None) -> list[str]:
        """Hourly announcement polling. Returns list of raw/ paths written."""
        from .adapters.rss_adapter import RSSAdapter
        feeds = feed_urls or self._config().get("rss", {}).get("feeds", [])
        if not feeds:
            return []
        written: list[str] = []
        for ann in RSSAdapter(feeds).fetch_all():
            if "error" in ann:
                continue
            text = ann.get("text", "")
            if not text:
                continue
            title = ann.get("title", "RSS announcement")
            slug = _slugify(f"rss-{title}-{_today()}")
            path = self._ingest_candidate(
                text=text, title=title, source=ann.get("url", ann.get("feed", "rss")),
                type_="articles", tags=["announcement", "rss"],
                summary=f"RSS announcement: {title[:120]}",
                slug=slug, origin="rss",
            )
            if path:
                written.append(path)
        return written

    # ── v4 Build 1: authoritative-source adapters (G8) ──────────────────────
    # cninfo (cninfo.com.cn), sse (sse.com.cn), szse (szse.cn) are first-class
    # authoritative sources per the project memory allowlist. Each adapter MUST
    # emit `disclosed:` (the upstream announcement date) — see INTEGRATION_CONTRACT.md
    # §1.2 and compliance_agent.py's `_check_insider_timeline` (B6 MNPI check).

    def run_cninfo_job(self, tickers: list[str] | None = None) -> list[str]:
        """Daily cninfo announcement pull. Returns list of raw/ paths written.

        cninfo.com.cn is the **first-class authoritative** source for A-share
        disclosures per the project memory allowlist. Each announcement is
        fetched via the official disclosure API and carries a `disclosed:`
        date from the upstream `announcementTime` field.
        """
        from .adapters.cninfo_adapter import CninfoAdapter
        adapter = CninfoAdapter()
        tickers = tickers or self._config().get("cninfo", {}).get("tickers", [])
        written: list[str] = []
        for ticker in tickers:
            try:
                announcements = adapter.fetch_announcements(ticker)
            except Exception as e:  # noqa: BLE001
                log.warning("cninfo fetch failed for %s: %s", ticker, e)
                continue
            for ann in announcements:
                if "error" in ann:
                    continue
                text = ann.get("text", "")
                if not text:
                    continue
                title = ann.get("title", f"cninfo announcement {ticker}")
                disclosed = ann.get("disclosed")  # YYYY-MM-DD from upstream
                slug = _slugify(f"cninfo-{ticker}-{title[:30]}-{disclosed or _today()}")
                path = self._ingest_candidate(
                    text=text, title=title, source=ann.get("url", f"cninfo:{ticker}"),
                    type_="articles", tags=["announcement", "cninfo", ticker.lower()],
                    summary=f"cninfo disclosure for {ticker}: {title[:120]}",
                    slug=slug, origin="cninfo",
                    disclosed=disclosed,
                )
                if path:
                    written.append(path)
        return written

    def run_sse_job(self, tickers: list[str] | None = None) -> list[str]:
        """SSE (Shanghai Stock Exchange) interim announcements. Authoritative."""
        from .adapters.sse_adapter import SSEAdapter
        adapter = SSEAdapter()
        tickers = tickers or self._config().get("sse", {}).get("tickers", [])
        written: list[str] = []
        for ticker in tickers:
            try:
                announcements = adapter.fetch_interim(ticker)
            except Exception as e:  # noqa: BLE001
                log.warning("sse fetch failed for %s: %s", ticker, e)
                continue
            for ann in announcements:
                if "error" in ann:
                    continue
                text = ann.get("text", "")
                if not text:
                    continue
                title = ann.get("title", f"sse interim {ticker}")
                disclosed = ann.get("disclosed")
                slug = _slugify(f"sse-{ticker}-{title[:30]}-{disclosed or _today()}")
                path = self._ingest_candidate(
                    text=text, title=title, source=ann.get("url", f"sse:{ticker}"),
                    type_="articles", tags=["announcement", "sse", ticker.lower()],
                    summary=f"SSE interim disclosure for {ticker}: {title[:120]}",
                    slug=slug, origin="sse",
                    disclosed=disclosed,
                )
                if path:
                    written.append(path)
        return written

    def run_szse_job(self, tickers: list[str] | None = None) -> list[str]:
        """SZSE (Shenzhen Stock Exchange) interim announcements. Authoritative."""
        from .adapters.szse_adapter import SZSEAdapter
        adapter = SZSEAdapter()
        tickers = tickers or self._config().get("szse", {}).get("tickers", [])
        written: list[str] = []
        for ticker in tickers:
            try:
                announcements = adapter.fetch_interim(ticker)
            except Exception as e:  # noqa: BLE001
                log.warning("szse fetch failed for %s: %s", ticker, e)
                continue
            for ann in announcements:
                if "error" in ann:
                    continue
                text = ann.get("text", "")
                if not text:
                    continue
                title = ann.get("title", f"szse interim {ticker}")
                disclosed = ann.get("disclosed")
                slug = _slugify(f"szse-{ticker}-{title[:30]}-{disclosed or _today()}")
                path = self._ingest_candidate(
                    text=text, title=title, source=ann.get("url", f"szse:{ticker}"),
                    type_="articles", tags=["announcement", "szse", ticker.lower()],
                    summary=f"SZSE interim disclosure for {ticker}: {title[:120]}",
                    slug=slug, origin="szse",
                    disclosed=disclosed,
                )
                if path:
                    written.append(path)
        return written

    def run_akshare_job(self, tickers: list[str] | None = None) -> list[str]:
        """Akshare A-share data pull. Behind feature flag FINWIKI_USE_AKSHARE=1.

        Akshare is a fallback source per the project memory allowlist (cninfo/
        csrc/sse/szse are first-class; akshare is corroboration-only). The
        adapter is lazy-imported so the pipeline runs without akshare installed.
        """
        if not os.getenv("FINWIKI_USE_AKSHARE"):
            log.info("akshare job skipped (set FINWIKI_USE_AKSHARE=1 to enable)")
            return []
        from .adapters.akshare_adapter import AkshareAdapter
        adapter = AkshareAdapter()
        tickers = tickers or self._config().get("akshare", {}).get("tickers", [])
        written: list[str] = []
        for ticker in tickers:
            try:
                data = adapter.fetch(ticker)
            except Exception as e:  # noqa: BLE001
                log.warning("akshare fetch failed for %s: %s", ticker, e)
                continue
            body = json.dumps(data, ensure_ascii=False, indent=2, default=str)
            title = f"{data.get('name', ticker)} akshare data"
            slug = _slugify(f"akshare-{ticker}-{_today()}")
            # Akshare is corroboration-only: source_tier=未核实 (unverified)
            # until cross-checked against cninfo/csrc per the project memory.
            path = self._ingest_candidate(
                text=body, title=title, source=f"akshare:{ticker}",
                type_="data", tags=["akshare", ticker.lower(), "unverified"],
                summary=f"Akshare A-share data for {ticker} (corroboration-only).",
                slug=slug, origin="akshare",
            )
            if path:
                written.append(path)
        return written

    def run_tushare_job(self, tickers: list[str] | None = None) -> list[str]:
        """Tushare A-share data pull. Behind feature flag FINWIKI_USE_TUSHARE=1.

        Tushare is closer to authoritative (closest to cninfo/csrc feeds) but
        still a fallback. Requires TUSHARE_TOKEN env var. Lazy-imported.
        """
        if not os.getenv("FINWIKI_USE_TUSHARE"):
            log.info("tushare job skipped (set FINWIKI_USE_TUSHARE=1 to enable)")
            return []
        from .adapters.tushare_adapter import TushareAdapter
        adapter = TushareAdapter()
        tickers = tickers or self._config().get("tushare", {}).get("tickers", [])
        written: list[str] = []
        for ticker in tickers:
            try:
                data = adapter.fetch(ticker)
            except Exception as e:  # noqa: BLE001
                log.warning("tushare fetch failed for %s: %s", ticker, e)
                continue
            body = json.dumps(data, ensure_ascii=False, indent=2, default=str)
            title = f"{data.get('name', ticker)} tushare data"
            slug = _slugify(f"tushare-{ticker}-{_today()}")
            path = self._ingest_candidate(
                text=body, title=title, source=f"tushare:{ticker}",
                type_="data", tags=["tushare", ticker.lower()],
                summary=f"Tushare A-share data for {ticker}.",
                slug=slug, origin="tushare",
            )
            if path:
                written.append(path)
        return written

    def run_inbox_file(self, path: str, raw_bytes: bytes) -> str | None:
        """Watchdog callback: ingest a file dropped into inbox/."""
        try:
            text = raw_bytes.decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            log.warning("Could not decode inbox file %s", path)
            return None
        title = os.path.basename(path)
        slug = _slugify(f"inbox-{title}-{_today()}")
        return self._ingest_candidate(
            text=text, title=title, source=f"file:{path}",
            type_="notes", tags=["inbox"],
            summary=f"File dropped into inbox/: {title}",
            slug=slug, origin="inbox",
        )

    # ── core ingest path ────────────────────────────────────────────────

    def _ingest_candidate(
        self,
        text: str,
        title: str,
        source: str,
        type_: str,
        tags: list[str],
        summary: str,
        slug: str,
        origin: str,
        disclosed: str | None = None,
    ) -> str | None:
        """Compliance gate -> dedup -> raw/ write -> log append.

        Returns the raw/ path written, or None if the candidate was
        intercepted (PII) or skipped (duplicate).

        ``disclosed`` (v4 B-3 fix): YYYY-MM-DD upstream disclosure date for
        cninfo/sse/szse adapters. ``None`` for non-disclosed sources —
        ``build_raw_frontmatter`` falls back to ``ingested``.
        """
        # 1. Compliance gate — zero-tolerance PII check.
        ok, payload = self.gate.safe_for_raw(text, source=origin)
        if not ok:
            log.warning("INTERCEPTED candidate %r: %s", slug, payload)
            return None

        # 2. Dedup — SHA256 against cache/hashes.json.
        raw_rel = f"raw/{type_}/{slug}.md"
        raw_abs = os.path.join(self.wiki_root, raw_rel)
        is_new, digest = self.dedup.check_and_register(payload, raw_rel, source=origin)
        if not is_new:
            log.info("SKIP duplicate candidate %r (sha256=%s)", slug, digest[:12])
            return None

        # 3. Write to raw/ with AGENTS.md frontmatter. raw/ is immutable.
        os.makedirs(os.path.dirname(raw_abs), exist_ok=True)
        frontmatter = build_raw_frontmatter(
            title=title, source=source, type_=type_, summary=summary, tags=tags,
            extra={"sha256": digest, "origin": origin, "compliance": "passed"},
            disclosed=disclosed,
        )
        with open(raw_abs, "w", encoding="utf-8") as f:
            f.write(frontmatter)
            f.write("\n")
            f.write(payload)

        # 4. Append to log.md (AGENTS.md append-only log invariant).
        self._append_log("ingest", f"{origin}: {title} -> {raw_rel}", raw_rel)

        log.info("INGESTED %s -> %s", slug, raw_rel)
        return raw_abs

    # ── async entry point (A1) ──────────────────────────────────────────

    async def write_raw_async(
        self,
        text: str,
        title: str,
        source: str,
        type_: str,
        tags: list[str],
        summary: str,
        slug: str,
        origin: str,
        disclosed: str | None = None,
    ) -> dict[str, Any]:
        """Async wrapper around ``_ingest_candidate``.

        Runs the sync compliance-gate + dedup + raw/ write in a thread
        executor so it does not block the event loop. Returns::

            {"path": <abs_path_or_None>, "status": "ok"|"intercepted_or_duplicate"}

        ``status == "intercepted_or_duplicate"`` covers both compliance-gate
        interceptions (PII / prompt injection) and dedup skips — in both cases
        no file was written to raw/.

        ``disclosed`` (v4 B-3 fix): passed through to ``_ingest_candidate``.
        """
        loop = asyncio.get_event_loop()
        path = await loop.run_in_executor(
            None,
            self._ingest_candidate,
            text, title, source, type_, tags, summary, slug, origin, disclosed,
        )
        if path is None:
            return {"path": None, "status": "intercepted_or_duplicate"}
        return {"path": path, "status": "ok"}

    # ── helpers ─────────────────────────────────────────────────────────

    def _config(self) -> dict[str, Any]:
        if self._sources is None:
            self._sources = _load_yaml(self.sources_config)
        return self._sources

    def _append_log(self, operation: str, detail: str, pages: str) -> None:
        """Append to wiki/log.md (AGENTS.md format: ## [YYYY-MM-DD] operation | Description)."""
        log_path = os.path.join(self.wiki_root, "log.md")
        ts = _today()
        entry = f"## [{ts}] {operation} | {detail} (pages: {pages})\n"
        # Append-only — never edit existing entries.
        mode = "a" if os.path.exists(log_path) else "w"
        with open(log_path, mode, encoding="utf-8") as f:
            if mode == "w":
                f.write("# FinWiki Operations Log\n\n> Append-only. AGENTS.md format.\n\n")
            f.write(entry)


def _load_yaml(path: str) -> dict[str, Any]:
    """Minimal YAML loader for the flat config files we ship.

    We avoid a PyYAML dependency by parsing only the simple ``key: value`` and
    ``- item`` forms our config files use. If the config is absent or
    unparseable we return {} — the pipeline falls back to empty source lists.
    """
    if not os.path.exists(path):
        return {}
    config: dict[str, Any] = {}
    current_key: str | None = None
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            raw = line.rstrip("\n")
            stripped = raw.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("- ") and current_key is not None:
                val = stripped[2:].strip()
                if isinstance(config.get(current_key), list):
                    config[current_key].append(val)
                else:
                    config[current_key] = [val]
                continue
            if ":" in raw and not raw.startswith(" "):
                key, _, val = raw.partition(":")
                key = key.strip()
                val = val.strip()
                current_key = key
                if val:
                    config[key] = val
                else:
                    config[key] = []
    return config
