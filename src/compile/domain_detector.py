"""domain_detector.py — Domain detection for uploaded PDFs.

Prevents the "fox guarding the henhouse" hallucination problem: when a
non-financial document (e.g., a C programming handbook) is uploaded, the
system must NOT force financial extraction and fabricate a target_price
from the first number in the text.

Conservative principle: when unsure, lean toward "non-financial" to
prevent hallucination. "可证明的局限"比"声称的能力"更有价值 — the
system must say "未在文档中找到相关信息" and STOP, not fabricate.

Usage:
    from compile.domain_detector import detect_domain
    result = detect_domain(pdf_text)
    # result = {"domain": "financial"|"non-financial"|"unknown",
    #           "confidence": "high"|"medium"|"low",
    #           "indicators": [...],  # if financial or non-financial
    #           "reason": "..."}       # if non-financial or unknown
"""
from __future__ import annotations

import re


# ── Financial indicators ────────────────────────────────────────────────────

# Stock codes with explicit label (strong signal)
# Shanghai: 600xxx/601xxx/603xxx/605xxx, STAR: 688xxx
# Shenzhen: 000xxx/001xxx/002xxx/003xxx, ChiNext: 300xxx/301xxx
_STOCK_CODE_LABELED_RE = re.compile(
    r"(?:股票代码|证券代码|代码)[:\s]*"
    r"((?:60[0135]\d{3}|688\d{3}|(?:000|001|002|003|300|301)\d{3}|8\d{5}))"
)
# Bare stock codes (weaker signal — could be page numbers, IDs, etc.)
# Uses digit-boundary lookaround (works in CJK context where \b fails)
_STOCK_CODE_BARE_RE = re.compile(
    r"(?<!\d)(?:60[0135]\d{3}|688\d{3}|(?:000|001|002|003|300|301)\d{3})(?!\d)"
)

# Financial report terms (财报术语)
_FINANCIAL_TERMS = [
    "营收", "营业收入", "净利润", "归母净利润", "扣非净利润",
    "每股收益", "市盈率", "市净率", "毛利率", "净利率",
    "资产负债率", "净资产收益率", "ROE", "ROA", "EPS", "PE", "PB",
    "现金流", "经营性现金流", "总资产", "净资产",
    "同比", "环比", "增长率", "增速",
    "估值", "市值", "EBITDA",
]

# Research report terms (研报术语) — strong financial signal
_REPORT_TERMS = [
    "目标价", "投资评级", "评级", "首次覆盖", "深度报告",
    "买入", "卖出", "增持", "减持", "中性", "推荐", "回避",
    "风险提示", "研究员", "分析师",
    "研报", "研究报告",
]

# Broker names (券商名称) — strong financial signal
_BROKER_NAMES = [
    "中信证券", "海通证券", "华泰证券", "国泰君安", "招商证券",
    "广发证券", "申万宏源", "兴业证券", "东方证券", "中金公司",
    "中信建投", "中国银河", "国信证券", "长江证券", "平安证券",
]

# Financial units (e.g., "3.5亿元", "100万元")
_FINANCIAL_UNITS_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:亿元|万元|百万元|千万元)")


# ── Non-financial indicators ────────────────────────────────────────────────

# Programming keywords (strong signal of code/technical content)
# Matches common patterns across C, C++, Java, Python, JavaScript
_PROGRAMMING_KEYWORDS_RE = re.compile(
    r"(?:"
    r"#include\s*<\w+\.h>"          # C/C++ include
    r"|#define\s+\w+"               # C/C++ macro
    r"|int\s+main\s*\("             # C/C++ main
    r"|void\s+main\s*\("
    r"|printf\s*\("                 # C printf
    r"|scanf\s*\("
    r"|return\s+0\s*;"             # C return
    r"|std::"                       # C++ std
    r"|cout\s*<<"
    r"|cin\s*>>"
    r"|malloc\s*\("
    r"|free\s*\("
    r"|typedef\s+struct"
    r"|public\s+class"             # Java
    r"|private\s+void"
    r"|def\s+\w+\s*\("             # Python
    r"|import\s+\w+"               # Python/Java import
    r"|from\s+\w+\s+import"
    r"|console\.log\s*\("          # JavaScript
    r"|System\.out\.println"       # Java
    r"|var\s+\w+\s*="              # JavaScript
    r"|let\s+\w+\s*="
    r"|const\s+\w+\s*="
    r")"
)

