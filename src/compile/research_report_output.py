# research_report_output.py — Four-tier research report renderer (v5 §5.2)
#
# Implements the NEW output type that proves the OutputTypeRegistry is
# genuinely pluggable. The minutes renderer has 3 tiers (会议口径 /
# 公开数据核实 / 估值参考框); the research_report renderer has 4
# (摘要 / 财务核实 / 风险因子 / 估值参考框). Because the registry dispatches
# on typed payloads (not positional tuples), adding this output type
# required zero changes to minutes' renderer or to the orchestrator
# (resolves v5.0 N-1).
#
# Maps to proposal §finance "投研报告自动编译":
#   - Tier 1 摘要 (Abstract): company/industry summary, no hard numbers.
#   - Tier 2 财务核实 (Financial Verification): revenue, EPS, margins —
#     each with fetchable URL + verbatim quote + CI breakdown (reuses v4
#     Tier2Claim).
#   - Tier 3 风险因子 (Risk Factors): regulatory/market/operational risks
#     with falsification criteria.
#   - Tier 4 估值参考框 (Valuation Frame): reuses v4 Tier3ValuationFrame —
#     Bull/Base/Bear sensitivity table with CI.
#   - Cross-meeting wiki layer: synthesized article with dual-links.
#
# Anti-cheating enforcement (same six-gate stack as minutes, v5 §10):
#   - Tier 2 claims reuse Tier2Claim's auto-omit hard floor (S_trace=0).
#   - Tier 3 RiskFactorClaim enforces fetchable source_url + CI breakdown.
#   - Tier 4 reuses Tier3ValuationFrame's auto-omit hard floor.
#
# Zero-dep stdlib only (dataclasses, pathlib, datetime, typing).

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from .confidence_index import (
    ConfidenceIndex,
    classify_source_tier,
    compute_ci,
    CROSS_CHECK_UNSAMPLED,
)
from .minutes_output import (
    Tier2Batch,
    Tier3ValuationFrame,
    render_tier2,
    render_tier3,
)

# TYPE_CHECKING-only import: output_registry.py imports ResearchAbstract /
# RiskFactorClaim from this module under TYPE_CHECKING (for static hints on
# ResearchReportPayload). At runtime, research_report_output imports
# ResearchReportPayload from output_registry for the adapter's isinstance
# check. The cycle is broken by the TYPE_CHECKING guard.
if TYPE_CHECKING:
    from .hub import TopicWiki
    from .output_registry import ResearchReportPayload


# ── Tier 1: 摘要 (ResearchAbstract) ─────────────────────────────────────────


@dataclass
class ResearchAbstract:
    """Tier 1 — 摘要 (Abstract) for a research report.

    Narrative summary of a company or industry. No hard numbers (those live
    in Tier 2 财务核实). Audience: portfolio manager deciding whether to
    read further.

    Attributes
    ----------
    company_or_industry : str
        E.g. "Alphabet Inc. (GOOGL)" or "全球光模块行业".
    period : str
        E.g. "2025 年报" / "2026 Q1" / "2026 上半年".
    summary : str
        Plain-language narrative. No hard numbers, no recommendations.
    tone : str
        "bullish" | "neutral" | "cautious" — surface read of the abstract.
    date : str
        YYYY-MM-DD — the date the abstract was authored.
    """

    company_or_industry: str
    period: str
    summary: str
    tone: str            # bullish | neutral | cautious
    date: str = ""

    def __post_init__(self) -> None:
        if not self.date:
            self.date = datetime.now(timezone.utc).strftime("%Y-%m-%d")


# ── Tier 3: 风险因子 (RiskFactorClaim) ───────────────────────────────────────


@dataclass
class RiskFactorClaim:
    """A single Tier 3 风险因子 (Risk Factor) claim.

    Each risk factor carries:
      - factor: the risk narrative (e.g. "原材料价格波动")
      - category: regulatory | market | operational
      - source_url: fetchable URL (Gate 1 hard floor — S_trace=0 → auto-omit)
      - verbatim_quote: byte-identical quote from the source (Gate 4b candidate)
      - source_label: cninfo / csrc / sse / szse / 研报 / akshare / 未核实
      - ci: the ConfidenceIndex breakdown
      - falsification_criterion: "wrong if observable X happens by date Y"
      - disclosed_date: YYYY-MM-DD disclosure date (B-3 fix)

    The CI is computed from source_url fetchability + source_label authority +
    corroboration + recency — same formula as Tier2Claim (v4 G7).
    """

    factor: str
    category: str                    # regulatory | market | operational
    source_url: str
    verbatim_quote: str
    source_label: str
    falsification_criterion: str
    disclosed_date: str | None = None
    cross_check_status: str = CROSS_CHECK_UNSAMPLED

    @property
    def ci(self) -> ConfidenceIndex:
        """Compute the CI for this risk factor (fetchable iff source_url
        is non-empty)."""
        return compute_ci(
            fetchable=bool(self.source_url),
            source_label=self.source_label,
            cross_check_status=self.cross_check_status,
            disclosed_date=self.disclosed_date,
        )

    @property
    def omitted(self) -> bool:
        """Auto-omit iff S_trace=0 (no fetchable URL)."""
        return self.ci.auto_omit


