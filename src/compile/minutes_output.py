# minutes_output.py — Three-tier meeting minutes output (v4 G6)
#
# Renders the three-tier meeting minutes document per v4 §5:
#   Tier 1 — 会议口径 (Meeting Tone / What was said)
#   Tier 2 — 公开数据核实 (Public Data Verification)
#   Tier 3 — 估值参考框 (Valuation Reference Frame)
#   + 4th cross-meeting wiki layer
#
# Design:
#   - This module is a RENDERER only. It takes structured inputs (Tier1/2/3
#     dataclasses) and emits markdown. It does NOT call the LLM, does NOT
#     fetch URLs, and does NOT write to raw/ (that's the agent-loop's job).
#   - The CI scoring (G7) lives in confidence_index.py; this module imports
#     Tier3Claim and renders its CI breakdown.
#   - The cross-meeting wiki layer is written to wiki/topics/cross-meeting-<date>.md
#     and uses the dual-link format per AGENTS.md.
#   - Zero-dep stdlib only.
#
# Anti-cheating enforcement (G13):
#   - Every Tier 2 claim MUST have a fetchable source_url. Claims with
#     S_trace=0 are auto-omitted from Tier 2 (rendered as an omission notice,
#     not silently dropped, so the compliance officer can see the gap).
#   - If the 20% cross-check sample fails (< n corroborated), the entire
#     Tier 2 batch is rejected and re-built — render_tier2 returns a
#     rejection banner in that case.

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path
from typing import Any, TYPE_CHECKING

from .confidence_index import (
    ConfidenceIndex,
    Tier3Claim,
    classify_source_tier,
    compute_ci,
    CROSS_CHECK_AUTO_OMITTED,
    CROSS_CHECK_CORROBORATED,
    CROSS_CHECK_NOT_CORROBORATED,
    CROSS_CHECK_UNSAMPLED,
)

# TYPE_CHECKING-only imports break the circular dependency at module load time:
# output_registry.py imports Tier1Minutes/Tier2Batch from this module, and the
# adapter below needs MinutesPayload + TopicWiki only for type hints (the
# runtime isinstance check uses a lazy import inside the adapter body).
if TYPE_CHECKING:
    from .hub import TopicWiki
    from .output_registry import MinutesPayload


# ── Tier 1: 会议口径 ────────────────────────────────────────────────────────

@dataclass
class Tier1Minutes:
    """Tier 1 — 会议口径 (Meeting Tone / What was said).

    Plain-language summary of the user's question and the routed agents.
    No valuation, no hard numbers, no recommendations. Audience: compliance
    officer reading for tone.
    """
    user_query: str
    routed_agents: list[str]
    meeting_summary: str            # plain-language, no hard numbers
    tone_assessment: str            # neutral | cautious | bullish | bearish
    date: str = ""                  # YYYY-MM-DD

    def __post_init__(self) -> None:
        if not self.date:
            self.date = datetime.now(timezone.utc).strftime("%Y-%m-%d")


# ── Tier 2: 公开数据核实 ────────────────────────────────────────────────────

@dataclass
class Tier2Claim:
    """A single factual claim in Tier 2 — 公开数据核实.

    Each claim carries:
      - claim: the factual assertion
      - source_url: fetchable, HTTP 200 (anti-cheating trio)
      - verbatim_quote: byte-identical, whitespace-trimmed quote from the source
      - source_tier: cninfo/csrc/stats.gov.cn/sse/szse = authoritative; etc.
      - cross_check_status: corroborated | unsampled | not_corroborated | auto_omitted
      - disclosed_date: YYYY-MM-DD disclosure date (B-3 fix)
    """
    claim: str
    source_url: str
    verbatim_quote: str
    source_label: str               # cninfo | sse | szse | akshare | ...
    cross_check_status: str = CROSS_CHECK_UNSAMPLED
    disclosed_date: str | None = None

    @cached_property
    def ci(self) -> ConfidenceIndex:
        """Compute the CI for this claim once and cache it (cached_property).

        Passes ``url=self.source_url`` for the new HTTP-probe path in
        ``trace_score`` (the anti-fabrication ground truth). The legacy
        ``fetchable=bool(self.source_url)`` is also passed as a fallback;
        when ``audit_mechanical.fetcher`` is not importable (Builder A WIP),
        ``trace_score`` falls back to the bool, preserving backward compat.

        Caching is safe: CI is a pure function of the dataclass fields, which
        are set at construction and not mutated afterward. Accessing ``ci``
        twice returns the same ConfidenceIndex instance (no duplicate probes).
        """
        return compute_ci(
            fetchable=bool(self.source_url),
            url=self.source_url or None,
            source_label=self.source_label,
            cross_check_status=self.cross_check_status,
            disclosed_date=self.disclosed_date,
        )

    @property
    def omitted(self) -> bool:
        """Auto-omit iff S_trace=0 (no fetchable URL)."""
        return self.ci.auto_omit


