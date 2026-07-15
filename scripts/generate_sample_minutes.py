#!/usr/bin/env python3
"""Generate a three-tier meeting-minutes sample (v4 G6 end-to-end demo).

Constructs realistic Tier1/Tier2/Tier3 data for 旭光电子 (600353) and calls
``render_full()`` to produce:
  - output/minutes-2026-06-26.md  (three-tier document)
  - wiki/topics/cross-meeting-2026-06-26.md  (4th cross-meeting wiki layer)

Run:  python scripts/generate_sample_minutes.py
"""
from __future__ import annotations

import os
import sys

# Make src/ importable
_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.normpath(os.path.join(_HERE, "..", "src"))
sys.path.insert(0, _SRC)

from compile.confidence_index import (  # noqa: E402
    CROSS_CHECK_CORROBORATED,
    CROSS_CHECK_NOT_CORROBORATED,
    CROSS_CHECK_UNSAMPLED,
    Tier3Claim,
    compute_ci,
)
from compile.minutes_output import (  # noqa: E402
    Tier1Minutes,
    Tier2Batch,
    Tier2Claim,
    Tier3ValuationFrame,
    render_full,
)

# ── Tier 1: 会议口径 ─────────────────────────────────────────────────────────
# Plain-language meeting tone. No hard numbers, no valuation, no recommendations.
# Audience: compliance officer reading for tone.

t1 = Tier1Minutes(
    user_query="旭光电子(600353)最新业绩和估值分析",
    routed_agents=["research_analyst", "market_analyst"],
    meeting_summary=(
        "用户就旭光电子(600353)的最新经营业绩与估值水平提出问询。"
        "research_analyst 基于已 ingest 的国泰海通、浙商证券、东北证券三份"
        "研究报告及 cninfo 公告进行了公开数据核实；market_analyst "
        "补充了 SSE 交易所披露的股价区间与成交量参考。本次会议未触及"
        "未公告重大事项，所有引用均可追溯至公开来源。"
    ),
    tone_assessment="cautious",
    date="2026-06-26",
)

# ── Tier 2: 公开数据核实 ───────────────────────────────────────────────────
# Each claim carries a fetchable source_url, a byte-identical verbatim_quote,
# the source_tier per G8, and the cross_check_status per G13 20% SRSWOR.
# One claim is deliberately S_trace=0 (no fetchable URL) to demonstrate the
# auto-omit hard floor.

t2_claims = [
    Tier2Claim(
        claim="旭光电子2025年年度报告披露的营业收入为人民币4.32亿元",
        source_url="http://www.cninfo.com.cn/new/disclosure/detail?stockCode=600353&announcementId=sample-2025-annual",
        verbatim_quote="本公司2025年度实现营业收入人民币432,000,000.00元",
        source_label="cninfo",
        cross_check_status=CROSS_CHECK_CORROBORATED,
        disclosed_date="2026-04-28",
    ),
    Tier2Claim(
        claim="SSE披露旭光电子2026年6月25日收盘价为人民币8.45元",
        source_url="http://www.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-06-25-600353-sample",
        verbatim_quote="旭光电子(600353)2026年6月25日收盘价8.45元",
        source_label="sse",
        cross_check_status=CROSS_CHECK_UNSAMPLED,
        disclosed_date="2026-06-25",
    ),
    Tier2Claim(
        claim="国泰海通研报预测旭光电子2026年归母净利润同比增长15%-20%",
        source_url="https://www.gtja.com/research/report/sample-600353-2026-05-21",
        verbatim_quote="我们预计公司2026年归母净利润同比增长15%-20%",
        source_label="research_report",
        cross_check_status=CROSS_CHECK_UNSAMPLED,
        disclosed_date="2026-05-21",
    ),
    Tier2Claim(
        claim="某内部消息指公司即将获得大额军工订单",
        # Deliberately no fetchable URL → S_trace=0 → auto-omit hard floor.
        source_url="",
        verbatim_quote="",
        source_label="unverified",
        cross_check_status=CROSS_CHECK_NOT_CORROBORATED,
        disclosed_date=None,
    ),
]
t2 = Tier2Batch(claims=t2_claims)

