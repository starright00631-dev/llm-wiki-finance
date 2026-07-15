# test_audit_mechanical.py -- Tests for the 10 mechanical audit gates (Loop 8)
#
# Pattern follows src/tests/test_output_registry.py.
# Run: python -m unittest src.tests.test_audit_mechanical -v

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone, timedelta
from pathlib import Path
from unittest.mock import patch, MagicMock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from audit_mechanical import (
    AuditReport, GateDefect, GateResult,
    extract_numbers, fatal_result, normalize_text,
    parse_frontmatter, pass_result, run_all_gates, strip_frontmatter,
)
from audit_mechanical.fetcher import fetch_url, FetchResult
from audit_mechanical.pdf_text import PdfTextError, extract_pdf_pages
from audit_mechanical.g1_sha256 import gate_pdf_sha256
from audit_mechanical.g2_page_quote import gate_page_bounded_quote
from audit_mechanical.g3_number_coverage import gate_number_coverage
from audit_mechanical.g4_no_placeholder import gate_no_placeholder
from audit_mechanical.g5_cross_source import gate_cross_source_numeric
from audit_mechanical.g6_falsification_numeric import gate_falsification_numeric
from audit_mechanical.g7_query_citation import gate_query_citation_loop
from audit_mechanical.g8_authority_non_launder import gate_authority_non_launder
from audit_mechanical.g9_query_grounding import gate_query_answer_grounding
from audit_mechanical.g10_log_hash import gate_log_hash_chain
from audit_mechanical.g11_url_status import gate_url_status
from audit_mechanical.g13_origin_domain import gate_origin_domain


class FetcherTest(unittest.TestCase):
    def test_fetch_success(self):
        mock_resp = MagicMock()
        mock_resp.read.return_value = b"hello world"
        mock_resp.getcode.return_value = 200
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        with patch("audit_mechanical.fetcher.urlopen", return_value=mock_resp):
            result = fetch_url("https://example.com/test")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.body, "hello world")
        self.assertEqual(result.sha256, hashlib.sha256(b"hello world").hexdigest())

    def test_fetch_network_error(self):
        from urllib.error import URLError
        with patch("audit_mechanical.fetcher.urlopen", side_effect=URLError("fail")):
            result = fetch_url("https://example.com/bad")
        self.assertEqual(result.status_code, 0)
        self.assertEqual(result.body, "")


class PdfTextTest(unittest.TestCase):
    def test_extract_pages_success(self):
        fake = MagicMock()
        fake.returncode = 0
        fake.stdout = "page one\x0cpage two\x0c"
        fake.stderr = ""
        with patch("audit_mechanical.pdf_text.shutil.which", return_value="/fake"):
            with patch("audit_mechanical.pdf_text.subprocess.run", return_value=fake):
                with patch("pathlib.Path.exists", return_value=True):
                    pages = extract_pdf_pages("/fake/test.pdf")
        self.assertEqual(len(pages), 2)
        self.assertIn("page one", pages[0])

    def test_pdftotext_missing(self):
        with patch("audit_mechanical.pdf_text.shutil.which", return_value=None):
            with self.assertRaises(PdfTextError) as ctx:
                extract_pdf_pages("/fake/test.pdf")
        self.assertIn("pdftotext not found", str(ctx.exception))


class G1PdfSha256Test(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="g1-"))

    def test_sha256_match(self):
        pdf = self._tmp / "test.pdf"
        content = b"PDF binary content"
        pdf.write_bytes(content)
        expected = hashlib.sha256(content).hexdigest()
        result = gate_pdf_sha256(str(pdf), expected)
        self.assertTrue(result.passed)
        self.assertIsNone(result.defect)

    def test_sha256_mismatch(self):
        pdf = self._tmp / "test.pdf"
        pdf.write_bytes(b"real content")
        result = gate_pdf_sha256(str(pdf), "abc123wrong")
        self.assertFalse(result.passed)
        self.assertEqual(result.defect.severity, "FATAL")

    def test_sha256_stub_rejected(self):
        pdf = self._tmp / "stub.pdf"
        pdf.write_bytes(b"fake bytes")
        md = self._tmp / "stub.md"
        md.write_text("---\nextraction_status: ocr-needed\n---\n\nstub\n", encoding="utf-8")
        result = gate_pdf_sha256(str(pdf), hashlib.sha256(b"fake bytes").hexdigest())
        self.assertFalse(result.passed)
        self.assertIn("stub", result.message.lower())


