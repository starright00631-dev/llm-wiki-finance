"""bpqs.py — Broker Product Quality Score (BPQS) for ICM-Marcus finance wiki.

Deterministic 4-dimension scorecard that ranks which broker produced the most
rigorous report. NO LLM calls — pure computation on structured_extract data.

Dimensions (V2 — D4 segment coverage is schema_missing, returns 0 gracefully):
  D1  Numeric Grounding        (0-25) — how much narrative is backed by numbers
  D2  Time-Bound Catalysts     (0-25) — fraction of catalysts with real deadlines
  D4  Segment Coverage         (schema_missing — segment_revenue_breakout absent)
  D5  Methodology Clarity      (0-25) — how explicit is the valuation method?
  D6  Rating Band Clarity      (0-25) — is the rating comparable across consensus?

Anti-hallucination contract:
  - PURE DETERMINISTIC COMPUTATION. No LLM calls.
  - Numeric token counting uses regex on verbatim_quote fields only.
  - Never infers numbers from narrative.
  - bpqs_status is honest — if a dim can't compute, marks "weak" with reason.
  - All verbatim quotes in output are byte-copied (never rephrased).

Usage:
    from src.compare.bpqs import build_bpqs_scorecard
    scorecard = build_bpqs_scorecard([extract1, extract2, extract3])
"""
from __future__ import annotations

import re
from typing import Any

# ── Imports with fallbacks (sibling modules may not exist yet) ──────────────

try:
    from src.audit_mechanical.falsifiability_register import is_time_bound
except ImportError:
    # Fallback: minimal inline implementation matching the falsifiability_register spec.
    # A "real time bound" is a specific date/year/deadline — NOT a vague status token.
    _VAGUE_TIMING_TOKENS = {
        "present", "past", "forward", "ongoing", "future",
        "持续", "已发生", "未明确", "未来", "进行中",
        "firm", "hoped",  # type markers, not timing
    }

    def is_time_bound(timing_str: str, report_date: str | None = None) -> bool:
        """Return True iff timing_str carries a specific time bound (testable deadline).

        Layer 1: empty/None → False.
        Layer 2: pure vague token (present/past/持续/未明确/forward) → False.
        Layer 3: compound vague phrases containing 'undated' or '未明确' → False.
        Layer 4: contains a 4-digit year (20XX/19XX) → True (specific date).
        Layer 5: contains quarter/half markers (Q1, H1, 半年, 季度) → True.
        Layer 6: everything else → False.
        """
        if not timing_str or not timing_str.strip():
            return False
        s = timing_str.strip()
        if s.lower() in _VAGUE_TIMING_TOKENS:
            return False
        if "undated" in s.lower() or "未明确" in s:
            return False
        if re.search(r"(?:20|19)\d{2}", s):
            return True
        if re.search(r"[QH]\d|半年|季度", s, re.IGNORECASE):
            return True
        return False


try:
    from src.consensus.engine import _RATING_ALIASES, _CANONICAL_RATINGS
except ImportError:
    _CANONICAL_RATINGS = ("买入", "增持", "中性", "减持", "卖出")
    _RATING_ALIASES = {
        "强烈推荐": "买入", "谨慎推荐": "增持", "推荐": "增持", "推荐+": "增持",
        "买入": "买入", "增持": "增持", "优于大市": "增持",
        "中性": "中性", "同步大市": "中性",
        "减持": "减持", "落后大市": "减持",
        "卖出": "卖出",
        "buy": "买入", "outperform": "增持", "overweight": "增持", "add": "增持",
        "hold": "中性", "neutral": "中性",
        "reduce": "减持", "underperform": "减持", "underweight": "减持",
        "sell": "卖出",
    }


# ── Helpers ─────────────────────────────────────────────────────────────────

# HARD numeric tokens: digits + optional decimal + unit (%/亿/万/元/x/倍).
_HARD_NUMERIC_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:%|亿|万|元|x|倍)")

_CLEAR_METHODS = {"PE", "PB", "DCF", "EV-EBITDA", "SOTP"}


def _broker_name(extract: dict) -> str:
    return extract.get("_broker_name") or extract.get("broker_name") or "未知券商"


def _report_date(extract: dict) -> str:
    return extract.get("_report_date") or extract.get("report_date") or ""


def _count_hard_numerics(text: str) -> int:
    """Count HARD numeric tokens (digits + unit) in a verbatim string."""
    if not text:
        return 0
    return len(_HARD_NUMERIC_RE.findall(text))


