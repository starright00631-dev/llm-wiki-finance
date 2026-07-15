"""Entity fusion: match new sources against existing wiki entities.

Resolves aliases (新能源车 = NEV = 新能源汽车), merges entities above a
confidence threshold, and flags contradictions below it.

The prototype's ingest.py did cross-referencing via a single LLM call that
read all existing entity pages. This module replaces that with a deterministic
alias-resolution layer (0 tokens) plus a contradiction detector, so the LLM
is only consulted for genuine semantic ambiguity.

Confidence scoring:
  1.00 — exact name match (case-insensitive)
  0.90 — alias match (from aliases.yaml)
  0.75 — fuzzy match (token overlap ratio)
  0.50 — partial substring match
  0.00 — no match

Merge policy:
  >= 0.90 → auto-merge (same entity, combine sources + fields)
  0.75–0.89 → flag for review (likely same, but check)
  < 0.75 → create new entity
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .schema import Entity, _slugify, _load_yaml

# ── Thresholds ───────────────────────────────────────────────────────────────

AUTO_MERGE_THRESHOLD = 0.90
FLAG_FOR_REVIEW_THRESHOLD = 0.75
FUZZY_MATCH_THRESHOLD = 0.60


@dataclass
class FusionResult:
    """Outcome of fusing a new entity against the existing wiki.

    `action` is one of: merge, update, create_new, flag_conflict.
    `target` is the existing entity (for merge/update) or None (for create_new).
    `conflicts` lists contradictory field values that need human review.
    """
    action: str  # merge | update | create_new | flag_conflict
    new_entity: Entity
    target: Entity | None = None
    confidence: float = 0.0
    conflicts: list[dict] = field(default_factory=list)
    merged_fields: dict[str, Any] = field(default_factory=dict)


@dataclass
class AliasIndex:
    """Bidirectional alias index built from aliases.yaml.

    Maps any known alias (case-insensitive) → canonical name.
    Also maps canonical name → list of aliases.
    """
    canonical_for: dict[str, str] = field(default_factory=dict)  # alias_lower → canonical
    aliases_for: dict[str, list[str]] = field(default_factory=dict)  # canonical → [aliases]

    def lookup(self, name: str) -> str | None:
        """Return the canonical name for an alias, or None if unknown."""
        return self.canonical_for.get(name.strip().lower())

    def all_aliases(self, canonical: str) -> list[str]:
        """Return all aliases for a canonical name (including itself)."""
        return [canonical] + self.aliases_for.get(canonical, [])


def load_aliases(config_dir: Path | None = None) -> AliasIndex:
    """Build an AliasIndex from aliases.yaml.

    The YAML maps canonical_name → [alias1, alias2, ...]. We invert this
    into a lookup table: any alias (lowercased) → canonical name.
    """
    if config_dir is None:
        config_dir = Path(__file__).resolve().parent.parent / "config"
    path = config_dir / "aliases.yaml"
    index = AliasIndex()
    if not path.exists():
        return index
    data = _load_yaml(path)
    for canonical, aliases in data.items():
        if not isinstance(aliases, list):
            continue
        # The canonical name is also an alias for itself
        index.canonical_for[canonical.strip().lower()] = canonical
        index.aliases_for.setdefault(canonical, [])
        for alias in aliases:
            alias_str = str(alias).strip()
            if alias_str:
                index.canonical_for[alias_str.lower()] = canonical
                index.aliases_for[canonical].append(alias_str)
    return index


# ── Matching ─────────────────────────────────────────────────────────────────

def match_confidence(new_name: str, existing: Entity, alias_index: AliasIndex) -> float:
    """Compute match confidence between a new entity name and an existing entity.

    Returns a float 0.0–1.0. Uses exact, alias, fuzzy, and partial matching.
    """
    new_lower = new_name.strip().lower()
    existing_lower = existing.name.strip().lower()

    # 1. Exact match
    if new_lower == existing_lower:
        return 1.0

    # 2. Alias match — check if both resolve to the same canonical name
    new_canon = alias_index.lookup(new_name)
    existing_canon = alias_index.lookup(existing.name)
    if new_canon and existing_canon and new_canon == existing_canon:
        return 0.95
    # New name is an alias of existing
    if new_canon and new_canon == existing.name:
        return 0.92
    # Existing name is an alias of new
    if existing_canon and existing_canon == new_name:
        return 0.92
    # Check if new name is in existing's aliases
    if new_lower in [a.lower() for a in existing.aliases]:
        return 0.90
    # Check if existing name is in new entity's potential aliases (via alias index)
    if existing_lower in [a.lower() for a in alias_index.all_aliases(new_name)]:
        return 0.90

    # 3. Fuzzy match — token overlap ratio
    score = _token_overlap(new_lower, existing_lower)
    if score >= FUZZY_MATCH_THRESHOLD:
        return 0.75 * score

    # 4. Partial substring match
    if new_lower in existing_lower or existing_lower in new_lower:
        # Penalize short substrings (e.g. "AI" in " Alphabet Inc.")
        if len(min(new_lower, existing_lower, key=len)) >= 3:
            return 0.50

    return 0.0


def _token_overlap(a: str, b: str) -> float:
    """Jaccard-like token overlap ratio between two strings."""
    tokens_a = set(re.findall(r"\w+", a))
    tokens_b = set(re.findall(r"\w+", b))
    if not tokens_a or not tokens_b:
        return 0.0
    intersection = tokens_a & tokens_b
    union = tokens_a | tokens_b
    return len(intersection) / len(union) if union else 0.0


# ── Fusion ───────────────────────────────────────────────────────────────────

def fuse_entity(
    new_entity: Entity,
    existing_entities: list[Entity],
    alias_index: AliasIndex,
) -> FusionResult:
    """Fuse a new entity against existing wiki entities.

    Returns a FusionResult describing the action to take:
    - merge: same entity (>= AUTO_MERGE_THRESHOLD), combine sources + fields
    - update: likely same (>= FLAG_FOR_REVIEW_THRESHOLD), update with conflicts flagged
    - create_new: no match, create a new entity
    - flag_conflict: match found but field values contradict
    """
    best_match: Entity | None = None
    best_score = 0.0

    for existing in existing_entities:
        if existing.kind != new_entity.kind:
            continue
        score = match_confidence(new_entity.name, existing, alias_index)
        if score > best_score:
            best_score = score
            best_match = existing

    if best_match is None or best_score < FLAG_FOR_REVIEW_THRESHOLD:
        return FusionResult(
            action="create_new",
            new_entity=new_entity,
            confidence=best_score,
        )

    # Detect conflicts in shared fields
    conflicts = _detect_conflicts(new_entity, best_match)

    if best_score >= AUTO_MERGE_THRESHOLD and not conflicts:
        # Auto-merge: combine sources and fill missing fields
        merged = _merge_fields(best_match, new_entity)
        return FusionResult(
            action="merge",
            new_entity=new_entity,
            target=best_match,
            confidence=best_score,
            merged_fields=merged,
        )

    if conflicts:
        return FusionResult(
            action="flag_conflict",
            new_entity=new_entity,
            target=best_match,
            confidence=best_score,
            conflicts=conflicts,
        )

    # Flag for review
    return FusionResult(
        action="update",
        new_entity=new_entity,
        target=best_match,
        confidence=best_score,
    )


def _detect_conflicts(new_entity: Entity, existing: Entity) -> list[dict]:
    """Detect contradictory field values between new and existing entities.

    A conflict is when the same field has different non-empty values in both
    entities. Numeric metrics with the same period but different values are
    always conflicts (this is the prototype's contradiction detection logic).
    """
    conflicts: list[dict] = []
    for key, new_val in new_entity.fields.items():
        if key in ("created", "updated", "tags", "summary", "quarter", "period"):
            continue
        existing_val = existing.fields.get(key)
        if existing_val and new_val and str(existing_val).strip() != str(new_val).strip():
            # Skip if one is a substring of the other (enrichment, not conflict)
            if str(new_val) in str(existing_val) or str(existing_val) in str(new_val):
                continue
            conflicts.append({
                "field": key,
                "old_value": str(existing_val),
                "new_value": str(new_val),
                "entity": existing.name,
                "severity": "HIGH" if key in ("revenue", "eps", "net_income", "ticker") else "MEDIUM",
            })
    return conflicts


def _merge_fields(existing: Entity, new: Entity) -> dict[str, Any]:
    """Merge new entity's fields into existing. Existing values take precedence;
    new values fill gaps. Returns the merged field dict."""
    merged = dict(existing.fields)
    for key, val in new.fields.items():
        if key not in merged or not merged[key]:
            merged[key] = val
    # Combine sources (deduplicated)
    existing.sources.extend(s for s in new.sources if s not in existing.sources)
    # Combine aliases (deduplicated)
    for alias in new.aliases:
        if alias not in existing.aliases and alias.lower() != existing.name.lower():
            existing.aliases.append(alias)
    return merged


def fuse_batch(
    new_entities: list[Entity],
    existing_entities: list[Entity],
    alias_index: AliasIndex,
) -> tuple[list[Entity], list[FusionResult]]:
    """Fuse a batch of new entities against existing ones.

    Returns (entities_to_create, fusion_results) where fusion_results
    includes all merge/update/conflict decisions for logging.
    """
    to_create: list[Entity] = []
    results: list[FusionResult] = []
    # Work on a copy so merges don't affect the original list mid-iteration
    current_existing = list(existing_entities)

    for new_ent in new_entities:
        result = fuse_entity(new_ent, current_existing, alias_index)
        results.append(result)
        if result.action == "create_new":
            to_create.append(new_ent)
            current_existing.append(new_ent)  # available for subsequent matches
        elif result.action == "merge" and result.target is not None:
            result.target.fields.update(result.merged_fields)
        # update and flag_conflict don't modify the entity here —
        # the compiler applies them after human/LLM review

    return to_create, results