# ── Renderers ──────────────────────────────────────────────────────────────


def render_research_abstract(abstract: ResearchAbstract) -> str:
    """Render Tier 1 — 摘要 as markdown."""
    md = "## Tier 1 — 摘要 (Abstract)\n\n"
    md += f"**Date:** {abstract.date}\n\n"
    md += f"**Subject:** {abstract.company_or_industry}\n\n"
    md += f"**Period:** {abstract.period}\n\n"
    md += f"**Tone:** {abstract.tone.upper()}\n\n"
    md += "### Summary\n\n"
    md += f"{abstract.summary}\n\n"
    md += (
        "*Tier 1 contains no hard numbers and no recommendations. It is "
        "the narrative entry point for the portfolio manager.*\n\n"
    )
    return md


def render_risk_factors(risk_factors: list[RiskFactorClaim]) -> str:
    """Render Tier 3 — 风险因子 as markdown.

    Auto-omitted risk factors (S_trace=0) are listed in a separate
    subsection, not in the active table — same hard-floor enforcement
    as Tier2Claim and Tier3Claim.
    """
    md = "## Tier 3 — 风险因子 (Risk Factors)\n\n"

    active = [r for r in risk_factors if not r.omitted]
    omitted = [r for r in risk_factors if r.omitted]

    n_total = len(risk_factors)
    n_active = len(active)
    n_omitted = len(omitted)

    md += (
        f"**Total risk factors:** {n_total} | **Active:** {n_active} | "
        f"**Auto-omitted (S_trace=0):** {n_omitted}\n\n"
    )

    if active:
        md += (
            "| # | Factor | Category | Source URL | Source Tier | "
            "Falsification Criterion | CI Breakdown |\n"
        )
        md += (
            "|---|--------|----------|------------|-------------|"
            "------------------------|--------------|\n"
        )
        for i, r in enumerate(active, 1):
            tier = classify_source_tier(r.source_label)
            md += (
                f"| {i} | {r.factor[:60]} | {r.category} | "
                f"[source]({r.source_url}) | {tier} | "
                f"{r.falsification_criterion[:60]} | "
                f"{r.ci.to_breakdown_str()} |\n"
            )
        md += "\n"

        # Verbatim quotes (collapsible)
        md += (
            "<details><summary>Verbatim quotes "
            "(byte-identical, click to expand)</summary>\n\n"
        )
        for i, r in enumerate(active, 1):
            md += (
                f"**Risk {i}** ({r.source_label}):\n"
                f"> {r.verbatim_quote}\n\n"
            )
        md += "</details>\n\n"
    else:
        md += "*No active risk factors — all rows auto-omitted (S_trace=0).*\n\n"

    if omitted:
        md += "### Omitted Risk Factors (S_trace=0 hard floor)\n\n"
        md += (
            "The following risk factors were auto-omitted because they carry "
            "no fetchable URL:\n\n"
        )
        for r in omitted:
            md += (
                f"- **{r.factor}** ({r.category}): "
                f"*(no fetchable URL — omitted)*\n"
            )
        md += "\n"

    md += (
        "**Hard floor:** `S_trace=0 → auto_omit=True` regardless of CI score "
        "(project_memory anti-cheating constraint).\n\n"
    )
    return md


