# test_confidence_index.py — Tests for the CI scoring + three-tier output (v4 G6/G7)
#
# Verifies:
#   - CI formula: CI = 0.4*S_trace + 0.3*S_authority + 0.2*S_corroboration + 0.1*S_recency
#   - Hard floor: S_trace=0 → auto_omit=True regardless of CI score
#   - Source tier classification (G8 allowlist)
#   - Recency scoring by disclosed date
#   - Three-tier rendering produces valid markdown
#   - Cross-check gate (G13 20% SRSWOR) rejects failed batches
#
# Run: python -m unittest src.tests.test_confidence_index -v

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from compile.confidence_index import (  # noqa: E402
    ConfidenceIndex,
    Tier3Claim,
    authority_score,
    classify_source_tier,
    compute_ci,
    corroboration_score,
    recency_score,
    trace_score,
    CROSS_CHECK_AUTO_OMITTED,
    CROSS_CHECK_CORROBORATED,
    CROSS_CHECK_NOT_CORROBORATED,
    CROSS_CHECK_UNSAMPLED,
)
from compile.minutes_output import (  # noqa: E402
    Tier1Minutes,
    Tier2Batch,
    Tier2Claim,
    Tier3ValuationFrame,
    render_full,
    render_tier1,
    render_tier2,
    render_tier3,
)


class ConfidenceIndexFormulaTest(unittest.TestCase):
    """Verifies the CI formula: CI = 0.4*trace + 0.3*auth + 0.2*corr + 0.1*rec."""

    def test_ci_formula_all_max(self) -> None:
        """All sub-scores = 1.0 → CI = 1.0."""
        ci = ConfidenceIndex(1.0, 1.0, 1.0, 1.0)
        self.assertAlmostEqual(ci.ci, 1.0, places=4)

    def test_ci_formula_all_min(self) -> None:
        """All sub-scores = 0.0 → CI = 0.0."""
        ci = ConfidenceIndex(0.0, 0.0, 0.0, 0.0)
        self.assertAlmostEqual(ci.ci, 0.0, places=4)

    def test_ci_formula_weighted(self) -> None:
        """CI = 0.4*1.0 + 0.3*0.8 + 0.2*0.5 + 0.1*1.0 = 0.84."""
        ci = ConfidenceIndex(s_trace=1.0, s_authority=0.8,
                             s_corroboration=0.5, s_recency=1.0)
        self.assertAlmostEqual(ci.ci, 0.84, places=4)

    def test_ci_formula_trace_only(self) -> None:
        """Only trace contributes: CI = 0.4*1.0 = 0.4."""
        ci = ConfidenceIndex(1.0, 0.0, 0.0, 0.0)
        self.assertAlmostEqual(ci.ci, 0.4, places=4)

    def test_ci_formula_authority_only(self) -> None:
        """Only authority: CI = 0.3*1.0 = 0.3."""
        ci = ConfidenceIndex(0.0, 1.0, 0.0, 0.0)
        self.assertAlmostEqual(ci.ci, 0.3, places=4)


class AutoOmitHardFloorTest(unittest.TestCase):
    """Verifies S_trace=0 → auto_omit=True (project_memory hard constraint)."""

    def test_trace_zero_auto_omit_true(self) -> None:
        """S_trace=0 → auto_omit=True even if all other scores are max."""
        ci = ConfidenceIndex(0.0, 1.0, 1.0, 1.0)
        self.assertTrue(ci.auto_omit, "S_trace=0 must force auto_omit=True")

    def test_trace_nonzero_auto_omit_false(self) -> None:
        """S_trace=1.0 → auto_omit=False."""
        ci = ConfidenceIndex(1.0, 0.0, 0.0, 0.0)
        self.assertFalse(ci.auto_omit, "S_trace>0 must NOT auto-omit")

    def test_compute_ci_no_url_auto_omit(self) -> None:
        """compute_ci(fetchable=False, ...) → auto_omit=True."""
        ci = compute_ci(fetchable=False, source_label="cninfo")
        self.assertTrue(ci.auto_omit)
        self.assertEqual(ci.s_trace, 0.0)

    def test_compute_ci_with_url_not_omitted(self) -> None:
        """compute_ci(fetchable=True, ...) → auto_omit=False."""
        ci = compute_ci(fetchable=True, source_label="cninfo")
        self.assertFalse(ci.auto_omit)
        self.assertEqual(ci.s_trace, 1.0)

    def test_high_ci_still_omitted_when_trace_zero(self) -> None:
        """A claim with high authority/corroboration/recency but no URL is omitted.

        This is the anti-fabrication floor: no fetchable URL → no claim,
        regardless of how authoritative the source label claims to be.
        """
        ci = ConfidenceIndex(0.0, 1.0, 1.0, 1.0)
        # CI is 0.6 (0.3+0.2+0.1) but auto_omit is True
        self.assertAlmostEqual(ci.ci, 0.6, places=4)
        self.assertTrue(ci.auto_omit, "high CI cannot override S_trace=0 hard floor")


