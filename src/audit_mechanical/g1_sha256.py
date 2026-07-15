# g1_sha256.py -- Gate G1: PDF-bytes SHA256 verification
#
# Closes exploit: stub-ingest fakeable hash. Hashes the .pdf binary bytes
# (not the .md). If a sibling .md has extraction_status: ocr-needed, the
# PDF is a stub and the gate returns FATAL.

from __future__ import annotations

import hashlib
from pathlib import Path

from . import (
    extract_frontmatter_value,
    fatal_result,
    pass_result,
)

GATE_NAME = "G1_pdf_sha256"


def gate_pdf_sha256(pdf_path: str, expected_sha256: str | None = None):
    """Hash the .pdf binary bytes and optionally verify against expected.

    If expected_sha256 is None, returns PASS with the computed hash in the
    message (introspection mode). If provided, verifies a match.
    If a sibling .md file has extraction_status: ocr-needed, returns FATAL.
    """
    p = Path(pdf_path)
    if not p.exists():
        return fatal_result(
            GATE_NAME,
            f"PDF file not found: {pdf_path}",
            file_path=pdf_path,
        )

    # Check for stub: sibling .md with extraction_status: ocr-needed
    sibling_md = p.with_suffix(".md")
    if sibling_md.exists():
        try:
            md_content = sibling_md.read_text(encoding="utf-8")
        except OSError:
            md_content = ""
        status = extract_frontmatter_value(md_content, "extraction_status")
        if status == "ocr-needed":
            return fatal_result(
                GATE_NAME,
                f"PDF stub detected: sibling .md has extraction_status=ocr-needed "
                f"(cannot hash a stub-ingested PDF)",
                file_path=pdf_path,
            )

    # Hash the binary bytes of the .pdf
    try:
        raw = p.read_bytes()
    except OSError as exc:
        return fatal_result(
            GATE_NAME,
            f"Cannot read PDF bytes: {exc}",
            file_path=pdf_path,
        )

    computed = hashlib.sha256(raw).hexdigest()

    if expected_sha256 is None:
        return pass_result(
            GATE_NAME,
            f"Computed SHA256: {computed}",
        )

    if computed.lower() == expected_sha256.lower():
        return pass_result(
            GATE_NAME,
            f"SHA256 match: {computed}",
        )
    return fatal_result(
        GATE_NAME,
        f"SHA256 mismatch: expected {expected_sha256}, got {computed}",
        file_path=pdf_path,
    )
