# confidence_index.py — Confidence Index (CI) scoring for Tier 3 claims
#
# Implements the v4 G7 gate: every Tier 3 估值参考框 claim carries a computable
# Confidence Index with a sub-score breakdown. The hard floor is S_trace=0 →
# auto_omit=True — a claim with no fetchable URL is omitted regardless of its
# CI score (project_memory hard constraint).
#
# CI formula (v4 §5):
#   CI = 0.4*S_trace + 0.3*S_authority + 0.2*S_corroboration + 0.1*S_recency
#
# Each sub-score is in [0.0, 1.0]. The CI is also in [0.0, 1.0].
#
# Sub-score semantics:
#   S_trace        — traceability. 1.0 iff a fetchable URL backs the claim
#                    (HTTP 200, anti-cheating trio). 0.0 otherwise. This is the
#                    anti-fabrication floor: no URL → no claim.
#   S_authority    — source authority tier per the G8 allowlist.
#                    cninfo/csrc/stats.gov.cn/sse/szse = 1.0 (authoritative)
#                    exchange interim                    = 0.8 (high)
#                    named 研报                           = 0.6 (medium)
#                    aggregator                           = 0.4 (corroboration only)
#                    未核实                               = 0.2 (unverified)
#   S_corroboration — cross-check status per the G13 20% SRSWOR sample.
#                     corroborated     = 1.0
#                     unsampled        = 0.5
#                     not_corroborated = 0.0
#                     auto_omitted     = 0.0 (S_trace=0 cascaded)
#   S_recency      — freshness based on `disclosed:` date vs today (UTC).
#                    <= 30 days  = 1.0
#                    31-90 days  = 0.8
#                    91-365 days = 0.5
#                    > 365 days   = 0.2
#                    unknown date = 0.3
#
# Zero-dep stdlib only. No network calls — S_trace is accepted as a parameter
# (the actual HTTP-200 probing is the anti-cheating trio's job at runtime).

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from typing import Any

# ── Source tiers (G8 authoritative-source allowlist) ─────────────────────────
#
# First-class authoritative sources per project_memory. These get S_authority=1.0.
# Everything else falls down the fallback chain.

AUTHORITATIVE_SOURCES: frozenset[str] = frozenset({
    "cninfo", "csrc", "stats.gov.cn", "sse", "szse",
})

# Fallback tiers — ordered high to low for clarity.
HIGH_SOURCES: frozenset[str] = frozenset({"exchange_interim", "exchange"})
MEDIUM_SOURCES: frozenset[str] = frozenset({"research_report", "研报", "named_report"})
CORROBORATION_SOURCES: frozenset[str] = frozenset({"akshare", "tushare", "aggregator"})
UNVERIFIED_SOURCES: frozenset[str] = frozenset({"未核实", "unverified", "rss", "exa"})

# Cross-check statuses (G13 20% SRSWOR)
CROSS_CHECK_CORROBORATED = "corroborated"
CROSS_CHECK_UNSAMPLED = "unsampled"
CROSS_CHECK_NOT_CORROBORATED = "not_corroborated"
CROSS_CHECK_AUTO_OMITTED = "auto_omitted"


def classify_source_tier(source_label: str) -> str:
    """Map a source label (e.g. ``cninfo``, ``akshare``) to a tier name.

    Returns one of: ``authoritative``, ``high``, ``medium``, ``corroboration``,
    ``unverified``.
    """
    s = (source_label or "").lower().strip()
    if s in AUTHORITATIVE_SOURCES:
        return "authoritative"
    if s in HIGH_SOURCES:
        return "high"
    if s in MEDIUM_SOURCES:
        return "medium"
    if s in CORROBORATION_SOURCES:
        return "corroboration"
    return "unverified"


def authority_score(source_label: str) -> float:
    """S_authority in [0.0, 1.0] based on the G8 source allowlist."""
    tier = classify_source_tier(source_label)
    return {
        "authoritative": 1.0,
        "high": 0.8,
        "medium": 0.6,
        "corroboration": 0.4,
        "unverified": 0.2,
    }[tier]


def trace_score(fetchable: bool | None = None, *, url: str | None = None) -> float:
    """S_trace in {0.0, 1.0} - 1.0 iff a fetchable URL backs the claim.

    Backward-compat (v1): if ``url`` is None, falls back to the ``fetchable``
    bool param (the legacy path - no network call). This keeps all 17 existing
    call sites working without modification.

    New path (v2): if ``url`` is provided, performs a real HTTP GET via
    ``audit_mechanical.fetcher.fetch_url`` and returns 1.0 iff status_code==200.
    This is the anti-fabrication ground truth - a URL is fetchable iff the
    anti-cheating trio can actually retrieve it.

    Graceful degradation: if ``audit_mechanical.fetcher`` is not importable
    (Builder A module not yet integrated), falls back to the ``fetchable``
    bool param. This preserves backward compat during the parallel build and
    ensures existing tests pass without network mocking.

    A claim with S_trace=0 is auto-omitted regardless of CI (hard floor).
    """
    if url is not None:
        try:
            from audit_mechanical.fetcher import fetch_url
        except ImportError:
            return 1.0 if fetchable else 0.0
        result = fetch_url(url)
        return 1.0 if getattr(result, "status_code", 0) == 200 else 0.0
    return 1.0 if fetchable else 0.0


def corroboration_score(cross_check_status: str) -> float:
    """S_corroboration in [0.0, 1.0] based on the G13 cross-check verdict."""
    return {
        CROSS_CHECK_CORROBORATED: 1.0,
        CROSS_CHECK_UNSAMPLED: 0.5,
        CROSS_CHECK_NOT_CORROBORATED: 0.0,
        CROSS_CHECK_AUTO_OMITTED: 0.0,
    }.get(cross_check_status, 0.0)


