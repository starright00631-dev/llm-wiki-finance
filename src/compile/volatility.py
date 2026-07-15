"""Volatility grading: hot / warm / cold with decay curves.

Classifies entities and sources by how fast their information decays, then
computes a freshness score. This drives the prototype's stale-page detection
(lint.py used a flat 30-day cutoff; this replaces it with tiered decay).

Tiers:
  hot  — fast decay (half-life 7 days): current events, pricing, market
         sentiment, breaking news, intraday moves.
  warm — medium decay (half-life 90 days): quarterly earnings, product specs,
         guidance, analyst ratings, industry trends.
  cold — slow decay (half-life 365 days): basic concepts, company history,
         industry structure, accounting definitions.

Freshness score (0–100):
  Based on days since the source date + volatility tier. A hot-tier article
  is "stale" after ~14 days; a cold-tier article is fine for a year+.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .schema import Entity, EVENT, OPINION, METRIC, COMPANY, INDUSTRY, RISK_FACTOR

# ── Tiers ────────────────────────────────────────────────────────────────────

HOT = "hot"
WARM = "warm"
COLD = "cold"
TIERS = (HOT, WARM, COLD)

# Half-life in days for each tier (time for freshness to drop to 50)
HALF_LIFE_DAYS = {
    HOT: 7,
    WARM: 90,
    COLD: 365,
}

# ── Keyword signals for auto-classification ──────────────────────────────────

_HOT_KEYWORDS = {
    # English
    "breaking", "just in", "today", "hour", "minute", "intraday", "real-time",
    "price target", "upgrade", "downgrade", "rating", "surge", "plunge",
    "rally", "selloff", "gap up", "gap down", "premarket", "after hours",
    "live", "developing", "urgent",
    # Chinese
    "突发", "快讯", "今日", "实时", "盘中", "异动", "拉升", "跳水",
    "涨停", "跌停", "评级", "上调", "下调", "目标价",
}

_WARM_KEYWORDS = {
    # English
    "quarterly", "earnings", "guidance", "outlook", "forecast", "estimate",
    "consensus", "revision", "spec", "launch", "release", "update", "patch",
    "initiative", "strategy", "roadmap", "guidance", "outlook",
    # Chinese
    "财报", "季报", "年报", "指引", "展望", "预测", "预期", "共识",
    "发布", "上线", "更新", "战略", "规划", "路线图",
}

_COLD_KEYWORDS = {
    # English
    "history", "founded", "overview", "definition", "concept", "structure",
    "background", "introduction", "primer", "basics", "fundamental",
    "accounting", "methodology", "framework", "glossary",
    # Chinese
    "历史", "成立", "概述", "定义", "概念", "结构", "背景", "入门",
    "基础", "会计", "方法论", "框架", "术语",
}


@dataclass
class VolatilityAssessment:
    """Result of volatility classification for a source or entity."""
    tier: str  # hot | warm | cold
    confidence: float  # 0.0–1.0
    signals: list[str]  # keywords/patterns that triggered the classification
    source_date: datetime | None = None
    freshness_score: float = 100.0  # 0–100, decays over time


def classify_entity(entity: Entity) -> VolatilityAssessment:
    """Classify an entity into a volatility tier based on its kind and content.

    Uses the schema's default tier as a starting point, then adjusts based on
    the entity's fields and name (e.g. a metric named 'current_price' is hot).
    """
    # Start with schema default
    from .schema import get_volatility_default
    base_tier = get_volatility_default(entity.kind)

    # Override based on specific fields
    text = (entity.name + " " + " ".join(str(v) for v in entity.fields.values())).lower()

    # Event type overrides
    if entity.kind == EVENT:
        etype = str(entity.fields.get("type", "")).lower()
        if etype in ("earnings", "guidance"):
            base_tier = WARM
        elif etype in ("ma", "regulatory", "product"):
            base_tier = WARM
        elif etype in ("macro",):
            base_tier = HOT

    # Metric name overrides
    if entity.kind == METRIC:
        mname = entity.name.lower()
        if any(kw in mname for kw in ("price", "return", "volume", "flow", "sentiment")):
            base_tier = HOT
        elif any(kw in mname for kw in ("revenue", "eps", "margin", "income", "cash")):
            base_tier = WARM
        elif any(kw in mname for kw in ("history", "founded", "employees")):
            base_tier = COLD

    # Keyword signals in the text
    signals: list[str] = []
    hot_hits = [kw for kw in _HOT_KEYWORDS if kw in text]
    warm_hits = [kw for kw in _WARM_KEYWORDS if kw in text]
    cold_hits = [kw for kw in _COLD_KEYWORDS if kw in text]

    if hot_hits and len(hot_hits) >= max(len(warm_hits), len(cold_hits)):
        return VolatilityAssessment(
            tier=HOT, confidence=0.8, signals=hot_hits,
        )
    if cold_hits and len(cold_hits) > len(warm_hits):
        return VolatilityAssessment(
            tier=COLD, confidence=0.8, signals=cold_hits,
        )
    if warm_hits:
        signals = warm_hits
        return VolatilityAssessment(
            tier=WARM, confidence=0.7, signals=signals,
        )

    return VolatilityAssessment(tier=base_tier, confidence=0.6, signals=[])


def classify_source(
    frontmatter: dict[str, Any],
    body_text: str,
    headings: list[str],
) -> VolatilityAssessment:
    """Classify a raw source file into a volatility tier.

    Examines frontmatter (type, date), headings, and body keywords.
    """
    text = (body_text + " " + " ".join(headings)).lower()
    source_type = str(frontmatter.get("type", "")).lower()

    # Source type overrides
    if source_type in ("news", "breaking", "flash"):
        return VolatilityAssessment(tier=HOT, confidence=0.9, signals=[f"type={source_type}"])
    if source_type in ("transcript", "earnings", "research", "report"):
        base = WARM
    elif source_type in ("paper", "reference", "glossary", "concept"):
        base = COLD
    else:
        base = WARM

    # Keyword signals
    hot_hits = [kw for kw in _HOT_KEYWORDS if kw in text]
    warm_hits = [kw for kw in _WARM_KEYWORDS if kw in text]
    cold_hits = [kw for kw in _COLD_KEYWORDS if kw in text]

    signals: list[str] = []
    if hot_hits and len(hot_hits) >= 2:
        signals.extend(hot_hits[:5])
        return VolatilityAssessment(tier=HOT, confidence=0.75, signals=signals)
    if cold_hits and len(cold_hits) >= 2:
        signals.extend(cold_hits[:5])
        return VolatilityAssessment(tier=COLD, confidence=0.75, signals=signals)
    if warm_hits:
        signals.extend(warm_hits[:5])

    # Parse source date for freshness scoring
    source_date = _parse_date(frontmatter)
    return VolatilityAssessment(
        tier=base, confidence=0.6, signals=signals, source_date=source_date,
    )


def compute_freshness(tier: str, source_date: datetime | None, now: datetime | None = None) -> float:
    """Compute a freshness score (0–100) based on tier and age.

    Uses exponential decay: score = 100 * 0.5^(days / half_life).
    A hot-tier article is at 50 after 7 days, 25 after 14, etc.
    """
    if source_date is None:
        return 50.0  # unknown date — neutral
    now = now or datetime.now()
    days_old = max(0, (now - source_date).days)
    half_life = HALF_LIFE_DAYS.get(tier, 90)
    if days_old == 0:
        return 100.0
    # Exponential decay: 100 * 0.5^(days/half_life)
    import math
    score = 100.0 * (0.5 ** (days_old / half_life))
    return round(max(0.0, min(100.0, score)), 1)


def is_stale(tier: str, source_date: datetime | None, threshold: float = 30.0,
             now: datetime | None = None) -> bool:
    """Return True if a source is stale (freshness below threshold).

    Default threshold 30 means: hot articles stale after ~12 days,
    warm after ~155 days, cold after ~632 days. This replaces the
    prototype's flat 30-day cutoff with tiered staleness.
    """
    return compute_freshness(tier, source_date, now) < threshold


def staleness_threshold_days(tier: str, threshold: float = 30.0) -> int:
    """Return the number of days after which a tier becomes stale.

    Inverse of compute_freshness: days = half_life * log2(100/threshold).
    """
    import math
    half_life = HALF_LIFE_DAYS.get(tier, 90)
    if threshold >= 100:
        return 0
    return int(half_life * math.log2(100.0 / threshold))


# ── Date parsing ─────────────────────────────────────────────────────────────

_DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%d %b %Y",
    "%B %d, %Y",
    "%b %d, %Y",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m-%dT%H:%M:%S.%f",
)


def _parse_date(frontmatter: dict[str, Any]) -> datetime | None:
    """Try to parse a date from common frontmatter fields."""
    for key in ("date", "fetched", "ingested", "date_compiled", "published", "created"):
        val = frontmatter.get(key)
        if not val:
            continue
        val_str = str(val).strip()
        # Try ISO format first
        try:
            return datetime.fromisoformat(val_str.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            pass
        for fmt in _DATE_FORMATS:
            try:
                return datetime.strptime(val_str, fmt)
            except ValueError:
                continue
        # Try extracting a date from a longer string (e.g. "2026-04-21T10:30:00 UTC")
        m = re.search(r"(\d{4}-\d{2}-\d{2})", val_str)
        if m:
            try:
                return datetime.strptime(m.group(1), "%Y-%m-%d")
            except ValueError:
                pass
    return None
