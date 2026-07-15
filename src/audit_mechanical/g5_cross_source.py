# g5_cross_source.py -- Gate G5: Cross-source numeric citation
#
# Closes exploit: lazy same-citation. Every number in the wiki body must
# be byte-found in at least one cited raw/papers/*.md file. This prevents
# citing a source for numbers that source does not actually contain.

from __future__ import annotations

from pathlib import Path

from . import extract_numbers, fatal_result, normalize_text, pass_result, strip_frontmatter, strip_metadata

GATE_NAME = "G5_cross_source_numeric"


def gate_cross_source_numeric(wiki_body: str, cited_raw_paths: list):
    """Verify every wiki number appears in >=1 cited raw source file.

    Reads each cited raw file, normalizes its text (NFC + whitespace
    collapse), and extracts numbers. Checks that every wiki body number
    is present in the union of all cited raw file numbers.
    FATAL if any number is not found in any cited raw file.
    """
    body = strip_metadata(strip_frontmatter(wiki_body))
    wiki_numbers = extract_numbers(body)

    if not wiki_numbers:
        return pass_result(
            GATE_NAME,
            "No numeric tokens in wiki body; nothing to verify.",
        )

    if not cited_raw_paths:
        return fatal_result(
            GATE_NAME,
            "Wiki body contains numbers but no cited raw paths provided.",
        )

    raw_numbers = set()
    missing_files = []
    for raw_path in cited_raw_paths:
        p = Path(raw_path)
        if not p.exists():
            missing_files.append(raw_path)
            continue
        try:
            content = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            missing_files.append(raw_path)
            continue
        normalized = normalize_text(content)
        raw_numbers |= extract_numbers(normalized)

    if missing_files:
        # Warn but continue -- missing files are not a FATAL for this gate
        # unless we cannot verify any numbers
        pass

    missing = wiki_numbers - raw_numbers
    if missing:
        sorted_missing = sorted(missing)
        return fatal_result(
            GATE_NAME,
            f"Numbers in wiki body not found in any cited raw file: {sorted_missing}",
        )
    return pass_result(
        GATE_NAME,
        f"All {len(wiki_numbers)} wiki numbers found in cited raw sources.",
    )
