# pipeline.py -- Orchestrator: run all applicable mechanical gates
#
# run_all_gates(wiki_path, raw_path, query_answer, log_path) -> AuditReport
#
# The pipeline reads wiki/raw files, parses frontmatter, extracts inputs
# (PDF path, verbatim quotes, cited sources, falsification field), and
# runs each gate whose required inputs are available.

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from . import (
    AuditReport,
    GateResult,
    parse_frontmatter,
    strip_frontmatter,
)
from .g1_sha256 import gate_pdf_sha256
from .g2_page_quote import gate_page_bounded_quote
from .pdf_text import PdfTextError, extract_pdf_pages
from .g3_number_coverage import gate_number_coverage
from .g4_no_placeholder import gate_no_placeholder
from .g5_cross_source import gate_cross_source_numeric
from .g6_falsification_numeric import gate_falsification_numeric
from .g7_query_citation import gate_query_citation_loop
from .g8_authority_non_launder import gate_authority_non_launder
from .g9_query_grounding import gate_query_answer_grounding
from .g10_log_hash import gate_log_hash_chain
from .g11_url_status import gate_url_status
from .g13_origin_domain import gate_origin_domain

_PAGE_RE = re.compile(r"page\s*:\s*(\d+)", re.IGNORECASE)


def _read_file(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _extract_page_number(quote: str) -> int | None:
    m = _PAGE_RE.search(quote)
    return int(m.group(1)) if m else None


def _resolve_source_paths(sources, wiki_path: str) -> list:
    if isinstance(sources, str):
        sources = [sources]
    if not isinstance(sources, list):
        return []
    wiki_p = Path(wiki_path)
    wiki_root = wiki_p.parent.parent.parent
    resolved = []
    for s in sources:
        if not s:
            continue
        p = Path(s)
        if p.is_absolute() and p.exists():
            resolved.append(str(p))
        else:
            resolved.append(str(wiki_root / s))
    return resolved


def _extract_log_entry_for_file(log_content: str) -> dict:
    """Parse fenced JSON blocks from log.md and return the best entry for G10.

    log.md is markdown with embedded `````json````` blocks (one per log entry).
    Each entry may carry a ``file_sha256`` field (the SHA256 of a referenced
    file recorded at ingest time). G10 verifies that field against the current
    file bytes.

    Returns the LAST entry that has a ``file_sha256`` field (most recent ingest
    of the file). Falls back to the last entry if none have ``file_sha256``
    (G10 will then report "no sha256 field" - by design). Returns ``{}`` if no
    JSON blocks can be parsed.
    """
    entries: list[dict] = []
    block_re = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)
    for m in block_re.finditer(log_content):
        try:
            parsed = json.loads(m.group(1))
            if isinstance(parsed, dict):
                entries.append(parsed)
        except (json.JSONDecodeError, ValueError):
            continue
    if not entries:
        return {}
    for entry in reversed(entries):
        if entry.get("file_sha256"):
            return {"sha256": entry["file_sha256"]}
    return entries[-1]


def _read_sha256_from_log(log_path: str, raw_path: str) -> str | None:
    """Read the expected ``file_sha256`` for ``raw_path`` from log.md.

    log.md contains fenced `````json````` blocks (one per log entry). Each
    ingest entry may carry a ``file_sha256`` field recording the SHA256 of the
    ingested file's bytes. G1 uses this field to verify the PDF has not been
    swapped since ingest.

    Matching strategy (in order):
      1. An explicit ``raw_path`` field on the entry that matches ``raw_path``
         (forward-compatible with future log formats).
      2. The basename of ``raw_path`` appears in the entry's ``description``
         field (the legacy format — descriptions look like
         ``"摄入 PDF: <basename>.md"``).

    Returns the ``file_sha256`` of the most recent matching entry. Returns
    ``None`` if log.md is unreadable, has no JSON blocks, has no matching
    entry, or the matching entry has no ``file_sha256`` field. When ``None``
    is returned, G1 still runs in introspection mode (computes the hash
    without verifying).
    """
    try:
        log_content = Path(log_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    block_re = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)
    entries: list[dict] = []
    for m in block_re.finditer(log_content):
        try:
            parsed = json.loads(m.group(1))
            if isinstance(parsed, dict):
                entries.append(parsed)
        except (json.JSONDecodeError, ValueError):
            continue

    if not entries:
        return None

    raw_basename = Path(raw_path).name
    matching: list[dict] = []
    for entry in entries:
        entry_raw_path = entry.get("raw_path")
        if entry_raw_path and (
            entry_raw_path == raw_path
            or Path(entry_raw_path).name == raw_basename
        ):
            matching.append(entry)
            continue
        description = entry.get("description") or ""
        if raw_basename and raw_basename in description:
            matching.append(entry)

    for entry in reversed(matching):
        file_sha = entry.get("file_sha256")
        if file_sha:
            return file_sha
    return None


