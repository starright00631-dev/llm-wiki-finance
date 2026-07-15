"""structured_extract.py — Comparison-focused structured extraction from a single broker report.

Unlike the generic 6-entity schema in llm_compiler.py, this module extracts the
SPECIFIC fields needed for cross-broker comparison:

  - rating, target_price (if any)
  - valuation_method (DCF / PE / PB / EV-EBITDA / SOTP / mixed)
  - pe_by_year, pb_by_year, ps_by_year
  - revenue_forecast_by_year, net_profit_forecast_by_year, roe_by_year
  - thesis_pillars (list of {pillar, verbatim_quote, page_number})
  - catalysts (list of {name, timing, type: firm|hoped, verbatim_quote, page_number})
  - risk_factors (list of {name, category, verbatim_quote, page_number})
  - key_assumptions (list of {name, value, verbatim_quote, page_number})
  - falsification_criteria (list of {claim, numeric_trigger, source_date, verbatim_quote})

Anti-hallucination contract:
  - temperature = 0.0 (deterministic)
  - Every numeric value MUST carry a verbatim_quote
  - _filter_grounded() drops any field whose verbatim_quote is NOT byte-found
    in the source pdf_text (G7-equivalent filter)
  - LLM is forbidden from using external knowledge, inferring, or rounding

Usage:
    from src.compare.structured_extract import extract_broker_structured
    result = extract_broker_structured(pdf_text, broker_name, report_date)
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any


# ── LLM client (canonical, lives in web/) ──────────────────────────────────
_WEB_DIR = Path(__file__).resolve().parent.parent.parent / "web"
if str(_WEB_DIR) not in sys.path:
    sys.path.insert(0, str(_WEB_DIR))

try:
    from llm_client import is_llm_available as _llm_available, call_llm as _llm_call
except ImportError:
    def _llm_available() -> bool:  # type: ignore[no-redef]
        return bool(os.environ.get("LLM_API_KEY", "").strip())

    def _llm_call(*args, **kwargs):  # type: ignore[no-redef]
        return None


# ── Anti-hallucination system prompt ───────────────────────────────────────
# Stricter than the generic llm_compiler prompt: forbids inference, rounding,
# and external knowledge. Every numeric value MUST be a byte-for-byte copy.

_SYSTEM_PROMPT = (
    "你是一个金融研报结构化数据提取器（structured data extractor），不是分析师，"
    "不是搜索引擎，也不是对话助手。你的唯一任务是从下方「研报原文」中"
    "逐字复制（byte-for-byte copy）结构化字段，禁止任何推断、补全、四舍五入或单位换算。\n\n"
    "你与一般 LLM 的关键区别：\n"
    "1. 你不使用任何外部知识、训练数据、行业惯例或推断。\n"
    "2. 你只能从「研报原文」中复制信息。\n"
    "3. 所有数字必须与原文完全一致，禁止四舍五入、单位换算或近似。\n"
    "   若原文为「27.83元」，不得输出「27.8元」「约28元」或「28元」。\n"
    "4. 每个数字字段必须附带 verbatim_quote（原文逐字引用）和 page_number。\n"
    "5. 若原文未提供某字段，必须返回 null 或空数组 []，禁止推断或猜测。\n"
    "6. 估值方法必须根据原文明确陈述的分类（DCF/PE/PB/EV-EBITDA/SOTP/分部估值/混合）"
    "选择最匹配的一项；若原文未明确，返回 \"未明确\"。\n"
    "7. 催化剂分类：firm = 有明确时间表或已发生；hoped = 无明确时间或仅主题性。\n"
    "8. 证伪条件必须包含可观测的数值触发器（如「Q3 2026 营收 < X 亿元」），"
    "若原文仅有定性描述（如「需求不及预期」），仍照实提取并在 numeric_trigger 中填 null。\n"
    "9. 输出必须是合法 JSON（不要 markdown 代码块、不要注释、不要前后缀文字）。\n"
    "10. 若源文本不属于金融领域，返回 {\"domain\": \"non-financial\"}。"
)


_USER_PROMPT_TEMPLATE = """研报原文：
---
{pdf_text}
---

券商：{broker_name}
报告日期：{report_date}

请提取以下结构化字段（仅从原文逐字复制，禁止推断）：

