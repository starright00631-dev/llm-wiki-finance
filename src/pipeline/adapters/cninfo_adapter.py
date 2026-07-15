# cninfo_adapter.py — cninfo.com.cn official disclosure API adapter
#
# cninfo (巨潮资讯网) is the **first-class authoritative** source for A-share
# disclosures per the project memory allowlist. It hosts the official
# announcement repository for SSE, SZSE, and BSE listings — every listed
# company's mandatory disclosures (年报/季报/临时公告) flow through here.
#
# v4 G8 (authoritative-source allowlist): cninfo is first-class.
# v4 B-3 (disclosed: field): this adapter emits `disclosed:` from the upstream
#   `announcementTime` field so compliance_agent's MNPI timeline check can run.
#
# Zero-dep design (G3): this adapter uses only stdlib urllib + json. No extra
# pip dependency is added to the core path. Network calls happen only at
# runtime (when the scheduler invokes `run_cninfo_job`); at build time the
# module is importable but makes no fetches (per v4 G10).
#
# API reference (公开, no auth required for the announcement-list endpoint):
#   POST http://www.cninfo.com.cn/new/hisAnnouncement/query
#   Form params: stock, tabName=full, pageSize, pageNum, category, seDate
#   Returns JSON with announcement list including:
#     - announcementTitle
#     - announcementTime (ms since epoch — converted to YYYY-MM-DD)
#     - adjunctUrl (the relative path to the PDF/HTML)
#     - secCode, secName
#
# The PDF/HTML adjunct is fetched in a second call and converted to text.

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone, timedelta
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

log = logging.getLogger("finwiki.adapter.cninfo")

# cninfo endpoints (public, no auth required for announcement list)
_CNINFO_LIST_URL = "http://www.cninfo.com.cn/new/hisAnnouncement/query"
_CNINFO_BASE = "http://www.cninfo.com.cn"
_CNINFO_ADJUNCT = "http://www.cninfo.com.cn/new/announcement/download"

# Beijing time (UTC+8) — cninfo announcements are timestamped in CST
_CST = timezone(timedelta(hours=8))

# Sensible defaults; tunable via env for test isolation
_TIMEOUT = float(os.getenv("CNINFO_TIMEOUT", "15"))
_USER_AGENT = os.getenv(
    "CNINFO_UA",
    "Mozilla/5.0 (compatible; FinWikiBot/1.0; +https://finwiki.local)",
)


def _post_form(url: str, form: dict[str, str], timeout: float = _TIMEOUT) -> dict[str, Any]:
    """POST a form-encoded request and return parsed JSON.

    Uses stdlib urllib only (zero pip deps). Raises on non-200 or JSON error.
    """
    data = urlencode(form).encode("utf-8")
    req = Request(
        url, data=data, method="POST",
        headers={
            "User-Agent": _USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json, text/plain, */*",
            # cninfo rejects requests without a Referer
            "Referer": "http://www.cninfo.com.cn/new/commonUrl?url=disclosure/list/notice",
        },
    )
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def _ms_to_date(ms: int | None) -> str | None:
    """Convert cninfo's announcementTime (ms since epoch) to YYYY-MM-DD (CST)."""
    if not ms:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000.0, tz=_CST).strftime("%Y-%m-%d")
    except (ValueError, TypeError, OverflowError, OSError):
        return None


def _fetch_adjunct_text(adjunct_url: str, timeout: float = _TIMEOUT) -> str:
    """Fetch the announcement body text from a cninfo adjunct URL.

    cninfo serves both HTML and PDF adjuncts. For HTML we extract text via a
    simple regex strip (no extra deps); for PDFs we return a metadata stub
    noting `extraction_status: ocr-needed` per AGENTS.md (PDF text extraction
    is the responsibility of the ingest pipeline, not this adapter).
    """
    if not adjunct_url:
        return ""
    url = adjunct_url if adjunct_url.startswith("http") else _CNINFO_BASE + adjunct_url
    try:
        req = Request(url, headers={"User-Agent": _USER_AGENT})
        with urlopen(req, timeout=timeout) as resp:
            content_type = resp.headers.get("Content-Type", "")
            raw = resp.read()
    except Exception as e:  # noqa: BLE001
        log.warning("cninfo adjunct fetch failed for %s: %s", url, e)
        return ""

    if "pdf" in content_type.lower() or url.lower().endswith(".pdf"):
        # Per AGENTS.md: PDFs are single-source ingests handled by ingest.py.
        # Return a metadata stub — the pipeline's PDF extractor will replace it.
        return f"[PDF adjunct at {url} — extraction_status: ocr-needed]"

    text = raw.decode("utf-8", errors="replace")
    # Strip HTML tags (zero-dep; we do NOT add BeautifulSoup to the core path)
    text = re.sub(r"<script[^>]*>.*?</script>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<style[^>]*>.*?</style>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"&amp;", "&", text)
    text = re.sub(r"&lt;", "<", text)
    text = re.sub(r"&gt;", ">", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


class CninfoAdapter:
    """Wraps the cninfo.com.cn disclosure API.

    Returns normalized candidate dicts. Does NOT write to raw/ — the
    IngestOrchestrator's `run_cninfo_job` handles compliance gate + dedup +
    raw/ write.

    Each returned announcement dict has:
        title:     str   — announcement title
        text:      str   — extracted body text (HTML stripped; PDFs stubbed)
        url:       str   — canonical cninfo URL
        disclosed: str   — YYYY-MM-DD (CST) announcement date from upstream
        sec_code:  str   — the security code (e.g. '000002')
        sec_name:  str   — the security name (e.g. '万科A')
    """

    def __init__(self, timeout: float = _TIMEOUT) -> None:
        self.timeout = timeout

    def fetch_announcements(
        self,
        ticker: str,
        *,
        category: str = "",
        page_size: int = 30,
        lookback_days: int = 30,
    ) -> list[dict[str, Any]]:
        """Fetch recent announcements for ``ticker`` (a stock code like '000002').

        ``category`` filters by cninfo category code (e.g. 'category_ndbg_szsh'
        for annual reports). Empty string = all categories.

        ``lookback_days`` bounds the date range (default 30 days back).
        """
        # Build date range (CST)
        today_cst = datetime.now(tz=_CST)
        start = (today_cst - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
        end = today_cst.strftime("%Y-%m-%d")
        date_range = f"{start}~{end}"

        form = {
            "stock": ticker,
            "tabName": "full",
            "pageSize": str(page_size),
            "pageNum": "1",
            "column": "szse",  # szse main board; cninfo dispatches by stock prefix
            "category": category,
            "seDate": date_range,
            "isHLtitle": "true",
        }
        try:
            payload = _post_form(_CNINFO_LIST_URL, form, timeout=self.timeout)
        except Exception as e:  # noqa: BLE001
            return [{"error": str(e), "ticker": ticker}]

        announcements = payload.get("announcements") or []
        out: list[dict[str, Any]] = []
        for ann in announcements:
            title = ann.get("announcementTitle", "").strip()
            if not title:
                continue
            disclosed = _ms_to_date(ann.get("announcementTime"))
            adjunct_url = ann.get("adjunctUrl", "")
            text = _fetch_adjunct_text(adjunct_url) if adjunct_url else ""
            url = _CNINFO_BASE + adjunct_url if adjunct_url else _CNINFO_BASE
            out.append({
                "title": title,
                "text": text,
                "url": url,
                "disclosed": disclosed or datetime.now(_CST).strftime("%Y-%m-%d"),
                "sec_code": ann.get("secCode", ticker),
                "sec_name": ann.get("secName", ""),
            })
        return out
