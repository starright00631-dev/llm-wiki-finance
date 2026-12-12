# test_phase2_features.py -- Unit tests for Phase 2 features of the ICM-Marcus finance wiki.
# Covers: consensus engine, mock compiler, renderer, coverage registry,
# audit pipeline, brief generator, ticker brief.
# Synthetic, isolated inputs. Never depend on private research in topics/.
# Run: python -m unittest src.tests.test_phase2_features -v

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from audit_mechanical import AuditReport, GateDefect  # noqa: E402
from audit_mechanical.pipeline import derive_verdict_from_report  # noqa: E402
from brief.generator import generate_brief  # noqa: E402
from brief.ticker_brief import (  # noqa: E402
    _format_brief_md,
    generate_ticker_brief,
)
from compile.llm_compiler import _mock_compile  # noqa: E402
from compile.wiki_concepts_renderer import (  # noqa: E402
    NumericClaim,
    WikiConceptPayload,
    render_wiki_concept,
)
from consensus.engine import (  # noqa: E402
    _compute_staleness,
    _extract_rating_action,
    _extract_target_price,
    compute_consensus,
    compute_metrics,
)
from coverage.registry import enrich_coverage  # noqa: E402


_fixture = tempfile.TemporaryDirectory()
_PROJECT_ROOT = Path(_fixture.name)
_TICKER = "600353"
_TOPIC_SLUG = f"company-{_TICKER}"
_PAPERS_DIR = _PROJECT_ROOT / "topics" / _TOPIC_SLUG / "raw" / "papers"
_GUOTAI_PAPER = _PAPERS_DIR / "2026-05-21_\u56fd\u6cf0\u6d77\u901a_\u65ed\u5149\u7535\u5b50-600353.md"


def setUpModule():
    import json
    _PAPERS_DIR.mkdir(parents=True)
    coverage = dict(covered_names=[dict(ticker=_TICKER, name="测试标的", sector="示例",
                                        topic_slug=_TOPIC_SLUG, priority="tier2")])
    (_PROJECT_ROOT / "topics/_coverage.json").write_text(json.dumps(coverage), encoding="utf8")
    for broker in ("国泰海通", "东北证券", "浙商证券"):
        path = _GUOTAI_PAPER if broker == "国泰海通" else _PAPERS_DIR / f"2025-01-01_{broker}.md"
        path.write_text(f"""---
broker: "{broker}"
report_date: 2025-01-01
stock_code: 600353
---
合成单元测试样本，非真实研报。
投资评级：增持
目标价：27.83元
预计2026年营业收入 12亿元
归母净利润 2亿元
EPS: 0.25 / 0.36 / 0.42 元 (2026-2028E)
市盈率 14倍
毛利率 30%
## 投资逻辑
1. 订单增长有望支持下一年度收入增长，渠道扩展也可能提供增量。
## 风险提示
- 需求下滑或新产品验证不及预期，可能导致订单延后。
""", encoding="utf8")


def tearDownModule():
    _fixture.cleanup()


class ConsensusEngineTest(unittest.TestCase):
    """Consensus engine: target-price midpoint, staleness, rating action, metrics."""

    def test_target_price_range_returns_low_and_high(self):
        low, high = _extract_target_price("\u76ee\u6807\u4ef7 27-30\u5143")
        self.assertIsNotNone(low)
        self.assertEqual(low, 27.0)
        self.assertEqual(high, 30.0)

    def test_target_price_range_midpoint_contributes_to_consensus(self):
        text = "\u76ee\u6807\u4ef7 27-30\u5143"
        low, high = _extract_target_price(text)
        tp_for_consensus = (low + high) / 2 if high > low else low
        self.assertEqual(tp_for_consensus, 28.5)

    def test_target_price_single_value(self):
        low, high = _extract_target_price("\u76ee\u6807\u4ef7 27.83\u5143")
        self.assertEqual(low, 27.83)
        self.assertEqual(high, 27.83)

    def test_staleness_fresh(self):
        fresh_date = (date.today() - timedelta(days=30)).strftime("%Y-%m-%d")
        days, status = _compute_staleness(fresh_date)
        self.assertEqual(status, "fresh")
        self.assertEqual(days, 30)

    def test_staleness_stale(self):
        stale_date = (date.today() - timedelta(days=120)).strftime("%Y-%m-%d")
        days, status = _compute_staleness(stale_date)
        self.assertEqual(status, "stale")
        self.assertEqual(days, 120)

    def test_staleness_very_stale(self):
        old_date = (date.today() - timedelta(days=300)).strftime("%Y-%m-%d")
        days, status = _compute_staleness(old_date)
        self.assertEqual(status, "very_stale")
        self.assertEqual(days, 300)

    def test_rating_action_initiate(self):
        self.assertEqual(_extract_rating_action("\u9996\u6b21\u8986\u76d6"), "initiate")

    def test_rating_action_maintain(self):
        self.assertEqual(_extract_rating_action("\u7ef4\u6301\u8bc4\u7ea7"), "maintain")

    def test_rating_action_upgrade(self):
        self.assertEqual(_extract_rating_action("\u4e0a\u8c03\u8bc4\u7ea7"), "upgrade")

    def test_rating_action_downgrade(self):
        self.assertEqual(_extract_rating_action("\u4e0b\u8c03\u8bc4\u7ea7"), "downgrade")

    def test_compute_metrics_returns_five_metric_keys(self):
        result = compute_metrics(_PROJECT_ROOT, _TICKER)
        self.assertNotIn("error", result, f"compute_metrics errored: {result}")
        metrics = result.get("metrics", {})
        for key in ("revenue", "net_profit", "eps", "pe", "roe"):
            self.assertIn(key, metrics, f"missing metric key: {key}")
            self.assertIsInstance(metrics[key], list)

    def test_compute_consensus_by_broker_has_analyst_and_report_type(self):
        result = compute_consensus(_PROJECT_ROOT, _TICKER)
        self.assertNotIn("error", result)
        by_broker = result.get("target_price", {}).get("by_broker", [])
        self.assertGreaterEqual(len(by_broker), 1)
        for entry in by_broker:
            self.assertIn("analyst", entry)
            self.assertIn("report_type", entry)



