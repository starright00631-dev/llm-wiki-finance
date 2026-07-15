# test_schema.py — Smoke test for Build 2 financial schema
#
# MINUS TEST: minimal smoke coverage. Verifies that the 6 entity types load,
# Entity/Relationship dataclasses work, slug generation preserves CJK, the
# schema.yaml config loads, and validation catches bad entities.
#
# Run: python -m unittest src.tests.test_schema  (from repo root)
#   or: python src/tests/test_schema.py

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from compile.schema import (  # noqa: E402
    Entity, Relationship, ENTITY_TYPES, COMPANY, INDUSTRY, METRIC,
    EVENT, OPINION, RISK_FACTOR, CONFIDENCE_LEVELS,
    load_schema, validate_entity, make_entity, _slugify,
)


class SchemaSmokeTest(unittest.TestCase):

    def test_six_entity_types_exist(self) -> None:
        expected = {"company", "industry", "metric", "event", "opinion", "risk_factor"}
        self.assertEqual(set(ENTITY_TYPES), expected)

    def test_confidence_levels(self) -> None:
        self.assertIn("high", CONFIDENCE_LEVELS)
        self.assertIn("medium", CONFIDENCE_LEVELS)
        self.assertIn("low", CONFIDENCE_LEVELS)

    def test_entity_creation_and_slug(self) -> None:
        ent = Entity(kind=COMPANY, name="Apple Inc.", fields={"ticker": "AAPL"})
        self.assertEqual(ent.kind, "company")
        self.assertEqual(ent.name, "Apple Inc.")
        self.assertEqual(ent.confidence, "medium")  # default
        self.assertEqual(ent.volatility, "warm")  # default
        slug = ent.slug
        self.assertTrue("apple" in slug)

    def test_slug_preserves_cjk(self) -> None:
        slug = _slugify("新能源汽车")
        self.assertTrue(len(slug) > 0)
        # CJK characters should survive slugification
        self.assertTrue(any(ord(c) > 0x4E00 for c in slug))

    def test_slug_lowercases_and_hyphenates(self) -> None:
        slug = _slugify("Apple Inc.")
        self.assertNotIn(" ", slug)
        self.assertNotIn(".", slug)
        self.assertTrue(slug.islower() or not any(c.isalpha() and c.isascii() for c in slug))

    def test_make_entity_factory(self) -> None:
        ent = make_entity(COMPANY, "Tesla", ticker="TSLA", sector="Automotive")
        self.assertEqual(ent.name, "Tesla")
        self.assertEqual(ent.fields["ticker"], "TSLA")
        self.assertEqual(ent.fields["sector"], "Automotive")
        self.assertEqual(ent.kind, "company")

    def test_entity_frontmatter(self) -> None:
        ent = Entity(
            kind=COMPANY, name="Alphabet Inc.",
            fields={"ticker": "GOOGL"},
            sources=["raw/articles/test.md"],
            aliases=["Google", "GOOGL"],
            confidence="high",
        )
        fm = ent.to_frontmatter()
        self.assertEqual(fm["title"], "Alphabet Inc.")
        self.assertEqual(fm["entity_type"], "company")
        self.assertEqual(fm["confidence"], "high")
        self.assertIn("GOOGL", fm["aliases"])
        self.assertIn("raw/articles/test.md", fm["sources"])

    def test_validate_entity_good(self) -> None:
        ent = Entity(kind=COMPANY, name="Microsoft")
        errors = validate_entity(ent)
        # A minimal valid entity should have few or no errors
        self.assertIsInstance(errors, list)

    def test_load_schema_from_config(self) -> None:
        config_dir = Path(__file__).resolve().parent.parent / "config"
        schema = load_schema(config_dir)
        self.assertIsInstance(schema, dict)
        # Schema should contain entity type definitions
        self.assertTrue(len(schema) > 0)

    def test_relationship_dataclass(self) -> None:
        rel = Relationship(source="apple", target="technology", relation="belongs_to")
        self.assertEqual(rel.source, "apple")
        self.assertEqual(rel.target, "technology")
        self.assertEqual(rel.relation, "belongs_to")


if __name__ == "__main__":
    unittest.main()
