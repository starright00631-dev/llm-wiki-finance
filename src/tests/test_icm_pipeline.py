# test_icm_pipeline.py - Tests for the ICM-Marcus pipeline
#
# Verifies:
#   - WikiConceptPayload rendering produces valid wiki/concepts/<slug>.md
#   - CitedAnswer.from_payload validates citations correctly (G7/G9)
#   - trace_score with url=None falls back to legacy fetchable path
#   - trace_score with url= calls fetch_url (mocked)
#   - Tier2Claim.ci is cached (cached_property: access twice, probe once)
#   - CLI main() returns 0 on valid input
#
# Run: python -m unittest src.tests.test_icm_pipeline -v

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from compile.confidence_index import (  # noqa: E402
    ConfidenceIndex,
    compute_ci,
    trace_score,
)
from compile.minutes_output import Tier2Claim  # noqa: E402
from compile.wiki_concepts_renderer import (  # noqa: E402
    NumericClaim,
    WikiConceptPayload,
    extract_origin_from_raw,
    render_wiki_concept,
)
from query.cited_answer import (  # noqa: E402
    Citation,
    CitedAnswer,
    CitedAnswerPayload,
)


def _inject_audit_mechanical_mock(status_code=200):
    """Inject a mock audit_mechanical.fetcher module into sys.modules.

    Returns (modules_dict, fetch_url_mock) so tests can configure the mock
    and restore sys.modules afterward via patch.dict.
    """
    fetch_url_mock = MagicMock(return_value=MagicMock(status_code=status_code))
    modules = {
        "audit_mechanical": MagicMock(),
        "audit_mechanical.fetcher": MagicMock(fetch_url=fetch_url_mock),
    }
    return modules, fetch_url_mock


class TraceScoreRefactorTest(unittest.TestCase):
    """Verifies trace_score backward compat + new url= path."""

    def test_trace_score_legacy_no_url(self) -> None:
        """trace_score(fetchable=True) -> 1.0 (legacy path, no network)."""
        self.assertEqual(trace_score(fetchable=True), 1.0)
        self.assertEqual(trace_score(fetchable=False), 0.0)

    def test_trace_score_url_none_uses_fetchable(self) -> None:
        """trace_score(fetchable=True, url=None) -> 1.0 (legacy)."""
        self.assertEqual(trace_score(fetchable=True, url=None), 1.0)
        self.assertEqual(trace_score(fetchable=False, url=None), 0.0)

    def test_trace_score_url_probed_when_module_available(self) -> None:
        """trace_score(url=...) calls fetch_url when audit_mechanical exists."""
        modules, fetch_url_mock = _inject_audit_mechanical_mock(status_code=200)
        with patch.dict(sys.modules, modules, clear=False):
            result = trace_score(url="https://example.com/test")
        self.assertEqual(result, 1.0)
        fetch_url_mock.assert_called_once_with("https://example.com/test")

    def test_trace_score_url_404_returns_zero(self) -> None:
        """trace_score(url=...) returns 0.0 when status_code != 200."""
        modules, fetch_url_mock = _inject_audit_mechanical_mock(status_code=404)
        with patch.dict(sys.modules, modules, clear=False):
            result = trace_score(url="https://example.com/missing")
        self.assertEqual(result, 0.0)

    def test_trace_score_url_fallback_when_module_missing(self) -> None:
        """trace_score(url=...) falls back to fetchable when import fails.

        Setting sys.modules[name] = None forces ImportError on subsequent
        imports (Python: None in sys.modules means import halted).
        """
        with patch.dict(sys.modules, {"audit_mechanical": None,
                                       "audit_mechanical.fetcher": None}):
            result = trace_score(fetchable=True, url="https://example.com/x")
        self.assertEqual(result, 1.0)

    def test_compute_ci_accepts_url_param(self) -> None:
        """compute_ci accepts url= and passes it to trace_score."""
        modules, fetch_url_mock = _inject_audit_mechanical_mock(status_code=200)
        with patch.dict(sys.modules, modules, clear=False):
            ci = compute_ci(
                fetchable=True, source_label="cninfo",
                url="https://example.com/report",
            )
        self.assertEqual(ci.s_trace, 1.0)
        self.assertFalse(ci.auto_omit)
        fetch_url_mock.assert_called_once_with("https://example.com/report")
