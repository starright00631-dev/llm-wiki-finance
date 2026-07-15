"""Financial domain schema — 6 entity types with fields and relationships.

Extends the prototype's SCHEMA.md (summaries/entities/concepts) with a richer
typed model. The prototype's page types map onto these entities:
  wiki/summaries/*  → Event (earnings) + Metrics + Opinions
  wiki/entities/*   → Company
  wiki/concepts/*   → Industry / RiskFactor (cross-cutting themes)

This module is the single source of truth for entity structure. It loads
schema.yaml for human-editable config but also exposes Python dataclasses
for programmatic access and validation.

Zero external dependencies: YAML is parsed with a minimal stdlib loader
(see _load_yaml) so the core compilation engine stays dep-free.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ── Entity type identifiers ──────────────────────────────────────────────────

COMPANY = "company"
INDUSTRY = "industry"
METRIC = "metric"
EVENT = "event"
OPINION = "opinion"
RISK_FACTOR = "risk_factor"

ENTITY_TYPES = (COMPANY, INDUSTRY, METRIC, EVENT, OPINION, RISK_FACTOR)

# Confidence levels (mirrors AGENTS.md frontmatter convention)
CONFIDENCE_HIGH = "high"
CONFIDENCE_MEDIUM = "medium"
CONFIDENCE_LOW = "low"
CONFIDENCE_LEVELS = (CONFIDENCE_HIGH, CONFIDENCE_MEDIUM, CONFIDENCE_LOW)


# ── Dataclasses for typed entity access ──────────────────────────────────────

@dataclass
class Entity:
    """A typed financial entity extracted from raw sources.

    `kind` is one of ENTITY_TYPES. `fields` holds the type-specific payload.
    `sources` lists raw/ paths (Builder A's output) that contributed to this
    entity — provenance for the wiki article frontmatter.
    """
    kind: str
    name: str
    fields: dict[str, Any] = field(default_factory=dict)
    sources: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    confidence: str = CONFIDENCE_MEDIUM
    volatility: str = "warm"  # set by volatility.py

    @property
    def slug(self) -> str:
        """URL/wiki-safe slug: lowercase, hyphens, no special chars."""
        return _slugify(self.name)

    def to_frontmatter(self) -> dict[str, Any]:
        """Produce wiki article frontmatter (per INTEGRATION_CONTRACT_B)."""
        return {
            "title": self.name,
            "entity_type": self.kind,
            "sources": self.sources,
            "aliases": self.aliases,
            "confidence": self.confidence,
            "volatility": self.volatility,
            "created": self.fields.get("created", ""),
            "updated": self.fields.get("updated", ""),
            "tags": self.fields.get("tags", []),
            "summary": self.fields.get("summary", ""),
        }


@dataclass
class Relationship:
    """A typed edge between two entities.

    Mirrors graphify's edge schema (source/target/relation/confidence) but
    uses financial relation vocabulary from schema.yaml.
    """
    source: str   # entity slug or name
    target: str   # entity slug or name
    relation: str  # e.g. belongs_to, reports, affects
    confidence: str = "EXTRACTED"  # EXTRACTED | INFERRED | AMBIGUOUS
    source_file: str = ""


# ── Relationship vocabulary (from schema.yaml) ───────────────────────────────

RELATIONSHIPS = {
    COMPANY: {
        "belongs_to": INDUSTRY,
        "reports": METRIC,
        "participates_in": EVENT,
        "subject_of": OPINION,
        "exposed_to": RISK_FACTOR,
    },
    INDUSTRY: {
        "contains": COMPANY,
        "affected_by": EVENT,
        "exposes": RISK_FACTOR,
    },
    METRIC: {
        "reported_by": COMPANY,
        "derived_from": METRIC,
    },
    EVENT: {
        "affects": COMPANY,
        "occurs_in": INDUSTRY,
        "generates": OPINION,
    },
    OPINION: {
        "about": COMPANY,   # also METRIC
        "references": EVENT,
    },
    RISK_FACTOR: {
        "exposes": COMPANY,
        "affects": INDUSTRY,
        "mitigated_by": RISK_FACTOR,
    },
}

# Event subtypes
EVENT_TYPES = ("earnings", "ma", "regulatory", "product", "macro", "guidance")

# Risk categories
RISK_CATEGORIES = ("regulatory", "market", "operational", "financial", "esg", "supply_chain")


# ── Minimal YAML loader (stdlib only) ────────────────────────────────────────
# Handles the simple subset used by schema.yaml/aliases.yaml/agents.yaml:
# nested mappings, inline flow {key: val}, and dash lists. Avoids pulling in
# PyYAML to preserve the zero-dependency core. Falls back to PyYAML if the
# user has it installed and the file uses features we don't parse.

def _load_yaml(path: Path) -> dict:
    """Load a YAML file using a minimal stdlib parser.

    Tries PyYAML first if available (full fidelity), then falls back to a
    minimal hand-rolled parser for the subset we emit. This keeps the core
    zero-dep while allowing richer YAML if the user has PyYAML.
    """
    text = path.read_text(encoding="utf-8")
    try:
        import yaml  # type: ignore
        data = yaml.safe_load(text)
        return data if isinstance(data, dict) else {}
    except ImportError:
        pass
    return _parse_minimal_yaml(text)


def _parse_minimal_yaml(text: str) -> dict:
    """Parse the minimal YAML subset we emit: comments, key: value, nested
    via indentation, dash lists, and inline {key: value} flow mappings.

    Not a general YAML parser — only handles our config files' structure.
    """
    root: dict[str, Any] = {}
    # Stack of (indent_level, container_dict) for nested mappings
    stack: list[tuple[int, dict]] = [(-1, root)]
    current_list: list | None = None
    list_indent = -1

    for raw_line in text.splitlines():
        # Strip comments (but keep # inside quotes — simple heuristic)
        line = raw_line
        if "#" in line:
            # Only strip if # is not inside a quoted string
            hash_idx = line.find("#")
            if hash_idx == 0 or line[hash_idx - 1] != '"':
                line = line[:hash_idx]
        stripped = line.rstrip()
        if not stripped.strip():
            continue

        indent = len(stripped) - len(stripped.lstrip())
        content = stripped.lstrip()

        # Dash list item
        if content.startswith("- "):
            item = content[2:].strip()
            # Pop stack to the right level for this list
            while stack and stack[-1][0] >= indent:
                stack.pop()
            parent = stack[-1][1] if stack else root
            # Find the list key — the last key added to parent
            if current_list is None or indent != list_indent:
                # Start a new list: the last key in parent becomes the list
                current_list = []
                list_indent = indent
                # Attach to the most recent key
                if parent:
                    last_key = list(parent.keys())[-1] if parent else None
                    if last_key:
                        parent[last_key] = current_list
            val = _parse_scalar(item)
            current_list.append(val)
            continue

        # Key: value
        current_list = None
        if ":" in content:
            key, _, val = content.partition(":")
            key = key.strip()
            val = val.strip()

            # Pop stack to find the right parent
            while stack and stack[-1][0] >= indent:
                stack.pop()
            parent = stack[-1][1] if stack else root

            if val == "":
                # Nested mapping follows
                new_dict: dict[str, Any] = {}
                parent[key] = new_dict
                stack.append((indent, new_dict))
            else:
                parent[key] = _parse_scalar(val)

    return root


def _parse_scalar(val: str) -> Any:
    """Parse a scalar value: inline flow mapping, quoted string, int, bool, or raw str."""
    val = val.strip()
    if not val:
        return ""
    # Inline flow mapping {key: value, ...}
    if val.startswith("{") and val.endswith("}"):
        inner = val[1:-1]
        result: dict[str, Any] = {}
        for part in _split_flow(inner):
            part = part.strip()
            if ":" in part:
                k, _, v = part.partition(":")
                result[k.strip()] = _parse_scalar(v.strip())
        return result
    # Quoted string
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        return val[1:-1]
    # Boolean
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "none", "~"):
        return None
    # Integer
    try:
        return int(val)
    except ValueError:
        pass
    # Float
    try:
        return float(val)
    except ValueError:
        pass
    return val


def _split_flow(s: str) -> list[str]:
    """Split a flow-mapping body on commas, respecting nested braces."""
    parts: list[str] = []
    depth = 0
    start = 0
    for i, ch in enumerate(s):
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif ch == "," and depth == 0:
            parts.append(s[start:i])
            start = i + 1
    parts.append(s[start:])
    return parts


# ── Schema loader ────────────────────────────────────────────────────────────

_SCHEMA_CACHE: dict[str, Any] | None = None


def load_schema(config_dir: Path | None = None) -> dict[str, Any]:
    """Load and cache schema.yaml. Returns the parsed config dict."""
    global _SCHEMA_CACHE
    if _SCHEMA_CACHE is not None:
        return _SCHEMA_CACHE
    if config_dir is None:
        config_dir = Path(__file__).resolve().parent.parent / "config"
    schema_path = config_dir / "schema.yaml"
    if not schema_path.exists():
        # Fallback to hardcoded defaults if config missing
        _SCHEMA_CACHE = _default_schema()
    else:
        _SCHEMA_CACHE = _load_yaml(schema_path)
    return _SCHEMA_CACHE


def _default_schema() -> dict[str, Any]:
    """Hardcoded fallback matching schema.yaml — used if config is absent."""
    return {
        "version": 1,
        "entity_types": {
            et: {"fields": {}, "relationships": RELATIONSHIPS.get(et, {})}
            for et in ENTITY_TYPES
        },
        "volatility_defaults": {
            COMPANY: "cold", INDUSTRY: "cold", METRIC: "warm",
            EVENT: "hot", OPINION: "warm", RISK_FACTOR: "warm",
        },
    }


def get_entity_fields(entity_type: str) -> dict[str, Any]:
    """Return the field definitions for an entity type."""
    schema = load_schema()
    return schema.get("entity_types", {}).get(entity_type, {}).get("fields", {})


def get_relationships(entity_type: str) -> dict[str, str]:
    """Return the relationship definitions for an entity type."""
    schema = load_schema()
    return schema.get("entity_types", {}).get(entity_type, {}).get("relationships", {})


def get_volatility_default(entity_type: str) -> str:
    """Return the default volatility tier for an entity type."""
    schema = load_schema()
    return schema.get("volatility_defaults", {}).get(entity_type, "warm")


def validate_entity(entity: Entity) -> list[str]:
    """Validate an entity against the schema. Returns a list of error strings
    (empty if valid). Checks required fields and kind membership."""
    errors: list[str] = []
    if entity.kind not in ENTITY_TYPES:
        errors.append(f"Unknown entity type: {entity.kind!r} (expected one of {ENTITY_TYPES})")
        return errors
    fields_def = get_entity_fields(entity.kind)
    for fname, fdef in fields_def.items():
        if isinstance(fdef, dict) and fdef.get("required"):
            if fname not in entity.fields or not entity.fields[fname]:
                errors.append(f"Missing required field '{fname}' for {entity.kind} '{entity.name}'")
    if entity.confidence not in CONFIDENCE_LEVELS:
        errors.append(f"Invalid confidence '{entity.confidence}' (expected {CONFIDENCE_LEVELS})")
    return errors


# ── Helpers ──────────────────────────────────────────────────────────────────

_SLUG_RE = re.compile(r"[^\w\-]", re.UNICODE)


def _slugify(name: str) -> str:
    """Convert a name to a wiki-safe slug: lowercase, hyphens, no special chars.

    Preserves CJK characters (they pass \w with re.UNICODE) so Chinese entity
    names produce readable slugs.
    """
    s = name.strip().lower()
    s = _SLUG_RE.sub("-", s)
    s = re.sub(r"-+", "-", s).strip("-")
    return s or "unnamed"


def make_entity(kind: str, name: str, **fields: Any) -> Entity:
    """Convenience factory: create an Entity with defaults applied."""
    vol = get_volatility_default(kind)
    return Entity(
        kind=kind,
        name=name,
        fields=fields,
        volatility=vol,
    )
