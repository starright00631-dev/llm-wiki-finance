# g11_url_status.py -- Gate G11: URL status check
#
# Closes exploit E1: agent sets source_url to any non-empty string and
# S_trace is awarded 1.0 without verifying the URL is actually fetchable.
# This gate performs a real HTTP GET and requires a 200 response.

from __future__ import annotations

from . import GateResult, fatal_result, pass_result
from .fetcher import fetch_url

GATE_NAME = "G11_url_status"


def gate_url_status(source_url: str, timeout: float | None = None) -> GateResult:
    """Verify ``source_url`` is HTTP-200 fetchable.

    FATAL if:
      - ``source_url`` is empty/None
      - the HTTP GET returns a non-200 status (including 0 on network error)
    """
    if not source_url:
        return fatal_result(
            GATE_NAME,
            "source_url is empty",
            "",
        )
    result = fetch_url(source_url, timeout=timeout)
    if result.status_code != 200:
        return fatal_result(
            GATE_NAME,
            f"source_url returned HTTP {result.status_code}, not 200",
            "",
        )
    return pass_result(GATE_NAME, f"HTTP 200 OK")
