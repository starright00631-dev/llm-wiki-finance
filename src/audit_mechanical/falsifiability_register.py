# falsifiability_register.py -- Falsifiability Register (#3 feature)
#
# Scores how testable each broker's thesis is, based on whether catalysts
# and falsification criteria carry numeric triggers and real time bounds.
# Pure deterministic computation: no LLM calls, no network, no inference.
# Numeric triggers come from regex on verbatim_quote / numeric_trigger only.
#
# Closes the "vague thesis" exploit: a broker can assert "growth will be
# strong" without ever specifying a number or a date by which the claim
# could be falsified. This register makes that defect visible per-broker.

from __future__ import annotations

import re

# ── Module-level patterns (compiled once) ───────────────────────────────────

_PLACEHOLDERS = {
    "未明确", "未指定", "不确定", "暂无", "TBD", "N/A", "n/a", "NA",
    "无", "未提及", "",
}

_RELATIVE_TIME_RE = re.compile(
    r"(?:今年|明年|后年|今年内|明年内|未来|期内|期外|短期内|中期|长期"
    r"|this year|next year|within \d+ (?:year|month|quarter)"
    r"|\d+ (?:年|个月|季度)内)"
)

_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_FORECAST_YEAR_RE = re.compile(r"\d{4}E")
_BARE_YEAR_RE = re.compile(r"\b(20\d{2})\b")

# HARD numeric: number + unit (% / 亿 / 万 / 元 / x / 倍)
_HARD_NUMERIC_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*(?:%|亿|万|元|x|倍)")
_VAGUE_NUM_RE = re.compile(r"(翻倍|翻番|翻三倍|增长一倍|翻两番)")
_BARE_NUM_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)")


# ── Fix 1: is_time_bound — 6-layer predicate ───────────────────────────────


def is_time_bound(date_str: str, report_date: str) -> bool:
    """Return True iff ``date_str`` is a real event date distinct from
    ``report_date``.

    6 layers, short-circuit on first definitive answer:
      1. Placeholder rejection (未明确, N/A, empty, …)
      2. ISO dates (YYYY-MM-DD) — time-bound iff any differ from report_date
      3. Forecast-year notation (2025E, 2026E)
      4. Bare year (2025, 2026) — time-bound iff >= report year
      5. Relative time words (今年, 明年, within N years, …)
      6. Unrecognized format — conservative False
    """
    if not date_str or not isinstance(date_str, str):
        return False

    s = date_str.strip()

    # Layer 1: placeholder rejection
    if s in _PLACEHOLDERS:
        return False

    # Layer 2: ISO dates
    iso_dates = _ISO_DATE_RE.findall(s)
    if iso_dates:
        non_report = [d for d in iso_dates if d != report_date]
        return bool(non_report)

    # Layer 3: forecast-year notation
    if _FORECAST_YEAR_RE.search(s):
        return True

    # Layer 4: bare year
    bare_years = _BARE_YEAR_RE.findall(s)
    if bare_years:
        try:
            report_year = (
                int(report_date[:4])
                if report_date and report_date[:4].isdigit()
                else None
            )
            if report_year:
                return any(int(y) >= report_year for y in bare_years)
        except (ValueError, IndexError):
            pass
        return True

    # Layer 5: relative time words
    if _RELATIVE_TIME_RE.search(s):
        return True

    # Layer 6: unrecognized
    return False


# ── Fix 2: is_truly_numeric — 4-tier predicate ──────────────────────────────


def is_truly_numeric(trigger) -> tuple[str, str | None]:
    """Classify ``trigger`` into a numeric tier.

    Returns ``(tier, numeric_value)``:
      - HARD: number + unit (% / 亿 / 万 / 元 / x / 倍)
      - SOFT: bare number without unit
      - VAGUE_NUM: word numbers (翻倍, 翻番)
      - NULL: no numeric content
    """
    if not trigger or not isinstance(trigger, str):
        return ("NULL", None)

    s = trigger.strip()
    if not s or s.lower() in ("null", "none", "n/a", "未提及", "未明确"):
        return ("NULL", None)

    m = _HARD_NUMERIC_RE.search(s)
    if m:
        return ("HARD", m.group(1))

    m = _VAGUE_NUM_RE.search(s)
    if m:
        return ("VAGUE_NUM", "2x")

    m = _BARE_NUM_RE.search(s)
    if m:
        return ("SOFT", m.group(1))

    return ("NULL", None)


