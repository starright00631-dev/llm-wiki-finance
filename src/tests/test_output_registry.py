# test_output_registry.py — OutputTypeRegistry tests (v5 §8 step 6)
#
# Locks the generalizable output-type abstraction (v5.2 §3.4):
#   1. register/get round-trips a name.
#   2. Unknown name → None.
#   3. list_types matches registrations (insertion order preserved).
#   4. render() dispatches by name to the right renderer.
#   5. render("minutes", MinutesPayload, topic_wiki) calls render_full with
#      output_dir=topic_wiki.output_dir() and wiki_root=topic_wiki.path
#      (N-9 fix — NOT wiki_dir(); the doubled-path bug is locked out).
#   6. render() raises TypeError when payload type doesn't match
#      OutputType.payload_cls.
#   7. render("research_report", ResearchReportPayload, topic_wiki) dispatches
#      to the research renderer and writes the report under topics/<slug>/output/.
#
# These tests together prove the registry is genuinely pluggable: two output
# types with different tier counts (minutes=3, research_report=4) dispatch
# through one registry without orchestrator changes (resolves v5.0 N-1).
#
# Run: python -m unittest src.tests.test_output_registry  (from repo root)
#   or: python src/tests/test_output_registry.py

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from compile.confidence_index import (  # noqa: E402
    Tier3Claim,
    compute_ci,
    CROSS_CHECK_CORROBORATED,
)
from compile.hub import HubRegistry, TopicWiki  # noqa: E402
from compile.minutes_output import (  # noqa: E402
    Tier1Minutes,
    Tier2Batch,
    Tier2Claim,
    Tier3ValuationFrame,
)
from compile.output_registry import (  # noqa: E402
    MinutesPayload,
    OutputType,
    OutputTypeRegistry,
    ResearchReportPayload,
    build_default_registry,
)
from compile.research_report_output import (  # noqa: E402
    ResearchAbstract,
    RiskFactorClaim,
)