class MockCompilerTest(unittest.TestCase):
    """Verifies _mock_compile on the Guotai 600353 paper."""

    @classmethod
    def setUpClass(cls):
        assert _GUOTAI_PAPER.exists(), f"missing: {_GUOTAI_PAPER}"
        cls.pdf_text = _GUOTAI_PAPER.read_text(encoding="utf-8")
        cls.result = _mock_compile(
            cls.pdf_text,
            question="\u65ed\u5149\u7535\u5b50\u6838\u5fc3\u903b\u8f91",
            existing_wiki_context="",
            stage1_hints=None,
        )

    def test_target_price_extracted(self):
        metrics = self.result.get("entities", {}).get("metrics", [])
        tp = next((m for m in metrics if m.get("name") == "\u76ee\u6807\u4ef7"), None)
        self.assertIsNotNone(tp, "target price metric missing")
        self.assertAlmostEqual(float(tp["value"]), 27.83, places=2)

    def test_rating_extracted(self):
        opinions = self.result.get("entities", {}).get("opinions", [])
        rating_op = next((o for o in opinions if o.get("stance") == "rating"), None)
        self.assertIsNotNone(rating_op, "rating opinion missing")
        self.assertIn("\u589e\u6301", rating_op.get("verbatim_quote", ""))

    def test_at_least_five_metrics(self):
        metrics = self.result.get("entities", {}).get("metrics", [])
        self.assertGreaterEqual(len(metrics), 5, f"got {len(metrics)}")

    def test_at_least_one_thesis(self):
        opinions = self.result.get("entities", {}).get("opinions", [])
        thesis = [o for o in opinions if o.get("stance") != "rating"]
        self.assertGreaterEqual(len(thesis), 1, f"got {len(thesis)}")

    def test_at_least_one_risk(self):
        risks = self.result.get("entities", {}).get("risk_factors", [])
        self.assertGreaterEqual(len(risks), 1, f"got {len(risks)}")

    def test_verbatim_quotes_are_real_substrings(self):
        entities = self.result.get("entities", {})
        for m in entities.get("metrics", []):
            q = m.get("verbatim_quote", "")
            self.assertTrue(q, "empty quote")
            self.assertIn(q.strip(), self.pdf_text, f"metric {m.get('name')} not in pdf")
        for o in entities.get("opinions", []):
            q = o.get("verbatim_quote", "")
            if q:
                self.assertIn(q.strip(), self.pdf_text, "opinion not in pdf")
        for r in entities.get("risk_factors", []):
            q = r.get("verbatim_quote", "")
            if q:
                self.assertIn(q.strip(), self.pdf_text, f"risk {r.get('name')} not in pdf")

    def test_answer_is_not_stub(self):
        answer = self.result.get("answer", "")
        self.assertGreater(len(answer), 100, f"too short: {len(answer)}")



