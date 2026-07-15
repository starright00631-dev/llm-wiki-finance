# dedup.py — SHA256 增量去重 (Incremental Dedup)
#
# Each candidate payload is SHA256-hashed before entering raw/. The hash is
# compared against the existing hash library at ``cache/hashes.json``. New
# files trigger a full Ingest; already-seen files are skipped.
#
# Design notes:
#   - Pure stdlib (hashlib, json, os, threading). No extra deps.
#   - The cache is a flat JSON dict: { sha256_hex: {path, source, ts} }.
#   - Thread-safe: a single module-level lock guards cache reads/writes so the
#     scheduler's concurrent jobs do not race.
#   - The hash is computed over the NORMALIZED text that would be written to
#     raw/ (i.e. AFTER the compliance gate has masked/annotated). This means a
#     re-fetch of the same transcript with newly-masked PII is treated as a
#     new source, which is the correct behavior — masked content differs.

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from typing import Any

_LOCK = threading.Lock()


def sha256_text(text: str) -> str:
    """SHA256 hex digest of a text payload."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: str) -> str:
    """SHA256 hex digest of a file (streamed, for large transcripts)."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class DedupCache:
    """Manages ``cache/hashes.json`` — the seen-hash library.

    The cache file is read lazily on first access and rewritten on every
    ``register()``. Keeping it tiny (one line per hash) means the rewrite is
    cheap even at thousands of sources.
    """

    def __init__(self, cache_path: str = "cache/hashes.json") -> None:
        self.cache_path = cache_path
        self._cache: dict[str, dict[str, Any]] | None = None

    # ── public API ──────────────────────────────────────────────────────

    def is_seen(self, text: str) -> bool:
        """True if the SHA256 of ``text`` is already in the cache."""
        digest = sha256_text(text)
        with _LOCK:
            return digest in self._load()

    def register(self, text: str, raw_path: str, source: str = "unknown") -> str:
        """Record a hash. Returns the digest. Idempotent.

        Called by ``ingest.py`` AFTER the file has been written to raw/.
        """
        digest = sha256_text(text)
        entry = {
            "path": raw_path,
            "source": source,
            "ts": datetime.now(timezone.utc).isoformat(),
        }
        with _LOCK:
            cache = self._load()
            cache[digest] = entry
            self._dump(cache)
        return digest

    def check_and_register(self, text: str, raw_path: str, source: str = "unknown") -> tuple[bool, str]:
        """Atomic check-then-register.

        Returns ``(is_new, digest)``. When ``is_new`` is False the hash was
        already present and the candidate should be skipped (not written to
        raw/). When True the hash has been registered and the caller should
        proceed to write the file.
        """
        digest = sha256_text(text)
        with _LOCK:
            cache = self._load()
            if digest in cache:
                return False, digest
            cache[digest] = {
                "path": raw_path,
                "source": source,
                "ts": datetime.now(timezone.utc).isoformat(),
            }
            self._dump(cache)
            return True, digest

    def stats(self) -> dict[str, int]:
        """Return ``{total, ...}`` for healthcheck / index reporting."""
        with _LOCK:
            return {"total": len(self._load())}

    # ── internals ───────────────────────────────────────────────────────

    def _load(self) -> dict[str, dict[str, Any]]:
        if self._cache is not None:
            return self._cache
        if not os.path.exists(self.cache_path):
            self._cache = {}
            return self._cache
        try:
            with open(self.cache_path, "r", encoding="utf-8") as f:
                self._cache = json.load(f)
        except (json.JSONDecodeError, OSError):
            # Corrupt or empty cache — start fresh rather than blocking ingest.
            self._cache = {}
        if not isinstance(self._cache, dict):
            self._cache = {}
        return self._cache

    def _dump(self, cache: dict[str, dict[str, Any]]) -> None:
        os.makedirs(os.path.dirname(self.cache_path) or ".", exist_ok=True)
        tmp = self.cache_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.cache_path)
        self._cache = cache
