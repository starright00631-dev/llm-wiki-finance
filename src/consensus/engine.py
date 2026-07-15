"""Multi-report consensus engine — fuses target prices and ratings across brokers."""
import argparse
import json
import re
import sys
from datetime import datetime, date
from pathlib import Path


# ---------------------------------------------------------------------------
# Broker extraction
# ---------------------------------------------------------------------------

# YAML frontmatter block at the very start of the file: leading --- ... ---.
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?\n)---\s*\n", re.DOTALL)

# `broker:` line inside frontmatter. Accepts quoted ("东北证券") or bare values.
_FRONTMATTER_BROKER_RE = re.compile(r'^broker:\s*"?([^"\n]+?)"?\s*$', re.MULTILINE)

# Literal broker prefixes (NO greedy \S+ — that swallowed file paths and
# produced values like "600353\2024-07-11_东北证券"). Optional 证券/君安/公司
# suffix so we return the full house style (e.g. "东北证券", "国泰君安").
_BROKER_PATTERN = re.compile(
    r"(国泰海通|国泰君安|申万宏源|中金|东北|浙商|中信|华泰|海通|招商|广发|兴业|"
    r"光大|安信|平安|长江|国信|方正|华西|华安|东方|东吴|国元|西部|山西|西南|"
    r"天风|华创|开源|华鑫|财通|华林|瑞银|高盛|摩根|美林)(证券|君安|公司)?"
)


def _split_frontmatter(text):
    """Return (frontmatter_text, body_text). Frontmatter may be empty."""
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return "", text
    return m.group(1), text[m.end():]


def _extract_broker(text):
    """Extract a clean broker name.

    Strategy (per FIX 1): prefer the `broker:` field from YAML frontmatter
    (most reliable — parsed from the source PDF filename at ingest time).
    Fall back to a literal-prefix regex on the BODY ONLY (never the file path)
    so we never produce path-contaminated names like "600353\\2024-07-11_东北证券".
    """
    fm, body = _split_frontmatter(text)
    fm_match = _FRONTMATTER_BROKER_RE.search(fm)
    if fm_match:
        return fm_match.group(1).strip()

    m = _BROKER_PATTERN.search(body)
    if m:
        return (m.group(1) + (m.group(2) or "")).strip()
    return "未知"


# ---------------------------------------------------------------------------
# Staleness tracking (DEFECT 2)
# ---------------------------------------------------------------------------

def _compute_staleness(date_str):
    """Return (staleness_days, staleness_status) for a YYYY-MM-DD date string.

    staleness_status buckets:
      - fresh       : < 90 days old (or unparseable date)
      - stale       : 90-179 days old
      - very_stale  : >= 180 days old
    """
    today = date.today()
    try:
        report_date = datetime.strptime(date_str, "%Y-%m-%d").date()
        staleness_days = (today - report_date).days
    except (ValueError, TypeError):
        staleness_days = None

    staleness_status = (
        "fresh" if staleness_days is None or staleness_days < 90
        else "stale" if staleness_days < 180
        else "very_stale"
    )
    return staleness_days, staleness_status


# ---------------------------------------------------------------------------
# Rating action extraction (DEFECT 3)
# ---------------------------------------------------------------------------

# Order matters: "首次覆盖" must win over generic "维持"/"上调"/"下调" mentions
# because a首次覆盖 report often also contains phrases like "维持...评级定义".
_RATING_ACTION_PATTERNS = [
    (re.compile(r"首次覆盖"), "initiate"),
    (re.compile(r"维持"), "maintain"),
    (re.compile(r"上调"), "upgrade"),
    (re.compile(r"下调"), "downgrade"),
]


def _extract_rating_action(text):
    """Extract the rating action: initiate / maintain / upgrade / downgrade / unknown.

    Scans the full text for the first matching action keyword. 首次覆盖 is
    checked first because first-coverage reports frequently reuse 维持/上调
    boilerplate from rating-definition tables.
    """
    for pattern, action in _RATING_ACTION_PATTERNS:
        if pattern.search(text):
            return action
    return "unknown"


