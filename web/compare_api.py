#!/usr/bin/env python3
"""compare_api.py — API entry point for cross-broker comparison.

Invoked by server.js via execFile. Reads cached structured extracts for a
ticker, builds comparison artifacts, and prints JSON to stdout.

Usage:
    python web/compare_api.py <ticker>

Output:
    JSON envelope:
    {
        "ok": true,
        "ticker": "600353",
        "company": "旭光电子",
        "broker_count": 3,
        "brokers": [...],
        "artifacts": { ... 6 artifacts ... }
    }

    On error:
    { "ok": false, "error": "message" }
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

# Add project root to sys.path so we can import src.compare.*
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

# Add web/ to sys.path for llm_client
_WEB_DIR = Path(__file__).resolve().parent
if str(_WEB_DIR) not in sys.path:
    sys.path.insert(0, str(_WEB_DIR))

from src.compare.cross_broker import build_comparison_artifacts
from src.compare.structured_extract import extract_broker_structured


def _parse_frontmatter(content: str) -> dict:
    """Parse YAML frontmatter from a raw paper markdown file."""
    fm = {}
    match = re.match(r"^---\n(.*?)\n---", content, re.DOTALL)
    if not match:
        return fm
    fm_text = match.group(1)
    for line in fm_text.split("\n"):
        m = re.match(r'^(\w+):\s*"?(.+?)"?\s*$', line)
        if m:
            fm[m.group(1)] = m.group(2).strip('"')
    return fm


def _load_extracts_for_ticker(ticker: str) -> list[dict]:
    """Load (or build) structured extracts for all broker reports on a ticker.

    Reads from topics/company-<ticker>/raw/papers/*.md, parses frontmatter for
    broker + report_date, and calls extract_broker_structured on each.
    Uses cache when available.
    """
    project_root = Path(__file__).resolve().parent.parent
    papers_dir = project_root / "topics" / f"company-{ticker}" / "raw" / "papers"

    if not papers_dir.exists():
        raise FileNotFoundError(
            f"No papers directory found for ticker {ticker}: {papers_dir}"
        )

    paper_files = sorted(papers_dir.glob("*.md"))
    if len(paper_files) < 2:
        raise ValueError(
            f"Need ≥2 broker reports for comparison, found {len(paper_files)} "
            f"in {papers_dir}"
        )

    extracts = []
    for paper_path in paper_files:
        content = paper_path.read_text(encoding="utf-8")
        fm = _parse_frontmatter(content)
        broker = fm.get("broker", "未知券商")
        report_date = fm.get("report_date", "未知日期")

        # Strip frontmatter — pass only body text to LLM
        body = re.sub(r"^---\n.*?\n---\n?", "", content, count=1, flags=re.DOTALL)

        try:
            extract = extract_broker_structured(
                body, broker, report_date, use_cache=True
            )
            extracts.append(extract)
        except RuntimeError as e:
            print(f"[compare_api] WARNING: failed to extract {paper_path.name}: {e}", file=sys.stderr)
            continue

    if len(extracts) < 2:
        raise RuntimeError(
            f"Only {len(extracts)} extracts succeeded; need ≥2 for comparison."
        )

    return extracts


def main():
    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "error": "Usage: compare_api.py <ticker>"}))
        sys.exit(1)

    ticker = sys.argv[1].strip()
    if not re.match(r"^\d{6}$", ticker):
        print(json.dumps({"ok": False, "error": f"Invalid ticker: {ticker}"}))
        sys.exit(1)

    try:
        extracts = _load_extracts_for_ticker(ticker)
        artifacts = build_comparison_artifacts(extracts)

        # Envelope
        result = {
            "ok": True,
            "ticker": ticker,
            "company": artifacts.get("company", ""),
            "broker_count": artifacts.get("broker_count", 0),
            "brokers": artifacts.get("brokers", []),
            "artifacts": artifacts.get("artifacts", {}),
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (FileNotFoundError, ValueError, RuntimeError) as e:
        print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        sys.exit(1)


if __name__ == "__main__":
    main()
