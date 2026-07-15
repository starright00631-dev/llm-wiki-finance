# g4_no_placeholder.py -- Gate G4: CJK-aware no-placeholder check
#
# Closes exploit: Chinese bypass. Detects placeholder markers in both
# English and Chinese: placeholder, TODO, TBD, and CJK equivalents.

from __future__ import annotations

import re

from . import fatal_result, pass_result

GATE_NAME = "G4_no_placeholder"

_PLACEHOLDER_RE = re.compile(
    r"placeholder|TODO|TBD|占位|待补充|示例|example\.com|xxx|待定",
    re.IGNORECASE,
)


def gate_no_placeholder(text: str):
    """FATAL if text contains any placeholder/TODO/TBD marker.

    The regex is CJK-aware: it catches Chinese placeholder equivalents
    (占位, 待补充, 示例, 待定) in addition to English ones.
    """
    m = _PLACEHOLDER_RE.search(text)
    if m:
        return fatal_result(
            GATE_NAME,
            f"Placeholder marker found: '{m.group()}'",
        )
    return pass_result(GATE_NAME, "No placeholder markers detected.")
