"""thesis_drift_detector.py — Detect thesis drift across N broker reports on the same ticker.

This module is the #1 NOVEL feature of the ICM-Marcus finance wiki: it surfaces how
a stock's bull thesis shifted across multiple broker reports over time. It consumes
structured extracts (dicts) produced by src/compare/structured_extract.py and outputs
a drift report with verdict, concept trajectories, rating class, and revenue drift.

Anti-hallucination contract:
  - PURE DETERMINISTIC COMPUTATION on structured extract dicts. NO LLM calls.
  - Do NOT invent data. If a field is missing, treat as empty/None.
  - All concept matching uses the CONCEPT_LEXICON alias list — no fuzzy matching,
    no semantic inference.
  - Verbatim quotes in output are byte-copied from the extract's verbatim_quote fields.
  - If a concept cannot be classified, prominence = "SILENT" with reason.

Usage:
    from src.compare.thesis_drift_detector import detect_thesis_drift
    result = detect_thesis_drift([extract1, extract2, extract3])
"""
from __future__ import annotations

import re
from typing import Any


# ── Concept Lexicon (10 concepts with aliases) ─────────────────────────────

CONCEPT_LEXICON = {
    "核聚变": ["核聚变", "聚变", "fusion", "托卡马克", "ITER", "核电聚变"],
    "氮化铝": ["氮化铝", "AlN", "氮化铝陶瓷", "AlN陶瓷", "氮化物陶瓷"],
    "军工": ["军工", "军事", "国防", "军用", "航空航天军工", "army"],
    "真空灭弧室": ["真空灭弧室", "灭弧室", "vacuum interrupter", "VI"],
    "电网": ["电网", "智能电网", "power grid", "特高压", "输配电"],
    "大功率激光器": ["大功率激光器", "激光器", "high-power laser"],
    "电子射频管": ["电子射频管", "射频管", "RF tube", "电子管"],
    "功率半导体": ["功率半导体", "IGBT", "SiC", "功率器件"],
    "新能源": ["新能源", "储能", "new energy", "光伏", "风电"],
    "航空航天": ["航空航天", "航空", "航天", "aerospace", "卫星"],
}

# Prominence ranks (lower number = higher prominence)
_STANDALONE = 1
_HEADLINE = 2
_DEMOTED = 3
_SILENT = 4
# Intermediate ranks (refined to one of the 4 final ranks)
_CATALYST = 10
_SUMMARY = 11
_RISK = 12

_RANK_NAME = {1: "STANDALONE", 2: "HEADLINE", 3: "DEMOTED", 4: "SILENT"}


# ── Helpers ─────────────────────────────────────────────────────────────────

