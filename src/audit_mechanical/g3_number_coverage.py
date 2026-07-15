# g3_number_coverage.py -- Gate G3: Number-coverage in wiki body
#
# Closes exploit: body fabrication. Every number in the wiki body must
# appear in at least one cited verbatim_quote. Numbers in frontmatter
# are ignored (frontmatter is stripped before extraction).

from __future__ import annotations

from . import extract_numbers, fatal_result, pass_result, strip_frontmatter, strip_metadata

GATE_NAME = "G3_number_coverage"


def gate_number_coverage(wiki_body: str, cited_quotes: list):
    """Verify every number in wiki_body appears in >=1 cited_quote.

    Extracts all numeric tokens (\\d+(\\.\\d+)?%?) from the wiki body
    (after stripping frontmatter) and checks each against the union of
    numbers extracted from all cited quotes.
    FATAL if any wiki number is absent from all quotes.
    """
    body = strip_metadata(strip_frontmatter(wiki_body))
    wiki_numbers = extract_numbers(body)

    if not wiki_numbers:
        return pass_result(
            GATE_NAME,
            "No numeric tokens in wiki body; nothing to verify.",
        )

    # Union of all numbers across cited quotes
    quote_numbers = set()
    for q in cited_quotes:
        quote_numbers |= extract_numbers(q)

    missing = wiki_numbers - quote_numbers
    if missing:
        sorted_missing = sorted(missing)
        return fatal_result(
            GATE_NAME,
            f"Numbers in wiki body not found in any cited quote: {sorted_missing}",
        )
    return pass_result(
        GATE_NAME,
        f"All {len(wiki_numbers)} wiki numbers found in cited quotes.",
    )