class SourceTierClassificationTest(unittest.TestCase):
    """Verifies the G8 authoritative-source allowlist classification."""

    def test_authoritative_sources(self) -> None:
        """cninfo, csrc, stats.gov.cn, sse, szse are authoritative (1.0)."""
        for src in ["cninfo", "csrc", "stats.gov.cn", "sse", "szse"]:
            self.assertEqual(classify_source_tier(src), "authoritative",
                             f"{src} must be authoritative")
            self.assertEqual(authority_score(src), 1.0)

    def test_corroboration_sources(self) -> None:
        """akshare, tushare are corroboration-only (0.4)."""
        for src in ["akshare", "tushare"]:
            self.assertEqual(classify_source_tier(src), "corroboration")
            self.assertEqual(authority_score(src), 0.4)

    def test_unverified_sources(self) -> None:
        """rss, exa are unverified (0.2)."""
        for src in ["rss", "exa", "unverified"]:
            self.assertEqual(classify_source_tier(src), "unverified")
            self.assertEqual(authority_score(src), 0.2)

    def test_case_insensitive(self) -> None:
        """Source labels are case-insensitive."""
        self.assertEqual(classify_source_tier("CNINFO"), "authoritative")
        self.assertEqual(classify_source_tier("AkShare"), "corroboration")


class RecencyScoreTest(unittest.TestCase):
    """Verifies the recency scoring by disclosed date."""

    def test_today_recency_max(self) -> None:
        """Disclosed today → S_recency = 1.0."""
        today = date(2026, 6, 26)
        disclosed = today.isoformat()
        self.assertEqual(recency_score(disclosed, today=today), 1.0)

    def test_30_days_recency_max(self) -> None:
        """30 days old → S_recency = 1.0."""
        today = date(2026, 6, 26)
        disclosed = (today - timedelta(days=30)).isoformat()
        self.assertEqual(recency_score(disclosed, today=today), 1.0)

    def test_90_days_recency_08(self) -> None:
        """90 days old → S_recency = 0.8."""
        today = date(2026, 6, 26)
        disclosed = (today - timedelta(days=90)).isoformat()
        self.assertEqual(recency_score(disclosed, today=today), 0.8)

    def test_365_days_recency_05(self) -> None:
        """365 days old → S_recency = 0.5."""
        today = date(2026, 6, 26)
        disclosed = (today - timedelta(days=365)).isoformat()
        self.assertEqual(recency_score(disclosed, today=today), 0.5)

    def test_over_365_days_recency_02(self) -> None:
        """>365 days old → S_recency = 0.2."""
        today = date(2026, 6, 26)
        disclosed = (today - timedelta(days=400)).isoformat()
        self.assertEqual(recency_score(disclosed, today=today), 0.2)

    def test_unknown_date_recency_03(self) -> None:
        """No date → S_recency = 0.3."""
        self.assertEqual(recency_score(None), 0.3)
        self.assertEqual(recency_score(""), 0.3)
        self.assertEqual(recency_score("not-a-date"), 0.3)


class CorroborationScoreTest(unittest.TestCase):
    """Verifies the cross-check status scoring (G13)."""

    def test_corroborated(self) -> None:
        self.assertEqual(corroboration_score(CROSS_CHECK_CORROBORATED), 1.0)

    def test_unsampled(self) -> None:
        self.assertEqual(corroboration_score(CROSS_CHECK_UNSAMPLED), 0.5)

    def test_not_corroborated(self) -> None:
        self.assertEqual(corroboration_score(CROSS_CHECK_NOT_CORROBORATED), 0.0)

    def test_auto_omitted(self) -> None:
        self.assertEqual(corroboration_score(CROSS_CHECK_AUTO_OMITTED), 0.0)