def _collect_verbatim_fields(extract: dict) -> list[str]:
    """Gather all verbatim_quote fields from catalysts, falsification_criteria,
    key_assumptions, thesis_pillars — the four narrative-bearing collections."""
    fields: list[str] = []
    for collection_key in ("catalysts", "falsification_criteria",
                           "key_assumptions", "thesis_pillars"):
        for item in extract.get(collection_key, []) or []:
            v = item.get("verbatim_quote", "")
            if v:
                fields.append(v)
    return fields


# ── D1: Numeric Grounding Score (0-25) ─────────────────────────────────────

def score_d1_numeric_grounding(extract: dict) -> dict:
    """How much of the report's narrative is backed by explicit numbers?

    Scans verbatim_quote fields across catalysts, falsification_criteria,
    key_assumptions, thesis_pillars. Counts HARD numeric tokens
    (regex: \\d+(?:\\.\\d+)?\\s*(?:%|亿|万|元|x|倍)).
    Score = min(25, hard_count * 2). Also computes density.
    """
    fields = _collect_verbatim_fields(extract)
    total_fields = len(fields)
    hard_count = sum(_count_hard_numerics(f) for f in fields)
    score = min(25, hard_count * 2)
    density = hard_count / total_fields if total_fields > 0 else 0.0
    return {
        "score": score,
        "max": 25,
        "hard_count": hard_count,
        "total_fields": total_fields,
        "density": round(density, 4),
        "detail": (
            f"{hard_count} hard numeric tokens across {total_fields} verbatim "
            f"fields (density {density:.2%})"
        ),
    }


# ── D2: Time-Bound Catalysts Score (0-25) ──────────────────────────────────

def score_d2_time_bound(extract: dict) -> dict:
    """What fraction of catalysts have a real time bound (not report_date artifact)?

    Reuses is_time_bound() from falsifiability_register (with inline fallback).
    Score = (time_bound_count / total_catalysts) * 25.
    """
    catalysts = extract.get("catalysts", []) or []
    total = len(catalysts)
    if total == 0:
        return {
            "score": 0,
            "max": 25,
            "time_bound_count": 0,
            "total": 0,
            "reason": "no_catalysts",
            "detail": "No catalysts in extract; cannot score time-binding.",
        }
    report_date = _report_date(extract)
    time_bound_count = sum(
        1 for cat in catalysts
        if is_time_bound(cat.get("timing", ""), report_date)
    )
    score = int(time_bound_count / total * 25)
    return {
        "score": score,
        "max": 25,
        "time_bound_count": time_bound_count,
        "total": total,
        "detail": f"{time_bound_count}/{total} catalysts have time-bound timing",
    }


# ── D4: Segment Coverage (GRACEFUL SCHEMA_MISSING) ──────────────────────────

def score_d4_segment_coverage(extract: dict) -> dict:
    """D4 cannot be computed — segment_revenue_breakout field does not exist
    in the structured_extract schema. Returns schema_missing gracefully."""
    return {
        "score": 0,
        "max": 25,
        "reason": "schema_missing",
        "detail": (
            "segment_revenue_breakout field not in structured_extract schema; "
            "cannot compare thesis pillars to segment revenue breakout. "
            "Requires schema extension + cache invalidation to enable."
        ),
    }


# ── D5: Methodology Clarity Score (0-25) ───────────────────────────────────

def score_d5_methodology_clarity(extract: dict) -> dict:
    """How explicit is the broker about their valuation methodology?

    - PE/PB/DCF/EV-EBITDA/SOTP (clear single method): 20pts
    - 混合 (mixed), documented in verbatim: 18pts; undocumented: 10pts
    - 未明确 (unclear): 5pts
    - Bonus +5pts if key_assumptions exist (methodology decomposition).
    Cap at 25.
    """
    method = extract.get("valuation_method", "") or "未明确"
    verbatim = extract.get("valuation_method_verbatim_quote", "") or ""
    has_verbatim = bool(verbatim.strip())
    key_assumptions = extract.get("key_assumptions", []) or []
    has_assumptions = len(key_assumptions) > 0

    if method in _CLEAR_METHODS:
        base_score, method_type = 20, "clear_single"
    elif method == "混合":
        if has_verbatim:
            base_score, method_type = 18, "mixed_documented"
        else:
            base_score, method_type = 10, "mixed_undocumented"
    else:
        base_score, method_type = 5, "unclear"

    bonus = 5 if has_assumptions else 0
    score = min(25, base_score + bonus)
    return {
        "score": score,
        "max": 25,
        "method": method,
        "method_type": method_type,
        "has_verbatim": has_verbatim,
        "has_assumptions": has_assumptions,
        "detail": f"valuation_method={method} ({method_type}), assumptions={has_assumptions}",
    }


# ── D6: Rating Band Clarity Score (0-25) ───────────────────────────────────