class G2PageQuoteTest(unittest.TestCase):
    @patch("audit_mechanical.g2_page_quote.extract_pdf_pages")
    def test_quote_found_whitespace_collapse(self, mock_extract):
        mock_extract.return_value = ["page one", "the    quick\nbrown   fox"]
        result = gate_page_bounded_quote("quick brown fox", 2, "/fake.pdf")
        self.assertTrue(result.passed)

    @patch("audit_mechanical.g2_page_quote.extract_pdf_pages")
    def test_quote_wrong_page(self, mock_extract):
        mock_extract.return_value = ["the quick brown fox", "different text"]
        result = gate_page_bounded_quote("quick brown fox", 2, "/fake.pdf")
        self.assertFalse(result.passed)
        self.assertEqual(result.defect.severity, "FATAL")

    @patch("audit_mechanical.g2_page_quote.extract_pdf_pages")
    def test_quote_encoding_mismatch(self, mock_extract):
        # Full-width percent U+FF05 vs half-width U+0025
        # NFC does not convert these, so match should FAIL
        page_text = "\u8425\u6536 5.2\uff05"
        mock_extract.return_value = ["", page_text]
        quote = "\u8425\u6536 5.2%"
        result = gate_page_bounded_quote(quote, 2, "/fake.pdf")
        self.assertFalse(result.passed)
        self.assertEqual(result.defect.severity, "FATAL")


class G3NumberCoverageTest(unittest.TestCase):
    def test_all_numbers_covered(self):
        body = "Revenue grew 10% to 500 million."
        quotes = ["Revenue grew 10%", "total 500 million"]
        result = gate_number_coverage(body, quotes)
        self.assertTrue(result.passed)

    def test_number_missing(self):
        body = "Revenue grew 10% to 500 million."
        quotes = ["Revenue grew 10%"]
        result = gate_number_coverage(body, quotes)
        self.assertFalse(result.passed)
        self.assertIn("500", result.defect.message)


class G4NoPlaceholderTest(unittest.TestCase):
    def test_clean_text(self):
        result = gate_no_placeholder("This is a proper article with real content.")
        self.assertTrue(result.passed)

    def test_placeholder_found(self):
        result = gate_no_placeholder("This is a TODO item.")
        self.assertFalse(result.passed)
        self.assertIn("TODO", result.defect.message)


class G5CrossSourceTest(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="g5-"))

    def test_all_numbers_in_raw(self):
        raw = self._tmp / "source.md"
        raw.write_text("Revenue 10% and 500 million yuan.", encoding="utf-8")
        body = "Revenue 10% and 500 million."
        result = gate_cross_source_numeric(body, [str(raw)])
        self.assertTrue(result.passed)

    def test_number_not_in_raw(self):
        raw = self._tmp / "source.md"
        raw.write_text("Revenue 10%.", encoding="utf-8")
        body = "Revenue 10% and 999 million."
        result = gate_cross_source_numeric(body, [str(raw)])
        self.assertFalse(result.passed)
        self.assertIn("999", result.defect.message)


class G6FalsificationNumericTest(unittest.TestCase):
    def test_numeric_threshold_found(self):
        result = gate_falsification_numeric("If revenue growth falls below 5%")
        self.assertTrue(result.passed)

    def test_no_numeric_threshold(self):
        result = gate_falsification_numeric("If performance is poor")
        self.assertFalse(result.passed)
        self.assertEqual(result.defect.severity, "FATAL")


class G7QueryCitationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="g7-"))

    def test_valid_citation(self):
        cited = self._tmp / "cited.md"
        cited.write_text("x" * 100, encoding="utf-8")
        old = time.time() - 3600
        os.utime(str(cited), (old, old))
        qt = datetime.now(timezone.utc).isoformat()
        result = gate_query_citation_loop("a" * 25, str(cited), qt)
        self.assertTrue(result.passed)

    def test_file_modified_after_query(self):
        cited = self._tmp / "cited.md"
        cited.write_text("x" * 100, encoding="utf-8")
        future = time.time() + 3600
        os.utime(str(cited), (future, future))
        qt = datetime.now(timezone.utc).isoformat()
        result = gate_query_citation_loop("a" * 25, str(cited), qt)
        self.assertFalse(result.passed)
        self.assertEqual(result.defect.severity, "FATAL")