class ThreeTierRenderingTest(unittest.TestCase):
    """Verifies the three-tier meeting minutes rendering (G6)."""

    def setUp(self) -> None:
        # This suite tests rendering, not the reachability of an investor site.
        fetch = patch("audit_mechanical.fetcher.fetch_url")
        self.addCleanup(fetch.stop)
        fetch.start().return_value.status_code = 200
        self._tmp = tempfile.mkdtemp()
        self.today = date(2026, 6, 26)

    def _make_tier1(self) -> Tier1Minutes:
        return Tier1Minutes(
            user_query="What is Alphabet's Q1 2026 outlook?",
            routed_agents=["market_analyst", "research_analyst"],
            meeting_summary="The agents assessed Alphabet's Q1 2026 outlook "
                            "with a neutral tone. No hard numbers or valuation "
                            "are presented in Tier 1.",
            tone_assessment="neutral",
            date="2026-06-26",
        )

    def _make_tier2(self) -> Tier2Batch:
        return Tier2Batch(claims=[
            Tier2Claim(
                claim="Alphabet Q1 2026 revenue was $80.5B",
                source_url="https://issuer.example/investor/",
                verbatim_quote="Alphabet reported Q1 2026 revenue of $80.5 billion",
                source_label="cninfo",  # using cninfo tier for authoritative
                cross_check_status=CROSS_CHECK_CORROBORATED,
                disclosed_date=date.today().isoformat(),
            ),
            Tier2Claim(
                claim="Unsourced claim with no URL",
                source_url="",  # S_trace=0 → auto_omit
                verbatim_quote="",
                source_label="unverified",
                cross_check_status=CROSS_CHECK_UNSAMPLED,
            ),
        ])

    def _make_tier3(self) -> Tier3ValuationFrame:
        return Tier3ValuationFrame(
            subject="Alphabet Inc. (GOOGL)",
            claims=[
                Tier3Claim(
                    scenario="Bull",
                    catalyst="Cloud growth exceeds 30%",
                    directional_implication="up",
                    falsification="wrong if cloud growth < 25% by Q3 2026",
                    source_label="cninfo",
                    claim_url="https://issuer.example/investor/",
                    verbatim_quote="Cloud revenue grew 28% YoY",
                    ci=compute_ci(fetchable=True, source_label="cninfo",
                                  cross_check_status=CROSS_CHECK_CORROBORATED,
                                  disclosed_date=date.today().isoformat()),
                ),
                Tier3Claim(
                    scenario="Bear",
                    catalyst="Regulatory action on ad business",
                    directional_implication="down",
                    falsification="wrong if no DOJ action by 2026-12-31",
                    source_label="unverified",
                    claim_url="",  # S_trace=0 → omitted
                    verbatim_quote="",
                    ci=compute_ci(fetchable=False, source_label="unverified"),
                ),
            ],
        )

    def test_tier1_render_has_no_hard_numbers(self) -> None:
        """Tier 1 must NOT contain valuation or hard numbers."""
        md = render_tier1(self._make_tier1())
        self.assertIn("会议口径", md)
        self.assertIn("neutral", md)
        # Tier 1 must have the compliance-only notice
        self.assertIn("no valuation", md.lower())

    def test_tier2_render_includes_claims_table(self) -> None:
        """Tier 2 must render the claims table with source URLs."""
        md = render_tier2(self._make_tier2())
        self.assertIn("公开数据核实", md)
        self.assertIn("source_url", md.lower())
        # The auto-omitted claim must be visible (not silently dropped)
        self.assertIn("AUTO-OMITTED", md)

    def test_tier2_cross_check_gate_rejects_failed_batch(self) -> None:
        """If cross-check fails, Tier 2 renders a rejection banner."""
        batch = Tier2Batch(claims=[
            Tier2Claim(claim="c1", source_url="http://a", verbatim_quote="q",
                       source_label="cninfo",
                       cross_check_status=CROSS_CHECK_NOT_CORROBORATED),
            Tier2Claim(claim="c2", source_url="http://b", verbatim_quote="q",
                       source_label="cninfo",
                       cross_check_status=CROSS_CHECK_NOT_CORROBORATED),
            Tier2Claim(claim="c3", source_url="http://c", verbatim_quote="q",
                       source_label="cninfo",
                       cross_check_status=CROSS_CHECK_NOT_CORROBORATED),
            Tier2Claim(claim="c4", source_url="http://d", verbatim_quote="q",
                       source_label="cninfo",
                       cross_check_status=CROSS_CHECK_NOT_CORROBORATED),
            Tier2Claim(claim="c5", source_url="http://e", verbatim_quote="q",
                       source_label="cninfo",
                       cross_check_status=CROSS_CHECK_NOT_CORROBORATED),
        ])
        # 20% of 5 = 1; 0 corroborated < 1 → fail
        self.assertFalse(batch.cross_check_passed())
        md = render_tier2(batch)
        self.assertIn("CROSS-CHECK FAILED", md)

    def test_tier3_render_has_catalyst_table(self) -> None:
        """Tier 3 must render the 催化剂情景敏感性表 with Bull/Base/Bear."""
        md = render_tier3(self._make_tier3())
        self.assertIn("估值参考框", md)
        self.assertIn("催化剂情景敏感性表", md)
        self.assertIn("Bull", md)
        # The Bear claim (S_trace=0) must appear in the omitted section
        self.assertIn("Omitted Rows", md)
        self.assertIn("S_trace=0", md)

    def test_full_render_writes_both_outputs(self) -> None:
        """render_full writes the minutes doc + cross-meeting wiki layer."""
        result = render_full(
            self._make_tier1(), self._make_tier2(), self._make_tier3(),
            output_dir=self._tmp,
            wiki_root=self._tmp,
        )
        self.assertTrue(os.path.exists(result["minutes_path"]))
        self.assertTrue(os.path.exists(result["cross_meeting_path"]))
        self.assertEqual(result["tier2_total"], 2)
        self.assertEqual(result["tier2_omitted"], 1)
        self.assertEqual(result["tier3_active"], 1)
        self.assertEqual(result["tier3_omitted"], 1)

    def test_minutes_frontmatter_is_well_formed(self) -> None:
        """Minutes document frontmatter must have each field on its own line.

        Regression: the fm list was joined with '' instead of '\n', collapsing
        all YAML fields onto a single line and breaking frontmatter parsing.
        """
        result = render_full(
            self._make_tier1(), self._make_tier2(), self._make_tier3(),
            output_dir=self._tmp,
            wiki_root=self._tmp,
        )
        with open(result["minutes_path"], encoding="utf-8") as f:
            content = f.read()
        # Frontmatter must start with --- on its own line.
        self.assertTrue(content.startswith("---\n"),
                        "minutes must start with '---\\n'")
        # The closing --- must be on its own line (not glued to the next field).
        # A well-formed frontmatter block is: ---\nfield: val\n...\n---\n\n# ...
        lines = content.split("\n")
        # Line 0 is ---; find the closing --- (line index > 0).
        closing_idx = None
        for i in range(1, len(lines)):
            if lines[i] == "---":
                closing_idx = i
                break
        self.assertIsNotNone(closing_idx, "frontmatter must have closing ---")
        # Every line between the fences must contain a key: value pair
        # (no glued fields like '---title: "..."').
        for i in range(1, closing_idx):
            self.assertIn(":", lines[i],
                          f"frontmatter line {i} must be a key:value pair, "
                          f"got: {lines[i]!r}")

    def test_cross_meeting_wiki_frontmatter_is_well_formed(self) -> None:
        """Cross-meeting wiki article frontmatter must have each field on its
        own line (same regression as test_minutes_frontmatter_is_well_formed).
        """
        result = render_full(
            self._make_tier1(), self._make_tier2(), self._make_tier3(),
            output_dir=self._tmp,
            wiki_root=self._tmp,
        )
        with open(result["cross_meeting_path"], encoding="utf-8") as f:
            content = f.read()
        self.assertTrue(content.startswith("---\n"),
                        "cross-meeting wiki must start with '---\\n'")
        lines = content.split("\n")
        closing_idx = None
        for i in range(1, len(lines)):
            if lines[i] == "---":
                closing_idx = i
                break
        self.assertIsNotNone(closing_idx, "frontmatter must have closing ---")
        for i in range(1, closing_idx):
            self.assertIn(":", lines[i],
                          f"frontmatter line {i} must be a key:value pair, "
                          f"got: {lines[i]!r}")

    def test_tier3_claim_omitted_property(self) -> None:
        """Tier3Claim.omitted reflects the CI auto_omit hard floor."""
        active = Tier3Claim(
            scenario="Bull", catalyst="x", directional_implication="up",
            falsification="wrong if y", source_label="cninfo",
            claim_url="http://example.com", verbatim_quote="q",
            ci=compute_ci(fetchable=True, source_label="cninfo"),
        )
        self.assertFalse(active.omitted)

        omitted = Tier3Claim(
            scenario="Bear", catalyst="x", directional_implication="down",
            falsification="wrong if y", source_label="unverified",
            claim_url="", verbatim_quote="",
            ci=compute_ci(fetchable=False, source_label="unverified"),
        )
        self.assertTrue(omitted.omitted)


if __name__ == "__main__":
    unittest.main()
