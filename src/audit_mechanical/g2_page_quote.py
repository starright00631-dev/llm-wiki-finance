# g2_page_quote.py -- Gate G2: Page-bounded verbatim quote verification
#
# Closes exploit: cherry-pick from disclaimer; multi-line/Chinese width issues.
# Verifies that a verbatim quote appears on the specified PDF page after
# NFC unicode normalization + whitespace collapse.

from __future__ import annotations

import re

from . import fatal_result, normalize_text, pass_result
from .pdf_text import extract_pdf_pages

GATE_NAME = "G2_page_bounded_quote"

_PAGE_MARKER_RE = re.compile(r"page\s*:\s*\d+", re.IGNORECASE)


def _strip_page_marker(quote: str) -> str:
    """Remove any 'page:N' marker from the quote text."""
    return _PAGE_MARKER_RE.sub("", quote).strip()


def gate_page_bounded_quote(verbatim_quote: str, page_number: int, pdf_path: str, *, pages=None):
    """Verify that verbatim_quote appears on page_number of the PDF.

    Normalizes both the quote and the PDF page text via:
      1. NFC unicode normalization (handles full/half-width CJK)
      2. Whitespace collapse (\\s+ -> single space)

    FATAL if: PDF has no pages, page_number out of range, or 0 matches.
    """
    # Extract PDF pages
    try:
        if pages is None:
            pages = extract_pdf_pages(pdf_path)
    except Exception as exc:
        return fatal_result(
            GATE_NAME,
            f"PDF text extraction failed: {exc}",
            file_path=pdf_path,
        )

    if not pages:
        return fatal_result(
            GATE_NAME,
            f"PDF has no extractable pages: {pdf_path}",
            file_path=pdf_path,
        )

    # Validate page number (1-indexed)
    if page_number < 1 or page_number > len(pages):
        return fatal_result(
            GATE_NAME,
            f"Page {page_number} out of range (PDF has {len(pages)} pages)",
            file_path=pdf_path,
        )

    page_text = pages[page_number - 1]

    # Strip the page marker from the quote before comparison
    clean_quote = _strip_page_marker(verbatim_quote)
    if not clean_quote:
        return fatal_result(
            GATE_NAME,
            "verbatim_quote is empty after stripping page marker",
            file_path=pdf_path,
        )

    # Normalize both via NFC + whitespace collapse
    norm_quote = normalize_text(clean_quote)
    norm_page = normalize_text(page_text)

    if norm_quote in norm_page:
        return pass_result(
            GATE_NAME,
            f"Quote found on page {page_number} (normalized match)",
        )
    return fatal_result(
        GATE_NAME,
        f"Quote not found on page {page_number} after NFC normalization. "
        f"Quote (first 80 chars): {norm_quote[:80]}...",
        file_path=pdf_path,
    )
