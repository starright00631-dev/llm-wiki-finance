# test_end_to_end_v5.py — End-to-end Phase 2 integration tests (v5 §12 criterion 6)
#
# Proves the v5 dispatch path actually works end-to-end:
#   1. ResearchReportPayload → registry.render("research_report", ...) →
#      output file under topics/<slug>/output/ with all 4 tiers present.
#      AND a sibling topic's output/ stays empty (pollution prevention).
#   2. MinutesPayload → registry.render("minutes", ...) → output file
#      under topics/<slug>/output/ (same pattern for the v4 type).
#   3. The N-6 fix holds: the See Also dual-link in the cross-meeting wiki
#      article resolves to the actual output file via the relative path
#      ``../../output/<name>.md`` (no 404 in Obsidian graph view).
#
# These tests use build_default_registry() (the canonical factory the
# orchestrator uses) so they exercise the real dispatch path, not a mock.
#
# Run: python -m unittest src.tests.test_end_to_end_v5  (from repo root)
#   or: python src/tests/test_end_to_end_v5.py

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from compile.confidence_index import (  # noqa: E402
    Tier3Claim,
    compute_ci,
    CROSS_CHECK_CORROBORATED,
)
from compile.hub import HubRegistry  # noqa: E402
from compile.minutes_output import (  # noqa: E402
    Tier1Minutes,
    Tier2Batch,
    Tier2Claim,
    Tier3ValuationFrame,
)
from compile.output_registry import (  # noqa: E402
    MinutesPayload,
    ResearchReportPayload,
    build_default_registry,
)
from compile.research_report_output import (  # noqa: E402
    ResearchAbstract,
    RiskFactorClaim,
)