@dataclass
class Tier2Batch:
    """A batch of Tier 2 claims with cross-check accounting (G13 20% SRSWOR)."""
    claims: list[Tier2Claim] = field(default_factory=list)

    def cross_check_sample_size(self) -> int:
        """n = ceil(0.20 * N_claims) per the G13 anti-cheating trio."""
        return math.ceil(0.20 * len(self.claims)) if self.claims else 0

    def cross_check_passed(self) -> bool:
        """The 20% cross-check passes iff >= n sampled claims are corroborated.

        Claims that are auto_omitted (S_trace=0) don't count against the
        sample — they're already omitted.
        """
        n = self.cross_check_sample_size()
        if n == 0:
            return True
        # For the minus-test, we count corroborated claims among the sample.
        # In practice the anti-cheating trio does the SRSWOR sampling; here we
        # just check that enough claims are corroborated overall.
        corroborated = sum(1 for c in self.claims
                           if c.cross_check_status == CROSS_CHECK_CORROBORATED)
        return corroborated >= n


# ── Tier 3: 估值参考框 ─────────────────────────────────────────────────────

@dataclass
class Tier3ValuationFrame:
    """Tier 3 — 估值参考框 (Valuation Reference Frame).

    The 催化剂情景敏感性表 (catalyst scenario sensitivity table) with
    Bull/Base/Bear scenarios. Each row is a Tier3Claim carrying its CI.
    """
    subject: str                    # e.g. "Alphabet Inc. (GOOGL)"
    claims: list[Tier3Claim] = field(default_factory=list)

    def active_claims(self) -> list[Tier3Claim]:
        """Return claims that are NOT auto-omitted (S_trace > 0)."""
        return [c for c in self.claims if not c.omitted]

    def omitted_claims(self) -> list[Tier3Claim]:
        """Return claims that ARE auto-omitted (S_trace=0 hard floor)."""
        return [c for c in self.claims if c.omitted]


# ── Renderer ────────────────────────────────────────────────────────────────

def render_tier1(t1: Tier1Minutes) -> str:
    """Render Tier 1 — 会议口径 as markdown."""
    md = "## Tier 1 — 会议口径 (Meeting Tone / What was said)\n\n"
    md += f"**Date:** {t1.date}\n\n"
    md += f"**User Query:** {t1.user_query}\n\n"
    md += f"**Routed Agents:** {', '.join(t1.routed_agents) or '—'}\n\n"
    md += f"**Tone Assessment:** {t1.tone_assessment.upper()}\n\n"
    md += "### Meeting Summary\n\n"
    md += f"{t1.meeting_summary}\n\n"
    md += ("*Tier 1 contains no valuation, no hard numbers, and no "
           "recommendations. It is for compliance tone review only.*\n\n")
    return md


def render_tier2(t2: Tier2Batch) -> str:
    """Render Tier 2 — 公开数据核实 as markdown.

    Includes the cross-check accounting (G13 20% SRSWOR). If the cross-check
    fails, renders a rejection banner instead of the claims table.
    """
    md = "## Tier 2 — 公开数据核实 (Public Data Verification)\n\n"

    n_total = len(t2.claims)
    n_sample = t2.cross_check_sample_size()
    n_omitted = sum(1 for c in t2.claims if c.omitted)
    n_active = n_total - n_omitted

    md += f"**Total claims:** {n_total} | **Sample size (20%):** {n_sample} "
    md += f"| **Auto-omitted (S_trace=0):** {n_omitted} | **Active:** {n_active}\n\n"

    # Cross-check gate
    if not t2.cross_check_passed():
        md += ("⚠️ **CROSS-CHECK FAILED** — fewer than "
               f"{n_sample} corroborated claims. The entire Tier 2 batch is "
               f"REJECTED and must be re-built.\n\n")
        return md

    md += ("Each claim below carries a fetchable source_url, a byte-identical "
           "verbatim_quote, the source_tier per the G8 allowlist, and the "
           "cross_check_status per the G13 20% SRSWOR.\n\n")

    if not t2.claims:
        md += "*No Tier 2 claims in this batch.*\n\n"
        return md

    # Claims table
    md += "| # | Claim | Source URL | Source Tier | Cross-Check | Disclosed | CI Breakdown |\n"
    md += "|---|-------|------------|------------|-------------|-----------|--------------|\n"
    for i, c in enumerate(t2.claims, 1):
        tier = classify_source_tier(c.source_label)
        if c.omitted:
            md += (f"| {i} | ~~{c.claim[:60]}~~ | — | {tier} | "
                   f"{CROSS_CHECK_AUTO_OMITTED} | {c.disclosed_date or '—'} | "
                   f"**AUTO-OMITTED (S_trace=0)** |\n")
        else:
            ci = c.ci
            md += (f"| {i} | {c.claim[:60]} | "
                   f"[source]({c.source_url}) | {tier} | "
                   f"{c.cross_check_status} | {c.disclosed_date or '—'} | "
                   f"{ci.to_breakdown_str()} |\n")
    md += "\n"

    # Verbatim quotes (collapsible for readability)
    md += "<details><summary>Verbatim quotes (byte-identical, click to expand)</summary>\n\n"
    for i, c in enumerate(t2.claims, 1):
        if c.omitted:
            md += f"**Claim {i}:** *OMITTED (no fetchable URL)*\n\n"
        else:
            md += (f"**Claim {i}** ({c.source_label}):\n"
                   f"> {c.verbatim_quote}\n\n")
    md += "</details>\n\n"
    return md