# ---------------------------------------------------------------------------
# Broker metadata: analyst & report_type (DEFECT 5)
# ---------------------------------------------------------------------------

# Accepts `analyst:` or `analysts:`. Captures the rest of the line, which may be
# a YAML list (["徐强"]) or a bare scalar.
_FRONTMATTER_ANALYST_RE = re.compile(
    r'^analysts?\s*:\s*(.+?)\s*$', re.MULTILINE
)

# Optional `report_type:` field in frontmatter.
_FRONTMATTER_REPORT_TYPE_RE = re.compile(
    r'^report_type\s*:\s*"?([^"\n]+?)"?\s*$', re.MULTILINE
)


def _extract_analyst(frontmatter):
    """Extract analyst name(s) from frontmatter.

    Returns a comma-joined string (e.g. "邱世梁, 周向昉") or None.
    Handles YAML list form ["邱世梁", "周向昉"] and bare scalars.
    """
    m = _FRONTMATTER_ANALYST_RE.search(frontmatter)
    if not m:
        return None
    raw = m.group(1).strip()
    # YAML list form: ["徐强"] or ["邱世梁", "周向昉"]
    if raw.startswith("["):
        names = re.findall(r'"([^"]+)"', raw)
        if names:
            return ", ".join(names)
        # Fall back to bare tokens inside brackets
        inner = raw.strip("[]")
        names = [n.strip().strip('"').strip("'") for n in inner.split(",") if n.strip()]
        if names:
            return ", ".join(names)
    # Bare scalar — strip wrapping quotes
    return raw.strip('"').strip("'") or None


def _extract_report_type(frontmatter, body):
    """Extract report type from frontmatter, or infer from body text.

    Returns one of: 深度报告 / 点评报告 / 首次覆盖报告 / unknown.
    """
    m = _FRONTMATTER_REPORT_TYPE_RE.search(frontmatter)
    if m:
        return m.group(1).strip()

    # Primary body signal: the "Type:" line in the Report type & coverage section
    # (e.g. "- Type: 公司深度报告 (full depth report), 首次覆盖 (first coverage)").
    # Stop at "(" so we capture only the Chinese type label, not the English gloss.
    type_match = re.search(r"Type\s*[:：]\s*([^\n(]+)", body)
    if type_match:
        type_str = type_match.group(1).strip()
        if "深度" in type_str:
            return "深度报告"
        if "点评" in type_str:
            return "点评报告"
        if "首次覆盖" in type_str:
            return "首次覆盖报告"

    # Fallback: scan the title (first few lines) for a type keyword. We do NOT
    # scan the whole body because comparison prose like "shorter than a full
    # 深度报告" would produce false positives.
    title_region = body[:500]
    if "深度报告" in title_region:
        return "深度报告"
    if "点评报告" in title_region or "公司点评" in title_region:
        return "点评报告"
    if "首次覆盖报告" in title_region or "首次覆盖" in title_region:
        return "首次覆盖报告"
    return "unknown"


# ---------------------------------------------------------------------------
# Target price extraction
# ---------------------------------------------------------------------------

# Broadened per FIX 3. Matches:
#   目标价 / 目标价格 / 目标价位 / 合理估值 / 合理价 / 估值区间 / 目标价格区间
# Optional "为" + colon/whitespace, then a number, optionally a range
# (- / ~ / 至) with a second number, then 元.
_TARGET_PRICE_PATTERN = re.compile(
    r"(?:目标价(?:格|位)?|合理估?值|合理价|估值区间|目标价(?:格|位)?区间)"
    r"(?:为)?[：:\s]*"
    r"([\d.]+)"                         # group 1: low (or single value)
    r"(?:\s*(?:-|~|至)\s*([\d.]+))?"    # group 2: optional range high
    r"\s*元"
)