class Tier2ClaimCachedPropertyTest(unittest.TestCase):
    """Verifies Tier2Claim.ci is cached (cached_property)."""

    def test_ci_cached_on_first_access(self) -> None:
        """Accessing ci twice triggers one fetch_url call (cached_property)."""
        modules, fetch_url_mock = _inject_audit_mechanical_mock(status_code=200)
        with patch.dict(sys.modules, modules, clear=False):
            claim = Tier2Claim(
                claim="Revenue 8.2 billion",
                source_url="https://example.com/cninfo/revenue",
                verbatim_quote="Revenue was 8.2 billion",
                source_label="cninfo",
            )
            ci1 = claim.ci
            ci2 = claim.ci
        self.assertIs(ci1, ci2, "cached_property must return same object")
        self.assertEqual(fetch_url_mock.call_count, 1,
                         "fetch_url must be called exactly once (cached)")

    def test_ci_legacy_when_no_audit_module(self) -> None:
        """Tier2Claim.ci falls back to fetchable when import fails.

        Setting sys.modules[name] = None forces ImportError (Python:
        None in sys.modules means import halted), so trace_score takes
        the legacy fetchable path.
        """
        with patch.dict(sys.modules, {"audit_mechanical": None,
                                       "audit_mechanical.fetcher": None}):
            claim = Tier2Claim(
                claim="Revenue 8.2 billion",
                source_url="https://example.com/cninfo/revenue",
                verbatim_quote="Revenue was 8.2 billion",
                source_label="cninfo",
            )
            ci = claim.ci
        self.assertEqual(ci.s_trace, 1.0)
        self.assertFalse(ci.auto_omit)

    def test_ci_omitted_when_url_empty(self) -> None:
        """Tier2Claim with empty source_url -> auto_omit (S_trace=0)."""
        claim = Tier2Claim(
            claim="unverified claim",
            source_url="",
            verbatim_quote="",
            source_label="unverified",
        )
        self.assertTrue(claim.ci.auto_omit)
        self.assertTrue(claim.omitted)
class WikiConceptRendererTest(unittest.TestCase):
    """Verifies wiki/concepts/<slug>.md rendering + validation."""

    def _make_payload(self, slug="600353-target-price",
                      summary="Analyst maintains bullish outlook on the stock.") -> WikiConceptPayload:
        return WikiConceptPayload(
            slug=slug,
            title="Xuguang Electronics (600353) Target Price",
            subject="Xuguang Electronics (600353)",
            raw_source_path="raw/papers/2026-05-21_test.md",
            origin="research_report",
            target_price=NumericClaim(
                claim="Target price 15.5 yuan",
                value="15.5",
                verbatim_quote="We maintain our target price of 15.5 yuan.",
                page_number=3,
                source_label="research_report",
            ),
            falsification=NumericClaim(
                claim="Wrong if Q3 revenue below 800 million",
                value="800",
                verbatim_quote="If Q3 revenue falls below 800 million yuan, downgrade.",
                page_number=4,
                source_label="research_report",
            ),
            summary=summary,
        )

    def test_render_produces_valid_file(self) -> None:
        """render_wiki_concept writes a valid wiki/concepts/<slug>.md."""
        with tempfile.TemporaryDirectory() as tmp:
            wiki_root = Path(tmp)
            payload = self._make_payload()
            out = render_wiki_concept(payload, wiki_root)
            self.assertTrue(out.exists())
            self.assertEqual(out.name, "600353-target-price.md")
            text = out.read_text(encoding="utf-8")
            self.assertIn("---", text)
            self.assertIn("## Abstract", text)
            self.assertIn("## Target Price", text)
            self.assertIn("## Falsification Condition", text)
            self.assertIn("## See Also", text)
            self.assertIn("## Sources", text)
            self.assertIn("15.5", text)
            self.assertIn("page 3", text)

    def test_render_rejects_summary_with_numbers(self) -> None:
        """G3: summary with digits is rejected."""
        with tempfile.TemporaryDirectory() as tmp:
            wiki_root = Path(tmp)
            payload = self._make_payload(summary="Target is 15.5 yuan.")
            with self.assertRaises(ValueError) as ctx:
                render_wiki_concept(payload, wiki_root)
            self.assertIn("G3", str(ctx.exception))

    def test_render_rejects_missing_verbatim_quote(self) -> None:
        """G2: numeric claim without verbatim_quote is rejected."""
        with tempfile.TemporaryDirectory() as tmp:
            wiki_root = Path(tmp)
            payload = self._make_payload()
            payload.target_price.verbatim_quote = ""
            with self.assertRaises(ValueError) as ctx:
                render_wiki_concept(payload, wiki_root)
            self.assertIn("G2", str(ctx.exception))

    def test_render_rejects_invalid_page_number(self) -> None:
        """G2: page_number < 1 is rejected."""
        with tempfile.TemporaryDirectory() as tmp:
            wiki_root = Path(tmp)
            payload = self._make_payload()
            payload.target_price.page_number = 0
            with self.assertRaises(ValueError) as ctx:
                render_wiki_concept(payload, wiki_root)
            self.assertIn("G2", str(ctx.exception))

    def test_extract_origin_from_raw(self) -> None:
        """extract_origin_from_raw reads origin from frontmatter."""
        with tempfile.TemporaryDirectory() as tmp:
            raw_path = Path(tmp) / "test.md"
            raw_path.write_text("---\norigin: research_report\ntitle: test\n---\nbody",
                                 encoding="utf-8")
            self.assertEqual(extract_origin_from_raw(raw_path), "research_report")

    def test_extract_origin_missing_returns_unknown(self) -> None:
        """extract_origin_from_raw returns unknown for missing file."""
        self.assertEqual(extract_origin_from_raw(Path("/nonexistent.md")), "unknown")
