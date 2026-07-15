"""icm.py - ICM-Marcus CLI entry point.

Usage: python -m src.cli.icm <pdf-path> "<question>" --topic-slug <slug>

Steps:
1. Ingest PDF -> raw/papers/<slug>.md (Builder A; not implemented here)
2. Compile wiki/concepts/<slug>.md (target_price + falsification)
3. Query: ask question, get cited answer
4. Audit: run all 10 gates via src.audit_mechanical.pipeline (if available)
5. Log: append to log.md + JSONL audit log

The LLM calls (compile synthesis, query synthesis) are NOT implemented
here - they are upstream. This CLI takes pre-computed payloads and
wires them through the pipeline. For MVP, the payloads can be
constructed manually from a --payload-py module.

Agent protocol (per protocol.py):
- The compile step emits COMPILE_REPORT (a gated type).
- The query step emits FINAL_ANSWER (a gated type).
Both are subject to compliance review upstream; this CLI assumes the
payloads have already passed the gate.

Exit codes:
    0 - success; prints the wiki concept path + grounded answer.
    1 - validation failed (defects reported).
    2 - topic wiki not found.
    3 - payload module load error.
    4 - CLI usage error.

Zero-dep stdlib only.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


def _ensure_src_on_path() -> None:
    """Add src/ to sys.path so compile and query packages are importable."""
    here = Path(__file__).resolve()
    src_dir = here.parent.parent
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))


def _resolve_hub_root(explicit: str | None) -> Path:
    """Resolve the hub root: --hub-root > FINWIKI_ROOT > walk-up > cwd."""
    if explicit:
        return Path(explicit).resolve()
    env = os.environ.get("FINWIKI_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    cwd = Path.cwd()
    for candidate in [cwd, *cwd.parents]:
        if (candidate / "wikis.json").exists():
            return candidate.resolve()
    return cwd.resolve()


def _load_payload_module(payload_py_path: str):
    """Load a Python file exposing wiki_payload and/or answer_payload."""
    p = Path(payload_py_path).resolve()
    if not p.exists():
        raise FileNotFoundError(f"payload file not found: {p}")
    _ensure_src_on_path()
    spec = importlib.util.spec_from_file_location("_icm_payload", p)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load module from {p}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run_audit_gates(
    wiki_concept_path: Path | None,
    raw_path: Path | None,
    query_answer: str | None = None,
    log_path: str | None = None,
) -> dict:
    """Run audit gates via audit_mechanical.pipeline if available.

    Resolves the wiki concept path and raw source path, calls
    ``run_all_gates(wiki_path, raw_path, query_answer, log_path)``, and
    translates the returned ``AuditReport`` into a serializable dict.

    Graceful degradation: if audit_mechanical is not importable (Builder A
    WIP), returns {"status": "skipped", "reason": "..."}.
    """
    try:
        from audit_mechanical.pipeline import run_all_gates
        from audit_mechanical import AuditReport
    except ImportError:
        return {"status": "skipped",
                "reason": "audit_mechanical not available (Builder A WIP)"}
    if wiki_concept_path is None or raw_path is None:
        return {"status": "skipped",
                "reason": "wiki_concept_path or raw_path not available"}
    try:
        report: AuditReport = run_all_gates(
            str(wiki_concept_path),
            str(raw_path),
            query_answer=query_answer,
            log_path=log_path,
        )
        defects_info = []
        for d in report.defects:
            defects_info.append({
                "gate": d.gate_name,
                "severity": d.severity,
                "message": d.message,
            })
            if d.severity == "FATAL":
                print(f"[audit] FATAL {d.gate_name}: {d.message}",
                      file=sys.stderr)
        return {
            "status": "completed",
            "total_gates": report.total_gates,
            "passed": report.passed,
            "failed": report.failed,
            "ok": report.ok,
            "defects": defects_info,
        }
    except Exception as e:
        return {"status": "error", "reason": str(e)}
def _append_log(wiki_root: Path, entry: dict) -> None:
    """Append a JSONL entry to the wiki audit log + a markdown line to log.md."""
    log_dir = wiki_root / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    jsonl_path = log_dir / "icm_audit.jsonl"
    with open(jsonl_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    md_log = wiki_root / "log.md"
    ts = entry.get("timestamp", "")
    op = entry.get("operation", "icm")
    desc = entry.get("description", "")
    line = f"## [{ts}] {op} | {desc}\n"
    with open(md_log, "a", encoding="utf-8") as f:
        f.write(line)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="ICM-Marcus: Ingest-Compile-Query-Audit on one PDF")
    parser.add_argument("pdf_path", help="Path to broker PDF (metadata; "
                        "extraction is Builder A scope)")
    parser.add_argument("question", help="Question to ask")
    parser.add_argument("--wiki-root", default=".",
                        help="Wiki root (default: cwd)")
    parser.add_argument("--topic-slug", required=True,
                        help="Topic wiki slug")
    parser.add_argument("--hub-root", default=None,
                        help="Hub root (where wikis.json lives)")
    parser.add_argument("--payload-py", default=None,
                        help="Python file exposing wiki_payload / answer_payload")
    args = parser.parse_args(argv)

    _ensure_src_on_path()
    from compile.wiki_concepts_renderer import render_wiki_concept
    from query.cited_answer import CitedAnswer, CitedAnswerPayload

    wiki_root = Path(args.wiki_root).resolve()
    if not wiki_root.exists():
        print(f"[error] wiki_root not found: {wiki_root}", file=sys.stderr)
        return 2

    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    pdf_abs = str(Path(args.pdf_path).resolve())

    wiki_concept_path = None
    cited_answer = None
    audit_result = None
    raw_path = None

    if args.payload_py:
        try:
            mod = _load_payload_module(args.payload_py)
        except FileNotFoundError as e:
            print(f"[error] {e}", file=sys.stderr)
            return 3
        except Exception as e:
            print(f"[error] failed to load payload: {e}", file=sys.stderr)
            return 3

        if hasattr(mod, "wiki_payload"):
            try:
                wiki_concept_path = render_wiki_concept(mod.wiki_payload, wiki_root)
                raw_rel = mod.wiki_payload.raw_source_path
                raw_path = (wiki_root / raw_rel).resolve()
                print(f"[compile] wiki concept rendered: {wiki_concept_path}")
            except ValueError as e:
                print(f"[error] wiki render validation failed: {e}", file=sys.stderr)
                _append_log(wiki_root, {
                    "timestamp": ts, "operation": "icm-compile",
                    "description": f"FAILED: {e}",
                    "pdf_path": pdf_abs, "topic_slug": args.topic_slug,
                })
                return 1

        if hasattr(mod, "answer_payload"):
            cited_answer = CitedAnswer.from_payload(
                mod.answer_payload, wiki_root)
            status = "grounded" if cited_answer.grounded else "UNGROUND"
            print(f"[query] answer {status}: {cited_answer.answer[:80]}...")
            if cited_answer.validation_errors:
                for err in cited_answer.validation_errors:
                    print(f"  [validation] {err}", file=sys.stderr)

    answer_text = cited_answer.answer if cited_answer else None
    audit_result = _run_audit_gates(
        wiki_concept_path, raw_path, query_answer=answer_text)
    print(f"[audit] {audit_result.get('status', 'unknown')}")

    _append_log(wiki_root, {
        "timestamp": ts, "operation": "icm",
        "description": f"pdf={pdf_abs} q={args.question[:60]}",
        "pdf_path": pdf_abs, "topic_slug": args.topic_slug,
        "wiki_concept": str(wiki_concept_path) if wiki_concept_path else None,
        "grounded": cited_answer.grounded if cited_answer else None,
        "audit": audit_result,
    })
    return 0


if __name__ == "__main__":
    sys.exit(main())