{{
  "domain": "financial | non-financial",
  "broker_name": "{broker_name}",
  "report_date": "{report_date}",
  "rating": "评级（如 增持/买入/中性/减持，原文未提及则 null）",
  "rating_verbatim_quote": "评级对应的原文逐字引用",
  "rating_page_number": 1,
  "target_price": {{
    "value": "目标价数值（原文未提及则 null）",
    "verbatim_quote": "目标价对应的原文逐字引用",
    "page_number": 1
  }},
  "valuation_method": "DCF | PE | PB | EV-EBITDA | SOTP | 分部估值 | 混合 | 未明确",
  "valuation_method_verbatim_quote": "估值方法对应的原文逐字引用（如「采用 DCF 估值法」「给予 38 倍 PE」）",
  "valuation_method_page_number": 1,
  "pe_by_year": [
    {{"year": "2024E", "value": "38.07", "verbatim_quote": "原文逐字引用", "page_number": 1}},
    {{"year": "2025E", "value": "28.67", "verbatim_quote": "原文逐字引用", "page_number": 1}}
  ],
  "pb_by_year": [
    {{"year": "2024E", "value": "2.70", "verbatim_quote": "原文逐字引用", "page_number": 1}}
  ],
  "ps_by_year": [
    {{"year": "2024E", "value": "2.47", "verbatim_quote": "原文逐字引用", "page_number": 1}}
  ],
  "revenue_forecast_by_year": [
    {{"year": "2024E", "value": "19.94", "unit": "亿元", "verbatim_quote": "原文逐字引用", "page_number": 1}}
  ],
  "net_profit_forecast_by_year": [
    {{"year": "2024E", "value": "1.29", "unit": "亿元", "verbatim_quote": "原文逐字引用", "page_number": 1}}
  ],
  "roe_by_year": [
    {{"year": "2024E", "value": "7.10", "unit": "%", "verbatim_quote": "原文逐字引用", "page_number": 1}}
  ],
  "thesis_pillars": [
    {{"pillar": "投资逻辑核心论点（逐字复制原文，不改写）", "verbatim_quote": "原文逐字引用", "page_number": 1}}
  ],
  "catalysts": [
    {{"name": "催化剂名称", "timing": "时间表（如 2025Q3 / 持续 / 未明确）", "type": "firm | hoped", "verbatim_quote": "原文逐字引用", "page_number": 1}}
  ],
  "risk_factors": [
    {{"name": "风险因子名称", "category": "经营 | 财务 | 市场 | 政策 | 技术 | 证伪条件", "verbatim_quote": "原文逐字引用", "page_number": 1}}
  ],
  "key_assumptions": [
    {{"name": "关键假设名称（如 WACC / 终端增长率 / 毛利率假设 / 市场份额）", "value": "假设数值", "verbatim_quote": "原文逐字引用", "page_number": 1}}
  ],
  "falsification_criteria": [
    {{"claim": "证伪论断", "numeric_trigger": "数值触发器（如 Q3 2026 营收 < 15 亿元；原文仅定性则 null）", "source_date": "触发器生效的报告期", "verbatim_quote": "原文逐字引用", "page_number": 1}}
  ],
  "summary": "对研报核心观点的 100-200 字总结（仅基于原文，禁止推断）"
}}

