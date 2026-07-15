# test_entity_fusion.py — Gate 2 (Contradiction) regression tests
#
# Locks the contradiction-detection path in compile/entity_fusion.py.
# Per v4 §4.4 Compliance Checker finding: this path had ZERO test coverage.
# A compliance-critical "sources that contradict each other must be flagged"
# gate cannot ship without a test that proves the flag fires when two
# entities carry conflicting field values.
#
# Run: python -m unittest src.tests.test_entity_fusion  (from repo root)
#   or: python src/tests/test_entity_fusion.py

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from compile.entity_fusion import (  # noqa: E402
    AliasIndex, FusionResult, fuse_entity, fuse_batch,
    AUTO_MERGE_THRESHOLD, FLAG_FOR_REVIEW_THRESHOLD,
)
from compile.schema import Entity, COMPANY, INDUSTRY  # noqa: E402


class FlagConflictTest(unittest.TestCase):
    """Gate 2: contradicting field values must produce action=flag_conflict."""

    def _make_alias_index(self) -> AliasIndex:
        # Empty alias index — we'll rely on exact-name matching (score 1.0).
        return AliasIndex()

    def test_contradicting_revenue_flags_conflict(self) -> None:
        """Two entities same name+kind, different revenue → flag_conflict."""
        existing = Entity(
            kind=COMPANY, name="Apple Inc.",
            fields={"revenue": "100", "currency": "USD"},
            sources=["raw/articles/aapl-q1.md"],
        )
        new = Entity(
            kind=COMPANY, name="Apple Inc.",
            fields={"revenue": "200", "currency": "USD"},
            sources=["raw/articles/aapl-q2.md"],
        )
        result = fuse_entity(new, [existing], self._make_alias_index())
        self.assertEqual(
            result.action, "flag_conflict",
            f"contradicting revenue should flag_conflict; got {result.action} "
            f"(conflicts={result.conflicts})",
        )
        self.assertGreaterEqual(len(result.conflicts), 1)
        self.assertEqual(result.conflicts[0]["field"], "revenue")
        self.assertEqual(result.conflicts[0]["old_value"], "100")
        self.assertEqual(result.conflicts[0]["new_value"], "200")
        self.assertEqual(result.conflicts[0]["severity"], "HIGH")

    def test_identical_fields_auto_merge(self) -> None:
        """Two entities same name+kind, identical fields → merge (no conflict)."""
        existing = Entity(
            kind=COMPANY, name="Apple Inc.",
            fields={"revenue": "100", "currency": "USD"},
            sources=["raw/articles/aapl-q1.md"],
        )
        new = Entity(
            kind=COMPANY, name="Apple Inc.",
            fields={"revenue": "100", "currency": "USD"},
            sources=["raw/articles/aapl-q2.md"],
        )
        result = fuse_entity(new, [existing], self._make_alias_index())
        self.assertEqual(
            result.action, "merge",
            f"identical fields should auto-merge; got {result.action}",
        )
        self.assertEqual(len(result.conflicts), 0)

    def test_no_match_creates_new(self) -> None:
        """Different name + kind → create_new (no flag_conflict path)."""
        existing = Entity(
            kind=INDUSTRY, name="Semiconductor",
            fields={"growth_rate": "5%"},
        )
        new = Entity(
            kind=COMPANY, name="Apple Inc.",
            fields={"revenue": "100"},
        )
        result = fuse_entity(new, [existing], self._make_alias_index())
        self.assertEqual(
            result.action, "create_new",
            f"different kind+name should create_new; got {result.action}",
        )

    def test_substring_values_do_not_flag(self) -> None:
        """Enrichment (one value substring of other) → no conflict.

        Per ``_detect_conflicts`` in entity_fusion.py: if one value is a
        substring of the other, it's enrichment, not a contradiction.
        """
        existing = Entity(
            kind=COMPANY, name="Apple Inc.",
            fields={"description": "Apple designs smartphones"},
        )
        new = Entity(
            kind=COMPANY, name="Apple Inc.",
            fields={"description": "Apple designs smartphones and computers"},
        )
        result = fuse_entity(new, [existing], self._make_alias_index())
        # The existing value is a substring of the new value → enrichment.
        self.assertNotEqual(
            result.action, "flag_conflict",
            f"substring enrichment should not flag_conflict; got {result.action} "
            f"(conflicts={result.conflicts})",
        )

    def test_fuse_batch_aggregates_conflict_results(self) -> None:
        """fuse_batch must surface flag_conflict results in the returned list."""
        existing_aapl = Entity(
            kind=COMPANY, name="Apple Inc.",
            fields={"revenue": "100"},
        )
        new_aapl_conflict = Entity(
            kind=COMPANY, name="Apple Inc.",
            fields={"revenue": "200"},
        )
        new_msft_clean = Entity(
            kind=COMPANY, name="Microsoft Corp.",
            fields={"revenue": "500"},
        )
        to_create, results = fuse_batch(
            [new_aapl_conflict, new_msft_clean],
            [existing_aapl],
            self._make_alias_index(),
        )
        # new_aapl_conflict → flag_conflict (existing revenue mismatch)
        # new_msft_clean → create_new (no match)
        actions = [r.action for r in results]
        self.assertIn("flag_conflict", actions)
        self.assertIn("create_new", actions)
        # to_create should contain only the new entity (msft), not aapl
        # (which matched existing and was flagged, not created).
        created_names = [e.name for e in to_create]
        self.assertIn("Microsoft Corp.", created_names)
        self.assertNotIn("Apple Inc.", created_names)

    def test_excluded_fields_do_not_flag(self) -> None:
        """Fields in the exclusion list (created, updated, tags, summary,
        quarter, period) do NOT trigger flag_conflict even when values differ.
        """
        existing = Entity(
            kind=COMPANY, name="Apple Inc.",
            fields={
                "revenue": "100",            # tracked — same value, no conflict
                "created": "2026-01-01",     # excluded
                "updated": "2026-01-01",     # excluded
                "tags": "old-tag",           # excluded
                "summary": "old summary",    # excluded
                "quarter": "Q1",             # excluded
                "period": "2025-Q1",         # excluded
            },
        )
        new = Entity(
            kind=COMPANY, name="Apple Inc.",
            fields={
                "revenue": "100",            # same → no conflict
                "created": "2026-06-01",     # differs but excluded
                "updated": "2026-06-01",     # differs but excluded
                "tags": "new-tag",          # differs but excluded
                "summary": "new summary",   # differs but excluded
                "quarter": "Q2",             # differs but excluded
                "period": "2025-Q2",         # differs but excluded
            },
        )
        result = fuse_entity(new, [existing], self._make_alias_index())
        self.assertEqual(
            result.action, "merge",
            f"only excluded fields differ → should merge; got {result.action} "
            f"(conflicts={result.conflicts})",
        )
        self.assertEqual(len(result.conflicts), 0)


if __name__ == "__main__":
    unittest.main()