def render_research_report_document(
    abstract: ResearchAbstract,
    financial_verification: Tier2Batch,
    risk_factors: list[RiskFactorClaim],
    valuation_frame: Tier3ValuationFrame,
    output_dir: str | Path,
) -> Path:
    """Render the full four-tier research report document.

    Writes to ``output/research-report-<date>.md`` and returns the path.
    The 4th cross-meeting wiki layer is written separately by
    ``render_research_cross_meeting_wiki``.
    """
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    filepath = out_dir / f"research-report-{abstract.date}.md"

    # Frontmatter (research-report schema)
    fm = [
        "---",
        f'title: "Research Report — {abstract.company_or_industry} '
        f'{abstract.period}"',
        "type: research_report",
        f"date: {abstract.date}",
        f"subject: \"{abstract.company_or_industry}\"",
        f"period: \"{abstract.period}\"",
        f"tone: {abstract.tone}",
        "tiers: [摘要, 财务核实, 风险因子, 估值参考框]",
        "---",
    ]

    md = "\n".join(fm) + "\n\n"
    md += (
        f"# Research Report — {abstract.company_or_industry} "
        f"({abstract.period})\n\n"
    )
    md += (
        "> Four-tier output per v5 §5.2. Tier 1 摘要 / Tier 2 财务核实 / "
        "Tier 3 风险因子 / Tier 4 估值参考框. The 4th cross-meeting wiki "
        "layer is written separately to wiki/topics/.\n\n---\n\n"
    )

    md += render_research_abstract(abstract)
    md += "---\n\n"
    md += render_tier2(financial_verification)
    md += "---\n\n"
    md += render_risk_factors(risk_factors)
    md += "---\n\n"
    # D-1 fix (Loop 3 strict-gate): pass tier_label="Tier 4" so the 4-tier
    # research report has distinct headers (摘要/财务核实/风险因子/估值参考框)
    # instead of two "Tier 3" labels. render_tier3 defaults to "Tier 3" for
    # v4 minutes (zero existing-test breakage).
    md += render_tier3(valuation_frame, tier_label="Tier 4")
    md += "---\n\n"

    md += (
        f"*Generated {datetime.now(timezone.utc).isoformat()} · "
        "FinWiki v5 Build · Four-tier research report*\n"
    )

    filepath.write_text(md, encoding="utf-8")
    return filepath


# ── Cross-meeting wiki layer ────────────────────────────────────────────────


def render_research_cross_meeting_wiki(
    abstract: ResearchAbstract,
    financial_verification: Tier2Batch,
    risk_factors: list[RiskFactorClaim],
    valuation_frame: Tier3ValuationFrame,
    wiki_root: Path,
) -> Path:
    """Write the cross-meeting wiki layer for a research report.

    Writes to ``wiki/topics/research-report-<date>.md`` under ``wiki_root``.
    Synthesized article (NOT a raw source) — dual-links per AGENTS.md.
    """
    topics_dir = Path(wiki_root) / "wiki" / "topics"
    topics_dir.mkdir(parents=True, exist_ok=True)
    date_str = abstract.date
    slug = f"research-report-{date_str}"
    filepath = topics_dir / f"{slug}.md"

    fm = [
        "---",
        f'title: "Research Report Synthesis {date_str} — '
        f'{abstract.company_or_industry}"',
        "category: topic",
        f"sources: [output/research-report-{date_str}.md]",
        f"created: {date_str}",
        f"updated: {date_str}",
        "tags: [research-report, synthesis, cross-meeting]",
        f"summary: \"Synthesis for {abstract.company_or_industry} "
        f"{abstract.period}\"",
        "confidence: medium",
        "---",
    ]

    md = "\n".join(fm) + "\n\n"
    md += (
        f"# Research Report Synthesis — {abstract.company_or_industry}\n\n"
        f"> Synthesized from research-report output. Period: "
        f"{abstract.period}. Tone: **{abstract.tone}**.\n\n---\n\n"
    )

    # Abstract
    md += "## Abstract\n\n"
    md += f"{abstract.summary}\n\n"

    # Tier 2 verified claims
    md += "## Verified Financial Claims\n\n"
    for c in financial_verification.claims:
        if not c.omitted:
            md += (
                f"- {c.claim} — [{c.source_label}]({c.source_url}) "
                f"(CI={c.ci.ci}, tier={classify_source_tier(c.source_label)})\n"
            )
    md += "\n"

    # Tier 3 risk factors
    md += "## Active Risk Factors\n\n"
    for r in risk_factors:
        if not r.omitted:
            md += (
                f"- **{r.factor}** ({r.category}): "
                f"falsification = {r.falsification_criterion} "
                f"(CI={r.ci.ci})\n"
            )
    md += "\n"

    # Tier 4 valuation scenarios
    md += "## Valuation Scenarios\n\n"
    for c in valuation_frame.active_claims():
        md += (
            f"- **{c.scenario}**: {c.catalyst} → {c.directional_implication} "
            f"(CI={c.ci.ci})\n"
        )
    md += "\n"

    # See Also (dual-links — bidirectional)
    # N-6 fix (Phase 2 strict-gate N-6): cross-meeting wiki article lives at
    # ``topics/<slug>/wiki/topics/cross-meeting-<date>.md``; research report
    # output lives at ``topics/<slug>/output/research-report-<date>.md``.
    # Correct relative path from the wiki article is ``../../output/...``
    # (the OLD ``../summaries/...`` link pointed at a nonexistent dir).
    # Wikilink uses the filename stem per AGENTS.md dual-link convention.
    md += "## See Also\n\n"
    md += (
        f"- [[research-report-{date_str}|Research Report {date_str}]] "
        f"([Research Report {date_str}](../../output/research-report-{date_str}.md))\n"
    )
    md += "\n"

    # Sources
    md += "## Sources\n\n"
    md += f"- output/research-report-{date_str}.md\n"

    filepath.write_text(md, encoding="utf-8")
    return filepath