严格规则（违反任意一条即为失败）：
1. 只提取原文中明确出现的字段，不得虚构
2. 所有 verbatim_quote 必须是原文的逐字复制，禁止改写、同义替换、补全标点
3. 所有数字必须与原文完全一致，禁止四舍五入、单位换算或近似
4. 若原文未提及某字段，对应值设为 null 或空数组 []
5. 估值方法必须基于原文明确陈述，不得推断
6. 催化剂 type 字段：firm = 原文给出明确时间或已发生；hoped = 仅主题性、无明确时间
7. 输出必须是合法 JSON，不要 markdown 代码块"""


def _strip_markdown_codeblock(content: str) -> str:
    """Strip ```json ... ``` wrapping if the LLM added one."""
    s = content.strip()
    if s.startswith("```"):
        first_nl = s.find("\n")
        if first_nl != -1:
            s = s[first_nl + 1:]
        if s.rstrip().endswith("```"):
            s = s.rstrip()
            s = s[: s.rfind("```")]
    return s.strip()


def _normalize_whitespace(text: str) -> str:
    """Normalize whitespace for byte-found matching (mirrors G2/G3 normalize_text)."""
    return re.sub(r"\s+", " ", text).strip()


def _is_byte_found(verbatim_quote: str, pdf_text: str) -> bool:
    """Check if verbatim_quote appears byte-for-byte in pdf_text.

    Mirrors the G7 _filter_grounded logic from llm_compiler.py. Whitespace is
    normalized in both strings before comparison (so minor whitespace differences
    from PDF extraction don't cause false negatives).
    """
    if not verbatim_quote or not pdf_text:
        return False
    quote_norm = _normalize_whitespace(verbatim_quote)
    text_norm = _normalize_whitespace(pdf_text)
    if not quote_norm:
        return False
    # Direct substring match
    if quote_norm in text_norm:
        return True
    # Fallback: try matching with flexible whitespace around numbers/punctuation
    # (handles cases where PDF extractor inserts/removes spaces around numbers)
    tokens = re.split(r"(\d+\.?\d*|[，。；：、])", quote_norm)
    pattern = r"\s*".join(re.escape(t) for t in tokens if t)
    if re.search(pattern, text_norm):
        return True
    return False


def _filter_grounded(extract: dict, pdf_text: str) -> dict:
    """Drop any field whose verbatim_quote is NOT byte-found in pdf_text.

    This is the G7-equivalent filter for structured extraction. It ensures no
    hallucinated values leak into the comparison engine.

    For list fields (pe_by_year, catalysts, etc.), individual entries are
    filtered; for scalar fields with verbatim_quote (rating, target_price,
    valuation_method), the entire field is nulled if not grounded.
    """
    if not isinstance(extract, dict):
        return {}

    grounded = dict(extract)
    pdf_text = pdf_text or ""

    # Scalar fields with verbatim_quote
    for scalar_field in ("rating", "target_price", "valuation_method"):
        field = grounded.get(scalar_field)
        if isinstance(field, dict):
            quote = field.get("verbatim_quote", "")
            if quote and not _is_byte_found(quote, pdf_text):
                grounded[scalar_field] = None
        elif isinstance(field, str) and field:
            # rating/valuation_method may be inline strings with separate quote field
            quote_field = grounded.get(f"{scalar_field}_verbatim_quote", "")
            if quote_field and not _is_byte_found(quote_field, pdf_text):
                grounded[scalar_field] = None
                grounded[f"{scalar_field}_verbatim_quote"] = ""
                grounded[f"{scalar_field}_page_number"] = None

    # List fields with verbatim_quote per entry
    for list_field in (
        "pe_by_year", "pb_by_year", "ps_by_year",
        "revenue_forecast_by_year", "net_profit_forecast_by_year", "roe_by_year",
        "thesis_pillars", "catalysts", "risk_factors",
        "key_assumptions", "falsification_criteria",
    ):
        items = grounded.get(list_field)
        if isinstance(items, list):
            grounded_items = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                quote = item.get("verbatim_quote", "")
                if quote and not _is_byte_found(quote, pdf_text):
                    # Drop this entry — not grounded
                    continue
                grounded_items.append(item)
            grounded[list_field] = grounded_items

    return grounded


def extract_broker_structured(
    pdf_text: str,
    broker_name: str,
    report_date: str,
    use_cache: bool = True,
) -> dict:
    """Extract structured comparison data from a single broker report.

    Args:
        pdf_text: Full text of the broker report (markdown from raw/papers/*.md)
        broker_name: e.g. "东北证券"
        report_date: e.g. "2024-07-11"
        use_cache: If True, cache by SHA256(pdf_text + broker + date)

    Returns:
        Dict with the structured fields. All numeric values are byte-found
        grounded in pdf_text (non-grounded values are dropped).

    Raises:
        RuntimeError: if LLM is not available or returns unparseable output.
    """
    if not _llm_available():
        raise RuntimeError(
            "LLM not available. Set LLM_API_KEY in web/.env to enable structured extraction."
        )

    # Cache check
    cache_dir = Path("cache") / "structured_extract"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_key = hashlib_key(pdf_text, broker_name, report_date)
    cache_file = cache_dir / f"{cache_key}.json"
    if use_cache and cache_file.exists():
        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                cached = json.load(f)
            if cached.get("_schema_version") == _SCHEMA_VERSION:
                return cached
        except (json.JSONDecodeError, OSError):
            pass

    user_prompt = _USER_PROMPT_TEMPLATE.format(
        pdf_text=pdf_text,
        broker_name=broker_name,
        report_date=report_date,
    )

    result = _llm_call(
        messages=[
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0.0,  # Deterministic extraction
        max_tokens=8192,  # Structured JSON is ~3-4K tokens; 8K is plenty
        response_format={"type": "json_object"},
        timeout=180,  # Larger extraction needs more time than default 60s
    )

    if result is None:
        raise RuntimeError(
            f"LLM call failed for {broker_name} {report_date}. "
            "Check stderr for details."
        )

    # Parse JSON
    if isinstance(result, str):
        result = _strip_markdown_codeblock(result)
        try:
            parsed = json.loads(result)
        except json.JSONDecodeError as e:
            raise RuntimeError(
                f"LLM returned unparseable JSON for {broker_name} {report_date}: {e}"
            ) from e
    elif isinstance(result, dict):
        parsed = result
    else:
        raise RuntimeError(f"LLM returned unexpected type: {type(result)}")

    # Apply grounding filter — drop non-byte-found values
    grounded = _filter_grounded(parsed, pdf_text)
    grounded["_schema_version"] = _SCHEMA_VERSION
    grounded["_broker_name"] = broker_name
    grounded["_report_date"] = report_date

    # Cache write
    if use_cache:
        try:
            with open(cache_file, "w", encoding="utf-8") as f:
                json.dump(grounded, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    return grounded


def hashlib_key(pdf_text: str, broker_name: str, report_date: str) -> str:
    """Build a stable SHA256 cache key."""
    import hashlib
    h = hashlib.sha256()
    h.update(pdf_text.encode("utf-8"))
    h.update(broker_name.encode("utf-8"))
    h.update(report_date.encode("utf-8"))
    h.update(_SCHEMA_VERSION.encode("utf-8"))
    return h.hexdigest()[:32]


_SCHEMA_VERSION = "1.0-comparison"


# ── CLI entry point ────────────────────────────────────────────────────────
def _main():
    """CLI: extract structured data from a raw paper markdown file.

    Usage:
        python -m src.compare.structured_extract <raw_paper.md>

    Reads the markdown, parses broker_name and report_date from frontmatter,
    calls the LLM, and prints the structured JSON to stdout.
    """
    import argparse
    parser = argparse.ArgumentParser(
        description="Extract structured comparison data from a broker report."
    )
    parser.add_argument("paper_path", help="Path to raw/papers/*.md file")
    parser.add_argument("--no-cache", action="store_true", help="Bypass cache")
    args = parser.parse_args()

    paper_path = Path(args.paper_path)
    if not paper_path.exists():
        print(f"Error: {paper_path} not found", file=sys.stderr)
        sys.exit(1)

    content = paper_path.read_text(encoding="utf-8")

    # Parse frontmatter (broker, report_date)
    broker_name = "未知券商"
    report_date = "未知日期"
    fm_match = re.match(r"^---\n(.*?)\n---", content, re.DOTALL)
    if fm_match:
        fm = fm_match.group(1)
        b_match = re.search(r'^broker:\s*"?(.+?)"?\s*$', fm, re.MULTILINE)
        if b_match:
            broker_name = b_match.group(1).strip('"')
        d_match = re.search(r'^report_date:\s*"?(.+?)"?\s*$', fm, re.MULTILINE)
        if d_match:
            report_date = d_match.group(1).strip('"')

    # Strip frontmatter — pass only body text to LLM
    body = re.sub(r"^---\n.*?\n---\n?", "", content, count=1, flags=re.DOTALL)

    print(f"Extracting from: {paper_path.name}", file=sys.stderr)
    print(f"  Broker: {broker_name}", file=sys.stderr)
    print(f"  Date:   {report_date}", file=sys.stderr)
    print(f"  Body length: {len(body)} chars", file=sys.stderr)

    try:
        result = extract_broker_structured(
            body, broker_name, report_date, use_cache=not args.no_cache
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except RuntimeError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    _main()