# Fallback for "目标价¥27.83" / "目标价￥27.83" (currency symbol instead of 元).
_TARGET_PRICE_YEN_PATTERN = re.compile(
    r"(?:目标价(?:格|位)?|合理估?值|合理价)[：:\s]*[¥￥]\s*([\d.]+)"
)


def _extract_target_price(text):
    """Return (low, high) floats. For a single value, low == high.

    Returns (None, None) when no target price is found.
    """
    m = _TARGET_PRICE_PATTERN.search(text)
    if m:
        low = float(m.group(1))
        high = float(m.group(2)) if m.group(2) else low
        return low, high

    m = _TARGET_PRICE_YEN_PATTERN.search(text)
    if m:
        v = float(m.group(1))
        return v, v

    return None, None


# ---------------------------------------------------------------------------
# Rating extraction
# ---------------------------------------------------------------------------

# Canonical rating buckets. Everything normalizes to one of these five.
_CANONICAL_RATINGS = ("买入", "增持", "中性", "减持", "卖出")

# Map raw tokens (lowercased for English; bare for Chinese) to canonical rating.
_RATING_ALIASES = {
    # Chinese variants
    "强烈推荐": "买入",
    "谨慎推荐": "增持",
    "推荐": "增持",
    "推荐+": "增持",
    "买入": "买入",
    "增持": "增持",
    "优于大市": "增持",
    "中性": "中性",
    "同步大市": "中性",
    "减持": "减持",
    "落后大市": "减持",
    "卖出": "卖出",
    # English -> Chinese canonical
    "buy": "买入",
    "outperform": "增持",
    "overweight": "增持",
    "add": "增持",
    "hold": "中性",
    "neutral": "中性",
    "reduce": "减持",
    "underperform": "减持",
    "underweight": "减持",
    "sell": "卖出",
}

# Broadened rating token set per FIX 4. Order matters: longer / compound
# tokens first so "强烈推荐" wins over "推荐", and "买入-A" wins over "买入".
_RATING_TOKEN = (
    r"强烈推荐|谨慎推荐|推荐\+?|买入-[A-Z]|增持-[A-Z]|"
    r"买入|增持|中性|减持|卖出|"
    r"优于大市|同步大市|落后大市|"
    r"Outperform|Underperform|Overweight|Underweight|Neutral|"
    r"Buy|Hold|Sell|Add|Reduce"
)

# Primary: search for a rating token IMMEDIATELY AFTER a rating-context
# keyword (Rating / 评级 / 投资评级 / 给予 / 首次覆盖 / 维持 / 上调 / 下调).
# This avoids false positives from English "buy"/"sell"/"hold" appearing in
# disclaimer prose ("do not sell", "sell-side research", "buy-side", etc.).
# IGNORECASE is safe here because the context keyword gates the match.
_RATING_CONTEXT_PATTERN = re.compile(
    r"(?:Rating|评级|投资评级|首次评级|维持评级|下调评级|上调评级|给予|维持|下调|上调|首次覆盖)"
    r"[\s：:|]*"
    r"(?:\"|\")?"
    r"(" + _RATING_TOKEN + r")",
    re.IGNORECASE,
)

# Fallback: broadened regex anywhere in the text. Case-SENSITIVE for English
# (so "Sell" matches "Sell" but not "sell" in "selling") to minimize false
# positives when no rating context keyword is present. Chinese tokens are
# unaffected by case sensitivity.
_RATING_FALLBACK_PATTERN = re.compile(r"(" + _RATING_TOKEN + r")")

# Strip trailing modifiers like "-A", "+", "(维持)", "（首次）" from a raw token.
_RATING_CLEANUP_RE = re.compile(r"[-+].*$|\(.*\).*$|（.*）.*$")


def _normalize_rating(token):
    """Normalize a raw rating token to a canonical Chinese rating."""
    if not token:
        return "未明确"
    base = _RATING_CLEANUP_RE.sub("", token).strip()
    # Try Chinese exact match first (preserves case-sensitive Chinese).
    if base in _RATING_ALIASES:
        return _RATING_ALIASES[base]
    # Then case-insensitive lookup (handles English variants).
    key = base.lower()
    if key in _RATING_ALIASES:
        return _RATING_ALIASES[key]
    return token


