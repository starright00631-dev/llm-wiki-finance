# g9_query_grounding.py -- Gate G9: Query answer grounding
#
# Closes exploit: query answer fabrication. Every number in the Query
# answer must be byte-found in at least one cited wiki/ file. This
# prevents the query engine from inventing numbers not in the wiki.

from __future__ import annotations

from pathlib import Path

from . import extract_numbers, fatal_result, normalize_text, pass_result

GATE_NAME = "G9_query_answer_grounding"


def gate_query_answer_grounding(answer: str, cited_wiki_paths: list):
    """Verify every number in answer appears in >=1 cited wiki file.

    Reads each cited wiki file, normalizes text, and extracts numbers.
    FATAL if any answer number is not found in any cited wiki file.
    """
    answer_numbers = extract_numbers(answer)

    if not answer_numbers:
        return pass_result(
            GATE_NAME,
            "No numeric tokens in answer; nothing to verify.",
        )

    if not cited_wiki_paths:
        return fatal_result(
            GATE_NAME,
            "Answer contains numbers but no cited wiki paths provided.",
        )

    wiki_numbers = set()
    for wiki_path in cited_wiki_paths:
        p = Path(wiki_path)
        if not p.exists():
            continue
        try:
            content = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        normalized = normalize_text(content)
        wiki_numbers |= extract_numbers(normalized)

    missing = answer_numbers - wiki_numbers
    if missing:
        sorted_missing = sorted(missing)
        return fatal_result(
            GATE_NAME,
            f"Answer numbers not found in any cited wiki file: {sorted_missing}",
        )
    return pass_result(
        GATE_NAME,
        f"All {len(answer_numbers)} answer numbers found in cited wiki files.",
    )
