# g7_query_citation.py -- Gate G7: Query citation closed-loop
#
# Closes exploit: self-referential loop. A cited string must (a) be at
# least 20 chars long (too-short = trivial/self-injected), and (b) the
# cited file must have been modified BEFORE the query time (if the file
# was modified after the query, it was self-injected post-query).

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from . import fatal_result, pass_result

GATE_NAME = "G7_query_citation_loop"

_MIN_CITED_LEN = 20


def gate_query_citation_loop(cited_string: str, cited_path: str, query_time: str):
    """Verify cited_string is long enough and cited_path predates query_time.

    FATAL if:
      - len(cited_string) < 20 (too short = trivial/self-injected)
      - cited_path mtime >= query_time (file modified at or after query)
    """
    # Check (a): cited string length
    if not cited_string or len(cited_string) < _MIN_CITED_LEN:
        actual_len = len(cited_string) if cited_string else 0
        return fatal_result(
            GATE_NAME,
            f"Cited string too short: {actual_len} chars (minimum {_MIN_CITED_LEN}).",
            file_path=cited_path,
        )

    # Check (b): cited path mtime < query_time
    p = Path(cited_path)
    if not p.exists():
        return fatal_result(
            GATE_NAME,
            f"Cited path does not exist: {cited_path}",
            file_path=cited_path,
        )

    try:
        file_mtime = datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc)
    except OSError as exc:
        return fatal_result(
            GATE_NAME,
            f"Cannot stat cited path: {exc}",
            file_path=cited_path,
        )

    # Parse query_time (ISO format string)
    try:
        qt = datetime.fromisoformat(query_time)
    except (ValueError, TypeError) as exc:
        return fatal_result(
            GATE_NAME,
            f"Cannot parse query_time '{query_time}': {exc}",
            file_path=cited_path,
        )

    # Normalize: if qt is naive, assume UTC
    if qt.tzinfo is None:
        qt = qt.replace(tzinfo=timezone.utc)

    if file_mtime >= qt:
        return fatal_result(
            GATE_NAME,
            f"Cited file modified at {file_mtime.isoformat()} "
            f"(>= query time {qt.isoformat()}); possible self-injection.",
            file_path=cited_path,
        )

    return pass_result(
        GATE_NAME,
        f"Cited string ({len(cited_string)} chars) from file predating query "
        f"(mtime={file_mtime.isoformat()}, query={qt.isoformat()}).",
    )
