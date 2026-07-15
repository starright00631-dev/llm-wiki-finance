#!/usr/bin/env python3
"""run_pipeline_demo.py — Demo runner for ICM-Marcus pipeline (LLM compiler).

Takes NO arguments. Runs the pipeline on existing demo data:
    topics/company-600353/raw/papers/

Works in MOCK MODE (no LLM_API_KEY needed). If a key is set in web/.env
or the environment, it uses the real GLM-4-Flash LLM instead.

Usage:
    cd <project_root>
    python web/run_pipeline_demo.py
"""
from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path

# Add web/ to sys.path so we can import run_pipeline
web_dir = Path(__file__).resolve().parent
if str(web_dir) not in sys.path:
    sys.path.insert(0, str(web_dir))

# Project root is the parent of web/
project_root = web_dir.parent

from run_pipeline import run_pipeline  # noqa: E402


DEMO_TOPIC_SLUG = "company-600353"
DEMO_QUESTION = "旭光电子 (600353) 的目标价是多少？什么条件下证伪？"


# ── All 12 gates for reference in the summary ───────────────────────────────

ALL_GATES = [
    ("G1", "G1_pdf_sha256", "PDF SHA256 验证"),
    ("G2", "G2_page_bounded_quote", "页内逐字引用"),
    ("G3", "G3_number_coverage", "数字覆盖"),
    ("G4", "G4_no_placeholder", "无占位符"),
    ("G5", "G5_cross_source_numeric", "跨源数字引用"),
    ("G6", "G6_falsification_numeric", "证伪条件含数字"),
    ("G7", "G7_query_citation_loop", "查询引用闭环"),
    ("G8", "G8_authority_non_launder", "权威不可洗白"),
    ("G9", "G9_query_answer_grounding", "回答数字溯源"),
    ("G10", "G10_log_hash_chain", "日志哈希链"),
    ("G11", "G11_url_status", "URL 可达性"),
    ("G13", "G13_origin_domain", "来源域名一致"),
]


def _print_separator(title: str = "") -> None:
    """Print a visual separator with optional title."""
    line = "=" * 64
    if title:
        print(f"\n{line}\n  {title}\n{line}", file=sys.stderr)
    else:
        print(line, file=sys.stderr)


def _print_gate_summary(audit: dict) -> None:
    """Print a clear summary of which gates ran and their results."""
    total = audit.get("total_gates", 0)
    passed = audit.get("passed", 0)
    failed = audit.get("failed", 0)
    defects = audit.get("defects", [])

    # Build a set of gate names that have defects
    defect_map = {d["gate_name"]: d for d in defects}

    print(f"\n  Gates run: {total} / 12", file=sys.stderr)
    print(f"  Passed: {passed}  |  Failed: {failed}", file=sys.stderr)

    print(f"\n  {'Gate':<8} {'Name':<32} {'Status':<8} {'Description'}", file=sys.stderr)
    print(f"  {'----':<8} {'----':<32} {'------':<8} {'-----------'}", file=sys.stderr)
    for num, name, desc in ALL_GATES:
        if name in defect_map:
            status = "FAIL"
        else:
            # Gate either passed or didn't run (skipped)
            # We can't distinguish from the report alone, but if total < 12
            # and the gate is not in defects, it was skipped
            status = "PASS" if total >= _count_gates_up_to(num) else "SKIP"
        print(f"  {num:<8} {name:<32} {status:<8} {desc}", file=sys.stderr)

    if defects:
        print(f"\n  Defects ({len(defects)}):", file=sys.stderr)
        for d in defects:
            msg = d.get("message", "")[:100]
            print(f"    [{d.get('severity', '?')}] {d.get('gate_name', '?')}: {msg}", file=sys.stderr)

    skipped = 12 - total
    if skipped > 0:
        print(f"\n  Skipped: {skipped} gate(s) — missing inputs (e.g. no source_url for G11/G13)", file=sys.stderr)


def _count_gates_up_to(gate_num: str) -> int:
    """Count how many gates come before (and including) the given gate number.

    Used to estimate whether a gate 'ran' vs 'skipped' based on total_gates.
    Gate order: G1, G2, G3, G4, G5, G6, G7, G8, G9, G10, G11, G13 (12 total).
    """
    order = ["G1", "G2", "G3", "G4", "G5", "G6", "G7", "G8", "G9", "G10", "G11", "G13"]
    try:
        return order.index(gate_num) + 1
    except ValueError:
        return 0


def _print_processing_steps(steps: list) -> None:
    """Print the processing steps for transparency."""
    if not steps:
        return
    print(f"\n  Processing Steps:", file=sys.stderr)
    for step in steps:
        label = step.get("label", "")
        detail = step.get("detail", "")
        status = step.get("status", "")
        marker = "[OK]" if status == "done" else "[!]" if status == "warn" else "[?]"
        print(f"    {marker} {label}: {detail}", file=sys.stderr)


def main() -> int:
    """Run the pipeline on existing demo data and output JSON to stdout."""
    _print_separator("ICM-Marcus Pipeline Demo (LLM Compiler)")
    print(f"  Topic:    {DEMO_TOPIC_SLUG}", file=sys.stderr)
    print(f"  Question: {DEMO_QUESTION}", file=sys.stderr)

    try:
        result = run_pipeline(
            pdf_path="",  # not used (demo mode uses existing raw)
            question=DEMO_QUESTION,
            topic_slug=DEMO_TOPIC_SLUG,
            project_root=project_root,
        )

        llm_mode = result.get("llm_mode", "unknown")
        mode_label = "MOCK MODE (no API key — regex-based)" if llm_mode == "mock" else f"REAL LLM ({llm_mode})"
        print(f"  LLM Mode: {mode_label}", file=sys.stderr)

        query_answer = result.get("query_answer", "")
        if query_answer:
            preview = query_answer[:200] + ("..." if len(query_answer) > 200 else "")
            print(f"\n  Query Answer:\n    {preview}", file=sys.stderr)

        # Print audit summary
        audit = result.get("audit_report", {})
        _print_separator("Audit Report (12 Mechanical Gates)")
        _print_gate_summary(audit)

        # Print processing steps
        _print_separator("Processing Steps")
        _print_processing_steps(result.get("processing_steps", []))

        _print_separator()
        print("  JSON output written to stdout.", file=sys.stderr)
        print("  (Pipe to a file or jq to inspect full result.)\n", file=sys.stderr)

        # Output JSON to stdout
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
        return 0
    except Exception as e:
        _print_separator("ERROR")
        print(f"  {e}", file=sys.stderr)
        print(f"\n  Traceback:\n{traceback.format_exc()}", file=sys.stderr)
        error_result = {
            "error": str(e),
            "traceback": traceback.format_exc(),
            "markdown": None,
            "audit_report": None,
            "citations": [],
            "processing_steps": [],
            "query_answer": None,
            "llm_mode": None,
            "wiki_path": None,
            "raw_path": None,
        }
        json.dump(error_result, sys.stdout, ensure_ascii=False, indent=2)
        return 1


if __name__ == "__main__":
    sys.exit(main())
