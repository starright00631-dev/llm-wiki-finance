# test_hub.py — HubRegistry + TopicWiki isolation tests (v5 §8 step 5)
#
# Locks the GREATEST gap fix: topic isolation (the anti-pollution floor).
# These 9 tests verify that:
#   1. create_topic() produces the full directory skeleton + _index.md.
#   2. Unknown slugs resolve to None (no spurious TopicWiki).
#   3. Two topics CANNOT pollute each other — the core isolation invariant.
#   4. peek() returns the first 40 lines of each sibling _index.md.
#   5. peek() writes NOTHING (read-only contract per v5 §6.1).
#   6. peek(query=...) filters siblings by case-insensitive substring.
#   7. archive_topic() moves the directory under topics/.archive/.
#   8. Archived siblings are excluded from peek() by default.
#   9. peek(include_archived=True) explicitly opts in to archived siblings.
#
# Per v5.2 §3.3 peek() contract (resolved N-7): excerpt = first 40 lines of
# _index.md, optionally filtered by query substring (case-insensitive match
# on the excerpt text), archived siblings excluded unless include_archived.
#
# Run: python -m unittest src.tests.test_hub  (from repo root)
#   or: python src/tests/test_hub.py

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from compile.hub import HubRegistry, TopicWiki  # noqa: E402


