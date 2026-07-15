"""_smoke_compile_real.py — One-off smoke test for real LLM compile (ingest mode).

Run from project root:
    python tests/_smoke_compile_real.py

Reads the 国泰海通 broker paper (which has the ¥27.83 target price), strips
YAML frontmatter, calls compile() with the real GLM-5.2 LLM, and prints
domain / confidence / target_price / citations / answer for human inspection.

This is NOT a unit test — it does not assert. It exists so a human can
verify the real LLM produces grounded, verbatim-quoted output. Discard
after inspection; do not hook into CI.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

# Add src/ and web/ to sys.path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "web"))

from compile.llm_compiler import LLMClient  # noqa: E402


def _strip_frontmatter(text: str) -> str:
    if not text.startswith("---"):
        return text
    end = text.find("\n---", 3)
    if end == -1:
        return text
    return text[end + 4:]


def main() -> int:
    paper_path = ROOT / "topics" / "company-600353" / "raw" / "papers" / "2026-05-21_国泰海通_旭光电子-600353.md"
    if not paper_path.exists():
        print(f"FAIL: paper not found at {paper_path}", file=sys.stderr)
        return 1
    raw_text = paper_path.read_text(encoding="utf-8")
    pdf_text = _strip_frontmatter(raw_text).strip()
    print(f"[smoke] paper: {paper_path.name} ({len(pdf_text)} chars after frontmatter strip)")

    client = LLMClient()
    print(f"[smoke] mock_mode={client.is_mock_mode()}")
    if client.is_mock_mode():
        print("[smoke] SKIP: LLM not available — set LLM_API_KEY in web/.env")
        return 2

    print("[smoke] calling compile() with real LLM (temperature=0.0)...")
    result = client.compile(
        pdf_text=pdf_text,
        question="旭光电子的目标价是多少？",
        existing_wiki_context="",
    )

    print()
    print("=" * 60)
    print("domain:", result.get("domain"))
    print("confidence:", result.get("confidence"))
    print("target_price:", result.get("target_price"))
    print()
    print("--- answer ---")
    print(result.get("answer", ""))
    print()
    print("--- synthesis ---")
    print(result.get("synthesis", ""))
    print()
    print("--- citations ---")
    for i, c in enumerate(result.get("citations", []), 1):
        cited = c.get("cited_string", "")
        page = c.get("page_number")
        print(f"[{i}] page={page} len={len(cited)}")
        print(f"    {cited}")
        # Byte-found check: is cited_string a substring of pdf_text?
        if cited and cited in pdf_text:
            print("    [OK] byte-found in pdf_text")
        else:
            print("    [WARN] NOT byte-found in pdf_text — possible paraphrase")
        print()
    print("--- entities.companies ---")
    for c in result.get("entities", {}).get("companies", []):
        print(f"  {c.get('name')} ({c.get('code')}) — {c.get('industry')}")
    print()
    print("--- entities.metrics (target prices) ---")
    for m in result.get("entities", {}).get("metrics", []):
        name = m.get("name", "")
        if "目标" in name or "target" in name.lower():
            print(f"  {name}: {m.get('value')} {m.get('unit')} (page {m.get('page_number')})")
            print(f"    quote: {m.get('verbatim_quote', '')}")
    print()
    print("=" * 60)
    print("[smoke] done — inspect output above for hallucination/paraphrase")
    return 0


if __name__ == "__main__":
    sys.exit(main())
