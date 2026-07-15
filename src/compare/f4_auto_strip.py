"""f4_auto_strip.py — Auto-strip narrative premiums from broker target prices.

This is the #2 NOVEL feature of the ICM-Marcus project. It identifies
valuation premiums embedded in broker target prices (TPs) for catalysts
that are NOT yet realized in financials, and strips them out to produce
a "clean" comparable TP.

Example (600353 旭光电子):
    国泰海通 TP = ¥27.83, embeds 30% 核聚变 premium (unvalidated catalyst)
    Stripped TP = ¥27.83 / 1.30 = ¥21.42
    This reveals that ¥6.41 of the headline TP rests on an unvalidated catalyst.

Anti-hallucination contract:
    - PURE DETERMINISTIC COMPUTATION. NO LLM calls.
    - Premium percent MUST come from regex match on verbatim_quote fields.
    - If no premium pattern matches, premium_detected = False (do NOT invent).
    - stripped_tp math: tp / (1 + premium_pct/100).
    - Verbatim quotes in output are byte-copied from extract. Do NOT paraphrase.

Usage:
    from src.compare.f4_auto_strip import auto_strip_premium
    result = auto_strip_premium(extracts)
"""
from __future__ import annotations

import re
from typing import Any

# ── Fix 1: V2 Premium Detection Regex ───────────────────────────────────────
# Matches more broker phrasings than original (case-insensitive for English).
PREMIUM_PATTERNS: list[re.Pattern] = [
    # "30%溢价", "30%估值溢价"
    re.compile(r"(\d+(?:\.\d+)?)\s*%\s*(?:估值)?溢价"),
    # "溢价30%", "估值溢价30%"
    re.compile(r"(?:估值)?溢价\s*(\d+(?:\.\d+)?)\s*%"),
    # "1.3倍溢价", "1.3倍估值溢价"
    re.compile(r"(\d+(?:\.\d+)?)\s*倍\s*(?:估值)?溢价"),
    # English: "30% premium", "premium of 30%"
    re.compile(r"(\d+(?:\.\d+)?)\s*%\s*premium", re.IGNORECASE),
    # "给予1.3倍估值" → (1.3 - 1) * 100 = 30% premium
    re.compile(r"给予\s*(\d+(?:\.\d+)?)\s*倍\s*估值"),
]

# ── Fix 2: classify_catalyst() heuristic ────────────────────────────────────
REVENUE_AMOUNT_TOKEN = re.compile(r"\d+(?:\.\d+)?\s*(?:亿|万|元)")
MILESTONE_NAME_TOKEN = re.compile(
    r"(?:中标|签约|交付|量产|投产|达产|验收|合作|订单|合同|进入|获得|通过)"
)
FUNDRAISING_NEG = re.compile(r"(?:增发|定增|配股|募资|非公开发行)")

# ── Fix 4: Expanded falsification tiebreaker library ────────────────────────
FALSIFICATION_TRIGGERS = re.compile(
    r"(?:证伪|失败|未达|未实现|低于|下滑|下降|亏损|延后|推迟|取消|终止|"
    r"不达预期|低于预期|未及预期|落空|泡汤|破灭|证伪条件|触发条件|"
    r"falsif|fail|miss|delay|cancel|abort)",
    re.IGNORECASE,
)

# Catalysts that, when mentioned as the premium driver, indicate a narrative
# (non-realized) premium. The 600353 case: 核聚变 is commercially unproven.
NARRATIVE_CATALYST_TOKENS = ("核聚变", "聚变", "fusion", "托卡马克", "ITER")


