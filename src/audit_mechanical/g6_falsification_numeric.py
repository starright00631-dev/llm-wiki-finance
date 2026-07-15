# g6_falsification_numeric.py -- Gate G6: Tier-3 numeric falsification
#
# Closes exploit: vague "if performance is poor" falsification criteria.
# The falsification field must contain a numeric threshold with a unit
# (%, yi, wan, yuan) so the claim is testable.

from __future__ import annotations

import re

from . import fatal_result, pass_result

GATE_NAME = "G6_falsification_numeric"

_NUMERIC_THRESHOLD_RE = re.compile(r"\d+(?:\.\d+)?(?:%|亿|万|元)")


def gate_falsification_numeric(falsification_text: str):
    """FATAL if falsification_text lacks a numeric threshold.

    The regex matches patterns like 5%, 3.5亿, 100万, 50元.
    Vague text like "if performance is poor" (no numbers) is rejected.
    """
    if not falsification_text or not falsification_text.strip():
        return fatal_result(
            GATE_NAME,
            "falsification field is empty or missing.",
        )
    m = _NUMERIC_THRESHOLD_RE.search(falsification_text)
    if m:
        return pass_result(
            GATE_NAME,
            f"Numeric threshold found: '{m.group()}'",
        )
    return fatal_result(
        GATE_NAME,
        f"No numeric threshold (N%/N亿/N万/N元) in falsification text: "
        f"'{falsification_text[:80]}'",
    )