class OutputTypeRegistryTest(unittest.TestCase):
    """The 7 enumerated test cases per v5.2 §8 step 6."""

    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="registry-test-"))
        self.hub = HubRegistry(self._tmp)
        self.topic_wiki = self.hub.create_topic(
            "company-600353",
            "Company 600353",
            "Single-company research",
        )

    # ── 1. register_and_get ─────────────────────────────────────────────

    def test_register_and_get(self) -> None:
        """Round-trip a name through register/get."""
        registry = OutputTypeRegistry()
        # Use a no-op renderer for this round-trip test
        def _noop_renderer(payload, topic_wiki):  # type: ignore[no-untyped-def]
            return Path("/tmp/unused")

        ot = OutputType(
            name="test_type",
            payload_cls=MinutesPayload,
            renderer=_noop_renderer,
            description="test",
            requires_tier3=True,
        )
        registry.register(ot)
        fetched = registry.get("test_type")
        self.assertIs(fetched, ot)
        self.assertEqual(fetched.name, "test_type")
        self.assertEqual(fetched.payload_cls, MinutesPayload)
        self.assertEqual(fetched.description, "test")
        self.assertTrue(fetched.requires_tier3)

    # ── 2. get_unknown_returns_none ─────────────────────────────────────

    def test_get_unknown_returns_none(self) -> None:
        """Unknown name → None."""
        registry = OutputTypeRegistry()
        self.assertIsNone(registry.get("nonexistent"))
        self.assertIsNone(registry.get("minutes"))
        self.assertIsNone(registry.get(""))

    # ── 3. list_types_returns_registered_names ──────────────────────────

    def test_list_types_returns_registered_names(self) -> None:
        """list_types() matches registrations, insertion order preserved."""
        registry = OutputTypeRegistry()
        self.assertEqual(registry.list_types(), [])

        def _r1(p, tw): return Path("/tmp/x")  # type: ignore[no-untyped-def]
        def _r2(p, tw): return Path("/tmp/y")  # type: ignore[no-untyped-def]

        registry.register(OutputType(
            name="alpha", payload_cls=MinutesPayload, renderer=_r1))
        registry.register(OutputType(
            name="beta", payload_cls=ResearchReportPayload, renderer=_r2))
        # Insertion order preserved (dict in 3.7+ is ordered)
        self.assertEqual(registry.list_types(), ["alpha", "beta"])

    # ── 4. render_dispatches_by_name_to_renderer ────────────────────────

    def test_render_dispatches_by_name_to_renderer(self) -> None:
        """render("minutes", ...) calls the minutes renderer;
        render("research_report", ...) calls the research one."""
        # Use spies to record which renderer was called
        minutes_calls: list[tuple] = []
        research_calls: list[tuple] = []

        def _minutes_spy(payload, topic_wiki):  # type: ignore[no-untyped-def]
            minutes_calls.append((payload, topic_wiki))
            return Path("/tmp/minutes.md")

        def _research_spy(payload, topic_wiki):  # type: ignore[no-untyped-def]
            research_calls.append((payload, topic_wiki))
            return Path("/tmp/research.md")

        registry = OutputTypeRegistry()
        registry.register(OutputType(
            name="minutes",
            payload_cls=MinutesPayload,
            renderer=_minutes_spy,
        ))
        registry.register(OutputType(
            name="research_report",
            payload_cls=ResearchReportPayload,
            renderer=_research_spy,
        ))

        # Dispatch minutes
        minutes_payload = self._make_minutes_payload()
        result_minutes = registry.render(
            "minutes", minutes_payload, self.topic_wiki)
        self.assertEqual(len(minutes_calls), 1)
        self.assertEqual(research_calls, [])
        self.assertIs(minutes_calls[0][0], minutes_payload)
        self.assertIs(minutes_calls[0][1], self.topic_wiki)
        self.assertEqual(result_minutes, Path("/tmp/minutes.md"))

        # Dispatch research_report
        research_payload = self._make_research_payload()
        result_research = registry.render(
            "research_report", research_payload, self.topic_wiki)
        self.assertEqual(len(research_calls), 1)
        self.assertEqual(research_calls[0][0], research_payload)
        self.assertEqual(result_research, Path("/tmp/research.md"))

    # ── 5. render_minutes_payload_calls_render_full_with_resolved_paths ─

    def test_render_minutes_payload_calls_render_full_with_resolved_paths(self) -> None:
        """Verify the adapter resolves topic_wiki.output_dir() /
        topic_wiki.path and passes them as output_dir / wiki_root to
        render_full. Also verifies the N-9 fix: wiki_root must be
        topic_wiki.path (the topic root), NOT topic_wiki.wiki_dir() —
        because render_cross_meeting_wiki joins wiki_root / "wiki" /
        "topics", and using wiki_dir() would yield the doubled path
        topics/<slug>/wiki/wiki/topics/."""
        from compile.minutes_output import _render_minutes_adapter

        # Spy on render_full — capture the kwargs it was called with.
        captured_kwargs: dict = {}
        captured_args: tuple = ()

        def _fake_render_full(t1, t2, t3, *, output_dir, wiki_root):  # type: ignore[no-untyped-def]
            nonlocal captured_kwargs, captured_args
            captured_args = (t1, t2, t3)
            captured_kwargs = {
                "output_dir": str(output_dir),
                "wiki_root": str(wiki_root),
            }
            return {
                "minutes_path": str(Path(output_dir) / f"minutes-{t1.date}.md"),
                "cross_meeting_path": str(
                    Path(wiki_root) / "wiki" / "topics" /
                    f"cross-meeting-{t1.date}.md"
                ),
                "date": t1.date,
                "tier2_total": len(t2.claims),
                "tier2_omitted": 0,
                "tier2_cross_check_passed": True,
                "tier3_active": len(t3.active_claims()),
                "tier3_omitted": 0,
            }

        payload = self._make_minutes_payload()
        # Patch render_full in the minutes_output module (where the adapter
        # looks it up via module-level name reference).
        with patch(
            "compile.minutes_output.render_full",
            side_effect=_fake_render_full,
        ) as mock_rf:
            result_path = _render_minutes_adapter(payload, self.topic_wiki)

        # render_full was called exactly once
        self.assertEqual(mock_rf.call_count, 1)

        # output_dir resolved from topic_wiki.output_dir()
        expected_output_dir = str(self.topic_wiki.output_dir())
        self.assertEqual(captured_kwargs["output_dir"], expected_output_dir)

        # N-9 fix: wiki_root must be topic_wiki.path (the topic root),
        # NOT topic_wiki.wiki_dir(). The doubled-path bug is locked out:
        #   topics/<slug>/wiki  (wiki_dir — WRONG) would join with
        #   /wiki/topics → topics/<slug>/wiki/wiki/topics/
        #   topics/<slug>       (path — CORRECT) joins with
        #   /wiki/topics → topics/<slug>/wiki/topics/
        expected_wiki_root = str(self.topic_wiki.path)
        self.assertEqual(captured_kwargs["wiki_root"], expected_wiki_root)
        self.assertNotEqual(
            captured_kwargs["wiki_root"],
            str(self.topic_wiki.wiki_dir()),
            "N-9 regression: wiki_root was set to topic_wiki.wiki_dir() — "
            "this would produce the doubled path topics/<slug>/wiki/wiki/topics/",
        )

        # Result is the minutes_path as a Path
        self.assertIsInstance(result_path, Path)
        self.assertIn("minutes-", result_path.name)

        # Now run the adapter WITHOUT the spy — actually write files and
        # verify the cross-meeting article lands at the correct path
        # (topics/<slug>/wiki/topics/cross-meeting-<date>.md, NOT doubled).
        # Use a fresh topic so we don't accumulate files from the spy run.
        tw2 = self.hub.create_topic(
            "company-600354", "Company 600354", "scope 2")
        payload2 = MinutesPayload(
            topic_slug="company-600354",
            t1=Tier1Minutes(
                user_query="test query",
                routed_agents=["market"],
                meeting_summary="test summary",
                tone_assessment="neutral",
                date="2026-06-26",
            ),
            t2=Tier2Batch(claims=[]),
            t3=Tier3ValuationFrame(subject="subj", claims=[]),
        )
        result_path2 = _render_minutes_adapter(payload2, tw2)

        # The minutes doc landed in the topic's output/
        self.assertTrue(result_path2.exists())
        self.assertEqual(
            result_path2,
            tw2.output_dir() / "minutes-2026-06-26.md",
        )
        # The cross-meeting wiki article landed at the CORRECT path
        # (NOT the doubled wiki/wiki/topics/ path).
        correct_cross_meeting = (
            tw2.path / "wiki" / "topics" / "cross-meeting-2026-06-26.md"
        )
        doubled_cross_meeting = (
            tw2.path / "wiki" / "wiki" / "topics" /
            "cross-meeting-2026-06-26.md"
        )
        self.assertTrue(
            correct_cross_meeting.exists(),
            f"cross-meeting wiki article missing at correct path: "
            f"{correct_cross_meeting}",
        )
        self.assertFalse(
            doubled_cross_meeting.exists(),
            f"N-9 regression: cross-meeting wiki article appeared at the "
            f"doubled path {doubled_cross_meeting} — adapter is using "
            f"wiki_dir() instead of path.",
        )

    # ── 6. render_unknown_payload_type_raises ───────────────────────────

    def test_render_unknown_payload_type_raises(self) -> None:
        """Passing a payload whose type doesn't match the OutputType's
        payload_cls raises TypeError."""
        registry = OutputTypeRegistry()
        registry.register(OutputType(
            name="minutes",
            payload_cls=MinutesPayload,
            renderer=lambda p, tw: Path("/tmp/x"),
        ))
        # Pass a ResearchReportPayload to the "minutes" OutputType
        research_payload = self._make_research_payload()
        with self.assertRaises(TypeError) as ctx:
            registry.render("minutes", research_payload, self.topic_wiki)
        self.assertIn("minutes", str(ctx.exception))
        self.assertIn("MinutesPayload", str(ctx.exception))
        self.assertIn("ResearchReportPayload", str(ctx.exception))

        # Also: unknown output_type name raises KeyError
        with self.assertRaises(KeyError):
            registry.render("nonexistent", research_payload, self.topic_wiki)

    # ── 7. render_research_report_payload_dispatches_to_research_renderer ─

    def test_render_research_report_payload_dispatches_to_research_renderer(self) -> None:
        """Full integration: payload → renderer → output file under
        topics/<slug>/output/. Proves the registry's pluggability by
        routing a 4-tier payload through the same render() API that
        minutes uses (resolves v5.0 N-1)."""
        from compile.research_report_output import _render_research_report_adapter

        registry = OutputTypeRegistry()
        registry.register(OutputType(
            name="research_report",
            payload_cls=ResearchReportPayload,
            renderer=_render_research_report_adapter,
            description="4-tier research report",
            requires_tier3=True,
        ))
        payload = self._make_research_payload()
        # Use a fresh topic to keep this test isolated
        tw = self.hub.create_topic(
            "company-600355", "Company 600355", "scope 5")

        result_path = registry.render("research_report", payload, tw)

        # The report doc landed in the topic's output/
        self.assertTrue(result_path.exists())
        self.assertEqual(
            result_path,
            tw.output_dir() / "research-report-2026-06-26.md",
        )
        # The cross-meeting wiki article also landed at the correct path
        # (N-9 fix applies to research_report too)
        cross_meeting = (
            tw.path / "wiki" / "topics" / "research-report-2026-06-26.md"
        )
        doubled_cross_meeting = (
            tw.path / "wiki" / "wiki" / "topics" /
            "research-report-2026-06-26.md"
        )
        self.assertTrue(cross_meeting.exists())
        self.assertFalse(
            doubled_cross_meeting.exists(),
            "N-9 regression in research_report renderer: doubled path",
        )

        # The report content includes all 4 tiers
        report_text = result_path.read_text(encoding="utf-8")
        self.assertIn("Tier 1 — 摘要", report_text)
        self.assertIn("Tier 2 — 公开数据核实", report_text)
        self.assertIn("Tier 3 — 风险因子", report_text)
        self.assertIn("Tier 4 — 估值参考框", report_text)
        self.assertIn("Alphabet Inc.", report_text)

    # ── build_default_registry smoke test (bonus, not in spec list) ────

    def test_build_default_registry_registers_both_types(self) -> None:
        """build_default_registry() registers minutes + research_report."""
        registry = build_default_registry()
        self.assertEqual(registry.list_types(), ["minutes", "research_report"])
        minutes_ot = registry.get("minutes")
        research_ot = registry.get("research_report")
        self.assertIsNotNone(minutes_ot)
        self.assertIsNotNone(research_ot)
        assert minutes_ot is not None
        assert research_ot is not None
        self.assertEqual(minutes_ot.payload_cls, MinutesPayload)
        self.assertEqual(research_ot.payload_cls, ResearchReportPayload)

    # ── helpers ─────────────────────────────────────────────────────────

    def _make_minutes_payload(self) -> MinutesPayload:
        """Build a minimal valid MinutesPayload for tests."""
        t1 = Tier1Minutes(
            user_query="test query",
            routed_agents=["market_analyst"],
            meeting_summary="summary",
            tone_assessment="neutral",
            date="2026-06-26",
        )
        t2 = Tier2Batch(claims=[
            Tier2Claim(
                claim="claim 1",
                source_url="https://example.com/cninfo/1",
                verbatim_quote="quote 1",
                source_label="cninfo",
                cross_check_status=CROSS_CHECK_CORROBORATED,
                disclosed_date="2026-06-01",
            ),
        ])
        t3 = Tier3ValuationFrame(
            subject="Alphabet Inc.",
            claims=[
                Tier3Claim(
                    scenario="Bull",
                    catalyst="earnings beat",
                    directional_implication="up",
                    falsification="wrong if Q3 revenue < X",
                    source_label="cninfo",
                    claim_url="https://example.com/cninfo/bull",
                    verbatim_quote="bull quote",
                    ci=compute_ci(
                        fetchable=True, source_label="cninfo",
                        cross_check_status=CROSS_CHECK_CORROBORATED,
                        disclosed_date="2026-06-01",
                    ),
                ),
            ],
        )
        return MinutesPayload(
            topic_slug="company-600353",
            t1=t1, t2=t2, t3=t3,
        )

    def _make_research_payload(self) -> ResearchReportPayload:
        """Build a minimal valid ResearchReportPayload for tests."""
        abstract = ResearchAbstract(
            company_or_industry="Alphabet Inc. (GOOGL)",
            period="2026 Q1",
            summary="Strong cloud segment growth partially offset by Search deceleration.",
            tone="bullish",
            date="2026-06-26",
        )
        financial_verification = Tier2Batch(claims=[
            Tier2Claim(
                claim="Revenue $80B",
                source_url="https://example.com/cninfo/revenue",
                verbatim_quote="Revenue was $80B",
                source_label="cninfo",
                cross_check_status=CROSS_CHECK_CORROBORATED,
                disclosed_date="2026-04-25",
            ),
        ])
        risk_factors = [
            RiskFactorClaim(
                factor="原材料价格波动",
                category="market",
                source_url="https://example.com/csrc/risk",
                verbatim_quote="raw material prices volatile",
                source_label="csrc",
                falsification_criterion="wrong if commodity index drops > 20% in Q3",
                disclosed_date="2026-04-25",
                cross_check_status=CROSS_CHECK_CORROBORATED,
            ),
        ]
        valuation_frame = Tier3ValuationFrame(
            subject="Alphabet Inc. (GOOGL)",
            claims=[
                Tier3Claim(
                    scenario="Bull",
                    catalyst="cloud margin expansion",
                    directional_implication="up",
                    falsification="wrong if cloud margin < 30% by Q4",
                    source_label="cninfo",
                    claim_url="https://example.com/cninfo/bull",
                    verbatim_quote="bullish cloud outlook",
                    ci=compute_ci(
                        fetchable=True, source_label="cninfo",
                        cross_check_status=CROSS_CHECK_CORROBORATED,
                        disclosed_date="2026-04-25",
                    ),
                ),
            ],
        )
        return ResearchReportPayload(
            topic_slug="company-600353",
            abstract=abstract,
            financial_verification=financial_verification,
            risk_factors=risk_factors,
            valuation_frame=valuation_frame,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
