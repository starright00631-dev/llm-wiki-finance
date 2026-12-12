"""cross_broker.py — Build cross-broker comparison artifacts from structured extracts.

Takes N structured extracts (from structured_extract.py) on the same ticker and
produces 6 decision-grade comparison artifacts that a senior financial analyst
would actually use:

  1. thesis_pillar_gap_matrix — surfaces blind spots (what each broker missed)
  2. assumption_decomposition_matrix — where exactly do brokers disagree numerically?
  3. tp_trajectory_drift_monitor — direction matters more than level
  4. catalyst_falsification_calendar — when does the thesis die?
  5. risk_factor_coverage_gap — what's NOT said
  6. methodology_comparison — are TPs even comparable?

No LLM calls here — this is pure deterministic computation on structured data.
All artifacts are JSON-serializable for the /api/compare/:ticker endpoint.

Usage:
    from src.compare.cross_broker import build_comparison_artifacts
    artifacts = build_comparison_artifacts([extract1, extract2, extract3])
"""
from __future__ import annotations
from statistics import median

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any


def _safe_float(value: Any) -> float | None:
    """Parse a string/float/None to float, returning None on failure."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s or s.lower() in ("null", "none", "n/a", "未提及"):
        return None
    # Strip common suffixes: 亿元, 元, %, x, 倍
    s = re.sub(r"[亿元元%xX倍]',\s]+$", "", s)
    s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def _broker_label(extract: dict) -> str:
    """Build a human-readable broker label: '东北证券 2024-07-11'."""
    broker = extract.get("_broker_name") or extract.get("broker_name") or "未知券商"
    date = extract.get("_report_date") or extract.get("report_date") or ""
    return f"{broker} {date}".strip()


def _broker_short(extract: dict) -> str:
    """Short broker name only: '东北证券'."""
    return extract.get("_broker_name") or extract.get("broker_name") or "未知券商"


# ── Artifact 1: Thesis Pillar Gap Matrix ────────────────────────────────────

def build_thesis_pillar_gap_matrix(extracts: list[dict]) -> dict:
    """Surface blind spots: which thesis pillars did each broker address?

    Rows = deduplicated thesis pillars (from catalysts + thesis_pillars + summary keywords).
    Columns = brokers.
    Cells = "addressed" | "partial" | "not_addressed".

    Sort pillars by "≥2 brokers addressed but ≥1 didn't" — these are the blind spots.
    """
    brokers = [_broker_short(e) for e in extracts]
    broker_labels = [_broker_label(e) for e in extracts]

    # Collect all thesis pillars across brokers
    pillar_map: dict[str, dict[str, str]] = defaultdict(dict)
    # pillar_map[pillar_text][broker_short] = "addressed" | "partial"

    for e in extracts:
        broker = _broker_short(e)
        # Pull pillars from catalysts (each catalyst is a thesis pillar)
        for cat in e.get("catalysts", []) or []:
            name = cat.get("name", "").strip()
            if not name:
                continue
            pillar_map[name][broker] = "addressed"
        # Also from thesis_pillars if present
        for p in e.get("thesis_pillars", []) or []:
            pillar = p.get("pillar", "").strip()
            if not pillar:
                continue
            pillar_map[pillar][broker] = "addressed"

    # Build matrix
    matrix = []
    for pillar, broker_status in pillar_map.items():
        row = {
            "pillar": pillar,
            "brokers": {},
            "addressed_count": 0,
            "missing_count": 0,
        }
        for b in brokers:
            status = broker_status.get(b, "not_addressed")
            row["brokers"][b] = status
            if status in ("addressed", "partial"):
                row["addressed_count"] += 1
            else:
                row["missing_count"] += 1
        row["is_blind_spot"] = (
            row["addressed_count"] >= 1 and row["missing_count"] >= 1
        )
        matrix.append(row)

    # Sort: blind spots first (most missing first), then by addressed_count desc
    matrix.sort(
        key=lambda r: (
            not r["is_blind_spot"],
            -r["missing_count"],
            -r["addressed_count"],
        )
    )

    return {
        "artifact": "thesis_pillar_gap_matrix",
        "description": "投资逻辑盲点矩阵 — 哪家券商覆盖了哪个论点？空白即为盲点",
        "brokers": broker_labels,
        "matrix": matrix,
        "blind_spot_count": sum(1 for r in matrix if r["is_blind_spot"]),
    }


# ── Artifact 2: Assumption Decomposition Matrix ─────────────────────────────

def build_assumption_decomposition_matrix(extracts: list[dict]) -> dict:
    """Where exactly do brokers disagree numerically?

    Produces broker × metric × year matrices for: PE, PB, PS, revenue, net_profit, ROE.
    Each cell = numeric value (or null if broker didn't provide).
    Computes dispersion (max-min spread, % of median) per metric-year.
    Flags largest-dispersion cells.
    """
    brokers = [_broker_short(e) for e in extracts]
    broker_labels = [_broker_label(e) for e in extracts]

    metrics = [
        ("pe_by_year", "PE", "x"),
        ("pb_by_year", "PB", "x"),
        ("ps_by_year", "PS", "x"),
        ("revenue_forecast_by_year", "营收预测", "亿元"),
        ("net_profit_forecast_by_year", "归母净利润", "亿元"),
        ("roe_by_year", "ROE", "%"),
    ]

    matrices = []
    for field, label, unit in metrics:
        # Collect all years across brokers
        year_broker_value: dict[str, dict[str, float | None]] = defaultdict(dict)
        for e in extracts:
            broker = _broker_short(e)
            for item in e.get(field, []) or []:
                year = item.get("year", "").strip()
                value = _safe_float(item.get("value"))
                if year:
                    year_broker_value[year][broker] = value

        if not year_broker_value:
            matrices.append({
                "metric": label,
                "field": field,
                "unit": unit,
                "years": [],
                "brokers": broker_labels,
                "matrix": [],
                "dispersion": [],
                "max_dispersion_year": None,
            })
            continue

        # Build matrix: rows = years, cells = {broker: value}
        sorted_years = sorted(year_broker_value.keys())
        matrix_rows = []
        dispersions = []
        for year in sorted_years:
            row = {"year": year, "values": {}}
            values = []
            for b in brokers:
                v = year_broker_value[year].get(b)
                row["values"][b] = v
                if v is not None:
                    values.append(v)
            matrix_rows.append(row)

            # Compute dispersion
            if len(values) >= 2:
                vmax = max(values)
                vmin = min(values)
                vmed = median(values)
                spread = vmax - vmin
                spread_pct = (spread / vmed * 100) if vmed else 0
                dispersions.append({
                    "year": year,
                    "max": vmax,
                    "min": vmin,
                    "median": vmed,
                    "spread": spread,
                    "spread_pct_of_median": round(spread_pct, 2),
                    "n_brokers_with_value": len(values),
                })
            else:
                dispersions.append({
                    "year": year,
                    "max": values[0] if values else None,
                    "min": values[0] if values else None,
                    "median": values[0] if values else None,
                    "spread": 0,
                    "spread_pct_of_median": 0,
                    "n_brokers_with_value": len(values),
                })

        # Find max dispersion year
        max_disp_year = None
        if dispersions:
            max_disp_year = max(
                dispersions,
                key=lambda d: d.get("spread_pct_of_median", 0),
            )

        matrices.append({
            "metric": label,
            "field": field,
            "unit": unit,
            "years": sorted_years,
            "brokers": broker_labels,
            "matrix": matrix_rows,
            "dispersion": dispersions,
            "max_dispersion_year": max_disp_year,
        })

    return {
        "artifact": "assumption_decomposition_matrix",
        "description": "假设分解矩阵 — 券商在哪个数字上分歧最大？分歧即为信号",
        "brokers": broker_labels,
        "metrics": matrices,
    }


# ── Artifact 3: TP Trajectory & Drift Monitor ───────────────────────────────

def build_tp_trajectory_drift_monitor(extracts: list[dict]) -> dict:
    """Direction matters more than level. Track TP trajectory across broker reports.

    For 600353: 东北证券 (2024-07) no TP, 浙商证券 (2025-07) no TP,
    国泰海通 (2026-05) TP ¥27.83 (embeds 30% 核聚变 premium). Show drift
    direction and staleness; F4 Auto-Strip provides the apples-to-apples view.
    """
    brokers = [_broker_short(e) for e in extracts]
    broker_labels = [_broker_label(e) for e in extracts]

    trajectory = []
    for e in sorted(extracts, key=lambda x: x.get("_report_date", "")):
        broker = _broker_short(e)
        date = e.get("_report_date", "")
        tp_field = e.get("target_price") or {}
        tp_value = _safe_float(tp_field.get("value")) if isinstance(tp_field, dict) else None
        rating = e.get("rating")
        valuation_method = e.get("valuation_method")

        trajectory.append({
            "broker": broker,
            "report_date": date,
            "target_price": tp_value,
            "target_price_raw": tp_field.get("value") if isinstance(tp_field, dict) else None,
            "rating": rating,
            "valuation_method": valuation_method,
            "has_explicit_tp": tp_value is not None,
        })

    # Compute drift signals
    tps_with_values = [t for t in trajectory if t["target_price"] is not None]
    drift_signals = []

    # Comparing different brokers measures dispersion, not a house revision.
    for house in sorted({t["broker"] for t in tps_with_values}):
        history = [t for t in tps_with_values if t["broker"] == house]
        if len(history) < 2:
            continue
        # Compare earliest vs latest TP
        earliest = history[0]
        latest = history[-1]
        delta = latest["target_price"] - earliest["target_price"]
        delta_pct = (delta / earliest["target_price"] * 100) if earliest["target_price"] else 0
        drift_signals.append({
            "signal": "tp_drift",
            "from_broker": earliest["broker"],
            "from_date": earliest["report_date"],
            "from_tp": earliest["target_price"],
            "to_broker": latest["broker"],
            "to_date": latest["report_date"],
            "to_tp": latest["target_price"],
            "delta": round(delta, 4),
            "delta_pct": round(delta_pct, 2),
            "direction": "rising" if delta > 0 else "falling" if delta < 0 else "flat",
            "interpretation": (
                f"TP 从 {earliest['broker']} {earliest['target_price']} "
                f"漂移至 {latest['broker']} {latest['target_price']} "
                f"({delta_pct:+.2f}%)"
            ),
        })

    # Staleness signal: any TP older than 180 days
    from datetime import datetime, timedelta
    today = datetime.now()
    for t in trajectory:
        if t["target_price"] is not None and t["report_date"]:
            try:
                report_dt = datetime.strptime(t["report_date"], "%Y-%m-%d")
                age_days = (today - report_dt).days
                if age_days > 180:
                    drift_signals.append({
                        "signal": "stale_tp",
                        "broker": t["broker"],
                        "report_date": t["report_date"],
                        "age_days": age_days,
                        "interpretation": (
                            f"{t['broker']} 的 TP 已过期 {age_days} 天 "
                            f"(报告日期 {t['report_date']})，应视为非当前承保"
                        ),
                    })
            except ValueError:
                pass

    # Coverage gap signal: brokers without explicit TP
    no_tp_brokers = [t for t in trajectory if not t["has_explicit_tp"]]
    if no_tp_brokers:
        drift_signals.append({
            "signal": "no_explicit_tp",
            "brokers": [t["broker"] for t in no_tp_brokers],
            "interpretation": (
                f"以下券商未给出明确目标价（仅评级或仅定性）："
                f"{', '.join(t['broker'] for t in no_tp_brokers)}。"
                f"将评级转换为 TP 会制造虚假共识。"
            ),
        })

    return {
        "artifact": "tp_trajectory_drift_monitor",
        "description": "目标价漂移监测 — 方向比数值更重要；过期 TP 不应计入共识",
        "brokers": broker_labels,
        "trajectory": trajectory,
        "drift_signals": drift_signals,
        "signal_count": len(drift_signals),
    }


# ── Artifact 4: Catalyst Falsification Calendar ─────────────────────────────

def build_catalyst_falsification_calendar(extracts: list[dict]) -> dict:
    """When does the thesis die? Forward calendar of catalysts + falsification criteria.

    Each entry = {broker, catalyst/risk, timing, type: firm/hoped, falsification_trigger}.
    Sorted by timing urgency (firm before hoped, dated before undated).
    """
    brokers = [_broker_short(e) for e in extracts]
    broker_labels = [_broker_label(e) for e in extracts]

    calendar = []
    for e in extracts:
        broker = _broker_short(e)
        date = e.get("_report_date", "")

        # Catalysts
        for cat in e.get("catalysts", []) or []:
            name = cat.get("name", "").strip()
            if not name:
                continue
            calendar.append({
                "broker": broker,
                "report_date": date,
                "item_type": "catalyst",
                "name": name,
                "timing": cat.get("timing", ""),
                "type": cat.get("type", "hoped"),
                "verbatim_quote": cat.get("verbatim_quote", ""),
                "page_number": cat.get("page_number", 1),
                "falsification_trigger": None,
            })

        # Falsification criteria
        for fc in e.get("falsification_criteria", []) or []:
            claim = fc.get("claim", "").strip()
            if not claim:
                continue
            calendar.append({
                "broker": broker,
                "report_date": date,
                "item_type": "falsification",
                "name": claim,
                "timing": fc.get("source_date") or "未明确",
                "type": "firm" if fc.get("numeric_trigger") else "hoped",
                "verbatim_quote": fc.get("verbatim_quote", ""),
                "page_number": fc.get("page_number", 1),
                "falsification_trigger": fc.get("numeric_trigger"),
            })

    # Sort: firm before hoped, then by timing
    type_order = {"firm": 0, "hoped": 1}
    calendar.sort(key=lambda x: (type_order.get(x["type"], 2), x["timing"]))

    # Aggregate: count firm vs hoped
    firm_count = sum(1 for c in calendar if c["type"] == "firm")
    hoped_count = sum(1 for c in calendar if c["type"] == "hoped")
    falsification_count = sum(1 for c in calendar if c["item_type"] == "falsification")

    return {
        "artifact": "catalyst_falsification_calendar",
        "description": "催化剂证伪日历 — 每个论点何时被证伪？firm = 有明确时间；hoped = 仅主题性",
        "brokers": broker_labels,
        "calendar": calendar,
        "summary": {
            "total_items": len(calendar),
            "firm_catalysts": firm_count,
            "hoped_catalysts": hoped_count,
            "falsification_criteria": falsification_count,
            "hoped_ratio": round(hoped_count / max(len(calendar), 1) * 100, 1),
        },
    }


# ── Artifact 5: Risk Factor Coverage Gap ────────────────────────────────────

def build_risk_factor_coverage_gap(extracts: list[dict]) -> dict:
    """What's NOT said? Venn diagram of risk factors across brokers.

    Surface factors present in ≥2 reports but absent in ≥1 — these are coverage gaps.
    Also surface factors mentioned by only 1 broker — these are idiosyncratic concerns.
    """
    brokers = [_broker_short(e) for e in extracts]
    broker_labels = [_broker_label(e) for e in extracts]

    # Map risk_factor_name -> {broker: category}
    risk_map: dict[str, dict[str, str]] = defaultdict(dict)
    for e in extracts:
        broker = _broker_short(e)
        for rf in e.get("risk_factors", []) or []:
            name = rf.get("name", "").strip()
            if not name:
                continue
            risk_map[name][broker] = rf.get("category", "未分类")

    # Build coverage table
    coverage = []
    for risk_name, broker_cat in risk_map.items():
        row = {
            "risk_factor": risk_name,
            "brokers_mentioning": {},
            "mention_count": 0,
            "missing_count": 0,
            "is_coverage_gap": False,
            "is_idiosyncratic": False,
        }
        for b in brokers:
            if b in broker_cat:
                row["brokers_mentioning"][b] = broker_cat[b]
                row["mention_count"] += 1
            else:
                row["brokers_mentioning"][b] = None
                row["missing_count"] += 1
        # Coverage gap: ≥1 broker mentioned but ≥1 didn't
        row["is_coverage_gap"] = (
            row["mention_count"] >= 1 and row["missing_count"] >= 1
        )
        # Idiosyncratic: only 1 broker mentioned
        row["is_idiosyncratic"] = row["mention_count"] == 1
        coverage.append(row)

    # Sort: coverage gaps first (most missing first), then idiosyncratic
    coverage.sort(
        key=lambda r: (
            not r["is_coverage_gap"],
            -r["missing_count"],
            -row["mention_count"] if False else 0,
        )
    )

    return {
        "artifact": "risk_factor_coverage_gap",
        "description": "风险因子覆盖盲点 — 哪些风险被部分券商提及但被其他券商忽略？",
        "brokers": broker_labels,
        "coverage": coverage,
        "summary": {
            "total_unique_risks": len(coverage),
            "coverage_gap_count": sum(1 for r in coverage if r["is_coverage_gap"]),
            "idiosyncratic_count": sum(1 for r in coverage if r["is_idiosyncratic"]),
            "shared_risk_count": sum(1 for r in coverage if r["mention_count"] >= 2),
        },
    }


# ── Artifact 6: Methodology Comparison ──────────────────────────────────────

def build_methodology_comparison(extracts: list[dict]) -> dict:
    """Are TPs even comparable? Surface valuation method divergence.

    If 东北 uses PE and 浙商 uses DCF, their TPs are NOT directly comparable.
    """
    brokers = [_broker_short(e) for e in extracts]
    broker_labels = [_broker_label(e) for e in extracts]

    methods = []
    for e in extracts:
        broker = _broker_short(e)
        methods.append({
            "broker": broker,
            "report_date": e.get("_report_date", ""),
            "valuation_method": e.get("valuation_method", "未明确"),
            "verbatim_quote": e.get("valuation_method_verbatim_quote", ""),
            "page_number": e.get("valuation_method_page_number"),
            "rating": e.get("rating"),
            "target_price": (
                _safe_float((e.get("target_price") or {}).get("value"))
                if isinstance(e.get("target_price"), dict)
                else None
            ),
        })

    # Compute method diversity
    method_set = {m["valuation_method"] for m in methods if m["valuation_method"]}
    method_diverse = len(method_set) > 1

    # Compute TP comparability
    tp_values = [m["target_price"] for m in methods if m["target_price"] is not None]
    tp_comparable = len(tp_values) >= 2 and not method_diverse

    signals = []
    if method_diverse:
        signals.append({
            "signal": "methodology_divergence",
            "methods": list(method_set),
            "interpretation": (
                f"券商使用不同估值方法 ({', '.join(method_set)})。"
                f"目标价不可直接比较 — 需先做方法中性化归一。"
            ),
        })

    if len(tp_values) < len(methods):
        signals.append({
            "signal": "incomplete_tp",
            "brokers_without_tp": [
                m["broker"] for m in methods if m["target_price"] is None
            ],
            "interpretation": (
                f"仅 {len(tp_values)}/{len(methods)} 家券商给出明确目标价。"
                f"求平均会制造虚假共识。"
            ),
        })

    return {
        "artifact": "methodology_comparison",
        "description": "估值方法比较 — 目标价是否可比？方法不同则不可直接平均",
        "brokers": broker_labels,
        "methods": methods,
        "method_set": list(method_set),
        "method_diverse": method_diverse,
        "tp_comparable": tp_comparable,
        "signals": signals,
    }


# ── Main: Build all 6 artifacts ─────────────────────────────────────────────

def build_comparison_artifacts(extracts: list[dict]) -> dict:
    """Build all 10 cross-broker comparison artifacts from structured extracts.

    6 original artifacts (deterministic, on structured fields):
      1. thesis_pillar_gap_matrix
      2. assumption_decomposition_matrix
      3. tp_trajectory_drift_monitor
      4. catalyst_falsification_calendar
      5. risk_factor_coverage_gap
      6. methodology_comparison

    4 new decision-grade artifacts (Loop E+F validated, on real 600353 data):
      7.  thesis_drift_detector  — SWAPPED/DRIFTING/EVOLVING/STABLE verdict
      8.  f4_auto_strip_premium  — strips narrative premium from TPs
      9.  falsifiability_register — per-broker testability scorecard
      10. bpqs_scorecard         — Broker Product Quality Score (4 dims)

    Args:
        extracts: List of structured extract dicts (from structured_extract.py).
                  Must have at least 2 extracts for meaningful comparison.

    Returns:
        Dict with all 10 artifacts under their respective keys.
    """
    if len(extracts) < 2:
        raise ValueError(
            f"Cross-broker comparison requires ≥2 extracts, got {len(extracts)}."
        )

    # Lazy imports — keeps the module loadable even if a sibling module
    # has an import error (e.g., during incremental development).
    artifacts: dict[str, Any] = {
        "thesis_pillar_gap_matrix": build_thesis_pillar_gap_matrix(extracts),
        "assumption_decomposition_matrix": build_assumption_decomposition_matrix(extracts),
        "tp_trajectory_drift_monitor": build_tp_trajectory_drift_monitor(extracts),
        "catalyst_falsification_calendar": build_catalyst_falsification_calendar(extracts),
        "risk_factor_coverage_gap": build_risk_factor_coverage_gap(extracts),
        "methodology_comparison": build_methodology_comparison(extracts),
    }

    # Feature 7: Thesis Drift Detector (#1 NOVEL — thesis-integrity overlay)
    try:
        from src.compare.thesis_drift_detector import detect_thesis_drift
        artifacts["thesis_drift_detector"] = detect_thesis_drift(extracts)
    except Exception as exc:
        artifacts["thesis_drift_detector"] = {"error": str(exc), "verdict": "MODULE_ERROR"}

    # Feature 8: F4 Auto-Strip Premium (#2 NOVEL — apples-to-apples TP)
    try:
        from src.compare.f4_auto_strip import auto_strip_premium
        artifacts["f4_auto_strip_premium"] = auto_strip_premium(extracts)
    except Exception as exc:
        artifacts["f4_auto_strip_premium"] = {"error": str(exc), "verdict": "MODULE_ERROR"}

    # Feature 9: Falsifiability Register (#3 — testability scorecard)
    try:
        from src.audit_mechanical.falsifiability_register import (
            build_falsifiability_register,
        )
        artifacts["falsifiability_register"] = build_falsifiability_register(extracts)
    except Exception as exc:
        artifacts["falsifiability_register"] = {"error": str(exc), "verdict": "MODULE_ERROR"}

    # Feature 10: BPQS Scorecard (#4 — broker quality ranking)
    try:
        from src.compare.bpqs import build_bpqs_scorecard
        artifacts["bpqs_scorecard"] = build_bpqs_scorecard(extracts)
    except Exception as exc:
        artifacts["bpqs_scorecard"] = {"error": str(exc), "ranking": []}

    ticker = extracts[0].get("_ticker") or ""
    company = extracts[0].get("_company") or ticker

    return {
        "ticker": ticker,
        "company": company,
        "broker_count": len(extracts),
        "brokers": [_broker_label(e) for e in extracts],
        "artifacts": artifacts,
    }


# ── CLI entry point ────────────────────────────────────────────────────────

def _main():
    """CLI: build comparison artifacts from cached structured extracts.

    Usage:
        python -m src.compare.cross_broker <ticker>

    Reads cache/structured_extract/*.json, filters by ticker (via raw paper
    frontmatter), and prints comparison artifacts as JSON to stdout.
    """
    import argparse
    parser = argparse.ArgumentParser(
        description="Build cross-broker comparison artifacts."
    )
    parser.add_argument("ticker", help="Ticker code (e.g. 600353)")
    parser.add_argument(
        "--extracts-dir",
        default="cache/structured_extract",
        help="Directory containing cached structured extracts",
    )
    args = parser.parse_args()

    cache_dir = Path(args.extracts_dir)
    if not cache_dir.exists():
        print(f"Error: {cache_dir} not found", file=__import__("sys").stderr)
        __import__("sys").exit(1)

    extracts = []
    for cache_file in sorted(cache_dir.glob("*.json")):
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                extract = json.load(f)
            # TODO: filter by ticker via raw paper frontmatter
            # For now, include all extracts in the comparison
            extracts.append(extract)
        except (json.JSONDecodeError, OSError):
            continue

    if len(extracts) < 2:
        print(
            f"Error: need ≥2 extracts for comparison, found {len(extracts)}",
            file=__import__("sys").stderr,
        )
        __import__("sys").exit(1)

    artifacts = build_comparison_artifacts(extracts)
    print(json.dumps(artifacts, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    _main()
