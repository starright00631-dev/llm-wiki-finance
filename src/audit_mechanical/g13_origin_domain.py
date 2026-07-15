# g13_origin_domain.py -- Gate G13: Origin-domain proof
#
# Closes exploit E4/N6: agent writes `origin: cninfo` in both raw+wiki
# frontmatter, but the actual source_url domain doesn't match. This gate
# verifies the origin label is consistent with the source_url domain.
#
# Domain mapping (per project_memory AUTHORITATIVE_SOURCES):
#   cninfo        → cninfo.com.cn
#   csrc          → csrc.gov.cn
#   stats.gov.cn  → stats.gov.cn
#   sse           → sse.com.cn
#   szse          → szse.cn
#   research_report → (any domain allowed, but S_auth=0.6 not 1.0)
#   unverified      → (any domain allowed, but S_auth=0.0)

from __future__ import annotations

from urllib.parse import urlparse

from . import GateResult, fatal_result, pass_result

GATE_NAME = "G13_origin_domain"

ORIGIN_DOMAIN_MAP: dict[str, str] = {
    "cninfo": "cninfo.com.cn",
    "csrc": "csrc.gov.cn",
    "stats.gov.cn": "stats.gov.cn",
    "sse": "sse.com.cn",
    "szse": "szse.cn",
}


def gate_origin_domain(origin: str, source_url: str) -> GateResult:
    """Verify ``origin`` matches the actual domain of ``source_url``.

    FATAL if:
      - ``origin`` is a known authoritative label but ``source_url``'s
        domain does not contain the expected domain.

    Origins not in ``ORIGIN_DOMAIN_MAP`` (e.g. ``research_report``,
    ``unverified``) have no domain constraint and always pass.
    """
    if origin not in ORIGIN_DOMAIN_MAP:
        return pass_result(
            GATE_NAME,
            f"origin '{origin}' has no domain constraint",
        )
    expected_domain = ORIGIN_DOMAIN_MAP[origin]
    try:
        parsed = urlparse(source_url)
        actual_domain = parsed.netloc.lower()
        if actual_domain.startswith("www."):
            actual_domain = actual_domain[4:]
    except Exception:
        return fatal_result(
            GATE_NAME,
            f"could not parse source_url: {source_url}",
            "",
        )
    if expected_domain not in actual_domain:
        return fatal_result(
            GATE_NAME,
            f"origin '{origin}' requires domain '{expected_domain}', "
            f"but source_url domain is '{actual_domain}'",
            "",
        )
    return pass_result(
        GATE_NAME,
        f"origin '{origin}' matches domain '{actual_domain}'",
    )
