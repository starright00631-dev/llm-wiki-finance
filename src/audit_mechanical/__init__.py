# audit_mechanical — 10 mechanical audit gates for the ICM-Marcus build (Loop 8)
#
# Each gate is a pure, side-effect-free function that returns a GateResult.
# FATAL defects block the pipeline; WARN defects log but do not block.
#
# The gates close the self-attestation exploits catalogued in Loop 6a/6c:
#   G1  PDF-bytes SHA256            — stub-ingest fakeable hash
#   G2  Page-bounded verbatim quote — cherry-pick from disclaimer; CJK width
#   G3  Number-coverage in wiki     — body fabrication
#   G4  CJK-aware no-placeholder    — Chinese bypass
#   G5  Cross-source numeric cite   — lazy same-citation
#   G6  Tier-3 falsification numeric— vague "若业绩不佳"
#   G7  Query citation closed-loop  — self-referential loop
#   G8  Authority non-laundering    — compliance_agent.py:713 exploit
#   G9  Query answer grounding      — query answer fabrication
#   G10 Log hash chain              — log tampering
#
# Zero-dep design: stdlib only (urllib, hashlib, re, unicodedata, subprocess,
# pathlib, dataclasses, json, os, datetime). No PyYAML, no requests.
#
# Run tests:  python -m unittest src.tests.test_audit_mechanical -v

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional


# ── Dataclasses ─────────────────────────────────────────────────────────────


@dataclass
class GateDefect:
    """A single defect found by a gate."""

    gate_name: str
    severity: str  # "FATAL" | "WARN"
    message: str
    file_path: str = ""


@dataclass
class GateResult:
    """Result of running one gate. ``defect`` is set when ``passed`` is False."""

    gate_name: str
    passed: bool
    message: str = ""
    defect: Optional[GateDefect] = None


@dataclass
class AuditReport:
    """Aggregated report across all gates run by ``run_all_gates``."""

    total_gates: int = 0
    passed: int = 0
    failed: int = 0
    defects: list = field(default_factory=list)
    gates: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.failed == 0


# ── Result helpers ──────────────────────────────────────────────────────────


def pass_result(gate_name: str, message: str = "") -> GateResult:
    """Build a passing GateResult."""
    return GateResult(gate_name=gate_name, passed=True, message=message)


def fatal_result(
    gate_name: str, message: str, file_path: str = ""
) -> GateResult:
    """Build a FATAL GateResult with an attached GateDefect."""
    return GateResult(
        gate_name=gate_name,
        passed=False,
        message=message,
        defect=GateDefect(
            gate_name=gate_name,
            severity="FATAL",
            message=message,
            file_path=file_path,
        ),
    )


def warn_result(
    gate_name: str, message: str, file_path: str = ""
) -> GateResult:
    """Build a WARN GateResult with an attached GateDefect (does not block)."""
    return GateResult(
        gate_name=gate_name,
        passed=True,  # WARN does not block
        message=message,
        defect=GateDefect(
            gate_name=gate_name,
            severity="WARN",
            message=message,
            file_path=file_path,
        ),
    )


# ── Frontmatter helpers (stdlib-only, mirrors compliance_agent.py:740) ──────


def strip_frontmatter(content: str) -> str:
    """Remove the leading ``---\\n...\\n---`` YAML block; return the body.

    If no frontmatter is present, return ``content`` unchanged.
    """
    if not content.startswith("---"):
        return content
    end = content.find("\n---", 3)
    if end == -1:
        return content
    # Skip past the closing "---" and the trailing newline
    return content[end + 4 :]


def parse_frontmatter(content: str) -> dict:
    """Parse the leading YAML frontmatter into a flat dict.

    Handles ``key: value`` scalars and ``key:\\n  - item`` lists.
    Inline list shorthand ``key: [a, b]`` is also supported.
    Quotes around values are stripped. This is a deliberately minimal parser —
    no PyYAML dependency.
    """
    if not content.startswith("---"):
        return {}
    end = content.find("\n---", 3)
    if end == -1:
        return {}
    block = content[3:end]
    result: dict = {}
    current_key: Optional[str] = None
    for line in block.splitlines():
        if not line.strip() or line.strip().startswith("#"):
            continue
        # List item under the current key
        if line.lstrip().startswith("- ") and current_key is not None:
            val = line.lstrip()[2:].strip().strip('"').strip("'")
            if isinstance(result.get(current_key), list):
                result[current_key].append(val)
            else:
                result[current_key] = [val]
            continue
        # key: value (scalar or inline list)
        if ":" in line and not line.startswith(" "):
            key, _, value = line.partition(":")
            key = key.strip()
            value = value.strip()
            if value.startswith("[") and value.endswith("]"):
                inner = value[1:-1]
                items = [
                    v.strip().strip('"').strip("'")
                    for v in inner.split(",")
                    if v.strip()
                ]
                result[key] = items
                current_key = key
            elif value:
                result[key] = value.strip('"').strip("'")
                current_key = key
            else:
                # Empty value — start collecting a list
                result[key] = []
                current_key = key
    return result