def _safe_float(value: Any) -> float | None:
    """Parse a string/float/None to float, returning None on failure."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    s = str(value).strip()
    if not s or s.lower() in ("null", "none", "n/a", "未提及", "未明确"):
        return None
    s = re.sub(r"[亿元元%xX倍\',\s]+$", "", s)
    s = s.replace(",", "")
    try:
        return float(s)
    except ValueError:
        return None


def _broker_short(extract: dict) -> str:
    return extract.get("_broker_name") or extract.get("broker_name") or "未知券商"


def _broker_date(extract: dict) -> str:
    return extract.get("_report_date") or extract.get("report_date") or ""


def _get_target_price(extract: dict) -> float | None:
    """Extract target price from the structured extract.

    Schema: extract["target_price"] = {"value": "27.83", "verbatim_quote": "..."}
    """
    tp = extract.get("target_price")
    if tp is None:
        return None
    if isinstance(tp, dict):
        return _safe_float(tp.get("value"))
    if isinstance(tp, (int, float, str)):
        return _safe_float(tp)
    return None


def _get_current_price(extract: dict) -> float | None:
    """Extract current price. Looks for an explicit field first, then falls
    back to parsing the pe_by_year verbatim ('at current price ¥23.91').
    """
    # Explicit field (if schema ever adds it)
    cp = extract.get("current_price")
    cp_val = _safe_float(cp)
    if cp_val is not None:
        return cp_val
    # Fallback: parse from pe_by_year verbatim
    for pe in extract.get("pe_by_year", []) or []:
        v = pe.get("verbatim_quote", "")
        m = re.search(r"current price\s*[¥￥]?\s*(\d+(?:\.\d+)?)", v, re.IGNORECASE)
        if m:
            return float(m.group(1))
        m = re.search(r"[¥￥]\s*(\d+(?:\.\d+)?)\s*(?:对应|当前)", v)
        if m:
            return float(m.group(1))
    return None


def classify_catalyst(catalyst: dict) -> str:
    """Classify a catalyst as 'revenue' / 'milestone' / 'fundraising' / 'unclear'.

    Revenue catalysts mention a specific revenue amount (e.g., "中标5亿元订单").
    Milestone catalysts mention a deliverable event (e.g., "交付首台套").
    Fundraising catalysts mention 增发/定增/配股/募资.
    """
    name = catalyst.get("name", "") or ""
    verbatim = catalyst.get("verbatim_quote", "") or ""
    text = f"{name} {verbatim}"
    if FUNDRAISING_NEG.search(text):
        return "fundraising"
    if REVENUE_AMOUNT_TOKEN.search(text) and MILESTONE_NAME_TOKEN.search(text):
        return "revenue"
    if REVENUE_AMOUNT_TOKEN.search(text):
        return "revenue"
    if MILESTONE_NAME_TOKEN.search(text):
        return "milestone"
    return "unclear"


def detect_premium(extract: dict) -> dict | None:
    """Scan key_assumptions, valuation_method verbatim, and thesis_pillars
    for premium patterns. Returns the first match as:

        {"premium_pct": float, "catalyst": str, "evidence": str, "source_field": str}

    Returns None if no premium is detected.
    """
    candidates: list[tuple[str, str, str]] = []  # (verbatim, source_field, assumed_catalyst)

    # key_assumptions — highest priority (explicit valuation decomposition)
    for ka in extract.get("key_assumptions", []) or []:
        v = ka.get("verbatim_quote", "") or ""
        assumption = ka.get("assumption", "") or ""
        # Try to identify which catalyst the premium is for
        catalyst = _identify_premium_catalyst(v + " " + assumption)
        candidates.append((v, "key_assumptions", catalyst))
        if assumption and assumption != v:
            candidates.append((assumption, "key_assumptions.assumption", catalyst))

    # valuation_method_verbatim_quote
    vmv = extract.get("valuation_method_verbatim_quote", "") or ""
    if vmv:
        catalyst = _identify_premium_catalyst(vmv)
        candidates.append((vmv, "valuation_method_verbatim_quote", catalyst))

    # thesis_pillars verbatim
    for tp in extract.get("thesis_pillars", []) or []:
        v = tp.get("verbatim_quote", "") or ""
        if v:
            catalyst = _identify_premium_catalyst(v) or tp.get("pillar", "")
            candidates.append((v, "thesis_pillars", catalyst))

    # Scan each candidate for premium patterns
    for verbatim, source_field, assumed_catalyst in candidates:
        for pattern in PREMIUM_PATTERNS:
            m = pattern.search(verbatim)
            if not m:
                continue
            try:
                pct = float(m.group(1))
            except (ValueError, IndexError):
                continue
            # "给予1.3倍估值" pattern: percent = (multiplier - 1) * 100
            if "倍" in pattern.pattern and "估值" in pattern.pattern and "%" not in pattern.pattern:
                pct = (pct - 1.0) * 100.0
            # Sanity bounds: 5%–200% premium
            if pct < 5 or pct > 200:
                continue
            return {
                "premium_pct": pct,
                "catalyst": assumed_catalyst or "未明确",
                "evidence": verbatim,
                "source_field": source_field,
            }

    return None


def _identify_premium_catalyst(text: str) -> str:
    """Identify which catalyst a premium is for, based on narrative tokens
    mentioned near the premium percent. Returns the catalyst name or "".
    """
    for token in NARRATIVE_CATALYST_TOKENS:
        if token in text:
            return "核聚变"  # canonical name (matches thesis_drift_detector lexicon)
    # Fallback: look for any catalyst name from the extract that's mentioned
    # in the same verbatim. Caller should pass extract context for full match.
    return ""


def r1_catalyst_in_thesis_or_revenue(extract: dict, catalyst_name: str) -> bool:
    """R1: catalyst appears in thesis_pillars verbatim OR in same-period
    revenue context (catalyst verbatim mentions a revenue amount).

    A catalyst that is NOT in thesis_pillars and has no revenue amount is
    speculative — premium is not justified by the broker's own framework.
    """
    if not catalyst_name or catalyst_name == "未明确":
        # Cannot verify R1 without a catalyst name; conservatively True
        # (premium was detected, but we can't tell what it's for)
        return True

    # Check thesis_pillars
    for p in extract.get("thesis_pillars", []) or []:
        pillar = p.get("pillar", "") or ""
        v = p.get("verbatim_quote", "") or ""
        if catalyst_name in (pillar + v):
            return True

    # Check if any catalyst with this name has a revenue amount in verbatim
    for cat in extract.get("catalysts", []) or []:
        name = cat.get("name", "") or ""
        if catalyst_name in name:
            v = cat.get("verbatim_quote", "") or ""
            if REVENUE_AMOUNT_TOKEN.search(v):
                return True

    # Check key_assumptions (premium in key_assumptions = broker's own framework)
    for ka in extract.get("key_assumptions", []) or []:
        v = ka.get("verbatim_quote", "") or ""
        if catalyst_name in v:
            return True

    return False


def r2_catalyst_realized(extract: dict, catalyst_name: str, classification: str) -> tuple[bool, str]:
    """R2: Is the catalyst realized in current financials?

    Returns (realized: bool, reason: str).

    For revenue catalysts: check if revenue_forecast_by_year contains the
    catalyst's revenue amount in the current/next year (not just forward).
    For milestone catalysts: check if type == "firm" AND timing is present/past.
    For fundraising catalysts: always not realized in revenue.
    For unclear: conservatively not realized.
    """
    if classification == "fundraising":
        return (False, "fundraising catalyst — not realized in operating revenue")

    if classification == "unclear":
        return (False, "catalyst classification unclear — conservatively not realized")

    # Find the catalyst in the extract
    target_cat = None
    for cat in extract.get("catalysts", []) or []:
        name = cat.get("name", "") or ""
        if catalyst_name and catalyst_name in name:
            target_cat = cat
            break

    if target_cat is None:
        # Catalyst not found in catalysts list — likely a narrative/standalone
        # concept (e.g., 核聚变 as a thesis pillar, not a tracked catalyst)
        return (False, "catalyst is a narrative thesis pillar, not a tracked catalyst with financials")

    if classification == "milestone":
        cat_type = target_cat.get("type", "")
        timing = target_cat.get("timing", "") or ""
        if cat_type != "firm":
            return (False, f"catalyst type='{cat_type}' (not firm) — not realized")
        # Check timing: if it contains past/present markers, realized
        if any(tok in timing for tok in ("present", "past", "当前", "已", "现", "持续")):
            return (True, "milestone catalyst with present/past timing")
        # Future timing
        return (False, f"milestone catalyst timing='{timing}' is forward-looking")

    if classification == "revenue":
        # Check if revenue_forecast_by_year contains a revenue amount matching
        # the catalyst's verbatim. For 600353, 核聚变 has no revenue amount in
        # any forecast year (it's a forward-looking narrative).
        cat_v = target_cat.get("verbatim_quote", "") or ""
        cat_amount_match = REVENUE_AMOUNT_TOKEN.search(cat_v)
        if not cat_amount_match:
            return (False, "revenue catalyst has no explicit revenue amount in verbatim")
        # Extract the amount and check if it appears in any forecast year
        cat_amount_str = cat_amount_match.group(0)
        for rf in extract.get("revenue_forecast_by_year", []) or []:
            v = rf.get("verbatim_quote", "") or ""
            if cat_amount_str in v:
                return (True, f"revenue amount '{cat_amount_str}' found in forecast")
        return (False, "catalyst revenue amount not found in any forecast year")

    return (False, "unknown classification — conservatively not realized")


def _strip_one_broker(extract: dict) -> dict:
    """Compute the F4 auto-strip result for a single broker."""
    broker = _broker_short(extract)
    report_date = _broker_date(extract)

    tp = _get_target_price(extract)
    if tp is None:
        return {
            "broker": broker,
            "report_date": report_date,
            "status": "no_tp",
            "reason": "no target_price in extract",
        }

    current_price = _get_current_price(extract)

    # Detect premium
    premium = detect_premium(extract)

    if premium is None:
        # No premium detected — return headline TP as-is
        upside_headline = (
            (tp - current_price) / current_price * 100 if current_price else None
        )
        return {
            "broker": broker,
            "report_date": report_date,
            "status": "ok",
            "headline_tp": tp,
            "current_price": current_price,
            "premium_detected": False,
            "premium_pct": None,
            "premium_catalyst": None,
            "premium_evidence": None,
            "catalyst_classification": None,
            "r1_in_thesis": None,
            "r2_realized": None,
            "r2_reason": None,
            "stripped_tp": tp,
            "upside_to_headline": round(upside_headline, 2) if upside_headline is not None else None,
            "upside_to_stripped": round(upside_headline, 2) if upside_headline is not None else None,
            "verdict": "NO_PREMIUM",
        }

    # Premium detected — classify catalyst and run R1/R2 checks
    catalyst_name = premium["catalyst"]

    # Find the catalyst dict to classify (may not exist if catalyst is a
    # thesis-pillar-only concept like 核聚变 in 国泰's case)
    target_cat = None
    for cat in extract.get("catalysts", []) or []:
        name = cat.get("name", "") or ""
        if catalyst_name and catalyst_name in name:
            target_cat = cat
            break
    # If not in catalysts, synthesize a stub for classification
    if target_cat is None:
        target_cat = {"name": catalyst_name, "verbatim_quote": premium["evidence"]}

    classification = classify_catalyst(target_cat)
    r1 = r1_catalyst_in_thesis_or_revenue(extract, catalyst_name)
    r2, r2_reason = r2_catalyst_realized(extract, catalyst_name, classification)

    # Decide verdict
    if r2:
        # Premium is justified — catalyst is realized in financials
        verdict = "PREMIUM_REALIZED"
        stripped_tp = tp
    elif not r1:
        # Premium is speculative — catalyst not in broker's own framework
        verdict = "PREMIUM_SPECULATIVE"
        stripped_tp = tp  # don't strip; flag for review
    else:
        # R1=True, R2=False — premium is for an unrealized catalyst.
        # STRIP IT.
        verdict = "PREMIUM_STRIPPED"
        stripped_tp = round(tp / (1 + premium["premium_pct"] / 100), 2)

    upside_headline = (
        (tp - current_price) / current_price * 100 if current_price else None
    )
    upside_stripped = (
        (stripped_tp - current_price) / current_price * 100 if current_price else None
    )

    return {
        "broker": broker,
        "report_date": report_date,
        "status": "ok",
        "headline_tp": tp,
        "current_price": current_price,
        "premium_detected": True,
        "premium_pct": premium["premium_pct"],
        "premium_catalyst": catalyst_name,
        "premium_evidence": premium["evidence"],
        "premium_source_field": premium["source_field"],
        "catalyst_classification": classification,
        "r1_in_thesis": r1,
        "r2_realized": r2,
        "r2_reason": r2_reason,
        "stripped_tp": stripped_tp,
        "upside_to_headline": round(upside_headline, 2) if upside_headline is not None else None,
        "upside_to_stripped": round(upside_stripped, 2) if upside_stripped is not None else None,
        "verdict": verdict,
    }


def auto_strip_premium(extracts: list[dict]) -> dict:
    """Top-level entry: strip narrative premiums from each broker's TP.

    Returns a structured report with per-broker results, ranges, and a summary.
    Implements the N=1 hard rule (Fix 6): if only 1 broker has a TP, the
    `comparable_tp_range` is flagged as `single_broker` and the verdict_summary
    notes that cross-validation is not possible.
    """
    brokers_with_tp: list[dict] = []
    brokers_without_tp: list[dict] = []

    for extract in extracts:
        result = _strip_one_broker(extract)
        if result["status"] == "no_tp":
            brokers_without_tp.append(
                {
                    "broker": result["broker"],
                    "report_date": result["report_date"],
                    "reason": result["reason"],
                }
            )
        else:
            brokers_with_tp.append(result)

    # Compute ranges
    tp_values = [b["stripped_tp"] for b in brokers_with_tp if b.get("stripped_tp") is not None]
    headline_values = [b["headline_tp"] for b in brokers_with_tp if b.get("headline_tp") is not None]

    if len(tp_values) == 0:
        comparable_range = {"low": None, "high": None, "count": 0}
    elif len(tp_values) == 1:
        comparable_range = {
            "low": tp_values[0],
            "high": tp_values[0],
            "count": 1,
            "status": "single_broker",
            "note": "Only 1 broker has TP; cannot cross-validate premium",
        }
    else:
        comparable_range = {
            "low": min(tp_values),
            "high": max(tp_values),
            "count": len(tp_values),
        }

    headline_range = (
        {
            "low": min(headline_values),
            "high": max(headline_values),
            "count": len(headline_values),
        }
        if headline_values
        else {"low": None, "high": None, "count": 0}
    )

    # Build verdict summary
    stripped_brokers = [b for b in brokers_with_tp if b.get("verdict") == "PREMIUM_STRIPPED"]
    if stripped_brokers:
        parts = []
        for b in stripped_brokers:
            parts.append(
                f"{b['broker']}'s ¥{b['headline_tp']:.2f} embeds "
                f"{b['premium_pct']:.1f}% {b['premium_catalyst']} premium → "
                f"stripped to ¥{b['stripped_tp']:.2f} "
                f"(-{(b['headline_tp'] - b['stripped_tp']) / b['headline_tp'] * 100:.1f}% from headline)"
            )
        summary = (
            f"{len(brokers_with_tp)} of {len(extracts)} brokers have TP; "
            + "; ".join(parts)
        )
    elif brokers_with_tp:
        summary = (
            f"{len(brokers_with_tp)} of {len(extracts)} brokers have TP; "
            "no narrative premiums detected"
        )
    else:
        summary = "No brokers have a target price in this comparison set"

    return {
        "brokers_with_tp": brokers_with_tp,
        "brokers_without_tp": brokers_without_tp,
        "comparable_tp_range": comparable_range,
        "headline_tp_range": headline_range,
        "verdict_summary": summary,
    }