class HubRegistryTest(unittest.TestCase):
    """The 9 enumerated test cases per v5.2 §8 step 5."""

    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="hub-test-"))
        self.hub = HubRegistry(self._tmp)

    # ── 1. create_topic_makes_dirs ──────────────────────────────────────

    def test_create_topic_makes_dirs(self) -> None:
        """create_topic() produces the full raw/wiki/output/inventory/
        datasets skeleton + _index.md + config.md + log.md."""
        tw = self.hub.create_topic(
            "company-600353",
            "Company 600353 Analysis",
            "Single-company research on 600353.SH",
        )
        self.assertEqual(tw.slug, "company-600353")
        self.assertEqual(tw.status, "active")
        self.assertTrue(tw.path.exists())
        self.assertTrue(tw.path.is_dir())
        # Full subdirectory skeleton per _TOPIC_SUBDIRS in hub.py
        for sub in [
            "inbox",
            "raw/articles", "raw/papers", "raw/repos", "raw/notes", "raw/data",
            "wiki/concepts", "wiki/topics", "wiki/references", "wiki/theses",
            "output",
            "inventory/items", "inventory/candidates", "inventory/entities",
            "inventory/corpora", "inventory/views",
            "datasets",
        ]:
            with self.subTest(subdir=sub):
                self.assertTrue(
                    (tw.path / sub).is_dir(),
                    f"missing subdir: {sub}",
                )
        # Core files
        self.assertTrue(tw.index_path().exists())
        self.assertTrue((tw.path / "config.md").exists())
        self.assertTrue((tw.path / "log.md").exists())
        # The _index.md must be non-empty (header + scope line)
        idx = tw.read_index()
        self.assertIn("Company 600353 Analysis", idx)
        # Registry entry was created with portable relative path
        reg = self.hub.get_topic("company-600353")
        self.assertIsNotNone(reg)
        assert reg is not None  # narrow for type checker
        self.assertEqual(reg.status, "active")

    # ── 2. get_topic_returns_none_for_missing ──────────────────────────

    def test_get_topic_returns_none_for_missing(self) -> None:
        """Unknown slug → None (no spurious TopicWiki)."""
        self.assertIsNone(self.hub.get_topic("nonexistent-slug"))
        self.assertIsNone(self.hub.get_topic(""))

    # ── 3. two_topics_no_cross_pollution ────────────────────────────────

    def test_two_topics_no_cross_pollution(self) -> None:
        """Write a file to topic A's output/, assert topic B's output/
        stays empty — the CORE ISOLATION INVARIANT (v5 §6.1)."""
        tw_a = self.hub.create_topic(
            "company-600353", "Company A", "scope A")
        tw_b = self.hub.create_topic(
            "industry-nev", "Industry B", "scope B")
        # Write a file into A's output/
        marker_a = tw_a.output_dir() / "minutes-2026-06-26.md"
        marker_a.parent.mkdir(parents=True, exist_ok=True)
        marker_a.write_text("# Minutes for A\n", encoding="utf-8")
        # Topic B's output/ stays empty
        b_files = list(tw_b.output_dir().iterdir())
        self.assertEqual(
            b_files, [],
            f"topic B's output/ is polluted: {b_files}",
        )
        # Symmetric: write to B's wiki/, A's wiki/ stays empty
        marker_b = tw_b.wiki_dir() / "topics" / "synthesis.md"
        marker_b.parent.mkdir(parents=True, exist_ok=True)
        marker_b.write_text("# Synthesis for B\n", encoding="utf-8")
        a_wiki_files = list(tw_a.wiki_dir().rglob("*"))
        a_wiki_files = [f for f in a_wiki_files if f.is_file()]
        self.assertEqual(
            a_wiki_files, [],
            f"topic A's wiki/ is polluted: {a_wiki_files}",
        )

    # ── 4. peek_returns_first_40_lines_of_sibling_index ────────────────

    def test_peek_returns_first_40_lines_of_sibling_index(self) -> None:
        """peek() returns the first 40 lines of each sibling _index.md."""
        # Create two topics with multi-line _index.md
        tw_a = self.hub.create_topic(
            "company-600353", "Company 600353", "scope A")
        tw_b = self.hub.create_topic(
            "industry-nev", "Industry NEV", "scope B")
        # Overwrite A's _index.md with a 100-line document
        long_index = "\n".join(f"Line {i+1}" for i in range(100))
        tw_a.index_path().write_text(long_index, encoding="utf-8")
        # B's index stays short
        tw_b.index_path().write_text("Short header only\n", encoding="utf-8")
        # Peek
        excerpts = self.hub.peek()
        self.assertEqual(len(excerpts), 2)
        slugs = {slug for slug, _ in excerpts}
        self.assertEqual(slugs, {"company-600353", "industry-nev"})
        # Each excerpt ≤ 40 lines
        for slug, excerpt in excerpts:
            with self.subTest(slug=slug):
                line_count = len(excerpt.splitlines())
                self.assertLessEqual(
                    line_count, 40,
                    f"peek excerpt for {slug} has {line_count} lines "
                    f"(> 40) — peek contract violation",
                )
        # The 100-line topic A's excerpt contains exactly 40 lines
        excerpt_a = next(e for s, e in excerpts if s == "company-600353")
        self.assertEqual(len(excerpt_a.splitlines()), 40)
        self.assertIn("Line 1", excerpt_a)
        self.assertIn("Line 40", excerpt_a)
        self.assertNotIn("Line 41", excerpt_a)

    # ── 5. peek_writes_nothing ─────────────────────────────────────────

    def test_peek_writes_nothing(self) -> None:
        """peek() writes NOTHING — read-only contract per v5 §6.1."""
        tw_a = self.hub.create_topic(
            "company-600353", "Company A", "scope A")
        tw_b = self.hub.create_topic(
            "industry-nev", "Industry B", "scope B")
        # Snapshot the entire hub tree before peek
        before = self._snapshot_tree(self._tmp)
        # Peek
        excerpts = self.hub.peek()
        self.assertEqual(len(excerpts), 2)
        # Snapshot after peek
        after = self._snapshot_tree(self._tmp)
        # Trees must be identical — peek wrote nothing
        self.assertEqual(
            before, after,
            "peek() wrote files to disk — read-only contract violated",
        )

    # ── 6. peek_filters_by_query_substring ─────────────────────────────

    def test_peek_filters_by_query_substring(self) -> None:
        """peek(query=...) filters siblings by case-insensitive substring
        match on the excerpt text."""
        # industry-nev has the word "NEV" in its scope line
        tw_a = self.hub.create_topic(
            "company-600353", "Company A", "company research scope")
        tw_b = self.hub.create_topic(
            "industry-nev", "Industry NEV", "NEV industry scope")
        # Query "nev" → only industry-nev
        excerpts = self.hub.peek(query="nev")
        self.assertEqual(len(excerpts), 1)
        self.assertEqual(excerpts[0][0], "industry-nev")
        # Query is case-insensitive
        excerpts_upper = self.hub.peek(query="NEV")
        self.assertEqual(len(excerpts_upper), 1)
        self.assertEqual(excerpts_upper[0][0], "industry-nev")
        # Query "company" → only company-600353
        excerpts_company = self.hub.peek(query="company")
        self.assertEqual(len(excerpts_company), 1)
        self.assertEqual(excerpts_company[0][0], "company-600353")
        # Query matching nothing returns []
        excerpts_none = self.hub.peek(query="zzz-no-match-zzz")
        self.assertEqual(excerpts_none, [])

    # ── 7. archive_topic_moves_to_dot_archive ──────────────────────────

    def test_archive_topic_moves_to_dot_archive(self) -> None:
        """archive_topic() moves topics/<slug>/ to topics/.archive/<slug>/."""
        tw = self.hub.create_topic(
            "company-600353", "Company 600353", "scope")
        active_path = tw.path
        self.assertTrue(active_path.exists())
        # Drop a marker file inside to verify the move carries content
        marker = active_path / "output" / "marker.md"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("marker", encoding="utf-8")
        # Archive
        self.hub.archive_topic("company-600353")
        # Active path no longer exists
        self.assertFalse(active_path.exists())
        # Archived path now exists under topics/.archive/
        archived_path = self._tmp / "topics" / ".archive" / "company-600353"
        self.assertTrue(archived_path.exists())
        self.assertTrue(archived_path.is_dir())
        # Marker carried over
        archived_marker = archived_path / "output" / "marker.md"
        self.assertTrue(archived_marker.exists())
        # Registry reflects status=archived + path under .archive/
        reg = self.hub.get_topic("company-600353")
        self.assertIsNotNone(reg)
        assert reg is not None
        self.assertEqual(reg.status, "archived")
        # Idempotent: archiving again is a no-op
        self.hub.archive_topic("company-600353")
        self.assertTrue(archived_path.exists())

    # ── 8. archive_excluded_from_peek_by_default ───────────────────────

    def test_archive_excluded_from_peek_by_default(self) -> None:
        """Archived sibling is excluded from peek() by default."""
        tw_active = self.hub.create_topic(
            "company-active", "Active Co", "active scope")
        tw_archived = self.hub.create_topic(
            "company-archived", "Archived Co", "archived scope")
        self.hub.archive_topic("company-archived")
        # Default peek excludes archived
        excerpts = self.hub.peek()
        slugs = {slug for slug, _ in excerpts}
        self.assertIn("company-active", slugs)
        self.assertNotIn(
            "company-archived", slugs,
            "archived topic appeared in default peek() — should be excluded",
        )

    # ── 9. peek_include_archived_flag_includes_archived_sibling ────────

    def test_peek_include_archived_flag_includes_archived_sibling(self) -> None:
        """peek(include_archived=True) explicitly opts in to archived siblings."""
        tw_active = self.hub.create_topic(
            "company-active", "Active Co", "active scope")
        tw_archived = self.hub.create_topic(
            "company-archived", "Archived Co", "archived scope")
        self.hub.archive_topic("company-archived")
        # Default: only active
        default_excerpts = self.hub.peek()
        self.assertEqual(len(default_excerpts), 1)
        self.assertEqual(default_excerpts[0][0], "company-active")
        # include_archived=True: both
        archived_excerpts = self.hub.peek(include_archived=True)
        slugs = {slug for slug, _ in archived_excerpts}
        self.assertEqual(slugs, {"company-active", "company-archived"})

    # ── helpers ─────────────────────────────────────────────────────────

    @staticmethod
    def _snapshot_tree(root: Path) -> dict[str, str]:
        """Return {relative_path: file_content} for all files under root."""
        snapshot: dict[str, str] = {}
        for p in sorted(root.rglob("*")):
            if p.is_file():
                rel = str(p.relative_to(root)).replace(os.sep, "/")
                try:
                    snapshot[rel] = p.read_text(encoding="utf-8")
                except (UnicodeDecodeError, OSError):
                    snapshot[rel] = "<binary>"
        return snapshot


if __name__ == "__main__":
    unittest.main(verbosity=2)