def _safe_float(value: Any) -> float | None:
    """Parse a string/float/None to float, returning None on failure."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s or s.lower() in ("null", "none", "n/a", "未提及"):
        return None
    s = re.sub(r"[亿元元%xX倍',\s]+$", "", s)
    s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def _rating_class(rating: str) -> str:
    """Collapse 5 canonical ratings into 3 classes.

    B (buyish): 买入, 增持, 推荐, 优于大市
    N (neutral): 中性, 同步大市
    S (sellish): 减持, 卖出, 落后大市
    """
    r = (rating or "").strip()
    if r in ("买入", "增持", "推荐", "优于大市", "overweight", "buy"):
        return "B"
    if r in ("中性", "同步大市", "neutral"):
        return "N"
    if r in ("减持", "卖出", "落后大市", "sell", "underweight"):
        return "S"
    return "?"


def _broker_short(e: dict) -> str:
    return e.get("_broker_name") or e.get("broker_name") or "未知券商"


def _broker_date(e: dict) -> str:
    return e.get("_report_date") or e.get("report_date") or ""


def _broker_label(e: dict) -> str:
    return f"{_broker_short(e)} {_broker_date(e)}".strip()


def _find_alias(aliases: list[str], *texts: str) -> str | None:
    """Return the first alias found in the combined texts, or None.

    ASCII aliases are matched case-insensitively; CJK aliases are matched
    as exact substrings (no case folding).
    """
    combined = " ".join(t or "" for t in texts)
    if not combined:
        return None
    lower = combined.lower()
    for a in aliases:
        if a.isascii():
            if a.lower() in lower:
                return a
        elif a in combined:
            return a
    return None


def _collect_aliases(extract: dict, aliases: list[str]) -> list[str]:
    """Collect all aliases that appear anywhere in the extract (for reporting)."""
    texts: list[str] = []
    for ka in extract.get("key_assumptions", []) or []:
        texts += [ka.get("name", ""), ka.get("verbatim_quote", "")]
    for tp in extract.get("thesis_pillars", []) or []:
        texts += [tp.get("pillar", ""), tp.get("verbatim_quote", "")]
    for cat in extract.get("catalysts", []) or []:
        if cat.get("type") == "firm":
            texts += [cat.get("name", ""), cat.get("verbatim_quote", "")]
    texts.append(extract.get("summary", ""))
    for rf in extract.get("risk_factors", []) or []:
        texts.append(rf.get("name", ""))
    combined = " ".join(texts)
    lower = combined.lower()
    return [a for a in aliases
            if (a.isascii() and a.lower() in lower) or (not a.isascii() and a in combined)]


# ── Prominence Classification ───────────────────────────────────────────────

def _raw_prominence(extract: dict, aliases: list[str]) -> tuple[int, str]:
    """Determine raw prominence (before DEMOTED refinement).

    Uses field priority (highest first):
      1. key_assumptions[*].verbatim_quote → STANDALONE
      2. thesis_pillars[*].pillar + verbatim_quote → HEADLINE
      3. catalysts[*].name + verbatim_quote (FIRM only) → CATALYST (refined later)
      4. summary → SUMMARY (treated as SILENT for prominence)
      5. risk_factors[*].name → RISK (treated as SILENT)

    Only "firm" catalysts count; "hoped" catalysts are forward-looking and not
    part of the current thesis.
    """
    # 1. key_assumptions → STANDALONE
    for ka in extract.get("key_assumptions", []) or []:
        if _find_alias(aliases, ka.get("name", ""), ka.get("verbatim_quote", "")):
            return _STANDALONE, f"key_assumptions: {ka.get('verbatim_quote') or ka.get('name', '')}"
    # 2. thesis_pillars → HEADLINE
    for tp in extract.get("thesis_pillars", []) or []:
        if _find_alias(aliases, tp.get("pillar", ""), tp.get("verbatim_quote", "")):
            return _HEADLINE, f"thesis_pillars: {tp.get('verbatim_quote') or tp.get('pillar', '')}"
    # 3. firm catalysts → CATALYST
    for cat in extract.get("catalysts", []) or []:
        if cat.get("type", "hoped") != "firm":
            continue
        if _find_alias(aliases, cat.get("name", ""), cat.get("verbatim_quote", "")):
            return _CATALYST, f"catalysts (firm): {cat.get('name', '')}"
    # 4. summary → SUMMARY
    alias = _find_alias(aliases, extract.get("summary", ""))
    if alias:
        return _SUMMARY, f"summary mention only: {alias}"
    # 5. risk_factors → RISK
    for rf in extract.get("risk_factors", []) or []:
        if _find_alias(aliases, rf.get("name", "")):
            return _RISK, f"risk_factor only: {rf.get('name', '')}"
    return _SILENT, "not mentioned"


def _classify_prominence(extract: dict, concept: str, aliases: list[str]) -> tuple[int, str]:
    """Classify prominence for one (broker, concept) pair. Returns (rank, evidence).

    Applies the DEMOTED rule: if a concept is in firm catalysts but NOT in
    thesis_pillars/key_assumptions, AND another concept is STANDALONE/HEADLINE,
    then DEMOTED; else HEADLINE (the catalyst is the highest prominence present).
    """
    raw, evidence = _raw_prominence(extract, aliases)
    if raw == _CATALYST:
        has_higher = False
        for oc, oa in CONCEPT_LEXICON.items():
            if oc == concept:
                continue
            orank, _ = _raw_prominence(extract, oa)
            if orank in (_STANDALONE, _HEADLINE):
                has_higher = True
                break
        return (_DEMOTED if has_higher else _HEADLINE), evidence
    if raw in (_SUMMARY, _RISK):
        return _SILENT, evidence
    return raw, evidence


# ── Verdict Logic ───────────────────────────────────────────────────────────

def _verdict(trajectories: list[dict]) -> tuple[str, str]:
    """Determine verdict from concept trajectories. Mutually exclusive, first match wins.

    1. SWAPPED: concept A was HEADLINE/STANDALONE in earliest AND SILENT/DEMOTED in
       latest, AND a DIFFERENT concept B is now HEADLINE/STANDALONE.
    2. DRIFTING: ≥2 concepts changed prominence rank by ≥2 levels.
    3. EVOLVING: ≥1 concept went SILENT→HEADLINE/STANDALONE (new headline added).
    4. STABLE: none of the above.
    """
    if not trajectories or len(trajectories[0]["_ranks"]) < 2:
        return "STABLE", "insufficient data for drift comparison"

    earliest = {t["concept"]: t["_ranks"][0] for t in trajectories}
    latest = {t["concept"]: t["_ranks"][-1] for t in trajectories}

    # 1. SWAPPED
    for concept, e_rank in earliest.items():
        l_rank = latest.get(concept, _SILENT)
        if e_rank in (_HEADLINE, _STANDALONE) and l_rank in (_SILENT, _DEMOTED):
            for other, o_rank in latest.items():
                if other != concept and o_rank in (_HEADLINE, _STANDALONE):
                    return ("SWAPPED",
                            f"{concept} was {_RANK_NAME[e_rank]} in earliest broker, "
                            f"now {_RANK_NAME[l_rank]}; {other} is now {_RANK_NAME[o_rank]}")

    # 2. DRIFTING
    drift_count = sum(1 for c in earliest
                      if abs(earliest[c] - latest.get(c, _SILENT)) >= 2)
    if drift_count >= 2:
        return ("DRIFTING", f"{drift_count} concepts changed prominence rank by ≥2 levels")

    # 3. EVOLVING
    silent_to_headline = any(
        earliest[c] == _SILENT and latest.get(c) in (_HEADLINE, _STANDALONE)
        for c in earliest
    )
    if silent_to_headline:
        return ("EVOLVING", "≥1 concept went from SILENT to HEADLINE/STANDALONE")

    # 4. STABLE
    return ("STABLE", "no significant thesis drift detected")


# ── Revenue Drift ───────────────────────────────────────────────────────────

def _revenue_drift(extracts: list[dict]) -> tuple[bool, dict | None]:
    """Check revenue drift between earliest and latest broker.

    flag = True iff the latest broker's revenue forecast for the first common
    forecast year differs from the earliest broker's by ≥30%.
    """
    if len(extracts) < 2:
        return False, None
    er = {item.get("year", ""): _safe_float(item.get("value"))
          for item in extracts[0].get("revenue_forecast_by_year", []) or []}
    lr = {item.get("year", ""): _safe_float(item.get("value"))
          for item in extracts[-1].get("revenue_forecast_by_year", []) or []}
    common = sorted(set(er.keys()) & set(lr.keys()))
    if not common:
        return False, None
    year = common[0]
    ev, lv = er[year], lr[year]
    if ev is None or lv is None or ev == 0:
        return False, None
    drift_pct = abs(ev - lv) / abs(ev) * 100
    return drift_pct >= 30, {
        "year": year,
        "earliest_value": ev,
        "latest_value": lv,
        "drift_pct": round(drift_pct, 2),
    }


# ── Main Entry Point ────────────────────────────────────────────────────────

def detect_thesis_drift(extracts: list[dict]) -> dict:
    """Detect thesis drift across N broker reports on the same ticker.

    Args:
        extracts: List of structured extract dicts (from structured_extract.py),
                  sorted or unsorted. Must have ≥2 extracts for meaningful drift.

    Returns:
        Dict with verdict, concept_trajectories, rating info, and revenue drift.
    """
    if len(extracts) < 2:
        raise ValueError(
            f"Thesis drift detection requires ≥2 extracts, got {len(extracts)}."
        )

    sorted_extracts = sorted(extracts, key=lambda e: e.get("_report_date", "") or "")

    # Classify prominence for each (broker, concept) pair
    trajectories = []
    for concept, aliases in CONCEPT_LEXICON.items():
        per_broker = []
        ranks = []
        all_matched: list[str] = []
        for e in sorted_extracts:
            rank, evidence = _classify_prominence(e, concept, aliases)
            for a in _collect_aliases(e, aliases):
                if a not in all_matched:
                    all_matched.append(a)
            per_broker.append({
                "broker": _broker_short(e),
                "date": _broker_date(e),
                "prominence": _RANK_NAME.get(rank, "UNCLASSIFIED"),
                "evidence": evidence,
            })
            ranks.append(rank)
        trajectories.append({
            "concept": concept,
            "aliases_matched": all_matched,
            "per_broker_prominence": per_broker,
            "trajectory_summary": " → ".join(_RANK_NAME.get(r, "?") for r in ranks),
            "_ranks": ranks,
        })

    verdict, reason = _verdict(trajectories)

    # Rating classes
    rating_classes = []
    prev_class: str | None = None
    rating_class_unchanged = True
    for e in sorted_extracts:
        rating = e.get("rating") or ""
        cls = _rating_class(rating)
        rating_classes.append({"broker": _broker_short(e), "rating": rating, "class": cls})
        if prev_class is not None and cls != prev_class:
            rating_class_unchanged = False
        prev_class = cls

    rev_flag, rev_detail = _revenue_drift(sorted_extracts)

    # Strip internal fields before returning
    clean_trajectories = [
        {k: v for k, v in t.items() if not k.startswith("_")}
        for t in trajectories
    ]

    return {
        "verdict": verdict,
        "verdict_reason": reason,
        "concept_trajectories": clean_trajectories,
        "rating_class_unchanged": rating_class_unchanged,
        "rating_classes": rating_classes,
        "revenue_drift_flag": rev_flag,
        "revenue_drift_detail": rev_detail,
        "brokers_chronological": [_broker_label(e) for e in sorted_extracts],
    }