class G8AuthorityNonLaunderTest(unittest.TestCase):
    def test_origin_match(self):
        wiki_fm = {"origin": "cninfo"}
        raw_fm = {"origin": "cninfo"}
        result = gate_authority_non_launder(wiki_fm, raw_fm)
        self.assertTrue(result.passed)

    def test_authority_laundering(self):
        wiki_fm = {"origin": "cninfo"}
        raw_fm = {"origin": "unverified"}
        result = gate_authority_non_launder(wiki_fm, raw_fm)
        self.assertFalse(result.passed)
        self.assertIn("laundering", result.defect.message.lower())


class G9QueryGroundingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="g9-"))

    def test_all_numbers_grounded(self):
        wiki = self._tmp / "article.md"
        wiki.write_text("Revenue 10% and 500 million.", encoding="utf-8")
        result = gate_query_answer_grounding("10% and 500", [str(wiki)])
        self.assertTrue(result.passed)

    def test_number_not_grounded(self):
        wiki = self._tmp / "article.md"
        wiki.write_text("Revenue 10%.", encoding="utf-8")
        result = gate_query_answer_grounding("10% and 999", [str(wiki)])
        self.assertFalse(result.passed)
        self.assertIn("999", result.defect.message)


class G10LogHashTest(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="g10-"))

    def test_hash_match(self):
        ref = self._tmp / "ref.md"
        content = b"referenced content"
        ref.write_bytes(content)
        h = hashlib.sha256(content).hexdigest()
        log_entry = {"sha256": h}
        result = gate_log_hash_chain(log_entry, str(ref))
        self.assertTrue(result.passed)

    def test_hash_mismatch(self):
        ref = self._tmp / "ref.md"
        ref.write_bytes(b"actual content")
        log_entry = {"sha256": "wronghash123"}
        result = gate_log_hash_chain(log_entry, str(ref))
        self.assertFalse(result.passed)
        self.assertEqual(result.defect.severity, "FATAL")


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="pipe-"))
        # Create wiki/raw directory structure
        (self._tmp / "wiki" / "concepts").mkdir(parents=True)
        (self._tmp / "raw" / "papers").mkdir(parents=True)

    def test_pipeline_basic(self):
        raw_file = self._tmp / "raw" / "papers" / "source.md"
        raw_file.write_text(
            "---\ntitle: Source\norigin: cninfo\n---\n\n"
            "Revenue grew 10% to 500 million yuan.\n",
            encoding="utf-8",
        )
        wiki_file = self._tmp / "wiki" / "concepts" / "article.md"
        wiki_file.write_text(
            "---\n"
            "title: Article\n"
            "origin: cninfo\n"
            "sources:\n  - raw/papers/source.md\n"
            "falsification: If growth below 5%\n"
            "---\n\n"
            "Revenue grew 10% to 500 million.\n",
            encoding="utf-8",
        )
        report = run_all_gates(str(wiki_file), str(raw_file))
        self.assertGreater(report.total_gates, 0)
        self.assertGreater(report.passed, 0)
        # G4, G8, G3, G5, G6 should all pass with consistent data
        fatal_defects = [d for d in report.defects if d.severity == "FATAL"]
        self.assertEqual(len(fatal_defects), 0, f"Unexpected FATAL defects: {fatal_defects}")





class G11UrlStatusTest(unittest.TestCase):
    """Gate G11: URL status check (closes E1: source_url must be HTTP-200)."""

    @patch("audit_mechanical.g11_url_status.fetch_url")
    def test_pass_on_http_200(self, mock_fetch):
        mock_fetch.return_value = MagicMock(status_code=200)
        result = gate_url_status("https://www.cninfo.com.cn/announcement/123")
        self.assertTrue(result.passed)
        self.assertIsNone(result.defect)
        mock_fetch.assert_called_once()

    @patch("audit_mechanical.g11_url_status.fetch_url")
    def test_fail_on_http_404(self, mock_fetch):
        mock_fetch.return_value = MagicMock(status_code=404)
        result = gate_url_status("https://www.cninfo.com.cn/missing")
        self.assertFalse(result.passed)
        self.assertEqual(result.defect.severity, "FATAL")
        self.assertIn("404", result.message)

    def test_fail_on_empty_url(self):
        result = gate_url_status("")
        self.assertFalse(result.passed)
        self.assertEqual(result.defect.severity, "FATAL")
        self.assertIn("empty", result.message.lower())


