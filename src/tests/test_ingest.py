# test_ingest.py — Smoke test for the IngestOrchestrator async entry point (A1)
#
# MINUS TEST: minimal smoke coverage. Verifies that:
#   - write_raw_async writes a raw/ file with frontmatter for clean input
#   - write_raw_async returns {"path": None, ...} for PII-bearing input
#
# Run: python -m unittest src.tests.test_ingest  (from repo root)
#   or: python src/tests/test_ingest.py

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
import unittest

# Make src/ importable when run directly.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from pipeline.ingest import IngestOrchestrator  # noqa: E402


class WriteRawAsyncSmokeTest(unittest.TestCase):

    def setUp(self) -> None:
        self._tmp = tempfile.mkdtemp()
        self.orch = IngestOrchestrator(wiki_root=self._tmp)

    def test_write_raw_async_writes_file(self) -> None:
        """Clean text is written to raw/ with frontmatter via the async path."""
        async def run():
            return await self.orch.write_raw_async(
                text="clean text for async ingest",
                title="Test Note",
                source="test",
                type_="notes",
                tags=["t"],
                summary="s",
                slug="test-slug",
                origin="test",
            )
        result = asyncio.run(run())

        self.assertEqual(result["status"], "ok")
        path = result["path"]
        self.assertIsNotNone(path, "path must be returned for clean input")
        self.assertTrue(os.path.exists(path), "raw file must exist on disk")

        # File must have YAML frontmatter (starts with ---).
        with open(path, "r", encoding="utf-8") as f:
            content = f.read()
        self.assertTrue(content.startswith("---"), "file must start with frontmatter")
        self.assertIn("title:", content)
        self.assertIn("type: notes", content)

    def test_write_raw_async_intercepts_pii(self) -> None:
        """PII-bearing input returns {"path": None, ...} (intercepted)."""
        async def run():
            return await self.orch.write_raw_async(
                text="id 110101199003071234 leaked",
                title="Bad Note",
                source="test",
                type_="notes",
                tags=["t"],
                summary="s",
                slug="bad-slug",
                origin="test",
            )
        result = asyncio.run(run())

        self.assertIsNone(result["path"], "intercepted input must return path=None")
        self.assertEqual(result["status"], "intercepted_or_duplicate")


if __name__ == "__main__":
    unittest.main()
