# pdf_text.py -- PDF text extraction via pdftotext -layout subprocess
#
# Per AGENTS.md:339, uses pdftotext -layout for text extraction.
# If pdftotext is not installed, raises PdfTextError (no silent fallback).
# Uses subprocess.run with capture_output=True, text=True, encoding=utf-8.

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


class PdfTextError(Exception):
    """Raised when PDF text extraction fails or pdftotext is unavailable."""


def _find_pdftotext() -> str:
    """Return the path to pdftotext, or raise PdfTextError."""
    found = shutil.which("pdftotext")
    if found:
        return found
    raise PdfTextError(
        "pdftotext not found on PATH. Install poppler/texlive to extract PDF text."
    )


def extract_pdf_text(pdf_path: str) -> str:
    """Extract full text from a PDF using pdftotext -layout.

    Raises PdfTextError if pdftotext is missing or the subprocess fails.
    """
    exe = _find_pdftotext()
    if not Path(pdf_path).exists():
        raise PdfTextError(f"PDF file not found: {pdf_path}")
    try:
        result = subprocess.run(
            [exe, "-layout", "-enc", "UTF-8", pdf_path, "-"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
    except subprocess.TimeoutExpired as exc:
        raise PdfTextError(f"pdftotext timed out on {pdf_path}") from exc
    if result.returncode != 0:
        raise PdfTextError(
            f"pdftotext failed (rc={result.returncode}): {result.stderr.strip()}"
        )
    return result.stdout


def extract_pdf_pages(pdf_path: str) -> list:
    """Extract per-page text from a PDF. Page 1 = index 0.

    Uses the form-feed character (\\f) that pdftotext inserts between pages
    to split the output into a list of page strings.
    Raises PdfTextError if pdftotext is missing or fails.
    """
    full = extract_pdf_text(pdf_path)
    # pdftotext separates pages with \f (form feed)
    pages = full.split("\f")
    # The last element after the final \f is typically empty; drop it
    if pages and pages[-1] == "":
        pages = pages[:-1]
    return pages