# ── Full research-report renderer (returns dict like render_full) ───────────


def render_research_full(
    abstract: ResearchAbstract,
    financial_verification: Tier2Batch,
    risk_factors: list[RiskFactorClaim],
    valuation_frame: Tier3ValuationFrame,
    *,
    output_dir: str | Path,
    wiki_root: str | Path,
) -> dict:
    """Render the four-tier document AND the cross-meeting wiki layer.

    Returns a dict with ``report_path`` and ``cross_meeting_path`` plus
    summary statistics. Mirrors render_full's shape so callers can treat
    both renderers uniformly.
    """
    report_path = render_research_report_document(
        abstract,
        financial_verification,
        risk_factors,
        valuation_frame,
        output_dir,
    )
    cross_meeting_path = render_research_cross_meeting_wiki(
        abstract,
        financial_verification,
        risk_factors,
        valuation_frame,
        Path(wiki_root),
    )
    return {
        "report_path": str(report_path),
        "cross_meeting_path": str(cross_meeting_path),
        "date": abstract.date,
        "subject": abstract.company_or_industry,
        "period": abstract.period,
        "tier2_total": len(financial_verification.claims),
        "tier2_omitted": sum(
            1 for c in financial_verification.claims if c.omitted
        ),
        "tier2_cross_check_passed": financial_verification.cross_check_passed(),
        "tier3_risk_factors_total": len(risk_factors),
        "tier3_risk_factors_omitted": sum(1 for r in risk_factors if r.omitted),
        "tier4_active": len(valuation_frame.active_claims()),
        "tier4_omitted": len(valuation_frame.omitted_claims()),
    }


# ── OutputTypeRegistry adapter (v5 §5.4) ────────────────────────────────────
#
# This adapter wraps render_research_full for the OutputTypeRegistry dispatch.
# It is the entry point the orchestrator calls when output_type="research_report":
#
#     registry.render("research_report", ResearchReportPayload(...), topic_wiki)
#
# The adapter resolves topic_wiki.output_dir() and topic_wiki.path into the
# output_dir / wiki_root kwargs render_research_full accepts. The N-9 fix
# (use topic_wiki.path, NOT topic_wiki.wiki_dir(), as wiki_root) applies here
# too — render_research_cross_meeting_wiki joins wiki_root/"wiki"/"topics".

def _render_research_report_adapter(
    payload: ResearchReportPayload,
    topic_wiki: TopicWiki,
) -> Path:
    """Adapter wrapping render_research_full for the OutputTypeRegistry.

    Parameters
    ----------
    payload : ResearchReportPayload
        Typed payload carrying abstract / financial_verification /
        risk_factors / valuation_frame and topic_slug.
    topic_wiki : TopicWiki
        The isolated topic wiki to render into. Writes ONLY to
        ``topic_wiki.output_dir()`` (report doc) and
        ``topic_wiki.path / "wiki" / "topics"`` (cross-meeting wiki article).
        Pollution prevention per v5 §6.1.

    Returns
    -------
    Path
        The path to the rendered research-report document
        (``topics/<slug>/output/research-report-<date>.md``).
    """
    # Lazy import breaks the circular dependency at module load time
    # (output_registry.py imports ResearchAbstract/RiskFactorClaim from
    # this module under TYPE_CHECKING; this runtime import goes the other
    # way and is only triggered when the adapter is actually called).
    from .output_registry import ResearchReportPayload

    assert isinstance(payload, ResearchReportPayload), (
        f"research_report renderer expects ResearchReportPayload, got "
        f"{type(payload).__name__}"
    )

    # N-9 fix: wiki_root = topic root (topic_wiki.path), NOT wiki_dir().
    # render_research_cross_meeting_wiki joins wiki_root / "wiki" / "topics".
    result = render_research_full(
        payload.abstract,
        payload.financial_verification,
        payload.risk_factors,
        payload.valuation_frame,
        output_dir=topic_wiki.output_dir(),
        wiki_root=topic_wiki.path,
    )
    return Path(result["report_path"])
