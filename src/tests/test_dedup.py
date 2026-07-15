# test_dedup.py — Smoke test for SHA256 incremental dedup
#
# MINUS TEST: minimal smoke coverage. Verifies the check-and-register semantics
# (first call is new, second call with identical text is a duplicate) and that
# the cache persists to cache/hashes.json.
#
# Run: python -m unittest src.tests.test_dedup  (from repo root)
#   or: python src/tests/test_dedup.py

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from pipeline.dedup import DedupCache, sha256_text  # noqa: E402


class DedupSmokeTest(unittest.TestCase):

    def setUp(self) -> None:
        self._tmp = tempfile.mkdtemp()
        self.cache_path = os.path.join(self._tmp, "hashes.json")
        self.cache = DedupCache(cache_path=self.cache_path)

    def test_first_register_is_new(self) -> None:
        is_new, digest = self.cache.check_and_register("transcript A", "raw/articles/a.md", "test")
        self.assertTrue(is_new)
        self.assertEqual(len(digest), 64)  # SHA256 hex

    def test_second_identical_is_duplicate(self) -> None:
        self.cache.check_and_register("transcript A", "raw/articles/a.md", "test")
        is_new, _ = self.cache.check_and_register("transcript A", "raw/articles/a.md", "test")
        self.assertFalse(is_new, "identical text must be detected as duplicate")

    def test_different_text_is_new(self) -> None:
        self.cache.check_and_register("transcript A", "raw/articles/a.md", "test")
        is_new, _ = self.cache.check_and_register("transcript B", "raw/articles/b.md", "test")
        self.assertTrue(is_new)

    def test_cache_persists_to_disk(self) -> None:
        self.cache.check_and_register("persist me", "raw/articles/c.md", "test")
        self.assertTrue(os.path.exists(self.cache_path))
        with open(self.cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertIsInstance(data, dict)
        self.assertEqual(len(data), 1)

    def test_cache_reloaded_across_instances(self) -> None:
        self.cache.check_and_register("reload me", "raw/articles/d.md", "test")
        # New instance pointing at the same file must see the prior hash.
        cache2 = DedupCache(cache_path=self.cache_path)
        is_new, _ = cache2.check_and_register("reload me", "raw/articles/d.md", "test")
        self.assertFalse(is_new, "cache must persist across instances")

    def test_sha256_deterministic(self) -> None:
        self.assertEqual(sha256_text("abc"), sha256_text("abc"))
        self.assertNotEqual(sha256_text("abc"), sha256_text("abd"))


if __name__ == "__main__":
    unittest.main()