# ── Scoring helpers ─────────────────────────────────────────────────────────


def _score_catalyst(time_bound: bool, numeric_tier: str, cat_type: str) -> int:
    """0-4 score: firm=2pts, time_bound=1pt, HARD numeric=1pt."""
    score = 0
    if cat_type == "firm":
        score += 2
    if time_bound:
        score += 1
    if numeric_tier == "HARD":
        score += 1
    return score


def _score_falsification(numeric_tier: str, date_time_bound: bool) -> int:
    """0-3 score: HARD=2pts, date_time_bound=1pt."""
    score = 0
    if numeric_tier == "HARD":
        score += 2
    if date_time_bound:
        score += 1
    return score


def _failure_modes(
    catalysts: list, falsifications: list, report_date: str = ""
) -> dict:
    """Distribution of why items are unfalsifiable."""
    modes = {
        "no_numeric": 0,
        "no_time_bound": 0,
        "hoped_not_firm": 0,
        "report_date_artifact": 0,
    }
    for c in catalysts:
        if c["numeric_tier"] == "NULL":
            modes["no_numeric"] += 1
        if not c["time_bound"]:
            modes["no_time_bound"] += 1
        if c["type"] != "firm":
            modes["hoped_not_firm"] += 1
    for f in falsifications:
        if f["numeric_tier"] == "NULL":
            modes["no_numeric"] += 1
        if not f["date_time_bound"]:
            modes["no_time_bound"] += 1
            # Detect report_date artifact: source_date copied from report_date
            if f.get("source_date") and f["source_date"] == report_date:
                modes["report_date_artifact"] += 1
    return modes


# ── Fix 3: Per-broker scorecard ─────────────────────────────────────────────


def compute_falsifiability(extract: dict) -> dict:
    """Build a per-broker falsifiability scorecard from a structured extract."""
    broker = extract.get("_broker_name", extract.get("broker_name", "未知券商"))
    report_date = extract.get("_report_date", extract.get("report_date", ""))

    catalysts = extract.get("catalysts", []) or []
    fals_criteria = extract.get("falsification_criteria", []) or []

    # Score each catalyst
    catalyst_scores = []
    for cat in catalysts:
        timing = cat.get("timing", "")
        time_bound = is_time_bound(timing, report_date)
        verbatim = cat.get("verbatim_quote", "")
        numeric_tier, numeric_val = is_truly_numeric(verbatim)
        catalyst_scores.append({
            "name": cat.get("name", ""),
            "type": cat.get("type", ""),
            "timing": timing,
            "time_bound": time_bound,
            "numeric_tier": numeric_tier,
            "numeric_value": numeric_val,
            "score": _score_catalyst(time_bound, numeric_tier, cat.get("type")),
        })

    # Score each falsification criterion
    fals_scores = []
    for fc in fals_criteria:
        trigger = fc.get("numeric_trigger")
        trigger_tier, trigger_val = is_truly_numeric(trigger)
        source_date = fc.get("source_date", "")
        date_time_bound = is_time_bound(source_date, report_date)
        fals_scores.append({
            "criterion": fc.get("criterion", fc.get("claim", "")),
            "numeric_trigger": trigger,
            "numeric_tier": trigger_tier,
            "numeric_value": trigger_val,
            "source_date": source_date,
            "date_time_bound": date_time_bound,
            "score": _score_falsification(trigger_tier, date_time_bound),
        })

    # Aggregate — weighted formula.
    # Falsification criteria are the PRIMARY testability signal (weight 0.7):
    # they explicitly state "the thesis dies if X happens". Catalysts are
    # secondary (weight 0.3): they describe what the broker thinks will go right
    # but don't inherently make the thesis falsifiable.
    # Mixing them with equal weight dilutes strong falsification_criteria when
    # a broker has many catalysts (e.g., 浙商: 2/3 criteria numeric, but 14
    # catalysts mostly non-numeric → equal-weight ratio collapses to 0.176).
    cat_hard = sum(1 for c in catalyst_scores if c["numeric_tier"] == "HARD")
    cat_time_bound = sum(1 for c in catalyst_scores if c["time_bound"])
    fals_hard = sum(1 for f in fals_scores if f["numeric_tier"] == "HARD")
    fals_time_bound = sum(1 for f in fals_scores if f["date_time_bound"])

    hard_count = cat_hard + fals_hard
    time_bound_count = cat_time_bound + fals_time_bound
    total_scoreable = len(catalyst_scores) + len(fals_scores)

    fals_ratio = (
        (fals_hard + fals_time_bound) / (2 * len(fals_scores))
        if fals_scores
        else None
    )
    cat_ratio = (
        (cat_hard + cat_time_bound) / (2 * len(catalyst_scores))
        if catalyst_scores
        else None
    )

    if fals_ratio is not None and cat_ratio is not None:
        falsifiability_ratio = 0.7 * fals_ratio + 0.3 * cat_ratio
    elif fals_ratio is not None:
        falsifiability_ratio = fals_ratio
    elif cat_ratio is not None:
        falsifiability_ratio = cat_ratio
    else:
        falsifiability_ratio = 0.0

    if falsifiability_ratio >= 0.5:
        verdict = "FALSIFIABLE"
    elif falsifiability_ratio >= 0.25:
        verdict = "PARTIALLY_FALSIFIABLE"
    else:
        verdict = "UNFALSIFIABLE"

    return {
        "broker": broker,
        "report_date": report_date,
        "verdict": verdict,
        "falsifiability_ratio": round(falsifiability_ratio, 3),
        "catalyst_count": len(catalyst_scores),
        "falsification_criteria_count": len(fals_scores),
        "hard_numeric_count": hard_count,
        "time_bound_count": time_bound_count,
        "catalyst_scores": catalyst_scores,
        "falsification_scores": fals_scores,
        "failure_mode_distribution": _failure_modes(
            catalyst_scores, fals_scores, report_date
        ),
    }


