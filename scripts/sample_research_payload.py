#!/usr/bin/env python3
"""sample_research_payload.py — Sample ResearchReportPayload for the CLI demo.

Exposes a module-level ``payload`` attribute (a ResearchReportPayload) that
``scripts/render_research_report.py`` loads via importlib.util.

The payload is a realistic 4-tier research report on 旭光电子 (600353):
  - Tier 1 摘要 (Abstract): company summary, no hard numbers.
  - Tier 2 财务核实 (Financial Verification): revenue claim with cninfo URL.
  - Tier 3 风险因子 (Risk Factors): raw-material price risk with csrc URL.
  - Tier 4 估值参考框 (Valuation Frame): Bull scenario with cninfo URL.

All source URLs use example.com (placeholder) — this is a structural demo,
not a factual claim. The CI breakdown is computed via compute_ci().

Run:
    python scripts/render_research_report.py company-600353 \\
        scripts/sample_research_payload.py
"""
from __future__ import annotations

import os
import sys

# Make src/ importable so `from compile...` works when this file is loaded
# by importlib.util from the CLI.
_HERE = os.path.dirname(os.path.abspath(__file__))
_SRC = os.path.normpath(os.path.join(_HERE, "..", "src"))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from compile.confidence_index import (  # noqa: E402
    CROSS_CHECK_CORROBORATED,
    Tier3Claim,
    compute_ci,
)
from compile.minutes_output import (  # noqa: E402
    Tier2Batch,
    Tier2Claim,
    Tier3ValuationFrame,
)
from compile.output_registry import ResearchReportPayload  # noqa: E402
from compile.research_report_output import (  # noqa: E402
    ResearchAbstract,
    RiskFactorClaim,
)


# ── Tier 1: 摘要 ────────────────────────────────────────────────────────────

abstract = ResearchAbstract(
    company_or_industry="旭光电子 (600353)",
    period="2025 年报",
    summary=(
        "公司主营真空开关管及光模块散热组件，2025 年营收稳健增长。"
        "散热业务受益于 AI 算力扩张带来的光模块需求，有望成为新增长极。"
        "原材料价格波动是主要风险。"
    ),
    tone="neutral",
    date="2026-06-26",
)

# ── Tier 2: 财务核实 ────────────────────────────────────────────────────────

financial_verification = Tier2Batch(claims=[
    Tier2Claim(
        claim="2025 年度营业收入 8.2 亿元，同比增长 12.3%",
        source_url="https://example.com/cninfo/600353/2025-annual-revenue",
        verbatim_quote="2025 年度公司实现营业收入 8.2 亿元，同比增长 12.3%",
        source_label="cninfo",
        cross_check_status=CROSS_CHECK_CORROBORATED,
        disclosed_date="2026-04-25",
    ),
])

# ── Tier 3: 风险因子 ────────────────────────────────────────────────────────

risk_factors = [
    RiskFactorClaim(
        factor="原材料价格波动风险",
        category="market",
        source_url="https://example.com/csrc/600353/2025-risk-factors",
        verbatim_quote="原材料价格波动可能对公司毛利率产生不利影响",
        source_label="csrc",
        falsification_criterion="若 2026 Q3 毛利率 < 25% 则风险兑现",
        disclosed_date="2026-04-25",
        cross_check_status=CROSS_CHECK_CORROBORATED,
    ),
]

# ── Tier 4: 估值参考框 ─────────────────────────────────────────────────────

valuation_frame = Tier3ValuationFrame(
    subject="旭光电子 (600353)",
    claims=[
        Tier3Claim(
            scenario="Bull",
            catalyst="光模块散热业务放量",
            directional_implication="估值上修",
            falsification="若 2026 Q3 散热业务收入 < 5000 万元则证伪",
            source_label="cninfo",
            claim_url="https://example.com/cninfo/600353/bull-scenario",
            verbatim_quote="散热业务有望成为公司新的增长极",
            ci=compute_ci(
                fetchable=True,
                source_label="cninfo",
                cross_check_status=CROSS_CHECK_CORROBORATED,
                disclosed_date="2026-04-25",
            ),
        ),
    ],
)

# ── Payload ─────────────────────────────────────────────────────────────────

payload = ResearchReportPayload(
    topic_slug="company-600353",
    abstract=abstract,
    financial_verification=financial_verification,
    risk_factors=risk_factors,
    valuation_frame=valuation_frame,
)