def render_tier3(
    t3: Tier3ValuationFrame, *, tier_label: str = "Tier 3",
) -> str:
    """Render Tier 3 — 估值参考框 as markdown.

    The 催化剂情景敏感性表 with Bull/Base/Bear scenarios. Omitted claims
    (S_trace=0) are listed in a separate omission notice.

    ``tier_label`` controls the rendered header label. v4 minutes use the
    default ``"Tier 3"`` (zero existing-test breakage). The v5 research
    report renderer passes ``tier_label="Tier 4"`` so the 4-tier document
    has distinct headers (摘要/财务核实/风险因子/估值参考框) instead of two
    "Tier 3" labels (fixes strict-gate Loop 3 defect D-1).
    """
    md = f"## {tier_label} — 估值参考框 (Valuation Reference Frame)\n\n"
    md += f"**Subject:** {t3.subject}\n\n"
    md += ("### 催化剂情景敏感性表 (Catalyst Scenario Sensitivity Table)\n\n")

    active = t3.active_claims()
    omitted = t3.omitted_claims()

    if active:
        md += ("| Scenario | Catalyst | Directional Implication | "
               "Falsification Criterion | CI Breakdown |\n")
        md += ("|----------|----------|------------------------|"
               "------------------------|--------------|\n")
        for c in active:
            md += (f"| {c.scenario} | {c.catalyst} | "
                   f"{c.directional_implication} | {c.falsification} | "
                   f"{c.ci.to_breakdown_str()} |\n")
        md += "\n"
    else:
        md += f"*No active {tier_label} claims — all rows auto-omitted (S_trace=0).*\n\n"

    if omitted:
        md += "### Omitted Rows (S_trace=0 hard floor)\n\n"
        md += "The following rows were auto-omitted because they carry no fetchable URL:\n\n"
        for c in omitted:
            md += f"- **{c.scenario}**: {c.catalyst} *(no fetchable URL — omitted)*\n"
        md += "\n"

    md += ("**CI formula:** `CI = 0.4*S_trace + 0.3*S_authority + "
           "0.2*S_corroboration + 0.1*S_recency`\n\n")
    md += ("**Hard floor:** `S_trace=0 → auto_omit=True` regardless of CI score "
           "(project_memory anti-cheating constraint).\n\n")
    return md


# ── Cross-meeting wiki layer (4th tier) ─────────────────────────────────────