def score_d6_rating_band(extract: dict) -> dict:
    """Is the broker's rating comparable across the consensus?

    - Canonical 5-bucket (买入/增持/中性/减持/卖出): 20pts
    - Alias (推荐/优于大市/etc — needs normalization): 15pts
    - Missing: 5pts
    - Bonus +5pts if rating_verbatim_quote exists.
    Cap at 25. Uses _RATING_ALIASES from src/consensus/engine.py.
    """
    rating = extract.get("rating", "") or ""
    verbatim = extract.get("rating_verbatim_quote", "") or ""
    has_verbatim = bool(verbatim.strip())

    if not rating or rating == "未明确":
        base_score, canonical, is_alias, rating_type = 5, False, False, "missing"
    elif rating in _CANONICAL_RATINGS:
        base_score, canonical, is_alias, rating_type = 20, True, False, "canonical"
    elif rating in _RATING_ALIASES or rating.lower() in _RATING_ALIASES:
        base_score, canonical, is_alias, rating_type = 15, False, True, "alias"
    else:
        base_score, canonical, is_alias, rating_type = 5, False, False, "unknown"

    bonus = 5 if has_verbatim else 0
    score = min(25, base_score + bonus)
    return {
        "score": score,
        "max": 25,
        "rating": rating,
        "canonical": canonical,
        "is_alias": is_alias,
        "has_verbatim": has_verbatim,
        "rating_type": rating_type,
        "detail": f"rating={rating} ({rating_type}), verbatim={has_verbatim}",
    }


# ── Aggregate per-broker scorecard ──────────────────────────────────────────

def _count_populated_fields(extract: dict) -> int:
    """Count how many top-level structured fields are non-empty."""
    keys = (
        "catalysts", "risk_factors", "thesis_pillars", "key_assumptions",
        "falsification_criteria", "valuation_method", "rating",
        "revenue_forecast_by_year", "net_profit_forecast_by_year",
        "pe_by_year", "pb_by_year",
    )
    return sum(1 for k in keys if extract.get(k))


def compute_bpqs(extract: dict) -> dict:
    """Compute the full BPQS scorecard for one broker's structured extract."""
    dimensions = {
        "D1_numeric_grounding": score_d1_numeric_grounding(extract),
        "D2_time_bound_catalysts": score_d2_time_bound(extract),
        "D4_segment_coverage": score_d4_segment_coverage(extract),
        "D5_methodology_clarity": score_d5_methodology_clarity(extract),
        "D6_rating_band": score_d6_rating_band(extract),
    }

    total_score = sum(d["score"] for d in dimensions.values())
    max_possible = sum(d["max"] for d in dimensions.values())  # 125
    normalized_score = (
        round(total_score / max_possible * 100, 1) if max_possible > 0 else 0.0
    )

    fields_populated = _count_populated_fields(extract)

    # bpqs_status: honest about what could/couldn't be computed.
    non_schema_reasons = [
        key for key, dim in dimensions.items()
        if key != "D4_segment_coverage"
        and dim.get("reason")
        and dim["reason"] != "schema_missing"
    ]
    if fields_populated < 2:
        bpqs_status = "n/a"
    elif non_schema_reasons:
        bpqs_status = "weak"
    elif total_score == 0:
        bpqs_status = "excluded"
    else:
        bpqs_status = "verified"

    return {
        "broker": _broker_name(extract),
        "report_date": _report_date(extract),
        "dimensions": dimensions,
        "total_score": total_score,
        "max_possible": max_possible,
        "normalized_score": normalized_score,
        "bpqs_status": bpqs_status,
    }


# ── Top-level: build scorecard across brokers ──────────────────────────────

def _dimension_winner(
    per_broker: list[dict],
    dim_key: str,
    tiebreak_keys: tuple = (),
) -> str | None:
    """Find the broker with the highest score on a dimension.

    Tiebreak order: score → tiebreak_keys (dim-level) → total_score → D5_score.
    First broker in list order wins if everything ties (deterministic).
    """
    best_broker: str | None = None
    best_key: tuple = ()
    for pb in per_broker:
        dim = pb["dimensions"].get(dim_key)
        if not dim:
            continue
        score = dim.get("score", 0)
        tiebreaks = tuple(dim.get(k, 0) for k in tiebreak_keys)
        total = pb.get("total_score", 0)
        d5 = pb["dimensions"]["D5_methodology_clarity"]["score"]
        key = (score, *tiebreaks, total, d5)
        if best_broker is None or key > best_key:
            best_key = key
            best_broker = pb["broker"]
    return best_broker