class G13OriginDomainTest(unittest.TestCase):
    """Gate G13: Origin-domain proof (closes E4/N6: origin must match URL domain)."""

    def test_pass_cninfo_matching_domain(self):
        result = gate_origin_domain("cninfo",
                                    "https://www.cninfo.com.cn/announcement/123")
        self.assertTrue(result.passed)
        self.assertIsNone(result.defect)

    def test_fail_cninfo_mismatched_domain(self):
        result = gate_origin_domain("cninfo", "https://example.com/fake")
        self.assertFalse(result.passed)
        self.assertEqual(result.defect.severity, "FATAL")
        self.assertIn("cninfo.com.cn", result.message)

    def test_pass_research_report_any_domain(self):
        result = gate_origin_domain("research_report",
                                    "https://example.com/anything")
        self.assertTrue(result.passed)

    def test_fail_unparseable_url(self):
        # urlparse raises ValueError for malformed IPv6 URLs, caught by
        # the gate's except block -> FATAL
        result = gate_origin_domain("cninfo", "http://[invalid")
        self.assertFalse(result.passed)
        self.assertEqual(result.defect.severity, "FATAL")


class G3MetadataStripTest(unittest.TestCase):
    """Verifies G3 does not false-positive FATAL on structural metadata.

    Wiki bodies rendered by wiki_concepts_renderer.py contain:
      - `page N` markers in NumericClaim rendering
      - `## See Also` / `## Sources` sections with file paths + dates
      - inline stock codes like `(600353)` in titles/subjects
    These contain digits but are NOT numeric claims. G3 must strip them
    before number extraction (fixes BUG 3).
    """

    def test_wiki_with_metadata_passes_g3(self):
        """A wiki body with page markers, Sources section, and stock code
        must PASS G3 - metadata numbers are stripped before extraction."""
        wiki_body = (
            "---\n"
            'title: "Xuguang Electronics (600353) Target Price"\n'
            "origin: research_report\n"
            "sources:\n"
            "  - raw/papers/2026-05-21_test.md\n"
            "falsification: If Q3 revenue below 800 million\n"
            "---\n\n"
            "# Xuguang Electronics (600353) Target Price\n\n"
            "## Abstract\n\n"
            "Analyst maintains bullish outlook.\n\n"
            "## Target Price\n\n"
            "Target price 15.5 yuan (page 3).\n\n"
            "## Falsification Condition\n\n"
            "Downgrade if Q3 revenue below 800 million (page 4).\n\n"
            "## See Also\n\n"
            "- [[xuguang-electronics-600353|Xuguang Electronics]]\n\n"
            "## Sources\n\n"
            "- raw/papers/2026-05-21_test.md\n"
        )
        # Quotes cover ONLY the real numeric claims (15.5, 800)
        quotes = [
            "Target price 15.5 yuan",
            "Q3 revenue below 800 million",
        ]
        result = gate_number_coverage(wiki_body, quotes)
        self.assertTrue(result.passed,
                        f"Expected PASS but got: {result.message}")


class G5MetadataStripTest(unittest.TestCase):
    """Verifies G5 does not false-positive FATAL on structural metadata.

    Same scenario as G3MetadataStripTest but for cross-source numeric
    citation: the raw file must contain the real numbers (15.5, 800),
    and the wiki body's metadata numbers (600353, 2026, page 3, etc.)
    must be stripped before extraction.
    """

    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="g5meta-"))

    def test_wiki_with_metadata_passes_g5(self):
        raw_file = self._tmp / "source.md"
        raw_file.write_text(
            "Target price 15.5 yuan. Q3 revenue below 800 million.",
            encoding="utf-8",
        )
        wiki_body = (
            "---\n"
            'title: "Xuguang Electronics (600353) Target Price"\n'
            "origin: research_report\n"
            "sources:\n"
            "  - raw/papers/2026-05-21_test.md\n"
            "---\n\n"
            "# Xuguang Electronics (600353) Target Price\n\n"
            "## Abstract\n\n"
            "Analyst maintains bullish outlook.\n\n"
            "## Target Price\n\n"
            "Target price 15.5 yuan (page 3).\n\n"
            "## Falsification Condition\n\n"
            "Downgrade if below 800 million (page 4).\n\n"
            "## See Also\n\n"
            "- [[xuguang-electronics-600353|Xuguang Electronics]]\n\n"
            "## Sources\n\n"
            "- raw/papers/2026-05-21_test.md\n"
        )
        result = gate_cross_source_numeric(wiki_body, [str(raw_file)])
        self.assertTrue(result.passed,
                        f"Expected PASS but got: {result.message}")
if __name__ == "__main__":
    unittest.main()