class EndToEndV5Test(unittest.TestCase):
    """The 3 enumerated end-to-end tests per Phase 2 plan."""

    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="e2e-v5-"))
        self.hub = HubRegistry(self._tmp)
        self.topic = self.hub.create_topic(
            "company-600353",
            "旭光电子 (600353) 公司分析",
            "公司投研与会议纪要 (company research + meeting minutes)",
        )
        # Sibling topic — used to assert pollution prevention.
        self.sibling = self.hub.create_topic(
            "company-000001",
            "Sibling Co.",
            "Sibling scope — must NOT receive content from topic A.",
        )
        self.registry = build_default_registry()

    # ── 1. research_report_renders_through_registry_into_topic ──────────

    def test_research_report_renders_through_registry_into_topic(self) -> None:
        """End-to-end: ResearchReportPayload → registry.render → file.

        Asserts:
          - The report file exists at topics/<slug>/output/research-report-<date>.md
          - The file content includes all 4 tier headers (摘要/财务核实/
            风险因子/估值参考框) — proving the 4-tier renderer ran.
          - The sibling topic's output/ is EMPTY — proving topic isolation
            (pollution prevention per v5 §6.1).
        """
        payload = self._make_research_payload("company-600353")
        result_path = self.registry.render("research_report", payload, self.topic)

        # The report file landed in the active topic's output/
        self.assertTrue(
            result_path.exists(),
            f"report file not written: {result_path}",
        )
        self.assertEqual(
            result_path,
            self.topic.output_dir() / "research-report-2026-06-26.md",
        )

        # All 4 tier headers present
        report_text = result_path.read_text(encoding="utf-8")
        self.assertIn("Tier 1 — 摘要", report_text)
        self.assertIn("Tier 2 — 公开数据核实", report_text)
        self.assertIn("Tier 3 — 风险因子", report_text)
        self.assertIn("Tier 4 — 估值参考框", report_text)
        self.assertIn("旭光电子 (600353)", report_text)

        # Cross-meeting wiki article also landed in the active topic's wiki/
        cross_meeting = (
            self.topic.path / "wiki" / "topics" /
            "research-report-2026-06-26.md"
        )
        self.assertTrue(
            cross_meeting.exists(),
            f"cross-meeting wiki article missing: {cross_meeting}",
        )

        # ── Pollution prevention (v5 §6.1) ──────────────────────────────
        # The sibling topic's output/ and wiki/topics/ MUST be empty —
        # the registry must never write across topics.
        sibling_outputs = list(self.sibling.output_dir().glob("*.md"))
        self.assertEqual(
            sibling_outputs,
            [],
            f"pollution: sibling output/ received files: {sibling_outputs}",
        )
        sibling_wiki = list(
            (self.sibling.path / "wiki" / "topics").glob("*.md")
        )
        self.assertEqual(
            sibling_wiki,
            [],
            f"pollution: sibling wiki/topics/ received files: {sibling_wiki}",
        )

    # ── 2. minutes_payload_through_registry_lands_in_topic_output ──────

    def test_minutes_payload_through_registry_lands_in_topic_output(self) -> None:
        """End-to-end: MinutesPayload → registry.render("minutes", ...) → file.

        Same pattern as test 1 but for the v4 three-tier minutes type.
        Asserts the 3 tier headers are present and the sibling stays clean.
        """
        payload = self._make_minutes_payload("company-600353")
        result_path = self.registry.render("minutes", payload, self.topic)

        # The minutes file landed in the active topic's output/
        self.assertTrue(
            result_path.exists(),
            f"minutes file not written: {result_path}",
        )
        self.assertEqual(
            result_path,
            self.topic.output_dir() / "minutes-2026-06-26.md",
        )

        # All 3 tier headers present
        minutes_text = result_path.read_text(encoding="utf-8")
        self.assertIn("Tier 1 — 会议口径", minutes_text)
        self.assertIn("Tier 2 — 公开数据核实", minutes_text)
        self.assertIn("Tier 3 — 估值参考框", minutes_text)

        # Cross-meeting wiki article landed in the active topic's wiki/
        cross_meeting = (
            self.topic.path / "wiki" / "topics" /
            "cross-meeting-2026-06-26.md"
        )
        self.assertTrue(
            cross_meeting.exists(),
            f"cross-meeting wiki article missing: {cross_meeting}",
        )

        # ── Pollution prevention ────────────────────────────────────────
        sibling_outputs = list(self.sibling.output_dir().glob("*.md"))
        self.assertEqual(
            sibling_outputs,
            [],
            f"pollution: sibling output/ received files: {sibling_outputs}",
        )

    # ── 3. cross_meeting_see_also_link_resolves (N-6 fix verification) ──

    def test_cross_meeting_see_also_link_resolves(self) -> None:
        """N-6 fix: the See Also dual-link in the cross-meeting wiki article
        resolves to the actual output file via the relative path
        ``../../output/<name>.md``.

        Before the N-6 fix, the link pointed at ``../summaries/minutes-<date>.md``
        — a nonexistent directory — which produced 404s in Obsidian graph view.
        The fix changed it to ``../../output/minutes-<date>.md`` (up from
        wiki/topics/ to wiki/, up from wiki/ to <slug>/, then into output/).

        This test verifies the relative path actually resolves to a file
        that EXISTS on disk (not just that the link text matches a pattern).
        """
        # Render a minutes payload (the simplest path to exercise N-6).
        payload = self._make_minutes_payload("company-600353")
        result_path = self.registry.render("minutes", payload, self.topic)

        # The cross-meeting wiki article is the file that contains the See Also link.
        cross_meeting = (
            self.topic.path / "wiki" / "topics" /
            "cross-meeting-2026-06-26.md"
        )
        self.assertTrue(cross_meeting.exists())

        cm_text = cross_meeting.read_text(encoding="utf-8")

        # Extract the markdown link destination from the See Also section.
        # The dual-link format is: [[slug|Name]] ([Name](relative/path.md))
        # We want the parenthesized markdown link destination.
        match = re.search(
            r"\]\((\.\./[^)]+minutes-2026-06-26\.md)\)",
            cm_text,
        )
        self.assertIsNotNone(
            match,
            f"See Also markdown link not found in cross-meeting article. "
            f"Text was:\n{cm_text}",
        )
        rel_link = match.group(1)

        # The relative link must NOT be the old broken path (../summaries/...).
        self.assertNotIn(
            "summaries",
            rel_link,
            f"N-6 regression: See Also link still points at the nonexistent "
            f"summaries/ directory: {rel_link}",
        )

        # The relative link must resolve to a file that EXISTS on disk
        # (resolved relative to the cross-meeting article's directory).
        article_dir = cross_meeting.parent
        resolved = (article_dir / rel_link).resolve()
        self.assertTrue(
            resolved.exists(),
            f"N-6 regression: See Also link {rel_link!r} resolved to "
            f"{resolved} which does NOT exist. The relative path is broken.",
        )
        # The resolved file must be the actual minutes output file.
        self.assertEqual(
            resolved,
            result_path.resolve(),
            f"N-6 regression: See Also link resolved to {resolved} but "
            f"the actual minutes output is at {result_path.resolve()}.",
        )

        # ── Same check for research_report (N-6 applies to both) ────────
        research_payload = self._make_research_payload("company-600353")
        # Use a different date to avoid clobbering the minutes file's date.
        research_payload.abstract.date = "2026-06-27"
        research_result = self.registry.render(
            "research_report", research_payload, self.topic,
        )
        research_cross_meeting = (
            self.topic.path / "wiki" / "topics" /
            "research-report-2026-06-27.md"
        )
        self.assertTrue(research_cross_meeting.exists())
        rcm_text = research_cross_meeting.read_text(encoding="utf-8")
        r_match = re.search(
            r"\]\((\.\./[^)]+research-report-2026-06-27\.md)\)",
            rcm_text,
        )
        self.assertIsNotNone(
            r_match,
            f"See Also markdown link not found in research cross-meeting. "
            f"Text was:\n{rcm_text}",
        )
        r_rel = r_match.group(1)
        self.assertNotIn("summaries", r_rel)
        r_resolved = (research_cross_meeting.parent / r_rel).resolve()
        self.assertTrue(
            r_resolved.exists(),
            f"N-6 regression (research): link {r_rel!r} resolved to "
            f"{r_resolved} which does NOT exist.",
        )
        self.assertEqual(r_resolved, research_result.resolve())

    # ── helpers ─────────────────────────────────────────────────────────

    def _make_minutes_payload(self, topic_slug: str) -> MinutesPayload:
        t1 = Tier1Minutes(
            user_query="旭光电子 2025 年报营收趋势?",
            routed_agents=["market_analyst", "research_analyst"],
            meeting_summary="讨论 600353 营收增长与光模块散热业务进展。",
            tone_assessment="neutral",
            date="2026-06-26",
        )
        t2 = Tier2Batch(claims=[
            Tier2Claim(
                claim="2025 年报营收同比增长 12.3%",
                source_url="https://example.com/cninfo/600353/revenue",
                verbatim_quote="2025 年度公司实现营业收入同比增长 12.3%",
                source_label="cninfo",
                cross_check_status=CROSS_CHECK_CORROBORATED,
                disclosed_date="2026-04-25",
            ),
        ])
        t3 = Tier3ValuationFrame(
            subject="旭光电子 (600353)",
            claims=[
                Tier3Claim(
                    scenario="Bull",
                    catalyst="光模块散热业务放量",
                    directional_implication="上行",
                    falsification="若 Q3 散热业务收入 < 5000 万则证伪",
                    source_label="cninfo",
                    claim_url="https://example.com/cninfo/600353/bull",
                    verbatim_quote="散热业务有望成为新增长极",
                    ci=compute_ci(
                        fetchable=True, source_label="cninfo",
                        cross_check_status=CROSS_CHECK_CORROBORATED,
                        disclosed_date="2026-04-25",
                    ),
                ),
            ],
        )
        return MinutesPayload(
            topic_slug=topic_slug, t1=t1, t2=t2, t3=t3,
        )

    def _make_research_payload(self, topic_slug: str) -> ResearchReportPayload:
        abstract = ResearchAbstract(
            company_or_industry="旭光电子 (600353)",
            period="2025 年报",
            summary="公司主营真空开关管及光模块散热组件，2025 年营收稳健增长。",
            tone="neutral",
            date="2026-06-26",
        )
        financial_verification = Tier2Batch(claims=[
            Tier2Claim(
                claim="2025 营收 8.2 亿元",
                source_url="https://example.com/cninfo/600353/revenue",
                verbatim_quote="2025 年度营业收入 8.2 亿元",
                source_label="cninfo",
                cross_check_status=CROSS_CHECK_CORROBORATED,
                disclosed_date="2026-04-25",
            ),
        ])
        risk_factors = [
            RiskFactorClaim(
                factor="原材料价格波动风险",
                category="market",
                source_url="https://example.com/csrc/600353/risk",
                verbatim_quote="原材料价格波动可能影响毛利率",
                source_label="csrc",
                falsification_criterion="若 Q3 毛利率 < 25% 则风险兑现",
                disclosed_date="2026-04-25",
                cross_check_status=CROSS_CHECK_CORROBORATED,
            ),
        ]
        valuation_frame = Tier3ValuationFrame(
            subject="旭光电子 (600353)",
            claims=[
                Tier3Claim(
                    scenario="Bull",
                    catalyst="光模块散热业务放量",
                    directional_implication="估值上修",
                    falsification="若 Q3 散热业务收入 < 5000 万则证伪",
                    source_label="cninfo",
                    claim_url="https://example.com/cninfo/600353/bull",
                    verbatim_quote="散热业务有望成为新增长极",
                    ci=compute_ci(
                        fetchable=True, source_label="cninfo",
                        cross_check_status=CROSS_CHECK_CORROBORATED,
                        disclosed_date="2026-04-25",
                    ),
                ),
            ],
        )
        return ResearchReportPayload(
            topic_slug=topic_slug,
            abstract=abstract,
            financial_verification=financial_verification,
            risk_factors=risk_factors,
            valuation_frame=valuation_frame,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