def _add_result(report: AuditReport, result) -> None:
    report.gates.append(dict(
        gate_name=result.gate_name,
        passed=result.passed,
        message=result.message,
        severity=result.defect.severity if result.defect else "",
    ))
    report.total_gates += 1
    if result.passed:
        report.passed += 1
    else:
        report.failed += 1
    if result.defect:
        report.defects.append(result.defect)


def run_all_gates(
    wiki_path: str,
    raw_path: str,
    query_answer: str | None = None,
    log_path: str | None = None,
    llm_citations: list | None = None,
) -> AuditReport:
    """Run all applicable mechanical gates and return an AuditReport.

    ``llm_citations`` is an optional list of citation dicts (each with at
    least ``cited_string`` and ``wiki_path``) produced by the LLM query
    pipeline. When provided alongside ``query_answer``, G7 verifies each
    real citation instead of the legacy ``raw_content[:200]`` stub.
    """
    report = AuditReport()

    wiki_content = _read_file(wiki_path)
    raw_content = _read_file(raw_path)

    wiki_fm = parse_frontmatter(wiki_content)
    wiki_body = strip_frontmatter(wiki_content)
    raw_fm = parse_frontmatter(raw_content)

    raw_p = Path(raw_path)
    pdf_path = str(raw_p.with_suffix(".pdf"))

    cited_raw_paths = _resolve_source_paths(
        wiki_fm.get("sources", []), wiki_path
    )

    verbatim_quotes = wiki_fm.get("verbatim_quotes", [])
    if isinstance(verbatim_quotes, str):
        verbatim_quotes = [verbatim_quotes]

    # G4: no placeholder
    _add_result(report, gate_no_placeholder(wiki_body))

    # G8: authority non-laundering
    _add_result(report, gate_authority_non_launder(wiki_fm, raw_fm))

    # G3: number coverage
    if verbatim_quotes:
        _add_result(report, gate_number_coverage(wiki_body, verbatim_quotes))
    else:
        _add_result(report, gate_number_coverage(wiki_body, [raw_content]))

    # G5: cross-source numeric
    if cited_raw_paths:
        _add_result(report, gate_cross_source_numeric(wiki_body, cited_raw_paths))
    else:
        _add_result(report, gate_cross_source_numeric(wiki_body, [raw_path]))

    # G6: falsification numeric
    falsification = wiki_fm.get("falsification", "")
    if falsification:
        _add_result(report, gate_falsification_numeric(falsification))

    # PDF and Markdown have independent hashes. G10 checks the raw Markdown.
    if Path(pdf_path).exists():
        expected_sha256 = (
            raw_fm.get("pdf_sha256") or (_read_sha256_from_log(log_path, pdf_path) if log_path else None)
        )
        _add_result(
            report,
            gate_pdf_sha256(pdf_path, expected_sha256=expected_sha256),
        )

    # G2: page-bounded quote — check ALL verbatim quotes with page numbers,
    # not just the first. The original `break` after the first match allowed
    # fabricated quotes on later pages to pass unaudited.
    if Path(pdf_path).exists() and verbatim_quotes:
        try:
            pages = extract_pdf_pages(pdf_path)
        except PdfTextError:
            pages = []
        for q in verbatim_quotes:
            page = _extract_page_number(q)
            if page is not None:
                _add_result(report, gate_page_bounded_quote(q, page, pdf_path, pages=pages))

    # G7: query citation closed-loop. Use REAL citations from the LLM result
    # when available; the legacy ``raw_content[:200]`` stub trivially passed
    # the length and mtime checks (it was a self-injected citation, the very
    # exploit G7 is meant to close). When no citations are provided, G7 is a
    # no-op (marked skipped/pass so it does not false-positive in ingest mode).
    if query_answer:
        real_citations = llm_citations or []
        if real_citations:
            query_time = datetime.now(timezone.utc).isoformat()
            for cite in real_citations:
                if not isinstance(cite, dict):
                    continue
                cited_string = cite.get("cited_string", "") or ""
                cited_file = cite.get("wiki_path", raw_path) or raw_path
                _add_result(
                    report,
                    gate_query_citation_loop(cited_string, cited_file, query_time),
                )
        else:
            _add_result(
                report,
                GateResult(
                    gate_name="G7_query_citation_loop",
                    passed=True,
                    message="Skipped: no citations provided (ingest mode)",
                ),
            )

    # G9: query answer grounding
    if query_answer:
        _add_result(
            report,
            gate_query_answer_grounding(query_answer, [wiki_path]),
        )

    # G10: log hash chain
    # log.md contains markdown + fenced JSON blocks (one per entry). We parse
    # the JSON blocks and find the most recent entry with a ``file_sha256``
    # field — that field records the SHA256 of the referenced file at ingest
    # time, which G10 verifies against the current file bytes.
    if log_path and Path(log_path).exists():
        log_content = _read_file(log_path)
        log_entry = _extract_log_entry_for_file(log_content)
        _add_result(report, gate_log_hash_chain(log_entry, raw_path))

    # G11: URL status check (closes E1: source_url must be HTTP-200 fetchable)
    source_url = wiki_fm.get("source_url") or raw_fm.get("source_url") or ""
    if source_url:
        _add_result(report, gate_url_status(source_url))

    # G13: origin-domain proof (closes E4/N6: origin must match source_url domain)
    origin = wiki_fm.get("origin") or raw_fm.get("origin") or ""
    if origin and source_url:
        _add_result(report, gate_origin_domain(origin, source_url))

    return report