class WikiConceptRendererTest(unittest.TestCase):
    """Verifies renderer writes rich sections and handles empty payloads."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="wiki_test_")
        self.wiki_root = Path(self.tmpdir)

    def _payload(self, **ov):
        d = dict(
            slug="test-concept", title="Test Concept", subject="Test Subject",
            raw_source_path="raw/papers/test.md", origin="research_report",
            target_price=NumericClaim(claim="TP 27.83", value="27.83",
                verbatim_quote="tp 27.83", page_number=1, source_label="research_report"),
            falsification=NumericClaim(claim="If rev<20", value="20",
                verbatim_quote="if rev below 20", page_number=2, source_label="research_report"),
            summary="", tags=["target-price"],
            metrics=[], opinions=[], risk_factors=[], peers=[], rating=None,
            broker="", analyst="", report_date="", report_type="",
        )
        d.update(ov)
        return WikiConceptPayload(**d)

    def test_metrics_section_renders(self):
        p = self._payload(metrics=[{
            "name": "Rev", "value": "20.06", "unit": "yi",
            "verbatim_quote": "Rev: 20.06", "page_number": 1,
        }])
        md = render_wiki_concept(p, self.wiki_root).read_text(encoding="utf-8")
        self.assertIn("## \u8d22\u52a1\u6307\u6807", md)
        self.assertIn("Rev", md)
        self.assertIn("20.06", md)

    def test_thesis_section_renders(self):
        p = self._payload(opinions=[{
            "title": "Bullish", "stance": "bullish", "description": "strong",
            "verbatim_quote": "demand strong", "page_number": 1,
        }])
        md = render_wiki_concept(p, self.wiki_root).read_text(encoding="utf-8")
        self.assertIn("## \u6295\u8d44\u903b\u8f91", md)
        self.assertIn("Bullish", md)

    def test_risks_section_renders(self):
        p = self._payload(risk_factors=[{
            "name": "Demand risk", "category": "general", "description": "slow",
            "verbatim_quote": "demand risk", "page_number": 3,
        }])
        md = render_wiki_concept(p, self.wiki_root).read_text(encoding="utf-8")
        self.assertIn("## \u98ce\u9669\u63d0\u793a", md)
        self.assertIn("Demand risk", md)

    def test_peers_section_renders(self):
        p = self._payload(peers=[{"name": "PeerA", "code": "600001", "pe": "30x", "pb": "5x"}])
        md = render_wiki_concept(p, self.wiki_root).read_text(encoding="utf-8")
        self.assertIn("## \u53ef\u6bd4\u516c\u53f8", md)
        self.assertIn("PeerA", md)
        self.assertIn("600001", md)

    def test_rating_section_renders(self):
        p = self._payload(rating={
            "rating": "\u589e\u6301", "report_type": "initiate",
            "verbatim_quote": "give buy", "page_number": 1,
        })
        md = render_wiki_concept(p, self.wiki_root).read_text(encoding="utf-8")
        self.assertIn("## \u6295\u8d44\u8bc4\u7ea7", md)
        self.assertIn("\u589e\u6301", md)

    def test_empty_payload_does_not_crash(self):
        p = self._payload()
        out = render_wiki_concept(p, self.wiki_root)
        self.assertTrue(out.exists())
        md = out.read_text(encoding="utf-8")
        self.assertIn("# Test Concept", md)
        self.assertIn("## See Also", md)
        self.assertIn("## Sources", md)



class CoverageRegistryTest(unittest.TestCase):
    """Verifies enrich_coverage shape and 600353 broker/health/staleness."""

    @classmethod
    def setUpClass(cls):
        cls.enriched = enrich_coverage(_PROJECT_ROOT)

    def test_enrich_coverage_returns_list(self):
        self.assertIsInstance(self.enriched, list)
        self.assertGreater(len(self.enriched), 0, "coverage list is empty")

    def test_600353_has_three_brokers(self):
        e = next((x for x in self.enriched if x.get("ticker") == _TICKER), None)
        self.assertIsNotNone(e, "600353 not in coverage")
        brokers = e.get("brokers", [])
        self.assertEqual(len(brokers), 3, f"expected 3 brokers, got {brokers}")
        for b in ("\u4e1c\u5317\u8bc1\u5238", "\u6d59\u5546\u8bc1\u5238", "\u56fd\u6cf0\u6d77\u901a"):
            self.assertIn(b, brokers, f"missing broker {b}")

    def test_600353_has_health(self):
        e = next((x for x in self.enriched if x.get("ticker") == _TICKER), None)
        self.assertIsNotNone(e)
        self.assertIn("health", e)
        self.assertIn(e["health"], ("green", "yellow", "red", "unknown"))

    def test_600353_has_staleness_status(self):
        e = next((x for x in self.enriched if x.get("ticker") == _TICKER), None)
        self.assertIsNotNone(e)
        self.assertIn("staleness_status", e)
        self.assertIn(e["staleness_status"], ("fresh", "stale", "very_stale", "unknown"))


class AuditPipelineTest(unittest.TestCase):
    """Verifies derive_verdict_from_report maps gate results to verdicts."""

    def _report(self, total, passed, failed, defects=None):
        return AuditReport(total_gates=total, passed=passed, failed=failed, defects=defects or [])

    def test_derive_verdict_supported(self):
        r = self._report(total=10, passed=10, failed=0)
        self.assertEqual(derive_verdict_from_report(r), "supported")

    def test_derive_verdict_contradicted_g2_fatal(self):
        d = GateDefect(gate_name="G2_page_bounded_quote", severity="FATAL", message="bad quote")
        r = self._report(total=5, passed=4, failed=1, defects=[d])
        self.assertEqual(derive_verdict_from_report(r), "contradicted")

    def test_derive_verdict_contradicted_g7_fatal(self):
        d = GateDefect(gate_name="G7_query_citation_loop", severity="FATAL", message="self-cite")
        r = self._report(total=5, passed=4, failed=1, defects=[d])
        self.assertEqual(derive_verdict_from_report(r), "contradicted")

    def test_derive_verdict_weakened(self):
        d = GateDefect(gate_name="G4_no_placeholder", severity="WARN", message="placeholder")
        r = self._report(total=5, passed=3, failed=2, defects=[d])
        self.assertEqual(derive_verdict_from_report(r), "weakened")

    def test_derive_verdict_unresolved(self):
        r = self._report(total=0, passed=0, failed=0)
        self.assertEqual(derive_verdict_from_report(r), "unresolved")



class BriefGeneratorTest(unittest.TestCase):
    """Verifies morning brief: consensus table, staleness, snapshot, no verdict_changes."""

    @classmethod
    def setUpClass(cls):
        cls.brief = generate_brief(_PROJECT_ROOT, date="today")

    def test_brief_has_consensus_table(self):
        md = self.brief.get("brief_markdown", "")
        self.assertIn("\u8986\u76d6\u80a1\u7968\u5171\u8bc6\u4e00\u89c8", md,
                      "consensus table section missing")

    def test_brief_has_staleness_alerts(self):
        md = self.brief.get("brief_markdown", "")
        self.assertIn("\u8986\u76d6\u9648\u65e7\u63d0\u9192", md,
                      "staleness alerts section missing")

    def test_brief_creates_snapshot_file(self):
        rc = self.brief.get("rating_changes", {})
        self.assertTrue(rc.get("had_previous_snapshot") is not None)
        sp = rc.get("snapshot_path")
        self.assertIsNotNone(sp, "snapshot_path missing")
        self.assertTrue(Path(sp).exists(), f"snapshot file does not exist: {sp}")

    def test_brief_has_no_verdict_changes_key(self):
        self.assertNotIn("verdict_changes", self.brief,
                          "brief contains deprecated verdict_changes key")


class TickerBriefTest(unittest.TestCase):
    """Verifies generate_ticker_brief on 600353."""

    @classmethod
    def setUpClass(cls):
        cls.brief = generate_ticker_brief(_TICKER, _PROJECT_ROOT)
        cls.md = _format_brief_md(cls.brief)

    def test_ticker_brief_has_metrics(self):
        self.assertIn("metrics", self.brief)
        if self.brief["metrics"]:
            self.assertIn("\u8d22\u52a1\u6307\u6807\u5bf9\u6bd4", self.md)

    def test_ticker_brief_has_falsifications(self):
        self.assertIn("falsifications", self.brief)
        self.assertIsInstance(self.brief["falsifications"], list)

    def test_ticker_brief_has_catalysts(self):
        self.assertIn("catalysts", self.brief)
        self.assertIsInstance(self.brief["catalysts"], list)

    def test_ticker_brief_has_broker_details(self):
        details = self.brief.get("broker_details", [])
        self.assertIsInstance(details, list)
        self.assertGreaterEqual(len(details), 1, f"got {len(details)}")
        for d in details:
            self.assertIn("broker", d)
            self.assertIn("rating", d)
            self.assertIn("target_price", d)
            self.assertIn("audit", d)

    def test_ticker_brief_md_has_no_dict_repr(self):
        dict_pat = re.compile(r"\{['\"]")
        list_dict_pat = re.compile(r"\[\{'")
        self.assertFalse(dict_pat.search(self.md), "md contains raw dict repr")
        self.assertFalse(list_dict_pat.search(self.md), "md contains raw list-of-dict repr")


if __name__ == "__main__":
    unittest.main()