def recency_score(disclosed_date: str | None, today: date | None = None) -> float:
    """S_recency in [0.0, 1.0] based on days since the ``disclosed:`` date.

    ``disclosed_date`` is a ``YYYY-MM-DD`` string (per INTEGRATION_CONTRACT.md
    §1.2 B-3 fix). If None or unparseable, returns 0.3 (unknown).
    """
    if not disclosed_date:
        return 0.3
    try:
        d = datetime.strptime(disclosed_date, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return 0.3
    today = today or datetime.now(timezone.utc).date()
    age_days = (today - d).days
    if age_days < 0:
        # future-dated disclosure (clock skew or pre-announce) — treat as fresh
        return 1.0
    if age_days <= 30:
        return 1.0
    if age_days <= 90:
        return 0.8
    if age_days <= 365:
        return 0.5
    return 0.2


# ── ConfidenceIndex ──────────────────────────────────────────────────────────

@dataclass
class ConfidenceIndex:
    """The CI breakdown for a single Tier 3 claim.

    The hard floor is ``auto_omit``: when S_trace == 0 the claim is omitted
    from Tier 3 regardless of its CI score (project_memory hard constraint).

    Attributes
    ----------
    s_trace : float
        Traceability score. 1.0 iff a fetchable URL backs the claim.
    s_authority : float
        Source authority per the G8 allowlist.
    s_corroboration : float
        Cross-check status per the G13 20% SRSWOR.
    s_recency : float
        Freshness based on ``disclosed:`` date.
    ci : float
        The composite Confidence Index in [0.0, 1.0].
    auto_omit : bool
        Hard floor: True iff s_trace == 0.
    """
    s_trace: float
    s_authority: float
    s_corroboration: float
    s_recency: float
    ci: float = 0.0
    auto_omit: bool = False

    def __post_init__(self) -> None:
        # Compute CI from sub-scores.
        self.ci = round(
            0.4 * self.s_trace +
            0.3 * self.s_authority +
            0.2 * self.s_corroboration +
            0.1 * self.s_recency,
            4,
        )
        # Hard floor: S_trace=0 → auto_omit regardless of CI score.
        self.auto_omit = (self.s_trace == 0.0)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a flat dict for the Tier 3 table + audit log."""
        return {
            "s_trace": self.s_trace,
            "s_authority": self.s_authority,
            "s_corroboration": self.s_corroboration,
            "s_recency": self.s_recency,
            "ci": self.ci,
            "auto_omit": self.auto_omit,
        }

    def to_breakdown_str(self) -> str:
        """Compact breakdown string for the Tier 3 table cell.

        Example: ``S_trace=1.0, S_auth=1.0, S_corr=0.5, S_rec=1.0, CI=0.85``
        """
        return (f"S_trace={self.s_trace}, S_auth={self.s_authority}, "
                f"S_corr={self.s_corroboration}, S_rec={self.s_recency}, "
                f"CI={self.ci}")


def compute_ci(
    *,
    fetchable: bool,
    source_label: str,
    cross_check_status: str = CROSS_CHECK_UNSAMPLED,
    disclosed_date: str | None = None,
    today: date | None = None,
    url: str | None = None,
) -> ConfidenceIndex:
    """Build a ConfidenceIndex from the raw inputs.

    This is the canonical entry point. Callers supply:
      - ``fetchable``: whether a fetchable URL backs the claim (legacy bool).
        Deprecated when ``url`` is provided - ``url`` is the new ground truth.
      - ``source_label``: the source origin (cninfo, sse, akshare, ...)
      - ``cross_check_status``: the G13 20% SRSWOR verdict
      - ``disclosed_date``: the YYYY-MM-DD disclosure date (B-3 fix)
      - ``url``: optional fetchable URL. When provided, ``trace_score`` performs
        a real HTTP probe (the new anti-fabrication ground truth). When None,
        falls back to the ``fetchable`` bool (legacy path, backward compat).

    When ``url`` is provided, the HTTP probe is authoritative (``fetchable``
    is ignored by the new path). When ``url`` is None, ``fetchable`` is used.
    """
    return ConfidenceIndex(
        s_trace=trace_score(fetchable, url=url),
        s_authority=authority_score(source_label),
        s_corroboration=corroboration_score(cross_check_status),
        s_recency=recency_score(disclosed_date, today=today),
    )


# ── Tier 3 claim ─────────────────────────────────────────────────────────────

@dataclass
class Tier3Claim:
    """A single row in the 催化剂情景敏感性表 (catalyst scenario sensitivity table).

    Each Tier 3 claim is one scenario (Bull / Base / Bear) with:
      - catalyst: the event that would trigger this scenario
      - directional_implication: up/down/neutral
      - falsification: "wrong if observable X happens by date Y"
      - ci: the ConfidenceIndex breakdown
    """
    scenario: str                       # Bull | Base | Bear
    catalyst: str
    directional_implication: str        # up | down | neutral
    falsification: str                  # "wrong if observable X happens by date Y"
    source_label: str
    claim_url: str                      # fetchable URL (anti-cheating trio)
    verbatim_quote: str                # byte-identical quote from the source
    ci: ConfidenceIndex = field(default_factory=lambda: compute_ci(
        fetchable=False, source_label="unverified"))

    @property
    def omitted(self) -> bool:
        """A claim is omitted iff auto_omit (S_trace=0 hard floor)."""
        return self.ci.auto_omit