# ── Verdict derivation ─────────────────────────────────────────────────────
#
# Closes the inconsistency between ticker_brief._derive_verdict (count-based
# threshold: failed >= 3 -> contradicted) and four_pass._compute_verdict
# (gate-name criticality: G2/G7 FATAL -> contradicted). The two could
# disagree: e.g. 2 non-critical failures → "weakened" in count-based but
# "weakened" in criticality-based; but a single G2 FATAL → "weakened" in
# count-based (failed=1) yet "contradicted" in criticality-based.
#
# Gate-name criticality is the correct semantics: a single fabricated quote
# (G2 FATAL) or self-injected citation (G7 FATAL) contradicts the audit
# regardless of how many other gates passed. This function aligns the
# per-file verdict with four_pass._compute_verdict so all callers converge
# on the same verdict for the same defect pattern.

_CRITICAL_GATE_NAMES = {"G2_page_bounded_quote", "G7_query_citation_loop"}


def derive_verdict_from_report(report) -> str:
    """Derive a per-file verdict from an ``AuditReport`` using gate-name
    criticality (matching ``four_pass._compute_verdict``).

    Returns one of ``"supported"``, ``"weakened"``, ``"contradicted"``,
    ``"unresolved"``:

      - ``total_gates == 0`` -> ``"unresolved"``  (no gates could run)
      - ``failed == 0``      -> ``"supported"``   (all gates pass clean)
      - any G2/G7 FATAL      -> ``"contradicted"`` (fabrication / self-injection)
      - non-critical failures:
          - ``failed <= 2``  -> ``"weakened"``
          - ``failed >= 3``  -> ``"contradicted"``
    """
    total = int(getattr(report, "total_gates", 0) or 0)
    failed = int(getattr(report, "failed", 0) or 0)
    if total == 0:
        return "unresolved"
    if failed == 0:
        return "supported"
    # Critical gate failures (G2/G7 FATAL) → contradicted, regardless of count
    for defect in getattr(report, "defects", []) or []:
        gate_name = getattr(defect, "gate_name", "") or ""
        severity = getattr(defect, "severity", "") or ""
        if gate_name in _CRITICAL_GATE_NAMES and severity == "FATAL":
            return "contradicted"
    # Non-critical failures: weakened for small counts, contradicted for large
    if failed <= 2:
        return "weakened"
    return "contradicted"
