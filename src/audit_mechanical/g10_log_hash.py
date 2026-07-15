# g10_log_hash.py -- Gate G10: Log hash chain verification
#
# Closes exploit: log tampering. A log entry carries a sha256:<hex> field
# of the file it references. The gate recomputes the SHA256 of the
# referenced file and verifies it matches. FATAL on mismatch or missing hash.

from __future__ import annotations

import hashlib
from pathlib import Path

from . import fatal_result, pass_result

GATE_NAME = "G10_log_hash_chain"


def gate_log_hash_chain(log_entry: dict, referenced_file_path: str):
    """Verify log_entry sha256 matches the recomputed hash of the file.

    FATAL if:
      - log_entry has no sha256 field
      - the referenced file does not exist
      - the recomputed hash does not match the logged hash
    """
    logged_hash = log_entry.get("sha256")
    if not logged_hash:
        return fatal_result(
            GATE_NAME,
            "Log entry has no 'sha256' field.",
            file_path=referenced_file_path,
        )

    p = Path(referenced_file_path)
    if not p.exists():
        return fatal_result(
            GATE_NAME,
            f"Referenced file does not exist: {referenced_file_path}",
            file_path=referenced_file_path,
        )

    try:
        raw = p.read_bytes()
    except OSError as exc:
        return fatal_result(
            GATE_NAME,
            f"Cannot read referenced file: {exc}",
            file_path=referenced_file_path,
        )

    computed = hashlib.sha256(raw).hexdigest()

    if computed.lower() == str(logged_hash).lower():
        return pass_result(
            GATE_NAME,
            f"Log hash chain verified: {computed}",
        )
    return fatal_result(
        GATE_NAME,
        f"Log hash mismatch: logged='{logged_hash}' vs computed='{computed}'",
        file_path=referenced_file_path,
    )
