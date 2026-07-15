# sse_adapter.py — Shanghai Stock Exchange (sse.com.cn) interim announcements
#
# SSE is a **first-class authoritative** source per the project memory
# allowlist. The exchange's own disclosure site (http://www.sse.com.cn/)
# publishes interim announcements for SSE-listed companies (600xxx, 601xxx,
# 603xxx, 605xxx, 688xxx STAR market).
#
# v4 G8 (authoritative-source allowlist): sse is first-class.
# v4 B-3 (disclosed: field): this adapter emits `disclosed:` from the upstream
#   `noticeDate` / `noticeTime` field.
#
# Zero-dep design (G3): stdlib urllib + json only. No runtime fetches at build
# time (per v4 G10); fetches happen only when the scheduler invokes
# `run_sse_job`.
#
# API reference (公开 disclosure search):
#   POST http://query.sse.com.cn/infodisplay/queryLatestBulletinNew.do
#   Form params: jsonCallBack, isSpf, isNotice, BEGIN_DATE, END_DATE,
#                TITLE, SECURITY_CODE, pageNum, pageSize
#   Returns JSON wrapped in jsonp-style callback; the wrapper is stripped
#   before parsing.

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone, timedelta
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

log = logging.getLogger("finwiki.adapter.sse")

_SSE_LIST_URL = "http://query.sse.com.cn/infodisplay/queryLatestBulletinNew.do"
_SSE_BASE = "http://www.sse.com.cn"

_CST = timezone(timedelta(hours=8))
_TIMEOUT = float(os.getenv("SSE_TIMEOUT", "15"))
_USER_AGENT = os.getenv(
    "SSE_UA",
    "Mozilla/5.0 (compatible; FinWikiBot/1.0; +https://finwiki.local)",
)


def _post_form(url: str, form: dict[str, str], timeout: float = _TIMEOUT) -> dict[str, Any]:
    """POST form-encoded request, strip jsonp wrapper, return parsed JSON."""
    data = urlencode(form).encode("utf-8")
    req = Request(
        url, data=data, method="POST",
        headers={
            "User-Agent": _USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json, text/javascript, */*",
            "Referer": "http://www.sse.com.cn/disclosure/list/infoservice/",
        },
    )
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    # Strip jsonp wrapper: callback({...}); -> {...}
    m = re.search(r"\((\{.*\})\)\s*;?\s*$", raw, re.DOTALL)
    if m:
        raw = m.group(1)
    return json.loads(raw)


def _fetch_text(url: str, timeout: float = _TIMEOUT) -> str:
    """Fetch announcement body text from an SSE bulletin URL (HTML strip)."""
    if not url:
        return ""
    full = url if url.startswith("http") else _SSE_BASE + url
    try:
        req = Request(full, headers={"User-Agent": _USER_AGENT})
        with urlopen(req, timeout=timeout) as resp:
            ct = resp.headers.get("Content-Type", "")
            raw = resp.read()
    except Exception as e:  # noqa: BLE001
        log.warning("sse adjunct fetch failed for %s: %s", full, e)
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


class SSEAdapter:
    """Wraps the SSE (Shanghai Stock Exchange) interim-announcement API.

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
        """Fetch recent SSE interim announcements for ``ticker`` (e.g. '600519').

        Only the security code is required; the exchange's own dispatch handles
        the listing-board routing.
        """
        today_cst = datetime.now(tz=_CST)
        start = (today_cst - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
        end = today_cst.strftime("%Y-%m-%d")

        form = {
            "jsonCallBack": "jsonpCallback",  # SSE always wraps in this
            "isSpf": "false",
            "isNotice": "true",
            "BEGIN_DATE": start.replace("-", ""),
            "END_DATE": end.replace("-", ""),
            "TITLE": "",
            "SECURITY_CODE": ticker,
            "pageNum": "1",
            "pageSize": str(page_size),
        }
        try:
            payload = _post_form(_SSE_LIST_URL, form, timeout=self.timeout)
        except Exception as e:  # noqa: BLE001
            return [{"error": str(e), "ticker": ticker}]

        bulletins = payload.get("result") or []
        out: list[dict[str, Any]] = []
        for b in bulletins:
            title = (b.get("title") or b.get("TITLE") or "").strip()
            if not title:
                continue
            # SSE returns noticeDate as YYYY-MM-DD or noticeTime as ms epoch
            disclosed = b.get("noticeDate") or b.get("NOTICE_DATE") or ""
            if not disclosed and b.get("noticeTime"):
                try:
                    disclosed = datetime.fromtimestamp(
                        int(b["noticeTime"]) / 1000.0, tz=_CST,
                    ).strftime("%Y-%m-%d")
                except (ValueError, TypeError, OverflowError, OSError):
                    disclosed = ""
            disclosed = (disclosed or "").strip() or today_cst.strftime("%Y-%m-%d")
            adjunct_url = b.get("URL") or b.get("url") or ""
            text = _fetch_text(adjunct_url) if adjunct_url else ""
            out.append({
                "title": title,
                "text": text,
                "url": _SSE_BASE + adjunct_url if adjunct_url else _SSE_BASE,
                "disclosed": disclosed,
                "sec_code": ticker,
                "sec_name": b.get("securityName") or b.get("SECURITY_NAME") or "",
            })
        return out
