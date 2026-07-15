# fetcher.py -- generic urllib GET fetcher for audit gates
#
# Mirrors the _TIMEOUT env pattern from cninfo_adapter.py:50.
# Zero-dep: stdlib urllib only (no requests). Handles HTTPS.
# Returns status_code=0 on network error so callers can branch cleanly.

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.request import Request, urlopen
from urllib.error import URLError

_TIMEOUT = float(os.getenv("AUDIT_FETCH_TIMEOUT", "15"))
_USER_AGENT = os.getenv(
    "AUDIT_UA",
    "Mozilla/5.0 (compatible; FinWikiAuditBot/1.0)",
)


@dataclass
class FetchResult:
    """Result of an HTTP GET fetch."""

    status_code: int
    body: str
    sha256: str
    fetched_at: str


def fetch_url(url: str, timeout: float | None = None) -> FetchResult:
    """GET a URL and return a FetchResult with body, sha256, and timestamp.

    On any network error (DNS, connection refused, timeout, SSL), returns
    FetchResult(status_code=0, body="", sha256=hash_of_empty, ...).
    The sha256 of the empty body is returned so the field is always populated.
    """
    to = float(timeout) if timeout is not None else _TIMEOUT
    fetched_at = datetime.now(timezone.utc).isoformat()

    req = Request(url, headers={"User-Agent": _USER_AGENT})
    try:
        with urlopen(req, timeout=to) as resp:
            raw = resp.read()
            status = resp.getcode() if hasattr(resp, "getcode") else 200
    except (URLError, OSError, TimeoutError):
        return FetchResult(
            status_code=0,
            body="",
            sha256=hashlib.sha256(b"").hexdigest(),
            fetched_at=fetched_at,
        )

    body = raw.decode("utf-8", errors="replace")
    return FetchResult(
        status_code=status,
        body=body,
        sha256=hashlib.sha256(raw).hexdigest(),
        fetched_at=fetched_at,
    )