# C/C++ specific patterns (very strong non-financial signal)
_C_CPP_PATTERNS_RE = re.compile(
    r"(?:"
    r"#include\s*<\w+\.h>"
    r"|#define\s+\w+"
    r"|int\s+\w+\s*\([^)]*\)\s*\{"
    r"|for\s*\(\s*int\s+\w+\s*="
    r"|while\s*\(\s*\w+\s*[<>=!]"
    r")"
)

# Other non-financial domain markers (require 2+ hits to count as a signal)
_NON_FINANCIAL_DOMAINS: dict[str, list[str]] = {
    "math": ["定理", "证明", "公理", "lemma", "theorem", "proof", "corollary"],
    "physics": ["牛顿", "电磁", "量子", "相对论", "力学", "热力学"],
    "chemistry": ["化学", "分子", "原子", "反应方程", "元素周期表"],
    "history": ["公元", "朝代", "皇帝", "战争史", "历史时期"],
    "literature": ["小说", "诗歌", "散文", "主人公", "叙事"],
    "medicine": ["病例", "诊断", "治疗方案", "患者", "临床症状"],
    "cooking": ["食谱", "配料", "做法", "烹饪", "食材"],
    "travel": ["旅游攻略", "景点", "行程安排", "酒店预订"],
}


# ── Helpers ─────────────────────────────────────────────────────────────────


def _count_substring_matches(text: str, patterns: list[str]) -> tuple[int, list[str]]:
    """Count how many distinct patterns from the list appear in text."""
    found = [p for p in patterns if p in text]
    return len(found), found


def _count_regex_matches(text: str, pattern: re.Pattern) -> tuple[int, list[str]]:
    """Count matches of a regex pattern in text (capped at 10 for display)."""
    matches = pattern.findall(text)
    return len(matches), [str(m) for m in matches[:10]]


# ── Main detection function ─────────────────────────────────────────────────