# ── Top-level register ─────────────────────────────────────────────────────


def build_falsifiability_register(extracts: list[dict]) -> dict:
    """Build the cross-broker falsifiability register.

    Returns per-broker scorecards, a cross-broker summary, and red flags
    surfacing the most visible unfalsifiability defects.
    """
    per_broker = [compute_falsifiability(e) for e in extracts]

    # Cross-broker summary
    verdicts = {b["broker"]: b["verdict"] for b in per_broker}
    ratios = {b["broker"]: b["falsifiability_ratio"] for b in per_broker}
    most_falsifiable = max(ratios, key=ratios.get) if ratios else ""
    least_falsifiable = min(ratios, key=ratios.get) if ratios else ""
    average_ratio = (
        round(sum(ratios.values()) / len(ratios), 3) if ratios else 0
    )

    # Red flags — surface the most visible unfalsifiability defects
    red_flags: list[str] = []
    for b in per_broker:
        broker = b["broker"]
        report_date = b["report_date"]
        cat_scores = b["catalyst_scores"]
        fals_scores = b["falsification_scores"]

        # All falsification_criteria have source_date == report_date (artifact)
        if fals_scores:
            artifact_count = sum(
                1
                for f in fals_scores
                if f.get("source_date") and f["source_date"] == report_date
            )
            if artifact_count == len(fals_scores) and artifact_count > 0:
                red_flags.append(
                    f"{broker}: {artifact_count}/{len(fals_scores)} "
                    f"falsification_criteria have source_date == report_date "
                    f"(artifact, not real time bound)"
                )

        # No catalysts with numeric triggers
        hard_cats = sum(1 for c in cat_scores if c["numeric_tier"] == "HARD")
        if cat_scores and hard_cats == 0:
            red_flags.append(
                f"{broker}: 0/{len(cat_scores)} catalysts have numeric triggers"
            )

        # No falsification_criteria with numeric triggers
        hard_fals = sum(1 for f in fals_scores if f["numeric_tier"] == "HARD")
        if fals_scores and hard_fals == 0:
            red_flags.append(
                f"{broker}: 0/{len(fals_scores)} falsification_criteria have "
                f"numeric triggers"
            )

        # All catalysts are "hoped" (none firm)
        firm_cats = sum(1 for c in cat_scores if c["type"] == "firm")
        if cat_scores and firm_cats == 0:
            red_flags.append(
                f"{broker}: 0/{len(cat_scores)} catalysts are firm (all hoped)"
            )

    return {
        "per_broker": per_broker,
        "cross_broker_summary": {
            "most_falsifiable": most_falsifiable,
            "least_falsifiable": least_falsifiable,
            "average_ratio": average_ratio,
            "verdicts": verdicts,
        },
        "red_flags": red_flags,
    }