class CitedAnswerValidationTest(unittest.TestCase):
    """Verifies CitedAnswer.from_payload validation (G7/G9)."""

    def _setup_wiki(self, tmpdir: Path) -> Path:
        """Create a minimal wiki with one concepts article containing numbers."""
        wiki_root = tmpdir
        concepts_dir = wiki_root / "wiki" / "concepts"
        concepts_dir.mkdir(parents=True, exist_ok=True)
        article = concepts_dir / "600353-target-price.md"
        article.write_text(
            "# Test\n\nTarget price is 15.5 yuan. "
            "Revenue reached 800 million yuan in Q3.",
            encoding="utf-8")
        return wiki_root

    def test_grounded_answer_passes(self) -> None:
        """A grounded answer with valid citations -> grounded=True."""
        with tempfile.TemporaryDirectory() as tmp:
            wiki_root = self._setup_wiki(Path(tmp))
            payload = CitedAnswerPayload(
                question="What is the target price?",
                answer="The target price is 15.5 yuan.",
                citations=[Citation(
                    wiki_path="wiki/concepts/600353-target-price.md",
                    cited_string="Target price is 15.5 yuan.",
                    page_number=3,
                )],
            )
            result = CitedAnswer.from_payload(payload, wiki_root)
            self.assertTrue(result.grounded)
            self.assertEqual(result.validation_errors, [])

    def test_short_citation_fails_g7(self) -> None:
        """Citation < 20 chars fails G7."""
        with tempfile.TemporaryDirectory() as tmp:
            wiki_root = self._setup_wiki(Path(tmp))
            payload = CitedAnswerPayload(
                question="q?",
                answer="No numbers here.",
                citations=[Citation(
                    wiki_path="wiki/concepts/600353-target-price.md",
                    cited_string="short",
                    page_number=1,
                )],
            )
            result = CitedAnswer.from_payload(payload, wiki_root)
            self.assertFalse(result.grounded)
            self.assertTrue(any("G7" in e for e in result.validation_errors))

    def test_citation_not_found_fails(self) -> None:
        """Citation string not in wiki file fails."""
        with tempfile.TemporaryDirectory() as tmp:
            wiki_root = self._setup_wiki(Path(tmp))
            payload = CitedAnswerPayload(
                question="q?",
                answer="No numbers.",
                citations=[Citation(
                    wiki_path="wiki/concepts/600353-target-price.md",
                    cited_string="This string is not in the wiki file at all.",
                    page_number=1,
                )],
            )
            result = CitedAnswer.from_payload(payload, wiki_root)
            self.assertFalse(result.grounded)
            self.assertTrue(any("not byte-found" in e for e in result.validation_errors))

    def test_uncovered_number_fails_g9(self) -> None:
        """Answer with a number not in any cited wiki file fails G9."""
        with tempfile.TemporaryDirectory() as tmp:
            wiki_root = self._setup_wiki(Path(tmp))
            payload = CitedAnswerPayload(
                question="q?",
                answer="The price is 99.9 yuan.",
                citations=[Citation(
                    wiki_path="wiki/concepts/600353-target-price.md",
                    cited_string="Target price is 15.5 yuan.",
                    page_number=3,
                )],
            )
            result = CitedAnswer.from_payload(payload, wiki_root)
            self.assertFalse(result.grounded)
            self.assertTrue(any("G9" in e for e in result.validation_errors))

    def test_missing_wiki_path_fails(self) -> None:
        """Citation to non-existent wiki file fails."""
        with tempfile.TemporaryDirectory() as tmp:
            wiki_root = self._setup_wiki(Path(tmp))
            payload = CitedAnswerPayload(
                question="q?",
                answer="No numbers.",
                citations=[Citation(
                    wiki_path="wiki/concepts/nonexistent.md",
                    cited_string="This is a long enough string but file missing.",
                    page_number=1,
                )],
            )
            result = CitedAnswer.from_payload(payload, wiki_root)
            self.assertFalse(result.grounded)
            self.assertTrue(any("not found" in e for e in result.validation_errors))