def detect_domain(pdf_text: str) -> dict:
    """Detect the domain of a PDF document.

    Returns a dict with:
      - domain: "financial" | "non-financial" | "unknown"
      - confidence: "high" | "medium" | "low"
      - indicators: list of detected indicators (if financial or non-financial)
      - reason: str (if non-financial or unknown)

    Conservative: when unsure, leans toward "non-financial" to prevent
    hallucination. A C programming handbook MUST be detected as
    non-financial; a real broker report MUST be detected as financial.
    """
    if not pdf_text or not pdf_text.strip():
        return {
            "domain": "unknown",
            "confidence": "low",
            "reason": "空文档或无法提取文本",
        }

    text = pdf_text

    # ── Score financial signals ──────────────────────────────────────────
    financial_indicators: list[str] = []
    fin_score = 0

    # Stock codes with label (strong signal, weight 3)
    labeled_count, labeled_codes = _count_regex_matches(text, _STOCK_CODE_LABELED_RE)
    if labeled_count > 0:
        financial_indicators.append(f"股票代码(标注): {labeled_codes[:3]}")
        fin_score += labeled_count * 3
    else:
        # Try bare stock code pattern (weaker signal, weight 1, capped at 3)
        bare_count, bare_codes = _count_regex_matches(text, _STOCK_CODE_BARE_RE)
        if bare_count > 0:
            financial_indicators.append(f"疑似股票代码: {bare_codes[:3]}")
            fin_score += min(bare_count, 3) * 1

    # Financial terms (weight 1 each)
    fin_term_count, fin_terms_found = _count_substring_matches(text, _FINANCIAL_TERMS)
    if fin_terms_found:
        financial_indicators.append(f"财报术语: {fin_terms_found[:5]}")
        fin_score += fin_term_count * 1

    # Research report terms (strong signal, weight 2 each)
    report_term_count, report_terms_found = _count_substring_matches(text, _REPORT_TERMS)
    if report_terms_found:
        financial_indicators.append(f"研报术语: {report_terms_found[:5]}")
        fin_score += report_term_count * 2

    # Broker names (strong signal, weight 2 each)
    broker_count, brokers_found = _count_substring_matches(text, _BROKER_NAMES)
    if brokers_found:
        financial_indicators.append(f"券商名称: {brokers_found[:3]}")
        fin_score += broker_count * 2

    # Financial units (weight 1 each, capped at 5)
    unit_count, units_found = _count_regex_matches(text, _FINANCIAL_UNITS_RE)
    if unit_count > 0:
        financial_indicators.append(f"金融单位: {units_found[:3]}")
        fin_score += min(unit_count, 5) * 1

    # ── Score non-financial signals ──────────────────────────────────────
    non_financial_indicators: list[str] = []
    non_fin_score = 0

    # Programming keywords (very strong signal, weight 3 each, capped at 10)
    prog_count, prog_matches = _count_regex_matches(text, _PROGRAMMING_KEYWORDS_RE)
    if prog_count > 0:
        non_financial_indicators.append(f"编程关键字: {prog_matches[:5]}")
        non_fin_score += min(prog_count, 10) * 3

    # C/C++ specific patterns (very strong signal, weight 3 each, capped at 10)
    c_cpp_count, c_cpp_matches = _count_regex_matches(text, _C_CPP_PATTERNS_RE)
    if c_cpp_count > 0:
        non_financial_indicators.append(f"C/C++模式: {c_cpp_matches[:5]}")
        non_fin_score += min(c_cpp_count, 10) * 3

    # Other non-financial domains (weight 1 per domain with 2+ hits)
    for domain, terms in _NON_FINANCIAL_DOMAINS.items():
        d_count, d_found = _count_substring_matches(text, terms)
        if d_count >= 2:
            non_financial_indicators.append(f"{domain}领域: {d_found[:3]}")
            non_fin_score += 1

    # ── Decision logic (conservative: lean toward non-financial) ─────────

    # Strong non-financial signals override weak financial signals.
    # A C handbook might contain numbers (e.g., "27") but is clearly not
    # a research report — the programming keywords dominate.
    if non_fin_score >= 6:
        return {
            "domain": "non-financial",
            "confidence": "high",
            "reason": f"检测到强烈的非金融特征 (score={non_fin_score}): "
                      f"{'; '.join(non_financial_indicators[:3])}",
            "indicators": non_financial_indicators,
        }

    if non_fin_score >= 3 and fin_score < 5:
        return {
            "domain": "non-financial",
            "confidence": "medium",
            "reason": f"检测到非金融特征 (score={non_fin_score}), "
                      f"金融特征较弱 (score={fin_score})",
            "indicators": non_financial_indicators,
        }

    # Strong financial signals
    if fin_score >= 6 and non_fin_score < 3:
        return {
            "domain": "financial",
            "confidence": "high",
            "indicators": financial_indicators,
        }

    if fin_score >= 3 and non_fin_score < 2:
        return {
            "domain": "financial",
            "confidence": "medium",
            "indicators": financial_indicators,
        }

    # Mixed signals — lean toward non-financial to prevent hallucination
    if non_fin_score >= 2 and fin_score <= non_fin_score:
        return {
            "domain": "non-financial",
            "confidence": "medium",
            "reason": f"混合信号，偏向非金融以防幻觉 "
                      f"(financial={fin_score}, non-financial={non_fin_score})",
            "indicators": non_financial_indicators,
        }

    # Weak signals both ways — genuinely unclear
    if fin_score < 3 and non_fin_score < 2:
        return {
            "domain": "unknown",
            "confidence": "low",
            "reason": f"信号不足，无法确定领域 "
                      f"(financial={fin_score}, non-financial={non_fin_score})",
        }

    # Default: lean toward non-financial (conservative)
    return {
        "domain": "non-financial",
        "confidence": "medium",
        "reason": f"默认偏向非金融以防幻觉 "
                  f"(financial={fin_score}, non-financial={non_fin_score})",
        "indicators": non_financial_indicators,
    }
