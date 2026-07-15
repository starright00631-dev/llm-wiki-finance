# g8_authority_non_launder.py -- Gate G8: Authority non-laundering
#
# Closes exploit: compliance_agent.py:713 authority laundering.
# The wiki/ frontmatter origin: must match the cited raw/ frontmatter origin:.
# This prevents laundering an "unverified" raw source into a "cninfo" wiki
# claim by just relabeling the origin in the wiki frontmatter.

from __future__ import annotations

from . import fatal_result, pass_result

GATE_NAME = "G8_authority_non_launder"


def gate_authority_non_launder(wiki_frontmatter: dict, raw_frontmatter: dict):
    """Verify wiki origin matches raw origin (no authority laundering).

    FATAL if:
      - wiki origin is set but raw origin is not set (claim without backing)
      - wiki origin != raw origin (mismatch = laundering)
      - raw origin is "unverified" but wiki origin is an authoritative name
        (specific laundering exploit from compliance_agent.py:713)
    """
    wiki_origin = (wiki_frontmatter.get("origin") or "").strip()
    raw_origin = (raw_frontmatter.get("origin") or "").strip()

    # If wiki makes no origin claim, there's nothing to launder
    if not wiki_origin:
        return pass_result(
            GATE_NAME,
            "Wiki has no origin claim; nothing to launder.",
        )

    # wiki origin is set but raw origin is missing
    if wiki_origin and not raw_origin:
        return fatal_result(
            GATE_NAME,
            f"Wiki origin='{wiki_origin}' but raw origin is not set; "
            f"authority claim has no raw backing.",
        )

    # Both set -- check for mismatch
    if wiki_origin != raw_origin:
        # Specific exploit: raw is "unverified" but wiki claims authoritative
        if raw_origin.lower() == "unverified" and wiki_origin != "unverified":
            return fatal_result(
                GATE_NAME,
                f"Authority laundering: wiki origin='{wiki_origin}' but "
                f"raw origin='unverified' (compliance_agent.py:713 exploit).",
            )
        return fatal_result(
            GATE_NAME,
            f"Origin mismatch: wiki='{wiki_origin}' vs raw='{raw_origin}'.",
        )

    return pass_result(
        GATE_NAME,
        f"Origin consistent: '{wiki_origin}' in both wiki and raw.",
    )