def _extract_rating(text):
    """Find the first rating token and normalize it.

    Prefers rating-context mentions (e.g. "Rating: 增持") to avoid false
    positives from English buy/sell/hold tokens in disclaimer text. Falls
    back to a body-wide case-sensitive search if no context is found.
    """
    m = _RATING_CONTEXT_PATTERN.search(text)
    if m:
        return _normalize_rating(m.group(1))
    m = _RATING_FALLBACK_PATTERN.search(text)
    if m:
        return _normalize_rating(m.group(1))
    return "未明确"


# ---------------------------------------------------------------------------
# Median helper (FIX 2)
# ---------------------------------------------------------------------------

def _median(values):
    """Proper median: averages the two middle elements for even-length lists.

    For [27.83, 28.0, 30.0, 32.0] (n=4) this returns
    (28.0 + 30.0) / 2 = 29.0, NOT the high-middle 30.0.
    """
    s = sorted(values)
    n = len(s)
    if n == 0:
        return None
    if n % 2 == 1:
        return round(s[n // 2], 2)
    return round((s[n // 2 - 1] + s[n // 2]) / 2, 2)


# ---------------------------------------------------------------------------
# Financial metrics extraction (DEFECT 4)
# ---------------------------------------------------------------------------
#
# Extracts revenue / net_profit / eps / pe / roe forecasts from each broker's
# raw paper so an analyst can compare forecasts across houses. Each metric is
# a list of entries: {broker, year_label, value, unit, verbatim_quote, raw_path}.

# A number list: "20.06 / 27.39 / 34.47" or "66.10x / 47.61x / 35.48x".
# Allows optional per-value suffixes (x, X, %) and thousands separators (,).
_NUM_LIST_PATTERN = r"[\d.,]+(?:x|X|%)?(?:\s*/\s*[\d.,]+(?:x|X|%)?)+"

# Year range in parens, e.g. "(2026-2028E)" or "(2026-2028E, at current price)".
# [^)]* lets us tolerate trailing content inside the same paren group.
_YEAR_RANGE_RE = r"\((\d{4})-(\d{4})(E)?[^)]*\)"

# Per-year PE format: "38.07x (2024E)" — value with its own year in parens.
_PE_PER_YEAR_PATTERN = re.compile(r"([\d.]+)x?\s*\((\d{4}E?)\)")


def _parse_num_list(s):
    """Parse '20.06 / 27.39 / 34.47' or '66.10x / 47.61x' into [20.06, 27.39, 34.47].

    Strips trailing x/X/% suffixes and thousands separators. Returns None if any
    token fails to parse as a float.
    """
    if not s:
        return None
    parts = re.split(r"\s*/\s*", s.strip())
    values = []
    for p in parts:
        cleaned = re.sub(r"[xX%,\s]", "", p)
        try:
            values.append(float(cleaned))
        except ValueError:
            return None
    return values if values else None


def _expand_year_range(start, end, has_e):
    """Expand '2026-2028' + 'E' into ['2026E', '2027E', '2028E']."""
    if not start or not end:
        return None
    suffix = "E" if has_e else ""
    try:
        s, e = int(start), int(end)
    except ValueError:
        return None
    if e < s:
        return None
    return [f"{y}{suffix}" for y in range(s, e + 1)]


def _find_default_year_range(text):
    """Find the first (YYYY-YYYYE) pattern in text and expand to a year list.

    Used as a fallback when a metric line omits its own year range (e.g. 东北证券
    net_profit line: "归母净利润 forecast: 1.29 / 1.72 / 2.26 亿元, yoy ...").
    """
    m = re.search(_YEAR_RANGE_RE, text)
    if m:
        return _expand_year_range(m.group(1), m.group(2), m.group(3))
    return None


# Metric patterns. Each entry is (compiled_regex, unit). The regex captures:
#   group 1: number list (e.g. "20.06 / 27.39 / 34.47")
#   group 2: start year (optional — None if no year range)
#   group 3: end year (optional)
#   group 4: E suffix (optional)
_METRIC_PATTERNS = {
    "revenue": [
        # "Revenue forecast: 20.06 / 27.39 / 34.47 亿元 (2026-2028E)"
        (re.compile(
            r"Revenue\s+forecast\s*[:：]\s*(" + _NUM_LIST_PATTERN + r")\s*亿元\s*"
            + _YEAR_RANGE_RE
        ), "亿元"),
        # "营业收入 (亿元): 20.06 / 27.39 / 34.47 (2026-2028E)"
        (re.compile(
            r"营业(?:总)?收入\s*\(亿元\)\s*[:：]\s*(" + _NUM_LIST_PATTERN + r")\s*"
            + _YEAR_RANGE_RE
        ), "亿元"),
        # "营收(亿元): 20.06 / 27.39 / 34.47"
        (re.compile(
            r"营收\s*\(亿元\)\s*[:：]\s*(" + _NUM_LIST_PATTERN + r")"
        ), "亿元"),
    ],
    "net_profit": [
        # "归母净利润 forecast: 2.16 / 3.00 / 4.03 亿元 (2026-2028E)"
        (re.compile(
            r"归母净利润\s+forecast\s*[:：]\s*(" + _NUM_LIST_PATTERN + r")\s*亿元\s*"
            + _YEAR_RANGE_RE
        ), "亿元"),
        # "归母净利润 forecast: 1.29 / 1.72 / 2.26 亿元" (no year range — 东北证券)
        (re.compile(
            r"归母净利润\s+forecast\s*[:：]\s*(" + _NUM_LIST_PATTERN + r")\s*亿元"
        ), "亿元"),
        # "归母净利润(亿元): 2.16 / 3.00 / 4.03"
        (re.compile(
            r"归母净利润\s*\(亿元\)\s*[:：]\s*(" + _NUM_LIST_PATTERN + r")"
        ), "亿元"),
    ],
    "eps": [
        # "EPS: 0.26 / 0.36 / 0.49 元 (2026-2028E)"
        (re.compile(
            r"EPS\s*[:：]\s*(" + _NUM_LIST_PATTERN + r")\s*元\s*" + _YEAR_RANGE_RE
        ), "元"),
        # "EPS(元): 0.26 / 0.36 / 0.49"
        (re.compile(
            r"EPS\s*\(元\)\s*[:：]\s*(" + _NUM_LIST_PATTERN + r")"
        ), "元"),
    ],
    "pe": [
        # "PE: 66.10x / 47.61x / 35.48x (2026-2028E, ...)"
        (re.compile(
            r"PE\s*[:：]\s*(" + _NUM_LIST_PATTERN + r")\s*" + _YEAR_RANGE_RE
        ), "x"),
        # "PE: 66.10x / 47.61x / 35.48x" (no year range)
        (re.compile(
            r"PE\s*[:：]\s*(" + _NUM_LIST_PATTERN + r")"
        ), "x"),
    ],
    "roe": [
        # "ROE: 10.6% / 13.5% / 16.2% (2026-2028E)"
        (re.compile(
            r"ROE\s*[:：]\s*(" + _NUM_LIST_PATTERN + r")\s*" + _YEAR_RANGE_RE
        ), "%"),
        # "ROE: 10.6% / 13.5% / 16.2%" (no year range)
        (re.compile(
            r"ROE\s*[:：]\s*(" + _NUM_LIST_PATTERN + r")"
        ), "%"),
    ],
}


def _extract_pe_per_year(line):
    """Handle 'PE: 38.07x (2024E) / 28.67x (2025E) / 21.72x (2026E)' format.

    Each value carries its own year in parens. Returns (nums, years, "x") or None.
    """
    if "PE" not in line and "P/E" not in line:
        return None
    matches = _PE_PER_YEAR_PATTERN.findall(line)
    if len(matches) < 2:
        return None
    nums, years = [], []
    for val, yr in matches:
        try:
            nums.append(float(val))
            years.append(yr)
        except ValueError:
            return None
    return nums, years, "x"


def _extract_metric_from_text(text, metric_name, default_years=None):
    """Extract one metric's forecast from text.

    Returns (nums, year_labels, unit, verbatim_quote) or None.
    `default_years` is used as a fallback when the matched line has no year range.
    """
    # PE has a special per-year format that the generic patterns don't cover.
    if metric_name == "pe":
        for line in text.splitlines():
            result = _extract_pe_per_year(line)
            if result:
                nums, years, unit = result
                return nums, years, unit, line.strip()

    patterns = _METRIC_PATTERNS.get(metric_name, [])
    for pattern, unit in patterns:
        m = pattern.search(text)
        if not m:
            continue
        nums = _parse_num_list(m.group(1))
        if not nums:
            continue
        years = None
        # Patterns with a trailing _YEAR_RANGE_RE capture groups 2/3/4.
        if len(m.groups()) >= 4 and m.group(2) and m.group(3):
            years = _expand_year_range(m.group(2), m.group(3), m.group(4))
        # Fallback to default_years if shape matches.
        if not years and default_years and len(default_years) == len(nums):
            years = list(default_years)
        if not years:
            years = [f"y{i + 1}" for i in range(len(nums))]
        return nums, years, unit, m.group(0).strip()
    return None


def compute_metrics(project_root, ticker):
    """Extract financial metrics (revenue / net_profit / eps / pe / roe) per broker.

    Scans each paper in topics/company-<ticker>/raw/papers/ and pulls forecast
    numbers from inline patterns like "Revenue forecast: X / Y / Z 亿元 (YYYY-YYYYE)".

    Returns:
        {
            "ticker": str,
            "metrics": {
                "revenue":    [{broker, year_label, value, unit, verbatim_quote, raw_path}, ...],
                "net_profit": [...],
                "eps":        [...],
                "pe":         [...],
                "roe":        [...],
            }
        }
    """
    topic_slug = f"company-{ticker}"
    topic_dir = Path(project_root) / "topics" / topic_slug
    if not topic_dir.exists():
        return {"error": "topic_not_found", "ticker": ticker}

    papers_dir = topic_dir / "raw" / "papers"
    if not papers_dir.exists():
        return {"error": "no_papers", "ticker": ticker}

    metrics = {
        "revenue": [],
        "net_profit": [],
        "eps": [],
        "pe": [],
        "roe": [],
    }

    for paper in papers_dir.glob("*.md"):
        try:
            text = paper.read_text(encoding="utf-8")
        except OSError:
            continue

        broker = _extract_broker(text)
        raw_path = str(paper.relative_to(topic_dir)).replace("\\", "/")
        # Default year range from the first (YYYY-YYYYE) in the text — used as
        # fallback for metric lines that omit their own year range.
        default_years = _find_default_year_range(text)

        for metric_name in metrics:
            result = _extract_metric_from_text(
                text, metric_name, default_years=default_years
            )
            if not result:
                continue
            nums, years, unit, verbatim = result
            for year_label, value in zip(years, nums):
                metrics[metric_name].append(
                    {
                        "broker": broker,
                        "year_label": year_label,
                        "value": value,
                        "unit": unit,
                        "verbatim_quote": verbatim,
                        "raw_path": raw_path,
                    }
                )

    return {
        "ticker": ticker,
        "metrics": metrics,
    }


# ---------------------------------------------------------------------------
# Main consensus computation
# ---------------------------------------------------------------------------

def compute_consensus(project_root, ticker):
    """Compute consensus for a ticker by scanning its raw/papers/."""
    topic_slug = f"company-{ticker}"
    topic_dir = Path(project_root) / "topics" / topic_slug
    if not topic_dir.exists():
        return {"error": "topic_not_found", "ticker": ticker}

    papers_dir = topic_dir / "raw" / "papers"
    if not papers_dir.exists():
        return {"error": "no_papers", "ticker": ticker}

    broker_reports = []
    for paper in papers_dir.glob("*.md"):
        try:
            text = paper.read_text(encoding="utf-8")
        except OSError:
            continue

        fm, body = _split_frontmatter(text)

        # Per-broker extraction (FIX 1): frontmatter first, body regex fallback.
        broker = _extract_broker(text)
        # Per-broker target price (FIX 3): single value or range.
        tp_low, tp_high = _extract_target_price(text)
        # Per-broker rating (FIX 4): broadened + normalized.
        rating = _extract_rating(text)
        # Rating action (DEFECT 3): initiate / maintain / upgrade / downgrade.
        rating_action = _extract_rating_action(text)
        # Broker metadata (DEFECT 5): analyst + report_type.
        analyst = _extract_analyst(fm)
        report_type = _extract_report_type(fm, body)
        # Date is still parsed from the filename (original behaviour).
        date_match = re.search(r"(\d{4}-\d{2}-\d{2})", paper.name)
        date_str = date_match.group(1) if date_match else "unknown"

        # Staleness (DEFECT 2): days since report date + bucket.
        staleness_days, staleness_status = _compute_staleness(date_str)

        # `target_price` keeps the original schema (single scalar) for display.
        # DEFECT 1 FIX: for ranges, use the midpoint (not the low end) when
        # contributing to the consensus mean/median/high/low. A broker saying
        # "目标价 27-30元" should contribute 28.5, not 27, to avoid low-bias.
        tp_for_consensus = (
            (tp_low + tp_high) / 2 if tp_high and tp_high > tp_low else tp_low
        )

        broker_reports.append(
            {
                "broker": broker,
                "target_price": tp_for_consensus,
                "target_price_low": tp_low,
                "target_price_high": tp_high,
                "rating": rating,
                "rating_action": rating_action,
                "analyst": analyst,
                "report_type": report_type,
                "date": date_str,
                "staleness_days": staleness_days,
                "staleness_status": staleness_status,
                "raw_path": str(paper.relative_to(topic_dir)).replace("\\", "/"),
            }
        )

    # Compute consensus using the midpoint-adjusted target prices.
    tps = [r["target_price"] for r in broker_reports if r["target_price"] is not None]
    if tps:
        consensus = {
            "mean": round(sum(tps) / len(tps), 2),
            "median": _median(tps),  # FIX 2: proper median for even counts
            "high": max(tps),
            "low": min(tps),
            "count": len(tps),
            "by_broker": broker_reports,
        }
    else:
        consensus = {"mean": None, "count": 0, "by_broker": broker_reports}

    # Rating distribution
    rating_dist = {}
    for r in broker_reports:
        rating_dist[r["rating"]] = rating_dist.get(r["rating"], 0) + 1

    # Financial metrics (DEFECT 4): revenue / net_profit / eps / pe / roe
    # extracted per broker. Returns {} on errors so consensus still serializes.
    try:
        metrics_result = compute_metrics(project_root, ticker)
        metrics = metrics_result.get("metrics", {}) if isinstance(metrics_result, dict) else {}
    except Exception:
        metrics = {}

    return {
        "ticker": ticker,
        "target_price": consensus,
        "rating_distribution": rating_dist,
        "report_count": len(broker_reports),
        "metrics": metrics,
        "as_of": datetime.now().strftime("%Y-%m-%d"),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Compute broker consensus for a ticker.")
    parser.add_argument("--ticker", required=True)
    parser.add_argument("--project-root", default=None)
    parser.add_argument(
        "--metrics-only",
        action="store_true",
        help="Only output financial metrics (revenue/profit/EPS/PE/ROE) per broker.",
    )
    args = parser.parse_args()

    project_root = args.project_root or str(Path(__file__).parent.parent.parent)
    if args.metrics_only:
        result = compute_metrics(project_root, args.ticker)
    else:
        result = compute_consensus(project_root, args.ticker)
    print(json.dumps(result, ensure_ascii=False, indent=2))