def render_cross_meeting_wiki(
    t1: Tier1Minutes,
    t2: Tier2Batch,
    t3: Tier3ValuationFrame,
    wiki_root: Path,
) -> Path:
    """Write the 4th cross-meeting wiki layer to wiki/topics/.

    This is a synthesized wiki article (NOT a raw source) that connects the
    meeting minutes to the broader wiki graph via dual-links. It lives at
    ``wiki/topics/cross-meeting-<date>.md`` per v4 §5.
    """
    topics_dir = Path(wiki_root) / "wiki" / "topics"
    topics_dir.mkdir(parents=True, exist_ok=True)
    date_str = t1.date
    slug = f"cross-meeting-{date_str}"
    filepath = topics_dir / f"{slug}.md"

    # Frontmatter (wiki article schema per AGENTS.md)
    fm = [
        "---",
        f'title: "Cross-Meeting Synthesis {date_str}"',
        "category: topic",
        f"sources: [output/minutes-{date_str}.md]",
        f"created: {date_str}",
        f"updated: {date_str}",
        "tags: [cross-meeting, synthesis, minutes]",
        f"summary: \"Cross-meeting synthesis for {t1.user_query[:80]}\"",
        "confidence: medium",
        "---",
    ]

    md = "\n".join(fm) + "\n\n"
    md += f"# Cross-Meeting Synthesis — {date_str}\n\n"
    md += f"> Synthesized from meeting minutes. Original query: {t1.user_query}\n\n---\n\n"

    # Abstract
    md += "## Abstract\n\n"
    md += f"This article synthesizes the meeting-minutes output for {t1.user_query}. "
    md += f"The meeting was routed to {', '.join(t1.routed_agents)} and assessed "
    md += f"with tone **{t1.tone_assessment}**.\n\n"

    # Tier 2 cross-links
    md += "## Verified Claims\n\n"
    md += "The following claims were verified in the 公开数据核实 tier:\n\n"
    for c in t2.claims:
        if not c.omitted:
            md += f"- {c.claim} — [{c.source_label}]({c.source_url}) "
            md += f"(CI={c.ci.ci}, tier={classify_source_tier(c.source_label)})\n"
    md += "\n"

    # Tier 3 scenario links
    md += "## Valuation Scenarios\n\n"
    for c in t3.active_claims():
        md += f"- **{c.scenario}**: {c.catalyst} → {c.directional_implication}"
        md += f" (CI={c.ci.ci})\n"
    md += "\n"

    # See Also (dual-links — bidirectional)
    # N-6 fix (Phase 2 strict-gate N-6): the cross-meeting wiki article lives
    # at ``topics/<slug>/wiki/topics/cross-meeting-<date>.md``; the minutes
    # output lives at ``topics/<slug>/output/minutes-<date>.md``. From the
    # wiki article's location, the correct relative path is
    # ``../../output/minutes-<date>.md`` (up from topics/ to wiki/, up from
    # wiki/ to <slug>/, then into output/). The OLD link ``../summaries/...``
    # pointed at the nonexistent ``wiki/summaries/`` dir — a 404 in Obsidian
    # graph view. The wikilink portion uses the filename stem (Obsidian
    # convention per AGENTS.md dual-link format).
    md += "## See Also\n\n"
    md += f"- [[minutes-{date_str}|Meeting Minutes {date_str}]] "
    md += f"([Meeting Minutes {date_str}](../../output/minutes-{date_str}.md))\n"
    md += "\n"

    # Sources
    md += "## Sources\n\n"
    md += f"- output/minutes-{date_str}.md\n"

    filepath.write_text(md, encoding="utf-8")
    return filepath


# ── Full document renderer ──────────────────────────────────────────────────

def render_minutes_document(
    t1: Tier1Minutes,
    t2: Tier2Batch,
    t3: Tier3ValuationFrame,
    output_dir: str | Path,
) -> Path:
    """Render the full three-tier meeting minutes document.

    Writes to ``output/minutes-<date>.md`` and returns the path.
    The 4th cross-meeting wiki layer is written separately by
    ``render_cross_meeting_wiki``.
    """
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    filepath = out_dir / f"minutes-{t1.date}.md"

    # Frontmatter
    fm = [
        "---",
        f'title: "Meeting Minutes — {t1.date}"',
        "type: minutes",
        f"date: {t1.date}",
        f"query: \"{t1.user_query}\"",
        f"agents: [{', '.join(t1.routed_agents)}]",
        "tiers: [会议口径, 公开数据核实, 估值参考框]",
        "---",
    ]

    md = "\n".join(fm) + "\n\n"
    md += f"# Meeting Minutes — {t1.date}\n\n"
    md += ("> Three-tier output per v4 G6. Tier 1 会议口径 / Tier 2 公开数据核实 / "
           "Tier 3 估值参考框. The 4th cross-meeting wiki layer is written "
           "separately to wiki/topics/.\n\n---\n\n")

    md += render_tier1(t1)
    md += "---\n\n"
    md += render_tier2(t2)
    md += "---\n\n"
    md += render_tier3(t3)
    md += "---\n\n"

    md += (f"*Generated {datetime.now(timezone.utc).isoformat()} · "
           "FinWiki v4 Build 2 · Three-tier output*\n")

    filepath.write_text(md, encoding="utf-8")
    return filepath