def build_bpqs_scorecard(extracts: list[dict]) -> dict:
    """Build the full BPQS scorecard across multiple brokers.

    Args:
        extracts: List of structured extract dicts on the same ticker.

    Returns:
        Dict with per_broker scorecards, ranking, dimension winners,
        weakest dimension, and a summary string.
    """
    per_broker = [compute_bpqs(e) for e in extracts]

    # Ranking: normalized_score → total_score → D5 → D1 (descending).
    ranking_sorted = sorted(
        per_broker,
        key=lambda pb: (
            pb["normalized_score"],
            pb["total_score"],
            pb["dimensions"]["D5_methodology_clarity"]["score"],
            pb["dimensions"]["D1_numeric_grounding"]["score"],
        ),
        reverse=True,
    )
    ranking = [
        {"rank": i + 1, "broker": pb["broker"], "normalized_score": pb["normalized_score"]}
        for i, pb in enumerate(ranking_sorted)
    ]

    dimension_winners = {
        "D1_numeric_grounding": _dimension_winner(
            per_broker, "D1_numeric_grounding", ("hard_count", "total_fields")),
        "D2_time_bound_catalysts": _dimension_winner(
            per_broker, "D2_time_bound_catalysts", ("time_bound_count", "total")),
        "D5_methodology_clarity": _dimension_winner(
            per_broker, "D5_methodology_clarity", ("score",)),
        "D6_rating_band": _dimension_winner(
            per_broker, "D6_rating_band", ("score",)),
    }

    # Weakest dimension = lowest aggregate score across all brokers.
    dim_totals = {
        key: sum(pb["dimensions"][key]["score"] for pb in per_broker)
        for key in (
            "D1_numeric_grounding", "D2_time_bound_catalysts",
            "D4_segment_coverage", "D5_methodology_clarity", "D6_rating_band",
        )
    }
    weakest = min(dim_totals, key=dim_totals.get)

    # Summary
    leader = ranking[0]["broker"] if ranking else "n/a"
    d1w = dimension_winners.get("D1_numeric_grounding", "n/a")
    d2w = dimension_winners.get("D2_time_bound_catalysts", "n/a")
    d5w = dimension_winners.get("D5_methodology_clarity", "n/a")
    d6w = dimension_winners.get("D6_rating_band", "n/a")
    summary = (
        f"{leader} leads overall; D1 numeric grounding → {d1w}; "
        f"D2 time-binding → {d2w}; D5 methodology → {d5w}; "
        f"D6 rating band → {d6w}. D4 segment coverage blocked by missing "
        f"schema field (segment_revenue_breakout)."
    )

    return {
        "per_broker": per_broker,
        "ranking": ranking,
        "dimension_winners": dimension_winners,
        "weakest_dimension": weakest,
        "summary": summary,
    }


# ── Soft-fallback consensus ─────────────────────────────────────────────────

def bpqs_weighted_consensus(
    extracts: list[dict],
    consensus_target_price: float | None,
) -> dict:
    """Weight consensus TP toward higher-BPQS brokers.

    weight_i = bpqs_score_i / sum(bpqs_scores)
    weighted_tp = sum(tp_i * weight_i) for brokers with explicit TP.

    For 600353: only 国泰海通 has TP=27.83, so weighted = 27.83 (passthrough).
    """
    scorecards = [compute_bpqs(e) for e in extracts]

    tp_entries: list[dict] = []
    for e, sc in zip(extracts, scorecards):
        tp_field = e.get("target_price") or {}
        tp_value: float | None = None
        if isinstance(tp_field, dict):
            raw = tp_field.get("value")
            if raw is not None:
                try:
                    cleaned = str(raw).replace(",", "").replace("元", "").replace("¥", "").strip()
                    tp_value = float(cleaned)
                except (ValueError, TypeError):
                    tp_value = None
        if tp_value is not None:
            tp_entries.append({
                "broker": sc["broker"],
                "tp": tp_value,
                "bpqs_score": sc["total_score"],
            })

    if not tp_entries:
        return {
            "weighted_tp": consensus_target_price,
            "method": "no_broker_tp",
            "detail": "No broker has explicit TP; returning consensus_target_price unchanged.",
        }

    total_bpqs = sum(entry["bpqs_score"] for entry in tp_entries)
    if total_bpqs == 0:
        weighted_tp = sum(e["tp"] for e in tp_entries) / len(tp_entries)
        method = "simple_mean_zero_bpqs"
    else:
        weighted_tp = sum(e["tp"] * e["bpqs_score"] / total_bpqs for e in tp_entries)
        method = "bpqs_weighted" if len(tp_entries) > 1 else "single_broker_passthrough"

    return {
        "weighted_tp": round(weighted_tp, 4),
        "method": method,
        "entries": tp_entries,
        "detail": (
            f"Weighted TP across {len(tp_entries)} broker(s) with explicit TP. "
            f"Higher-BPQS brokers dominate the consensus."
        ),
    }
