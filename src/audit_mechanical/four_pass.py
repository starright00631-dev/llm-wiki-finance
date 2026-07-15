"""four_pass.py — Proposal-aligned 4-pass audit skeleton.

The proposal defines a 4-pass audit:
  Pass 1: Content scan (librarian) — 12 mechanical gates sit HERE
  Pass 2: Dependency & drift detection
  Pass 3: Truth upgrade (re-fetch sources, adversarial verification)
  Pass 4: Session provenance

Verdicts: supported / weakened / contradicted / unresolved

Proposal references (llm-wiki-finance-proposal.html):
  - Line 604/763: "四遍审计：第一遍 Wiki 内容扫描（图书管理员），
    第二遍输出依赖与漂移检测，第三遍真相升级（重新获取来源，运行对抗性验证），
    第四遍会话溯源"
  - Line 1172: "审计四遍流程 + 判决机制（supported/weakened/contradicted/unresolved）"

The existing 12 mechanical gates (G1-G13, skipping G12) sit INSIDE Pass 1.
Passes 2, 3, 4 wrap the broader proposal concerns:
  - Pass 2: wiki↔raw dependency integrity + content drift since last compile
  - Pass 3: re-fetch sources + adversarial verification (network-bound, off by default)
  - Pass 4: log.md SHA256 hash-chain integrity (session provenance)

Verdict logic:
  - SUPPORTED: every run pass passed clean with no defects
  - WEAKENED: warnings present, no critical (FATAL) contradictions
  - CONTRADICTED: critical contradictions (G2/G7 fail, broken hash chain,
    raw drift, dangling source)
  - UNRESOLVED: Pass 1 skipped or no passes ran
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from . import parse_frontmatter
from .pipeline import run_all_gates
from .log_chain import verify_chain, read_entries


# Gate names whose FATAL failure counts as a contradiction (not just weakness).
# G2: page-bounded verbatim quote — fabrication of cited text.
# G7: query citation closed-loop — self-referential / self-injected citation.
_CRITICAL_GATE_NAMES = {"G2_page_bounded_quote", "G7_query_citation_loop"}

# Defect types from Pass 2/4 that count as contradictions.
_CRITICAL_DEFECT_TYPES = {
    "broken_hash_chain",
    "raw_drift",
    "dangling_source",
    "orphan_wiki_article",
}


class Verdict(str, Enum):
    SUPPORTED = "supported"
    WEAKENED = "weakened"
    CONTRADICTED = "contradicted"
    UNRESOLVED = "unresolved"


@dataclass
class PassResult:
    """Result of one audit pass."""
    pass_name: str
    passed: bool
    findings: list[dict] = field(default_factory=list)
    defects: list[dict] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)


@dataclass
class AuditReport:
    """Full 4-pass audit report."""
    verdict: Verdict
    passes: list[PassResult]
    overall_confidence: str  # high/medium/low
    summary: str


def run_four_pass_audit(
    wiki_path: str,
    raw_path: str,
    log_path: str | None = None,
    query_answer: str | None = None,
    run_pass_1: bool = True,
    run_pass_2: bool = True,
    run_pass_3: bool = False,  # Disabled by default (requires network)
    run_pass_4: bool = True,
) -> AuditReport:
    """Run the 4-pass audit.

    Pass 1 (content scan / librarian): runs the 12 mechanical gates.
    Pass 2 (dependency drift): checks wiki/raw dependency integrity.
    Pass 3 (truth upgrade): re-fetches sources, adversarial verification.
    Pass 4 (session provenance): verifies log.md hash chain.
    """
    passes: list[PassResult] = []

    if run_pass_1:
        passes.append(
            _pass1_content_scan(wiki_path, raw_path, query_answer, log_path)
        )
    if run_pass_2:
        passes.append(_pass2_dependency_drift(wiki_path, raw_path))
    if run_pass_3:
        passes.append(_pass3_truth_upgrade(wiki_path, raw_path))
    if run_pass_4:
        passes.append(_pass4_session_provenance(log_path))

    verdict = _compute_verdict(passes)
    overall_confidence = _compute_confidence(passes)
    summary = _build_summary(passes, verdict)

    return AuditReport(
        verdict=verdict,
        passes=passes,
        overall_confidence=overall_confidence,
        summary=summary,
    )


# ── Pass 1: Content scan (librarian) ───────────────────────────────────────


def _pass1_content_scan(
    wiki_path: str,
    raw_path: str,
    query_answer: str | None,
    log_path: str | None,
) -> PassResult:
    """Pass 1: Content scan (librarian). Runs the 12 mechanical gates.

    Wraps ``run_all_gates`` from pipeline.py. The 12-gate AuditReport is
    translated into a PassResult: FATAL gate failures become defects,
    WARN defects are preserved, and the pass passes when no FATAL defects
    occur.
    """
    report = run_all_gates(
        wiki_path=wiki_path,
        raw_path=raw_path,
        query_answer=query_answer,
        log_path=log_path,
    )

    findings: list[dict] = []
    defects: list[dict] = []
    for d in report.defects:
        entry = {
            "gate_name": d.gate_name,
            "severity": d.severity,
            "message": d.message,
            "file_path": d.file_path,
            "type": "gate_failure",
        }
        defects.append(entry)
        if d.severity == "FATAL":
            findings.append({"type": "fatal_gate_failure", **entry})

    return PassResult(
        pass_name="content_scan",
        passed=report.failed == 0,
        findings=findings,
        defects=defects,
        metadata={
            "total_gates": report.total_gates,
            "passed": report.passed,
            "failed": report.failed,
        },
    )


# ── Pass 2: Dependency & drift detection ───────────────────────────────────


def _topic_wiki_root(wiki_path: str) -> Path:
    """Derive the topic wiki root from a wiki concept file path.

    ``wiki_path`` is ``<topic_wiki>/wiki/concepts/<article>.md``, so the
    topic wiki root is three ``.parent`` calls up. Mirrors the convention
    in ``pipeline._resolve_source_paths``.
    """
    return Path(wiki_path).parent.parent.parent


def _resolve_source_path(src: str, topic_wiki: Path) -> Path:
    """Resolve a source path relative to the topic wiki root (or absolute)."""
    p = Path(src)
    if p.is_absolute():
        return p
    return topic_wiki / p


def _pass2_dependency_drift(wiki_path: str, raw_path: str) -> PassResult:
    """Pass 2: Dependency & drift detection.

    Checks:
    - Wiki article cites raw sources that still exist (dangling source)
    - Orphan wiki articles (no sources, or all sources missing)
    - Orphan raw files (not cited by any wiki article in the same topic)
    - Frontmatter ``sources:`` field resolves correctly
    - Content drift: raw file SHA256 matches the hash registered in
      ``.compiled.json`` at compile time
    """
    findings: list[dict] = []
    defects: list[dict] = []

    wiki_p = Path(wiki_path)
    raw_p = Path(raw_path)
    topic_wiki = _topic_wiki_root(wiki_path)

    # --- 1. Read wiki article frontmatter sources: ---
    try:
        wiki_text = wiki_p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        defects.append({
            "type": "wiki_unreadable",
            "severity": "FATAL",
            "message": f"Wiki article not readable: {wiki_path}",
            "file_path": str(wiki_path),
        })
        return PassResult(
            pass_name="dependency_drift",
            passed=False,
            findings=findings,
            defects=defects,
            metadata={"wiki_path": str(wiki_path)},
        )

    wiki_fm = parse_frontmatter(wiki_text)
    sources = wiki_fm.get("sources", [])
    if isinstance(sources, str):
        sources = [sources]
    if not isinstance(sources, list):
        sources = []
    sources = [s for s in sources if s]

    # --- 2. Verify each source resolves to an existing file ---
    missing_sources: list[str] = []
    for src in sources:
        resolved = _resolve_source_path(src, topic_wiki)
        if not resolved.exists():
            missing_sources.append(src)
            defects.append({
                "type": "dangling_source",
                "severity": "FATAL",
                "message": f"Wiki source does not resolve: {src}",
                "file_path": str(resolved),
            })

    # --- 3. Orphan wiki article check ---
    if not sources:
        defects.append({
            "type": "orphan_wiki_article",
            "severity": "WARN",
            "message": (
                f"Wiki article cites no sources: {wiki_p.name}"
            ),
            "file_path": str(wiki_path),
        })
    elif len(missing_sources) == len(sources):
        # All sources missing — treat as orphan (FATAL)
        defects.append({
            "type": "orphan_wiki_article",
            "severity": "FATAL",
            "message": (
                f"All cited sources missing for {wiki_p.name}: "
                f"{missing_sources}"
            ),
            "file_path": str(wiki_path),
        })

    # --- 4. Orphan raw file check (within the same topic) ---
    # Scan all wiki articles in the topic and collect cited raw paths.
    cited_raw_paths: set[str] = set()
    concepts_dir = topic_wiki / "wiki" / "concepts"
    if concepts_dir.exists():
        for md_file in concepts_dir.glob("*.md"):
            if md_file.name == "_index.md":
                continue
            try:
                text = md_file.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            fm = parse_frontmatter(text)
            fm_sources = fm.get("sources", [])
            if isinstance(fm_sources, str):
                fm_sources = [fm_sources]
            if isinstance(fm_sources, list):
                for s in fm_sources:
                    if not s:
                        continue
                    resolved = _resolve_source_path(s, topic_wiki)
                    try:
                        cited_raw_paths.add(str(resolved.resolve()))
                    except OSError:
                        cited_raw_paths.add(str(resolved))

    # Check the audited raw file
    try:
        raw_in_topic = raw_p.resolve().is_relative_to(topic_wiki.resolve())
    except (AttributeError, OSError):
        # Python < 3.9 fallback
        try:
            raw_in_topic = str(raw_p.resolve()).startswith(
                str(topic_wiki.resolve())
            )
        except OSError:
            raw_in_topic = False

    if raw_in_topic:
        try:
            raw_resolved = str(raw_p.resolve())
        except OSError:
            raw_resolved = str(raw_p)
        if raw_resolved not in cited_raw_paths:
            defects.append({
                "type": "orphan_raw_file",
                "severity": "WARN",
                "message": (
                    f"Raw file not cited by any wiki article: {raw_p.name}"
                ),
                "file_path": str(raw_path),
            })

    # --- 5. SHA256 drift detection via .compiled.json ---
    registry_path = topic_wiki / ".compiled.json"
    registry_exists = registry_path.exists()
    if registry_exists:
        try:
            registry = json.loads(
                registry_path.read_text(encoding="utf-8")
            )
        except (json.JSONDecodeError, OSError):
            registry = {}
        compiled_sources = registry.get("compiled_sources", {})

        # Build a raw_path -> hash_key lookup
        path_to_key: dict[str, str] = {}
        for hash_key, entry in compiled_sources.items():
            if isinstance(entry, dict):
                rel_path = entry.get("raw_path", "")
                if rel_path:
                    path_to_key[rel_path] = hash_key

        # Check the audited raw file for drift
        try:
            raw_rel = raw_p.relative_to(topic_wiki).as_posix()
        except ValueError:
            raw_rel = ""

        if raw_rel and raw_rel in path_to_key:
            registered_hash = path_to_key[raw_rel]
            try:
                current_hash = hashlib.sha256(
                    raw_p.read_bytes()
                ).hexdigest()[:16]
            except OSError:
                current_hash = ""
            if current_hash and current_hash != registered_hash:
                defects.append({
                    "type": "raw_drift",
                    "severity": "FATAL",
                    "message": (
                        f"Raw file changed since last compile: "
                        f"{raw_p.name} "
                        f"(registered={registered_hash}, "
                        f"current={current_hash})"
                    ),
                    "file_path": str(raw_path),
                })
                findings.append({
                    "type": "raw_drift",
                    "raw_path": str(raw_path),
                    "registered_hash": registered_hash,
                    "current_hash": current_hash,
                })

    passed = not any(d.get("severity") == "FATAL" for d in defects)
    return PassResult(
        pass_name="dependency_drift",
        passed=passed,
        findings=findings,
        defects=defects,
        metadata={
            "sources_count": len(sources),
            "missing_sources_count": len(missing_sources),
            "registry_exists": registry_exists,
        },
    )


# ── Pass 3: Truth upgrade (disabled by default) ────────────────────────────


def _pass3_truth_upgrade(wiki_path: str, raw_path: str) -> PassResult:
    """Pass 3: Truth upgrade.

    Re-fetches source URLs, runs adversarial verification.
    Disabled by default (requires network access), which violates project
    constraints. The stub returns a WARN so the verdict reflects
    "corroborated mechanically but not adversarially verified".
    """
    return PassResult(
        pass_name="truth_upgrade",
        passed=False,
        findings=[],
        defects=[{
            "type": "pass_disabled",
            "severity": "WARN",
            "message": (
                "Pass 3 (truth upgrade) disabled — requires network access"
            ),
            "file_path": "",
        }],
        metadata={"enabled": False, "reason": "requires_network"},
    )


# ── Pass 4: Session provenance ─────────────────────────────────────────────


def _pass4_session_provenance(log_path: str | None) -> PassResult:
    """Pass 4: Session provenance.

    Verifies the log.md SHA256 hash chain is intact by calling
    ``verify_chain`` from log_chain.py. A broken chain indicates log
    tampering (a FATAL contradiction).
    """
    findings: list[dict] = []
    defects: list[dict] = []

    if not log_path:
        defects.append({
            "type": "missing_log_path",
            "severity": "WARN",
            "message": (
                "log_path not provided; cannot verify session provenance"
            ),
            "file_path": "",
        })
        return PassResult(
            pass_name="session_provenance",
            passed=False,
            findings=findings,
            defects=defects,
            metadata={"log_path": None},
        )

    log_p = Path(log_path)
    if not log_p.exists():
        defects.append({
            "type": "missing_log_file",
            "severity": "WARN",
            "message": f"log.md does not exist: {log_path}",
            "file_path": str(log_path),
        })
        return PassResult(
            pass_name="session_provenance",
            passed=False,
            findings=findings,
            defects=defects,
            metadata={"log_path": str(log_path), "exists": False},
        )

    chain_ok = verify_chain(log_p)
    if not chain_ok:
        defects.append({
            "type": "broken_hash_chain",
            "severity": "FATAL",
            "message": (
                "log.md SHA256 hash chain broken — tamper detected"
            ),
            "file_path": str(log_path),
        })
        findings.append({"type": "broken_hash_chain"})
    else:
        findings.append({"type": "chain_intact"})

    # Session provenance requires at least one entry
    entries = read_entries(log_p)
    if not entries:
        defects.append({
            "type": "empty_log",
            "severity": "WARN",
            "message": "log.md has no parseable entries",
            "file_path": str(log_path),
        })

    passed = not any(d.get("severity") == "FATAL" for d in defects)
    return PassResult(
        pass_name="session_provenance",
        passed=passed,
        findings=findings,
        defects=defects,
        metadata={
            "log_path": str(log_path),
            "entry_count": len(entries),
            "chain_intact": chain_ok,
        },
    )


# ── Verdict / confidence / summary ─────────────────────────────────────────


def _compute_verdict(passes: list[PassResult]) -> Verdict:
    """Compute overall verdict from pass results.

    - SUPPORTED: all run passes passed, no defects
    - WEAKENED: warnings present, no critical (FATAL) contradictions
    - CONTRADICTED: any pass found critical contradictions
      (G2 fail, G7 fail, hash chain broken, raw drift, dangling source)
    - UNRESOLVED: Pass 1 skipped or no passes ran
    """
    if not passes:
        return Verdict.UNRESOLVED

    pass_names = {p.pass_name for p in passes}
    # Pass 1 (content scan) is required for a meaningful verdict.
    if "content_scan" not in pass_names:
        return Verdict.UNRESOLVED

    # Detect critical contradictions
    has_contradiction = False
    for p in passes:
        for d in p.defects:
            if d.get("severity") != "FATAL":
                continue
            gate_name = d.get("gate_name", "")
            if gate_name in _CRITICAL_GATE_NAMES:
                has_contradiction = True
            dtype = d.get("type", "")
            if dtype in _CRITICAL_DEFECT_TYPES:
                has_contradiction = True

    if has_contradiction:
        return Verdict.CONTRADICTED

    # All run passes passed clean with no defects → SUPPORTED
    all_passed_clean = all(p.passed and not p.defects for p in passes)
    if all_passed_clean:
        return Verdict.SUPPORTED

    # Warnings present, no critical → WEAKENED
    return Verdict.WEAKENED


def _compute_confidence(passes: list[PassResult]) -> str:
    """Compute overall confidence from pass results.

    - high: all run passes passed clean, no warnings, no disabled passes
    - medium: warnings present, or pass 3 disabled (not adversarially verified)
    - low: any FATAL defect or any pass failed
    """
    if not passes:
        return "low"

    has_fatal = any(
        d.get("severity") == "FATAL" for p in passes for d in p.defects
    )
    has_warn = any(
        d.get("severity") == "WARN" for p in passes for d in p.defects
    )
    has_disabled = any(
        p.metadata.get("enabled") is False for p in passes
    )
    any_failed = any(not p.passed for p in passes)

    if has_fatal or any_failed:
        return "low"
    if has_warn or has_disabled:
        return "medium"
    return "high"


def _build_summary(passes: list[PassResult], verdict: Verdict) -> str:
    """Build a human-readable summary of the audit."""
    lines: list[str] = []
    lines.append(f"4-pass audit verdict: {verdict.value}")
    for p in passes:
        fatal = sum(1 for d in p.defects if d.get("severity") == "FATAL")
        warn = sum(1 for d in p.defects if d.get("severity") == "WARN")
        status = "PASS" if p.passed else "FAIL"
        lines.append(
            f"  - {p.pass_name}: {status} "
            f"({fatal} fatal, {warn} warn, {len(p.findings)} findings)"
        )
    return "\n".join(lines)