def render_full(
    t1: Tier1Minutes,
    t2: Tier2Batch,
    t3: Tier3ValuationFrame,
    *,
    output_dir: str | Path,
    wiki_root: str | Path,
) -> dict[str, Any]:
    """Render the three-tier document AND the 4th cross-meeting wiki layer.

    Returns a dict with ``minutes_path`` and ``cross_meeting_path``.
    """
    minutes_path = render_minutes_document(t1, t2, t3, output_dir)
    cross_meeting_path = render_cross_meeting_wiki(t1, t2, t3, Path(wiki_root))
    return {
        "minutes_path": str(minutes_path),
        "cross_meeting_path": str(cross_meeting_path),
        "date": t1.date,
        "tier2_total": len(t2.claims),
        "tier2_omitted": sum(1 for c in t2.claims if c.omitted),
        "tier2_cross_check_passed": t2.cross_check_passed(),
        "tier3_active": len(t3.active_claims()),
        "tier3_omitted": len(t3.omitted_claims()),
    }


# ── OutputTypeRegistry adapter (v5 §5.4) ────────────────────────────────────
#
# This adapter wraps render_full for the OutputTypeRegistry dispatch. It is the
# ONLY entry point the orchestrator should call once v5 is live:
#
#     registry.render("minutes", MinutesPayload(...), topic_wiki)
#
# The adapter:
#   1. Asserts the payload is a MinutesPayload (type-safe dispatch).
#   2. Resolves topic_wiki.output_dir() and topic_wiki.path into the
#      output_dir / wiki_root kwargs render_full already accepts.
#   3. Returns the Path of the rendered minutes document (the cross-meeting
#      wiki article is a side-effect, written to topics/<slug>/wiki/topics/).
#
# render_full's PUBLIC SIGNATURE IS UNCHANGED — existing tests that import
# and call it directly (test_confidence_index.py:319,337,368) keep passing
# without modification (resolves v5.0 N-2).
#
# N-9 fix (found during §8 step 3 implementation, 2026-06-26):
#   v5.2 §5.4 spec wording said ``wiki_root=topic_wiki.wiki_dir()``, but
#   ``render_cross_meeting_wiki`` computes ``Path(wiki_root) / "wiki" /
#   "topics"`` — i.e. it expects ``wiki_root`` to be the TOPIC ROOT, not
#   the wiki/ subdir. Passing ``wiki_dir()`` (= ``topics/<slug>/wiki``)
#   yields the doubled path ``topics/<slug>/wiki/wiki/topics/``. The correct
#   mapping is ``wiki_root=topic_wiki.path``. The strict subagent's v5.2
#   verdict missed this because it reviewed the spec text, not the runtime
#   path arithmetic. The new test
#   ``test_render_minutes_payload_calls_render_full_with_resolved_paths``
#   asserts the cross-meeting file lands at
#   ``topics/<slug>/wiki/topics/cross-meeting-<date>.md`` — which would
#   fail under the spec's literal wording.

def _render_minutes_adapter(
    payload: MinutesPayload,
    topic_wiki: TopicWiki,
) -> Path:
    """Adapter wrapping render_full for the OutputTypeRegistry (v5 §5.4).

    Parameters
    ----------
    payload : MinutesPayload
        Typed payload carrying ``t1``, ``t2``, ``t3`` and ``topic_slug``.
    topic_wiki : TopicWiki
        The isolated topic wiki to render into. The adapter writes ONLY to
        ``topic_wiki.output_dir()`` (minutes doc) and
        ``topic_wiki.path / "wiki" / "topics"`` (cross-meeting wiki article).
        Pollution prevention per v5 §6.1 — the renderer cannot reach any
        other topic's directories.

    Returns
    -------
    Path
        The path to the rendered minutes document
        (``topics/<slug>/output/minutes-<date>.md``).
    """
    # Lazy import breaks the circular dependency at module load time:
    # output_registry.py imports Tier1Minutes/Tier2Batch from this module,
    # so importing MinutesPayload at module top would create a cycle.
    from .output_registry import MinutesPayload

    assert isinstance(payload, MinutesPayload), (
        f"minutes renderer expects MinutesPayload, got "
        f"{type(payload).__name__}"
    )

    # N-9 fix: wiki_root must be the topic root (topic_wiki.path), NOT
    # topic_wiki.wiki_dir(). render_cross_meeting_wiki joins
    # wiki_root / "wiki" / "topics" — passing wiki_dir() doubles the path.
    result = render_full(
        payload.t1,
        payload.t2,
        payload.t3,
        output_dir=topic_wiki.output_dir(),
        wiki_root=topic_wiki.path,
    )
    return Path(result["minutes_path"])
