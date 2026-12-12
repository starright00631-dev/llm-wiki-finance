#!/usr/bin/env python3
"""compare_api.py — API entry point for cross-broker comparison.

Invoked by server.js via execFile. Reads locally compiled evidence for a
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
from run_pipeline import load
from research.evidence import select
from datetime import date


def _load_extracts_for_ticker(ticker: str) -> list[dict]:
    """Keep the classic comparison screen usable without a model subscription."""
    docs, _ = load(_PROJECT_ROOT / "topics" / f"company-{ticker}")
    latest = {}
    for doc in sorted(docs, key=lambda x: x["date"]):
        if (
            doc["kind"] == "broker"
            and doc["broker"] != "未知"
            and doc["date"]
            and doc["date"] <= date.today().isoformat()
        ):
            latest[doc["broker"]] = doc
    if len(latest) < 2:
        raise ValueError("请先为同一代码导入两家带机构名称和发布日期的研报")
    extracts = []
    for name, d in latest.items():
        rating = select(d, "rating")
        target = select(d, "target")
        ex = dict(
            _ticker=ticker,
            _company=d["company"] or ticker,
            _broker_name=name,
            _report_date=d["date"],
            rating=rating["value"] if rating else None,
            target_price=target,
            valuation_method="未明确",
        )
        for key, field in (
            ("revenue", "revenue_forecast_by_year"),
            ("profit", "net_profit_forecast_by_year"),
            ("roe", "roe_by_year"),
            ("pe", "pe_by_year"),
        ):
            years = sorted({f["year"] for f in d["facts"] if f["key"] == key})
            ex[field] = [
                dict(v, verbatim_quote=v["quote"])
                for y in years
                if (v := select(d, key, y))
            ]
        for key, field, label in (
            ("driver", "thesis_pillars", "pillar"),
            ("risk", "risk_factors", "name"),
            ("catalyst", "catalysts", "name"),
            ("test", "falsification_criteria", "claim"),
        ):
            ex[field] = [
                {
                    label: f["quote"],
                    "verbatim_quote": f["quote"],
                    "page_number": f["page"],
                }
                for f in d["facts"]
                if f["key"] == key
            ]
        extracts.append(ex)
    return extracts


def main():
    if len(sys.argv) < 2:
        print(json.dumps({"ok": False, "error": "Usage: compare_api.py <ticker>"}))
        return

    ticker = sys.argv[1].strip()
    if not re.match(r"^\d{6}$", ticker):
        print(json.dumps({"ok": False, "error": f"Invalid ticker: {ticker}"}))
        return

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
        return


if __name__ == "__main__":
    main()