# ── Tier 3: 估值参考框 ─────────────────────────────────────────────────────
# 催化剂情景敏感性表 with Bull/Base/Bear scenarios. Each row carries its CI.
# One Bear-scenario claim is deliberately S_trace=0 to demonstrate the hard floor.

t3_claims = [
    # Bull — backed by cninfo (authoritative, S_auth=1.0), corroborated, fresh.
    Tier3Claim(
        scenario="Bull",
        catalyst="2026年中报营收超预期+军工电子订单落地",
        directional_implication="up",
        falsification="若2026年中报营收同比增速低于10%则证伪",
        source_label="cninfo",
        claim_url="http://www.cninfo.com.cn/new/disclosure/detail?stockCode=600353&announcementId=sample-2026-interim",
        verbatim_quote="公司2026年半年度业绩预增公告",
        ci=compute_ci(
            fetchable=True, source_label="cninfo",
            cross_check_status=CROSS_CHECK_CORROBORATED,
            disclosed_date="2026-06-26",
        ),
    ),
    # Base — backed by SSE (authoritative, S_auth=1.0), unsampled, fresh.
    Tier3Claim(
        scenario="Base",
        catalyst="2026年中报营收持平于市场一致预期",
        directional_implication="neutral",
        falsification="若2026年中报营收偏离一致预期±5%以外则证伪",
        source_label="sse",
        claim_url="http://www.sse.com.cn/disclosure/listedinfo/announcement/c/new/2026-06-25-600353-sample",
        verbatim_quote="旭光电子(600353)2026年6月25日收盘价8.45元",
        ci=compute_ci(
            fetchable=True, source_label="sse",
            cross_check_status=CROSS_CHECK_UNSAMPLED,
            disclosed_date="2026-06-25",
        ),
    ),
    # Bear — backed by 研报 (medium, S_auth=0.6), unsampled, 36 days old.
    Tier3Claim(
        scenario="Bear",
        catalyst="原材料成本上升+军品竞标失利致毛利承压",
        directional_implication="down",
        falsification="若2026年Q3毛利率不低于30%则证伪",
        source_label="research_report",
        claim_url="https://www.gtja.com/research/report/sample-600353-2026-05-21",
        verbatim_quote="我们预计公司2026年归母净利润同比增长15%-20%",
        ci=compute_ci(
            fetchable=True, source_label="research_report",
            cross_check_status=CROSS_CHECK_UNSAMPLED,
            disclosed_date="2026-05-21",
        ),
    ),
    # Bear-2 — deliberately S_trace=0 (no fetchable URL) → auto-omit hard floor.
    Tier3Claim(
        scenario="Bear",
        catalyst="某未核实渠道称公司遭遇监管问询",
        directional_implication="down",
        falsification="若30日内无监管问询公告则证伪",
        source_label="unverified",
        claim_url="",
        verbatim_quote="",
        ci=compute_ci(
            fetchable=False, source_label="unverified",
            cross_check_status=CROSS_CHECK_NOT_CORROBORATED,
            disclosed_date=None,
        ),
    ),
]
t3 = Tier3ValuationFrame(subject="旭光电子 (600353)", claims=t3_claims)

# ── Render ───────────────────────────────────────────────────────────────────
# output_dir is relative to the repo root (parent of scripts/).
REPO_ROOT = os.path.normpath(os.path.join(_HERE, ".."))
result = render_full(
    t1, t2, t3,
    output_dir=os.path.join(REPO_ROOT, "output"),
    wiki_root=REPO_ROOT,
)

print("=== Three-tier meeting-minutes sample generated ===")
for k, v in result.items():
    print(f"  {k}: {v}")
