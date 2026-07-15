"""log_chain.py — Append-only log.md writer with SHA256 hash chain.

G10 (log_hash.py) expects log entries in JSON format with a ``sha256`` field
that chains to the previous entry's hash. This module writes those entries.

The log.md file contains both human-readable markdown AND machine-readable
JSON entries (in fenced code blocks) to satisfy both humans and G10.

Hash chain invariant:
    entry.sha256 = SHA256(prev_entry.sha256 + JSON(entry_without_sha256))
    first entry  prev_hash = "0" * 64  (genesis)

Tamper detection: changing any entry invalidates all subsequent sha256 values.
``verify_chain()`` recomputes the chain and returns False on any mismatch.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path


GENESIS_HASH = "0" * 64

_JSON_BLOCK_RE = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)


# ── Internal helpers ──────────────────────────────────────────────────────


def _parse_entries(text: str) -> list[dict]:
    """Parse all JSON fenced blocks from log.md text.

    Returns a list of dicts in file order. Malformed blocks are skipped.
    """
    entries: list[dict] = []
    for m in _JSON_BLOCK_RE.finditer(text):
        try:
            parsed = json.loads(m.group(1))
            if isinstance(parsed, dict):
                entries.append(parsed)
        except (json.JSONDecodeError, ValueError):
            continue
    return entries


def _get_last_hash(log_path: Path) -> str:
    """Return the sha256 of the last entry in log.md, or GENESIS_HASH."""
    if not log_path.exists():
        return GENESIS_HASH
    try:
        text = log_path.read_text(encoding="utf-8")
    except OSError:
        return GENESIS_HASH
    entries = _parse_entries(text)
    if not entries:
        return GENESIS_HASH
    return entries[-1].get("sha256", GENESIS_HASH)


def _compute_sha256(prev_hash: str, entry_without_hash: dict) -> str:
    """Compute the chain hash: SHA256(prev_hash + JSON(entry)).

    ``sort_keys=True`` ensures deterministic serialization across runs and
    platforms (dict insertion order can vary in older Pythons).
    """
    payload = json.dumps(entry_without_hash, ensure_ascii=False, sort_keys=True)
    data = prev_hash + payload
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


# ── Public API ────────────────────────────────────────────────────────────


def append_log_entry(
    log_path: Path,
    operation: str,
    description: str,
    metadata: dict | None = None,
    file_path: Path | None = None,
) -> str:
    """Append a hash-chained log entry to log.md.

    Each entry is rendered as a markdown heading followed by a fenced JSON
    block containing the full entry (including ``prev_hash`` and ``sha256``).

    Format::

        ## [2026-07-04 10:30:00] ingest | Description here

        ```json
        {
          "timestamp": "2026-07-04T10:30:00",
          "operation": "ingest",
          "description": "Description here",
          "metadata": {},
          "prev_hash": "abc123...",
          "sha256": "def456...",
          "file_sha256": "feed..."   // only if file_path provided
        }
        ```

    The ``sha256`` field = SHA256(prev_hash + JSON of entry without sha256).
    First entry has ``prev_hash = "0" * 64``.

    If ``file_path`` is provided and exists, a ``file_sha256`` field is
    added containing the SHA256 of the file's bytes. G10 (log_hash.py) uses
    this field to verify the referenced file has not been tampered with
    since logging. The chain ``sha256`` is a tamper-detection hash for the
    log itself; ``file_sha256`` is a content-addressing hash for the file.

    Returns the sha256 of the new entry.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)

    now = datetime.now(timezone.utc)
    timestamp_human = now.strftime("%Y-%m-%d %H:%M:%S")
    timestamp_iso = now.strftime("%Y-%m-%dT%H:%M:%S")

    prev_hash = _get_last_hash(log_path)

    entry_without_hash = {
        "timestamp": timestamp_iso,
        "operation": operation,
        "description": description,
        "metadata": metadata or {},
        "prev_hash": prev_hash,
    }
    # Optionally record the SHA256 of a referenced file (for G10).
    if file_path is not None:
        try:
            file_bytes = Path(file_path).read_bytes()
            entry_without_hash["file_sha256"] = hashlib.sha256(file_bytes).hexdigest()
        except OSError:
            pass  # file not readable; skip file_sha256
    sha256 = _compute_sha256(prev_hash, entry_without_hash)
    entry = dict(entry_without_hash)
    entry["sha256"] = sha256

    block_lines = [
        "",
        f"## [{timestamp_human}] {operation} | {description}",
        "",
        "```json",
        json.dumps(entry, ensure_ascii=False, indent=2),
        "```",
        "",
    ]
    block = "\n".join(block_lines)

    if log_path.exists() and log_path.stat().st_size > 0:
        with log_path.open("a", encoding="utf-8") as f:
            f.write(block)
    else:
        header = (
            "# Activity Log\n"
            "\n"
            "_SHA256 hash chain — each entry chains to the previous entry's hash._\n"
        )
        log_path.write_text(header + block, encoding="utf-8")

    return sha256


def verify_chain(log_path: Path) -> bool:
    """Verify the hash chain integrity.

    Returns True if:
      - the file does not exist (trivially valid), or
      - every entry's ``sha256`` matches the recomputed value AND every
        entry's ``prev_hash`` matches the previous entry's ``sha256``.

    Returns False on any mismatch (tamper detected).
    """
    if not log_path.exists():
        return True
    try:
        text = log_path.read_text(encoding="utf-8")
    except OSError:
        return False

    entries = _parse_entries(text)
    prev_hash = GENESIS_HASH
    for entry in entries:
        actual_sha = entry.get("sha256", "")
        actual_prev = entry.get("prev_hash", GENESIS_HASH)
        # Verify prev_hash chains to the previous entry
        if actual_prev != prev_hash:
            return False
        # Recompute sha256 from the entry without the sha256 field
        entry_without_hash = {k: v for k, v in entry.items() if k != "sha256"}
        expected_sha = _compute_sha256(prev_hash, entry_without_hash)
        if expected_sha != actual_sha:
            return False
        prev_hash = actual_sha
    return True


def read_entries(log_path: Path) -> list[dict]:
    """Read all log entries as dicts.

    Used by UI to show an activity timeline. Returns an empty list if the
    file does not exist or has no parseable entries.
    """
    if not log_path.exists():
        return []
    try:
        text = log_path.read_text(encoding="utf-8")
    except OSError:
        return []
    return _parse_entries(text)
