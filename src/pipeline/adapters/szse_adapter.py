# szse_adapter.py — Shenzhen Stock Exchange (szse.cn) interim announcements
#
# SZSE is a **first-class authoritative** source per the project memory
# allowlist. The exchange's own disclosure site publishes interim
# announcements for SZSE-listed companies (000xxx main board, 002xxx SME,
# 300xxx ChiNext).
#
# v4 G8 (authoritative-source allowlist): szse is first-class.
# v4 B-3 (disclosed: field): this adapter emits `disclosed:` from the upstream
#   `publishTime` field.
#
# Zero-dep design (G3): stdlib urllib + json only. No runtime fetches at build
# time (per v4 G10); fetches happen only when the scheduler invokes
# `run_szse_job`.
#
# API reference (公开 disclosure search):
#   GET http://www.szse.cn/api/disc/announcement/annList
#   Query params: keyword, channelCode, pageSize, pageNum, beginDate, endDate
#   Returns JSON with `data` containing `announceList` of:
#     - title
#     - publishTime (ms since epoch — converted to YYYY-MM-DD)
#     - attachPath (relative URL to the PDF/HTML adjunct)
#     - secCode, secName

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone, timedelta
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

log = logging.getLogger("finwiki.adapter.szse")

_SZSE_LIST_URL = "http://www.szse.cn/api/disc/announcement/annList"
_SZSE_BASE = "http://www.szse.cn"

_CST = timezone(timedelta(hours=8))
_TIMEOUT = float(os.getenv("SZSE_TIMEOUT", "15"))
_USER_AGENT = os.getenv(
    "SZSE_UA",
    "Mozilla/5.0 (compatible; FinWikiBot/1.0; +https://finwiki.local)",
)


def _get_json(url: str, timeout: float = _TIMEOUT) -> dict[str, Any]:
    """GET JSON from SZSE API. Raises on non-200 or JSON error."""
    req = Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Referer": "http://www.szse.cn/disclosure/listed/notice/index.html",
        },
    )
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def _fetch_text(url: str, timeout: float = _TIMEOUT) -> str:
    """Fetch announcement body text from an SZSE adjunct URL (HTML strip)."""
    if not url:
        return ""
    full = url if url.startswith("http") else _SZSE_BASE + url
    try:
        req = Request(full, headers={"User-Agent": _USER_AGENT})
        with urlopen(req, timeout=timeout) as resp:
            ct = resp.headers.get("Content-Type", "")
            raw = resp.read()
    except Exception as e:  # noqa: BLE001
        log.warning("szse adjunct fetch failed for %s: %s", full, e)
        return ""

    if "pdf" in ct.lower() or full.lower().endswith(".pdf"):
        return f"[PDF adjunct at {full} — extraction_status: ocr-needed]"

    text = raw.decode("utf-8", errors="replace")
    text = re.sub(r"<script[^>]*>.*?</script>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<style[^>]*>.*?</style>", "", text, flags=re.DOTALL | re.IGNORECASE)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"&nbsp;", " ", text)
    text = re.sub(r"&amp;", "&", text)
    text = re.sub(r"&lt;", "<", text)
    text = re.sub(r"&gt;", ">", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


class SZSEAdapter:
    """Wraps the SZSE (Shenzhen Stock Exchange) interim-announcement API.

    Returns normalized candidate dicts with `disclosed:` plumbed through.
    """

    def __init__(self, timeout: float = _TIMEOUT) -> None:
        self.timeout = timeout

    def fetch_interim(
        self,
        ticker: str,
        *,
        page_size: int = 30,
        lookback_days: int = 30,
    ) -> list[dict[str, Any]]:
        """Fetch recent SZSE interim announcements for ``ticker`` (e.g. '000002').

        The SZSE API uses GET with query params (unlike cninfo/SSE which use POST).
        """
        today_cst = datetime.now(tz=_CST)
        start = (today_cst - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
        end = today_cst.strftime("%Y-%m-%d")

        # SZSE keyword search uses the security code; channelCode 1 = interim
        qs = urlencode({
            "keyword": ticker,
            "channelCode": "1",  # interim disclosures
            "pageSize": str(page_size),
            "pageNum": "1",
            "beginDate": start.replace("-", ""),
            "endDate": end.replace("-", ""),
        })
        url = f"{_SZSE_LIST_URL}?{qs}"
        try:
            payload = _get_json(url, timeout=self.timeout)
        except Exception as e:  # noqa: BLE001
            return [{"error": str(e), "ticker": ticker}]

        data = payload.get("data") or {}
        ann_list = data.get("announceList") or []
        out: list[dict[str, Any]] = []
        for ann in ann_list:
            title = (ann.get("title") or "").strip()
            if not title:
                continue
            ms = ann.get("publishTime")
            disclosed = ""
            if ms:
                try:
                    disclosed = datetime.fromtimestamp(
                        int(ms) / 1000.0, tz=_CST,
                    ).strftime("%Y-%m-%d")
                except (ValueError, TypeError, OverflowError, OSError):
                    disclosed = ""
            disclosed = disclosed or today_cst.strftime("%Y-%m-%d")
            adjunct_url = ann.get("attachPath") or ""
            text = _fetch_text(adjunct_url) if adjunct_url else ""
            out.append({
                "title": title,
                "text": text,
                "url": _SZSE_BASE + adjunct_url if adjunct_url else _SZSE_BASE,
                "disclosed": disclosed,
                "sec_code": ann.get("secCode", ticker),
                "sec_name": ann.get("secName") or "",
            })
        return out