def extract_frontmatter_value(content: str, key: str) -> Optional[str]:
    """Pull a single ``key: value`` scalar from the frontmatter block.

    Mirrors ``compliance_agent._extract_frontmatter_value`` (line 740).
    Returns None if not found.
    """
    if not content.startswith("---"):
        return None
    end = content.find("\n---", 3)
    if end == -1:
        return None
    block = content[3:end]
    pattern = re.compile(rf"^{re.escape(key)}:\s*(.+)$", re.MULTILINE)
    m = pattern.search(block)
    return m.group(1).strip().strip('"').strip("'") if m else None


# ── Number extraction helper (shared by G3, G5, G9) ─────────────────────────

_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?%?")


def extract_numbers(text: str) -> set:
    """Return the set of numeric tokens in ``text``.

    Matches ``42``, ``3.14``, ``5%``, ``100.5%``. Used by G3/G5/G9 to
    verify every number in the wiki/answer body is backed by a source.
    """
    return set(_NUMBER_RE.findall(text))


# ── Metadata stripping helper (shared by G3, G5) ────────────────────────────
#
# Wiki bodies rendered by wiki_concepts_renderer.py contain structural
# metadata that is NOT a numeric claim but DOES contain digits:
#   - `## See Also` section: subject slugs (e.g. `xuguang-electronics-600353`)
#   - `## Sources` section: file paths with embedded dates (`2026-05-21`)
#   - `page N` markers in NumericClaim rendering (`page 3`, `page 4`)
#   - inline stock codes in titles (`旭光电子 (600353)`)
# G3/G5 must strip these before extracting numbers, otherwise they
# false-positive FATAL on valid input (the metadata numbers are not in
# any cited quote/raw file).

_METADATA_HEADING_RE = re.compile(
    r"^##\s+(?:See Also|Sources)\s*$",
    re.MULTILINE,
)
_PAGE_MARKER_RE = re.compile(r"page\s+\d+", re.IGNORECASE)
_STOCK_CODE_RE = re.compile(r"\(\d{6}\)")
_RAW_PATH_LINE_RE = re.compile(
    r"^\s*[-*]?\s*.*raw/(?:papers|articles|notes|repos|data)/.*$",
    re.MULTILINE,
)


def strip_metadata(text: str) -> str:
    """Strip structural metadata from a wiki body before number extraction.

    Removes content that contains digits but is NOT a numeric claim:
      - The ``## See Also`` and ``## Sources`` sections (navigation links
        + file paths with embedded dates like ``2026-05-21``)
      - ``page N`` markers (page references in NumericClaim rendering)
      - Inline stock codes like ``(600353)`` in titles/subjects
      - Lines containing ``raw/`` file paths (which embed dates)

    Frontmatter should already be stripped by the caller via
    ``strip_frontmatter``. This helper operates on the body only.
    """
    m = _METADATA_HEADING_RE.search(text)
    if m:
        text = text[: m.start()]
    text = _PAGE_MARKER_RE.sub("", text)
    text = _STOCK_CODE_RE.sub("", text)
    text = _RAW_PATH_LINE_RE.sub("", text)
    return text


# ── NFC + whitespace normalization (shared by G2, G5) ───────────────────────


def normalize_text(text: str) -> str:
    """NFC-normalize and collapse all whitespace runs to single spaces.

    This handles full-width/half-width CJK punctuation divergence (G2 exploit)
    and multi-line/multi-space formatting differences between the quote and
    the PDF page text.
    """
    import unicodedata

    nfc = unicodedata.normalize("NFC", text)
    return re.sub(r"\s+", " ", nfc).strip()


# ── Lazy import of run_all_gates to avoid circular imports ─────────────────
# pipeline.py imports the dataclasses/helpers above; we import run_all_gates
# at the bottom so that ``from audit_mechanical import run_all_gates`` works.

from .pipeline import run_all_gates  # noqa: E402, F401
from .g11_url_status import gate_url_status  # noqa: E402, F401
from .g13_origin_domain import (  # noqa: E402, F401
    ORIGIN_DOMAIN_MAP,
    gate_origin_domain,
)

__all__ = [
    "GateResult",
    "GateDefect",
    "AuditReport",
    "pass_result",
    "fatal_result",
    "warn_result",
    "strip_frontmatter",
    "parse_frontmatter",
    "extract_frontmatter_value",
    "extract_numbers",
    "strip_metadata",
    "normalize_text",
    "run_all_gates",
    "gate_url_status",
    "gate_origin_domain",
    "ORIGIN_DOMAIN_MAP",
]