class CLIMainTest(unittest.TestCase):
    """Verifies the ICM CLI main() entry point."""

    def _make_payload_module(self, tmpdir: Path) -> Path:
        """Write a Python payload module exposing wiki_payload + answer_payload."""
        wiki_content = (
            "# Test Article\n\n"
            "Target price is 15.5 yuan based on DCF analysis. "
            "Revenue reached 800 million yuan."
        )
        wiki_dir = tmpdir / "wiki" / "concepts"
        wiki_dir.mkdir(parents=True, exist_ok=True)
        (wiki_dir / "600353-target-price.md").write_text(wiki_content, encoding="utf-8")
        # Create the raw source file so audit gates can verify against it
        raw_dir = tmpdir / "raw" / "papers"
        raw_dir.mkdir(parents=True, exist_ok=True)
        (raw_dir / "test.md").write_text(
            "---\norigin: research_report\ntitle: test\n---\n"
            "Target price is 15.5 yuan. Revenue reached 800 million yuan.",
            encoding="utf-8",
        )

        payload_path = tmpdir / "payload.py"
        payload_code = (
            "from compile.wiki_concepts_renderer import WikiConceptPayload, NumericClaim\n"
            "from query.cited_answer import CitedAnswerPayload, Citation\n"
            "wiki_payload = WikiConceptPayload(\n"
            "    slug='600353-target-price',\n"
            "    title='Test Target Price',\n"
            "    subject='TestCo',\n"
            "    raw_source_path='raw/papers/test.md',\n"
            "    origin='research_report',\n"
            "    target_price=NumericClaim(\n"
            "        claim='Target price 15.5 yuan',\n"
            "        value='15.5',\n"
            "        verbatim_quote='Target price is 15.5 yuan',\n"
            "        page_number=3,\n"
            "        source_label='research_report',\n"
            "    ),\n"
            "    summary='Analyst maintains a bullish outlook on the stock.',\n"
            ")\n"
            "answer_payload = CitedAnswerPayload(\n"
            "    question='What is the target price?',\n"
            "    answer='The target price is 15.5 yuan.',\n"
            "    citations=[Citation(\n"
            "        wiki_path='wiki/concepts/600353-target-price.md',\n"
            "        cited_string='Target price is 15.5 yuan',\n"
            "        page_number=3,\n"
            "    )],\n"
            ")\n"
        )
        payload_path.write_text(payload_code, encoding="utf-8")
        return payload_path

    def test_cli_returns_zero_on_valid_payload(self) -> None:
        """CLI main() returns 0 with a valid payload module."""
        from cli.icm import main
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            payload_py = self._make_payload_module(tmpdir)
            argv = [
                "fake.pdf",
                "What is the target price?",
                "--wiki-root", str(tmpdir),
                "--topic-slug", "test-topic",
                "--payload-py", str(payload_py),
            ]
            rc = main(argv)
            self.assertEqual(rc, 0)
            concept = tmpdir / "wiki" / "concepts" / "600353-target-price.md"
            self.assertTrue(concept.exists())
            jsonl = tmpdir / "logs" / "icm_audit.jsonl"
            self.assertTrue(jsonl.exists())
            # Assert the audit actually ran (status != error)
            import json as _json
            log_lines = jsonl.read_text(encoding="utf-8").strip().split("\n")
            entry = _json.loads(log_lines[-1])
            self.assertIn("audit", entry)
            self.assertNotEqual(entry["audit"]["status"], "error",
                                f"Audit should run, not error: {entry['audit']}")

    def test_cli_returns_two_on_missing_wiki_root(self) -> None:
        """CLI main() returns 2 when wiki_root does not exist."""
        from cli.icm import main
        rc = main([
            "fake.pdf", "q?",
            "--wiki-root", "/nonexistent/path/xyz",
            "--topic-slug", "test",
        ])
        self.assertEqual(rc, 2)

    def test_cli_returns_three_on_missing_payload(self) -> None:
        """CLI main() returns 3 when payload file not found."""
        from cli.icm import main
        with tempfile.TemporaryDirectory() as tmp:
            rc = main([
                "fake.pdf", "q?",
                "--wiki-root", tmp,
                "--topic-slug", "test",
                "--payload-py", "/nonexistent/payload.py",
            ])
            self.assertEqual(rc, 3)


if __name__ == "__main__":
    unittest.main()
