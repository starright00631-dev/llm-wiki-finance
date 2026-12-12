"""llm_compiler.py — The LLM compiler half of the ICM-Marcus pipeline.

The proposal says "LLM 是编译器，不是检索引擎" (the LLM is the compiler, not
the search engine). This module is the missing compiler: it calls an
OpenAI-compatible LLM (default: GLM-4-Flash, permanently free at
https://open.bigmodel.cn/) to extract structured data from PDF research-report
text and answer user questions with verbatim quotes.

Anti-hallucination is the critical invariant. The system prompt forbids the
LLM from using any external knowledge; every numeric claim must carry a
verbatim quote and page number traced to the supplied PDF text.

Design:
  - LLMClient: pluggable client. If no api_key is set, runs in MOCK MODE
    (regex-based, returns realistic structured JSON). This lets the pipeline
    run end-to-end during development without an API key.
  - SHA256 cache (cache/semantic/<hash>.json): same content-hash pattern as
    dual_stage.py. Key = SHA256(pdf_text + question + model_name). Repeated
    queries on the same PDF + question are 0-cost.
  - urllib.request (stdlib) for API calls — no `requests` dependency.
  - Error handling: any API/JSON failure falls back to MOCK MODE with a
    stderr warning, so the pipeline never hard-fails on LLM issues.

Schema (returned by compile()):
  {
    "domain": "financial" | "non-financial" | "unknown",
    "answer": str,                    # natural-language answer, 200-500 chars
    "entities": {                     # 6-entity financial schema
      "companies":     [{"name","code","industry","exchange","verbatim_quote","page_number"}],
      "industries":    [{"name","classification","macro_indicators","verbatim_quote","page_number"}],
      "metrics":       [{"name","value","unit","frequency","source","verbatim_quote","page_number"}],
      "events":        [{"date","type","scope","verbatim_quote","page_number"}],
      "opinions":      [{"source","stance","date","verbatim_quote","page_number"}],
      "risk_factors":  [{"name","category","related_metrics","verbatim_quote","page_number"}]
    },
    "relationships": [                # cross-entity refs
      {"from","relation","to","verbatim_quote","page_number"}
    ],
    "target_price": {                 # backwards-compat: derived from entities.metrics
      "value": str, "verbatim_quote": str, "page_number": int
    } | null,                         #   where name matches 目标价/target price
    "falsification": {                # backwards-compat: derived from entities.risk_factors
      "claim": str, "verbatim_quote": str, "page_number": int
    } | null,                         #   where category matches 证伪条件
    "synthesis": str,                 # ~200-char summary of the report
    "citations": [
      {"cited_string": str, "page_number": int, "context": str}
    ],
    "confidence": "high" | "medium" | "low"
  }
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


# ── Shared LLM client import ────────────────────────────────────────────────
# llm_client.py lives in web/ (next to .env). Add web/ to sys.path so we can
# import the canonical client. llm_client auto-loads web/.env on import.
_WEB_DIR = Path(__file__).resolve().parent.parent.parent / "web"
if str(_WEB_DIR) not in sys.path:
    sys.path.insert(0, str(_WEB_DIR))
try:
    from llm_client import is_llm_available as _llm_available, call_llm as _llm_call, get_config as _llm_config
except ImportError:
    # Fallback: llm_client not available — define no-op stubs so the module
    # still imports. Mock mode will be used.
    def _llm_available() -> bool:  # type: ignore[no-redef]
        return bool(os.environ.get("LLM_API_KEY", "").strip())

    def _llm_call(*args, **kwargs):  # type: ignore[no-redef]
        return None

    def _llm_config() -> dict:  # type: ignore[no-redef]
        return {"model": os.environ.get("LLM_MODEL", "z-ai/glm-5.2"), "available": False}


# ── Defaults ─────────────────────────────────────────────────────────────────

_DEFAULT_BASE_URL = "https://integrate.api.nvidia.com/v1"
_DEFAULT_MODEL = "z-ai/glm-5.2"
_API_TIMEOUT_SECONDS = 60
_CACHE_DIR = Path("cache") / "semantic"

# Schema version: bumping invalidates the SHA256 cache so old results from a
# previous schema don't get used with a new one. v2.0 = 6-entity financial
# schema. v2.1 = 6-entity schema, enriched mock-mode extraction (target price,
# rating, multi-year metrics, thesis, risks, peer comparables).
_SCHEMA_VERSION = "2.1"

# Schema version of the structured_extract cache (src/compare/structured_extract.py).
# Used to load LLM-extracted REAL financial numbers when regex-based _extract_metrics()
# fails or produces empty values. This is the root-cause fix for the "营收元" bug where
# wiki article summaries showed "label + unit with no number" because the regex couldn't
# find the number in the PDF text format.
_STRUCTURED_EXTRACT_SCHEMA_VERSION = "1.0-comparison"


def _load_structured_extract_cache(
    pdf_text: str, broker: str, report_date: str
) -> dict | None:
    """Load matching structured_extract cache file if available.

    The structured_extract pipeline (src/compare/structured_extract.py) caches
    LLM-extracted financial data keyed by SHA256(body_text + broker + report_date
    + schema_version)[:32], where body_text is the raw paper content with
    frontmatter stripped. This cache contains REAL numbers (revenue, net profit,
    PE, PB, ROE) extracted by the LLM at temperature=0.0.

    Returns the cached dict if found and schema matches, None otherwise.
    """
    import hashlib

    cache_dir = Path("cache") / "structured_extract"
    if not cache_dir.exists():
        return None
    # Strip frontmatter to match structured_extract.py's cache key computation
    # (it passes body text, not full file content, to extract_broker_structured)
    body_text = re.sub(r"^---\n.*?\n---\n?", "", pdf_text, count=1, flags=re.DOTALL)
    h = hashlib.sha256()
    h.update(body_text.encode("utf-8"))
    h.update(broker.encode("utf-8"))
    h.update(report_date.encode("utf-8"))
    h.update(_STRUCTURED_EXTRACT_SCHEMA_VERSION.encode("utf-8"))
    cache_key = h.hexdigest()[:32]
    cache_file = cache_dir / f"{cache_key}.json"
    if not cache_file.exists():
        return None
    try:
        with open(cache_file, "r", encoding="utf-8") as f:
            cached = json.load(f)
        if cached.get("_schema_version") == _STRUCTURED_EXTRACT_SCHEMA_VERSION:
            return cached
    except (json.JSONDecodeError, OSError):
        pass
    return None


def _enrich_metrics_from_cache(
    metrics: list[dict], cache: dict, broker: str
) -> None:
    """Enrich the metrics list with REAL numbers from structured_extract cache.

    Only fills in metrics that are missing or have empty values — does NOT
    overwrite regex-extracted values that already have real numbers. Mutates
    the metrics list in place by appending missing metrics.

    Maps structured_extract fields to compiler metric names:
      revenue_forecast_by_year → 营收
      net_profit_forecast_by_year → 净利润
      pe_by_year → PE
      pb_by_year → PB
      roe_by_year → ROE
    """
    metric_map = {m["name"]: m for m in metrics}

    field_mapping = [
        ("revenue_forecast_by_year", "营收", "亿元"),
        ("net_profit_forecast_by_year", "净利润", "亿元"),
        ("pe_by_year", "PE", "倍"),
        ("pb_by_year", "PB", "倍"),
        ("roe_by_year", "ROE", "%"),
    ]

    for se_field, metric_name, default_unit in field_mapping:
        existing = metric_map.get(metric_name)
        if existing and existing.get("value"):
            continue  # Already have a real value from regex
        years = cache.get(se_field, [])
        if not years:
            continue
        first = years[0]
        value = first.get("value", "")
        if not value:
            continue
        # Clean PE/PB values: structured_extract includes "x" suffix (e.g. "72.89x")
        # which would produce redundant "PE 72.89x倍" — strip trailing "x"
        if value.endswith("x") and metric_name in ("PE", "PB"):
            value = value[:-1]
        # Clean ROE values: structured_extract includes "%" suffix (e.g. "8.82%")
        # which would produce redundant "ROE 8.82%%" — strip trailing "%"
        if value.endswith("%") and metric_name == "ROE":
            value = value[:-1]
        # Clean unit (structured_extract pe/pb values include "x" suffix)
        unit = first.get("unit", default_unit) or default_unit
        metrics.append({
            "name": metric_name,
            "value": value,
            "unit": unit,
            "frequency": "/".join(y.get("year", "") for y in years),
            "source": broker,
            "verbatim_quote": first.get("verbatim_quote", ""),
            "page_number": first.get("page_number", 1),
        })


# ── Anti-hallucination prompt (Chinese) ──────────────────────────────────────

_SYSTEM_PROMPT = (
    "你是一个金融知识编译器（compiler），不是分析师，不是搜索引擎，"
    "也不是对话助手。你的唯一任务是从下方「研报原文」中抽取实体、"
    "指标、关系，并基于抽取的内容回答用户问题。\n\n"
    "你与一般 LLM 的关键区别：你不使用任何外部知识、训练数据、"
    "常识推断或市场惯例。你只能从「研报原文」中复制（copy）信息，"
    "不得改写、推断、补全、四舍五入或综合。若原文未提供，"
    "你必须明确返回「研报中未提及此问题」。\n\n"
    "必须抽取以下 6 类金融实体（仅当原文中明确出现时）：\n"
    "1. 公司 (Company)：名称、股票代码、所属行业、上市地\n"
    "2. 行业 (Industry)：名称、行业分类、关联宏观指标\n"
    "3. 指标 (Metric)：名称、数值、单位、频率、来源"
    "（包括目标价、毛利率、净利率、EPS、PE、营收、净利润等）\n"
    "4. 事件 (Event)：时间、类型、影响范围\n"
    "5. 观点 (Opinion)：来源、立场、时间、引用\n"
    "6. 风险因子 (Risk Factor)：名称、类别、关联指标"
    "（包括证伪条件、风险警示等）\n\n"
    "严格规则（违反任意一条即为失败，将导致整批输出被丢弃）：\n"
    "1. 只能使用下方「研报原文」中提供的信息。"
    "禁止使用任何外部知识、训练数据、行业惯例或推断。\n"
    "2. 所有 verbatim_quote 必须是原文的逐字复制（byte-for-byte copy），"
    "禁止改写、同义替换、补全标点、调整语序或合并句子。"
    "若原文为「2026年预测营收 12.5亿元」，引用必须为"
    "「2026年预测营收 12.5亿元」，不得变为「2026年营收预计12.5亿」"
    "或「预计 2026 年营收约 12.5 亿元」。\n"
    "3. 所有数字必须与原文完全一致，禁止四舍五入、单位换算或近似。"
    "若原文为「27.83元」，不得输出「27.8元」「约28元」或「28元」。\n"
    "4. 每个数字论断必须附带 verbatim_quote 和 page_number，"
    "page_number 必须是原文中实际出现的页码（若无法确定，填 1）。\n"
    "5. 若原文中没有答案，必须回答「研报中未提及此问题」，"
    "对应实体数组设为空 []，禁止推断或猜测。\n"
    "6. 不得给出投资建议、不得做价值判断、不得预测未来走势。"
    "本工具定位为信息提取与溯源，不是投资顾问。\n"
    "7. 若多篇研报数字冲突（如两家券商给出不同目标价），"
    "保留各方数字并标注来源，禁止选其一或求平均。\n"
    "8. 若问题模糊或与原文无关，回答「研报中未提及此问题」，"
    "禁止主动联想或扩展。\n"
    "9. 若源文本不属于金融领域（不含公司、股票代码、行业、金融指标"
    "等金融要素），必须返回 "
    "{\"domain\": \"non-financial\", \"answer\": \"文档中未找到相关金融信息。\", "
    "\"entities\": {\"companies\": [], \"industries\": [], \"metrics\": [], "
    "\"events\": [], \"opinions\": [], \"risk_factors\": []}, "
    "\"relationships\": []}，拒绝抽取实体。\n"
    "10. 输出必须是合法 JSON（不要 markdown 代码块、不要注释、"
    "不要前后缀文字）。所有字符串字段使用双引号。"
)


def _build_user_prompt(
    pdf_text: str,
    question: str,
    existing_wiki_context: str = "",
    stage1_hints: dict | None = None,
) -> str:
    """Build the user-message prompt with the report text and question.

    The report text is delimited by `---` lines so the LLM can clearly
    distinguish it from instructions. Empty optional sections are rendered
    as "(无)" so the LLM does not hallucinate context.
    """
    wiki_ctx = existing_wiki_context.strip() if existing_wiki_context else "(无)"
    hints_str = (
        json.dumps(stage1_hints, ensure_ascii=False, indent=2)
        if stage1_hints
        else "(无)"
    )
    return f"""研报原文：
---
{pdf_text}
---

用户问题：{question}

已有知识库上下文（如有）：
{wiki_ctx}

Stage 1 本地解析提示（如有）：
{hints_str}

请输出严格的JSON格式（不要markdown代码块，不要解释，直接输出JSON）：
{{
  "domain": "financial | non-financial | unknown",
  "answer": "对用户问题的自然语言回答（中文，200-500字）",
  "entities": {{
    "companies": [
      {{"name": "...", "code": "...", "industry": "...", "exchange": "...", "verbatim_quote": "...", "page_number": 1}}
    ],
    "industries": [
      {{"name": "...", "classification": "...", "macro_indicators": [], "verbatim_quote": "...", "page_number": 1}}
    ],
    "metrics": [
      {{"name": "...", "value": "...", "unit": "...", "frequency": "...", "source": "...", "verbatim_quote": "...", "page_number": 1}}
    ],
    "events": [
      {{"date": "...", "type": "...", "scope": "...", "verbatim_quote": "...", "page_number": 1}}
    ],
    "opinions": [
      {{"source": "...", "stance": "...", "date": "...", "verbatim_quote": "...", "page_number": 1}}
    ],
    "risk_factors": [
      {{"name": "...", "category": "...", "related_metrics": [], "verbatim_quote": "...", "page_number": 1}}
    ]
  }},
  "relationships": [
    {{"from": "company:600353", "relation": "belongs_to", "to": "industry:电力设备", "verbatim_quote": "...", "page_number": 1}}
  ],
  "synthesis": "对研报核心观点的200字总结",
  "citations": [
    {{"cited_string": "原文逐字引用", "page_number": 1, "context": "该引用在回答中的用途说明"}}
  ],
  "confidence": "high|medium|low"
}}

抽取规则：
1. 只抽取原文中明确出现的实体，不得虚构
2. 每个实体必须包含 verbatim_quote（原文逐字引用）和 page_number
3. 目标价 (target price) 作为 metrics 的一种抽取（name 字段为「目标价」），用于向后兼容
4. 证伪条件作为 risk_factors 的一种抽取（category 字段为「证伪条件」），用于向后兼容
5. 如果原文不属于金融领域，domain 设为 "non-financial"，entities 各项为空数组
6. 如果原文中不存在某实体类型，对应数组设为空 []
7. relationships 描述实体间关系（如 belongs_to / affects / holds / competes_with 等）"""


# ── Helpers ──────────────────────────────────────────────────────────────────


def _stderr_log(msg: str) -> None:
    """Log to stderr (so stdout JSON is not polluted)."""
    print(msg, file=sys.stderr)


def _extract_verbatim_quote(text: str, match: re.Match, context_chars: int = 80) -> str:
    """Extract a verbatim quote of ~context_chars surrounding the regex match.

    Whitespace is normalized so G2/G3 normalize_text matching can find it.
    Mirrors the helper in run_pipeline.py for consistency.
    """
    half = context_chars // 2
    start = max(0, match.start() - half)
    end = min(len(text), match.end() + half)
    quote = text[start:end]
    quote = re.sub(r"\s+", " ", quote).strip()
    return quote


def _strip_markdown_codeblock(content: str) -> str:
    """Strip a wrapping ```json ... ``` code block if the LLM added one.

    GLM with response_format=json_object usually returns raw JSON, but some
    models wrap it in markdown fences anyway. Strip them defensively.
    """
    s = content.strip()
    # ```json\n...\n```  or  ```\n...\n```
    if s.startswith("```"):
        # Drop the opening fence (and optional language tag)
        first_nl = s.find("\n")
        if first_nl != -1:
            s = s[first_nl + 1:]
        # Drop the closing fence
        if s.rstrip().endswith("```"):
            s = s.rstrip()
            s = s[: s.rfind("```")]
    return s.strip()


def _safe_page_number(value: Any) -> int:
    """Coerce a page_number value (str/int/None) to int >= 1."""
    if value is None:
        return 1
    try:
        n = int(value)
        return n if n >= 1 else 1
    except (ValueError, TypeError):
        return 1


def _normalize_response(raw: dict) -> dict:
    """Normalize an LLM-returned dict to the canonical 6-entity schema.

    Ensures:
    - `domain` is one of financial|non-financial|unknown (default unknown)
    - `entities` is a dict with all 6 keys (companies/industries/metrics/
      events/opinions/risk_factors), each a list of dicts (default empty)
    - `relationships` is a list (default empty)
    - `target_price` is derived from entities.metrics where name matches
      目标价 / target price (backwards compatibility with the 12 gates)
    - `falsification` is derived from entities.risk_factors where category
      matches 证伪条件 / falsification (backwards compatibility)
    - `answer`, `synthesis`, `citations`, `confidence` are present
    """
    # Domain
    domain = str(raw.get("domain", "unknown")).strip().lower()
    if domain not in ("financial", "non-financial", "unknown"):
        domain = "unknown"

    # Entities: ensure all 6 keys exist as lists
    raw_entities = raw.get("entities") if isinstance(raw.get("entities"), dict) else {}
    entity_keys = (
        "companies", "industries", "metrics",
        "events", "opinions", "risk_factors",
    )
    entities: dict[str, list] = {}
    for k in entity_keys:
        v = raw_entities.get(k)
        entities[k] = list(v) if isinstance(v, list) else []

    # Relationships
    raw_rels = raw.get("relationships")
    relationships = list(raw_rels) if isinstance(raw_rels, list) else []

    # Derive target_price from metrics (backwards compatibility)
    # Match metrics whose name is 目标价 / target price (case-insensitive)
    target_price = None
    tp_names = {
        "目标价", "目标价格", "目标价(元)", "目标价（元）",
        "target price", "target_price", "targetprice",
    }
    for m in entities["metrics"]:
        if not isinstance(m, dict):
            continue
        name = str(m.get("name", "")).strip().lower()
        if name in tp_names:
            target_price = {
                "value": str(m.get("value", "")).strip(),
                "verbatim_quote": str(m.get("verbatim_quote", "")).strip(),
                "page_number": _safe_page_number(m.get("page_number")),
            }
            break

    # Derive falsification from risk_factors (backwards compatibility)
    # Match risk_factors whose category is 证伪条件 / 证伪 / falsification
    falsification = None
    fc_categories = {"证伪条件", "证伪", "falsification"}
    for r in entities["risk_factors"]:
        if not isinstance(r, dict):
            continue
        category = str(r.get("category", "")).strip().lower()
        if category in fc_categories:
            falsification = {
                "claim": str(r.get("name", "")).strip(),
                "verbatim_quote": str(r.get("verbatim_quote", "")).strip(),
                "page_number": _safe_page_number(r.get("page_number")),
            }
            break

    # Citations
    citations: list[dict] = []
    cites = raw.get("citations")
    if isinstance(cites, list):
        for c in cites:
            if not isinstance(c, dict):
                continue
            citations.append({
                "cited_string": str(c.get("cited_string", "")).strip(),
                "page_number": _safe_page_number(c.get("page_number")),
                "context": str(c.get("context", "")).strip(),
            })

    # Confidence
    conf = str(raw.get("confidence", "medium")).strip().lower()
    if conf not in ("high", "medium", "low"):
        conf = "medium"

    return {
        "domain": domain,
        "answer": str(raw.get("answer", "")).strip(),
        "entities": entities,
        "relationships": relationships,
        "target_price": target_price,
        "falsification": falsification,
        "synthesis": str(raw.get("synthesis", "")).strip(),
        "citations": citations,
        "confidence": conf,
    }


# ── Ingest-mode G7: byte-found citation/entity filter ──────────────────────
#
# The query pipeline has G7 (cited_string must be byte-found in the cited
# wiki file). Ingest mode has no equivalent — until now. The real LLM
# (even at temperature=0.0 with a strict prompt) still produces paraphrased
# "citations" that are its own summary, not verbatim source text.
#
# _filter_grounded() drops any citation or entity whose verbatim_quote /
# cited_string is NOT byte-found in the source pdf_text. This prevents
# paraphrased content from being written into wiki articles.
#
# The check is two-pass:
#   1. Exact substring match (byte-for-byte)
#   2. Whitespace-normalized match (collapse all whitespace to single spaces
#      in both pdf_text and the quote, then substring match)
#
# If both fail, the citation/entity is dropped and a warning is logged.
# This is aggressive but necessary: the user explicitly warned that
# hallucination is the critical risk, and the LLM demonstrated paraphrasing
# even with temperature=0.0 + strict prompt.

def _normalize_ws(s: str) -> str:
    """Collapse all whitespace runs to a single space and strip."""
    return re.sub(r"\s+", " ", s).strip()


def _is_byte_found(quote: str, source_text: str) -> bool:
    """Return True if quote is byte-found in source_text (after ws normalization)."""
    if not quote or not source_text:
        return False
    # Pass 1: exact substring
    if quote in source_text:
        return True
    # Pass 2: whitespace-normalized substring
    norm_quote = _normalize_ws(quote)
    norm_source = _normalize_ws(source_text)
    if norm_quote and norm_quote in norm_source:
        return True
    return False


def _filter_grounded(result: dict, pdf_text: str) -> dict:
    """Drop citations and entities whose quotes are NOT byte-found in pdf_text.

    Mutates result in place AND returns it. Logs warnings for each dropped
    item so the operator can see what the LLM hallucinated.

    What gets filtered:
    - citations: drop any whose cited_string is not byte-found
    - entities.{companies,industries,metrics,events,opinions,risk_factors}:
      drop any whose verbatim_quote is not byte-found
    - relationships: drop any whose verbatim_quote is not byte-found
    - target_price: set to None if its verbatim_quote is not byte-found
    - falsification: set to None if its verbatim_quote is not byte-found

    The answer and synthesis fields are NOT filtered — they may contain
    the LLM's natural-language summary, which is allowed to paraphrase.
    The grounding requirement applies to quotes, not to the answer prose.
    However, if ALL citations are dropped, confidence is downgraded to "low"
    as a signal that the answer is ungrounded.
    """
    if not pdf_text:
        return result

    dropped_cites = 0
    kept_cites: list[dict] = []
    for c in result.get("citations", []):
        quote = c.get("cited_string", "")
        if _is_byte_found(quote, pdf_text):
            kept_cites.append(c)
        else:
            dropped_cites += 1
            _stderr_log(
                f"[LLM-G7] DROP citation (not byte-found): "
                f"{quote[:80]!r}..."
            )
    result["citations"] = kept_cites

    # Filter entities — drop any whose verbatim_quote is not byte-found
    entity_dropped = 0
    entities = result.get("entities", {})
    for key in ("companies", "industries", "metrics", "events", "opinions", "risk_factors"):
        kept: list[dict] = []
        for e in entities.get(key, []):
            if not isinstance(e, dict):
                continue
            quote = e.get("verbatim_quote", "")
            if not quote:
                # No quote to verify — keep but flag (shouldn't happen with
                # the strict prompt, but be defensive)
                kept.append(e)
                continue
            if _is_byte_found(quote, pdf_text):
                kept.append(e)
            else:
                entity_dropped += 1
                _stderr_log(
                    f"[LLM-G7] DROP {key} entity (quote not byte-found): "
                    f"{e.get('name', e.get('date', '?'))!r} "
                    f"quote={quote[:80]!r}..."
                )
        entities[key] = kept
    result["entities"] = entities

    # Filter relationships
    kept_rels: list[dict] = []
    for r in result.get("relationships", []):
        if not isinstance(r, dict):
            continue
        quote = r.get("verbatim_quote", "")
        if not quote or _is_byte_found(quote, pdf_text):
            kept_rels.append(r)
        else:
            _stderr_log(
                f"[LLM-G7] DROP relationship (quote not byte-found): "
                f"{r.get('from', '?')} -> {r.get('to', '?')} "
                f"quote={quote[:80]!r}..."
            )
    result["relationships"] = kept_rels

    # Filter target_price (backwards-compat field)
    tp = result.get("target_price")
    if tp and isinstance(tp, dict):
        quote = tp.get("verbatim_quote", "")
        if quote and not _is_byte_found(quote, pdf_text):
            _stderr_log(
                f"[LLM-G7] DROP target_price (quote not byte-found): "
                f"{quote[:80]!r}..."
            )
            result["target_price"] = None

    # Filter falsification (backwards-compat field)
    fals = result.get("falsification")
    if fals and isinstance(fals, dict):
        quote = fals.get("verbatim_quote", "")
        if quote and not _is_byte_found(quote, pdf_text):
            _stderr_log(
                f"[LLM-G7] DROP falsification (quote not byte-found): "
                f"{quote[:80]!r}..."
            )
            result["falsification"] = None

    # If all citations were dropped, downgrade confidence to "low"
    if dropped_cites > 0 and not kept_cites:
        _stderr_log(
            f"[LLM-G7] ALL {dropped_cites} citations dropped — "
            "downgrading confidence to 'low' (answer is ungrounded)"
        )
        result["confidence"] = "low"

    if dropped_cites > 0 or entity_dropped > 0:
        _stderr_log(
            f"[LLM-G7] filter summary: dropped "
            f"{dropped_cites} citations, {entity_dropped} entities"
        )

    return result


# ── MOCK MODE helpers ────────────────────────────────────────────────────────


def _parse_frontmatter(text: str) -> dict:
    """Parse YAML frontmatter (between --- lines) into a flat dict.

    Uses simple line-by-line regex — no PyYAML dependency. Handles quoted
    strings and list values like ["a", "b"] (flattened to "a, b"). Returns
    {} if no frontmatter is found. Only top-level scalar keys are parsed.
    """
    fm: dict[str, str] = {}
    m = re.match(r"^---\s*\n(.*?)\n---\s", text, re.DOTALL)
    if not m:
        return fm
    body = m.group(1)
    for line in body.split("\n"):
        m2 = re.match(r'^([A-Za-z_][\w]*)\s*:\s*(.*)$', line)
        if not m2:
            continue
        key = m2.group(1).strip()
        val = m2.group(2).strip()
        # Strip wrapping quotes
        if len(val) >= 2 and val[0] in ('"', "'") and val[-1] == val[0]:
            val = val[1:-1]
        # Flatten list ["a", "b"] -> "a, b"
        if val.startswith("[") and val.endswith("]"):
            inner = val[1:-1]
            items = re.findall(r'"([^"]*)"|\'([^\']*)\'|(\S+)', inner)
            vals = [a or b or c for a, b, c in items if (a or b or c)]
            val = ", ".join(vals)
        fm[key] = val
    return fm


def _extract_line_around(text: str, match: re.Match, context_chars: int = 120) -> str:
    """Extract a verbatim quote around a regex match — a real substring of text.

    Returns the line(s) containing the match, up to ~context_chars. No
    whitespace normalization: the returned string is a literal contiguous
    substring of text (after .strip() trims leading/trailing whitespace).
    """
    start = match.start()
    end = match.end()
    line_start = text.rfind("\n", 0, start)
    line_start = 0 if line_start == -1 else line_start + 1
    line_end = text.find("\n", end)
    line_end = len(text) if line_end == -1 else line_end
    if line_end - line_start > context_chars:
        half = context_chars // 2
        line_start = max(line_start, start - half)
        line_end = min(line_end, end + half)
    return text[line_start:line_end].strip()


# Rating normalization map (lowercase -> canonical Chinese tier)
_RATING_CANON = {
    # 买入 (Buy / Strong Buy)
    "买入": "买入", "buy": "买入", "strongbuy": "买入", "强烈推荐": "买入",
    # 增持 (Add / Overweight / Outperform / Recommended)
    "增持": "增持", "add": "增持", "overweight": "增持", "outperform": "增持",
    "优于大市": "增持", "推荐": "增持", "谨慎推荐": "增持",
    # 中性 (Neutral / Hold / In-line)
    "中性": "中性", "neutral": "中性", "hold": "中性", "同步大市": "中性",
    # 减持 (Reduce / Underweight / Underperform)
    "减持": "减持", "reduce": "减持", "underweight": "减持",
    "underperform": "减持", "落后大市": "减持",
    # 卖出 (Sell)
    "卖出": "卖出", "sell": "卖出",
}

# Rating label-style: "评级: X" or "Rating: X"
_RATING_LABEL_RE = re.compile(
    r"(?:评级|Rating|投资评级)\s*[:：]\s*"
    r"(买入|增持|中性|减持|卖出|强烈推荐|谨慎推荐|推荐|优于大市|同步大市|落后大市"
    r"|Buy|Hold|Sell|Outperform|Underperform|Overweight|Underweight|Neutral|Add|Reduce)",
    re.IGNORECASE,
)
# Rating context-gated: "给予X评级" / "首次覆盖，X" / "维持X"
_RATING_CONTEXT_RE = re.compile(
    r"(?:评级|Rating|投资评级|给予|首次覆盖|维持)"
    r"[^\n]{0,40}?"
    r"(买入|增持|中性|减持|卖出|强烈推荐|谨慎推荐|推荐|优于大市|同步大市|落后大市"
    r"|Buy|Hold|Sell|Outperform|Underperform|Overweight|Underweight|Neutral|Add|Reduce)",
    re.IGNORECASE,
)


def _normalize_rating(rating: str) -> str:
    """Normalize a rating string to canonical Chinese (买入/增持/中性/减持/卖出)."""
    return _RATING_CANON.get(rating.strip().lower(), "")


def _extract_rating(text: str) -> tuple[str, str] | None:
    """Extract the rating and its verbatim context line.

    Returns (canonical_rating, verbatim_quote) or None. Tries label-style
    "评级: X" first (most reliable), then context-gated "给予X评级".
    """
    m = _RATING_LABEL_RE.search(text)
    if not m:
        m = _RATING_CONTEXT_RE.search(text)
    if not m:
        return None
    canon = _normalize_rating(m.group(1))
    if not canon:
        return None
    return canon, _extract_line_around(text, m, 120)


# Target price patterns (broadened to handle multiple formats)
_TARGET_PRICE_PATTERNS = [
    # 目标价格(元): 27.83 / 目标价¥27.83 / 目标价27.83元 / 目标价: 27.83
    re.compile(
        r"目标价(?:格|位)?(?:\s*\(元\)|\s*（元）)?\s*[：:]\s*¥?\s*(\d+(?:\.\d+)?)\s*元?",
    ),
    # Target price: ¥27.83 / Target price: 27.83
    re.compile(
        r"Target\s*price\s*[：:]\s*¥?\s*(\d+(?:\.\d+)?)",
        re.IGNORECASE,
    ),
    # 合理估值: 27.83 元 / 合理估值27.83元
    re.compile(
        r"合理估?值\s*[：:]\s*¥?\s*(\d+(?:\.\d+)?)\s*元?",
    ),
]


def _extract_target_price(text: str) -> tuple[str, str] | None:
    """Extract target price and verbatim quote. Returns (value, quote) or None."""
    for pat in _TARGET_PRICE_PATTERNS:
        m = pat.search(text)
        if m:
            return m.group(1), _extract_line_around(text, m, 120)
    return None


# Financial metric definitions: (name, label_regex, unit)
# label_regex matches the metric label; the first number after it is the value.
# Word boundaries (\b) on short English abbreviations prevent substring matches
# (e.g. \bPS\b so "PS" doesn't match inside "EPS").
_METRIC_DEFS = [
    ("营收", r"(?:营业总收入|营业收入|营收)", "亿元"),
    ("净利润", r"(?:归母净利润|净利润)", "亿元"),
    ("EPS", r"(?:每股收益|\bEPS\b)", "元"),
    ("PE", r"(?:市盈率|P/E|\bPE\b)", "倍"),
    ("PB", r"(?:市净率|P/B|\bPB\b)", "倍"),
    ("PS", r"(?:市销率|P/S|\bPS\b)", "倍"),
    ("ROE", r"\bROE\b", "%"),
    ("毛利率", r"(?:综合毛利率|毛利率)", "%"),
    ("净利率", r"净利率", "%"),
]


def _extract_metrics(text: str) -> list[dict]:
    """Extract multi-year financial metrics.

    For each metric in _METRIC_DEFS, finds the first line where the label is
    followed by a number, and extracts:
      - value: first year value (string)
      - unit: from the metric def
      - frequency: joined year labels (e.g. "2026E/2027E/2028E") if present
      - verbatim_quote: the line containing the metric (real substring of text)
    """
    metrics: list[dict] = []
    seen: set[str] = set()
    for name, label_re, unit in _METRIC_DEFS:
        if name in seen:
            continue
        full_re = re.compile(
            r"(?P<label>" + label_re + r")"
            r"[^\d\n]{0,20}?"  # gap between label and first number (no newline)
            r"(?P<first>\d+(?:\.\d+)?)\s*" + re.escape(unit),
            re.IGNORECASE,
        )
        m = full_re.search(text)
        if not m:
            continue
        seen.add(name)
        quote = _extract_line_around(text, m, 150)
        years = re.findall(r"20\d{2}[A-Z]", quote)
        metrics.append({
            "name": name,
            "value": m.group("first"),
            "unit": unit,
            "frequency": "/".join(years) if years else "",
            "source": "",
            "verbatim_quote": quote,
            "page_number": 1,
        })
    return metrics


def _extract_company_name(text: str, fm: dict, code: str) -> str:
    """Extract the company name from frontmatter, title, or near the stock code."""
    # 1. Frontmatter: company / stock_name / title
    for key in ("company", "stock_name"):
        val = fm.get(key, "").strip()
        if val:
            return val
    # 2. Title pattern: "公司名(600353)" or "公司名（600353）"
    if code:
        m = re.search(r"([^\s()（）]{2,15})\s*[（(]\s*" + re.escape(code) + r"\s*[)）]", text)
        if m:
            return m.group(1).strip()
    # 3. "股票简称: 旭光电子" / "股票简称：旭光电子"
    m = re.search(r"股票简称\s*[:：]\s*([^\s,，。；\n]{2,15})", text)
    if m:
        return m.group(1).strip()
    return ""


def _extract_thesis(text: str, broker: str) -> list[dict]:
    """Extract investment thesis points from the report.

    Looks for sections marked by 投资逻辑/核心逻辑/投资要点/投资建议/
    Investment thesis IN A MARKDOWN HEADER, then extracts numbered bullets
    (1. ... 2. ...) or bullet points (• / - / ◆). Returns up to 5 opinion
    entities. Requiring the keyword inside a `## `/`### ` header avoids
    matching the same keywords when they appear inside prose/metadata.
    """
    header_re = re.compile(
        r"(?:^|\n)#{1,6}\s+[^\n]*?"
        r"(?:投资逻辑|核心逻辑|投资要点|投资建议|Investment\s+thesis)",
        re.IGNORECASE,
    )
    header_match = header_re.search(text)
    if not header_match:
        return []
    section_start = header_match.end()
    # Bound the section at the next markdown header (## or ###)
    next_header = re.search(r"\n#{2,3}\s", text[section_start:])
    section_end = (
        section_start + next_header.start() if next_header else len(text)
    )
    section = text[section_start:section_end]

    # Numbered bullets: "1. **text** — desc" or "1. text — desc"
    bullet_re = re.compile(
        r"(?:^|\n)\s*(\d+)[.、]\s+(.+?)(?=\n\s*\d+[.、]|\n\n|\Z)",
        re.DOTALL,
    )
    bullets: list[tuple[int, int]] = []  # (text_start, text_end) in `text` coords
    for m in bullet_re.finditer(section):
        s = section_start + m.start(2)
        e = section_start + m.end(2)
        bullets.append((s, e))
        if len(bullets) >= 5:
            break

    # Fallback: bullet points "• ..." / "- ..." / "◆ ..."
    if not bullets:
        bullet_re2 = re.compile(
            r"(?:^|\n)\s*[•◆\-]\s+(.+?)(?=\n\s*[•◆\-]|\n\n|\Z)",
            re.DOTALL,
        )
        for m in bullet_re2.finditer(section):
            s = section_start + m.start(1)
            e = section_start + m.end(1)
            bullets.append((s, e))
            if len(bullets) >= 5:
                break

    opinions: list[dict] = []
    for s, e in bullets:
        quote = text[s:e].strip()
        if len(quote) < 10:
            continue
        if len(quote) > 200:
            quote = quote[:200]
        # Determine stance from keywords
        stance = "neutral"
        if any(kw in quote for kw in
               ("增持", "买入", "增长", "驱动", "领先", "受益", "加速", "突破", "稳健")):
            stance = "bullish"
        elif any(kw in quote for kw in
                 ("风险", "下滑", "不及预期", "下降", "亏损", "负增长")):
            stance = "bearish"
        opinions.append({
            "source": broker,
            "stance": stance,
            "date": "",
            "verbatim_quote": quote,
            "page_number": 1,
        })
    return opinions


def _extract_risk_factors(text: str) -> list[dict]:
    """Extract risk factors from the report.

    Looks for sections marked by 风险提示/风险因素/主要风险/Risk factors/风险警示,
    then extracts individual risk items (numbered or bulleted). For each risk,
    tries to find a quantified falsification threshold; if found, category is
    "证伪条件", otherwise "风险提示". Falls back to inline "风险提示: text" format.
    """
    risks: list[dict] = []

    # Method 1: Section header + list items. Require the keyword inside a
    # markdown header so we don't match "风险提示" appearing in prose/metadata.
    header_re = re.compile(
        r"(?:^|\n)#{1,6}\s+[^\n]*?"
        r"(?:风险提示|风险因素|主要风险|Risk\s+factors?|风险警示)",
        re.IGNORECASE,
    )
    header_match = header_re.search(text)
    if header_match:
        section_start = header_match.end()
        next_header = re.search(r"\n#{2,3}\s", text[section_start:])
        section_end = (
            section_start + next_header.start() if next_header else len(text)
        )
        section = text[section_start:section_end]

        item_re = re.compile(
            r"(?:^|\n)\s*(?:\d+[.、]|[•◆\-])\s+(.+?)(?=\n\s*(?:\d+[.、]|[•◆\-])|\n\n|\Z)",
            re.DOTALL,
        )
        for m in item_re.finditer(section):
            s = section_start + m.start(1)
            e = section_start + m.end(1)
            quote = text[s:e].strip()
            if len(quote) < 4:
                continue
            # Skip editorial "Note:" bullets (not actual risk items)
            if re.match(r"^\*{0,2}Note\s*[:：]", quote, re.IGNORECASE):
                continue
            # Extract risk name: strip markdown bold, take text before "—"
            risk_name = re.sub(r"\*\*(.+?)\*\*", r"\1", quote)
            risk_name = risk_name.split("—")[0].split("-")[0].strip()
            if len(risk_name) > 80:
                risk_name = risk_name[:80]
            if len(risk_name) < 4:
                continue
            # Category: 证伪条件 if quantified threshold, else 风险提示
            category = "风险提示"
            if re.search(r"\d+(?:\.\d+)?\s*[%亿元]", quote):
                category = "证伪条件"
            if len(quote) > 150:
                quote = quote[:150]
            risks.append({
                "name": risk_name,
                "category": category,
                "related_metrics": [],
                "verbatim_quote": quote,
                "page_number": 1,
            })

    # Method 2: Inline format "风险提示: text" (legacy fallback)
    if not risks:
        inline_re = re.compile(
            r"(证伪条件|风险提示|风险因素|主要风险|风险警示)[：:\s]+([^\n。；,，]{2,80})",
        )
        for m in inline_re.finditer(text):
            risk_name = m.group(2).strip()
            category = "证伪条件" if m.group(1) == "证伪条件" else "风险提示"
            quote = _extract_line_around(text, m, 150)
            risks.append({
                "name": risk_name,
                "category": category,
                "related_metrics": [],
                "verbatim_quote": quote,
                "page_number": 1,
            })
            if len(risks) >= 5:
                break

    return risks


def _extract_peer_companies(text: str, main_code: str) -> list[dict]:
    """Extract peer-comparable companies from a peer comparison table.

    Looks for 可比公司 / Peer comparison / 可比估值 / Competitive set sections
    and extracts company names from markdown table rows. Returns up to 5 peers.
    """
    peers: list[dict] = []
    # Require the keyword inside a markdown header so we don't match
    # "可比公司" appearing in prose/metadata.
    header_re = re.compile(
        r"(?:^|\n)#{1,6}\s+[^\n]*?"
        r"(?:可比公司|Peer\s+comparison|可比估值|Competitive\s+set)",
        re.IGNORECASE,
    )
    header_match = header_re.search(text)
    if not header_match:
        return peers
    section_start = header_match.end()
    # Bound the section at the next markdown header so we don't pick up
    # cells from financial-forecast tables that appear later in the document.
    next_header = re.search(r"\n#{2,3}\s", text[section_start:])
    section_end = (
        section_start + next_header.start() if next_header else section_start + 2500
    )
    section = text[section_start:section_end]

    # Match the first cell of markdown table rows: | name | ...
    row_re = re.compile(r"\|\s*([^\|\n]{2,20}?)\s*\|")
    seen: set[str] = set()
    skip_cells = {
        "Peer", "Code", "公司", "名称", "—", "行业平均", "**行业平均**",
        "收盘价", "总市值", "Metric", "Metric", "yoy", "综合毛利率",
        "营业总收入", "归母净利润", "资产负债率", "ROIC",
    }
    for m in row_re.finditer(section):
        name = m.group(1).strip()
        # Strip markdown bold markers for comparison
        name_clean = re.sub(r"\*\*(.+?)\*\*", r"\1", name).strip()
        # Skip header cells, separators, averages, and the main company
        if name in seen or name_clean in skip_cells or name_clean in seen:
            continue
        if name == main_code:
            continue
        # Must contain at least one CJK character (peer names are Chinese)
        if not re.search(r"[\u4e00-\u9fff]", name_clean):
            continue
        # Skip if it starts with a digit or percent (metric values)
        if re.match(r"^[\d%]", name_clean):
            continue
        # Skip metric labels and table headers
        skip_prefixes = (
            "20", "PE", "PB", "PS", "ROE", "ROA", "ROIC", "EV", "市值",
            "收盘价", "总市值", "营业", "归母", "资产", "综合", "yoy",
            "每股", "EPS", "净利", "毛利", "净利", "Note", "注",
        )
        if name_clean.startswith(skip_prefixes):
            continue
        # Skip cells with parentheses containing units (e.g. "(亿元)", "（亿元）")
        if re.search(r"[（(]\s*(亿元|元|%|倍|x|万|亿)", name_clean):
            continue
        seen.add(name)
        # Build verbatim_quote from absolute position in text (m is relative
        # to `section`; adjust by section_start to get text coordinates).
        abs_start = section_start + m.start(1)
        abs_end = section_start + m.end(1)
        # Expand to the full line containing the match
        line_start = text.rfind("\n", 0, abs_start)
        line_start = 0 if line_start == -1 else line_start + 1
        line_end = text.find("\n", abs_end)
        line_end = len(text) if line_end == -1 else line_end
        quote = text[line_start:line_end].strip()
        peers.append({
            "name": name_clean,
            "code": "",
            "industry": "",
            "exchange": "",
            "verbatim_quote": quote,
            "page_number": 1,
        })
        if len(peers) >= 5:
            break
    return peers


# ── MOCK MODE ────────────────────────────────────────────────────────────────


def _mock_compile(
    pdf_text: str,
    question: str,
    existing_wiki_context: str = "",
    stage1_hints: dict | None = None,
) -> dict:
    r"""Regex-based mock compiler for the 6-entity financial schema.

    Used when no API key is set or API fails. First detects whether the text
    contains financial indicators (stock codes, financial metrics, ratings).
    If not, returns domain="non-financial" with the standardized empty answer.
    Otherwise extracts a rich entity set via regex:
      - companies (stock codes + names from frontmatter/title)
      - metrics (multi-year 营收/净利润/EPS/PE/PB/PS/ROE/毛利率/净利率 + 目标价)
      - opinions (rating + investment thesis bullets)
      - risk_factors (numbered/bulleted risk items with falsification category)
      - peer companies (from 可比公司/Peer comparison tables)
      - relationships (peer_of links between peer companies and the main code)

    Anti-hallucination invariant: every entity's verbatim_quote is a real
    contiguous substring of pdf_text (extracted via _extract_line_around,
    which preserves original characters and only trims leading/trailing
    whitespace). No whitespace normalization is applied to quotes.
    """
    # ── Step 1: Detect whether the text is financial ──
    fin_patterns = [
        # A-share stock codes: 600/601/603/605 (SH), 000/001/002/003/300/301
        # (SZ main + ChiNext), 688/689 (STAR)
        r"\b(?:600|601|603|605|000|001|002|003|300|301|688|689)\d{3}\b",
        r"(?:营收|营业收入|净利润|每股收益|EPS|市盈率|PE|市净率|PB)",
        r"(?:毛利率|净利率|ROE|ROA)",
        r"(?:目标价|评级|买入|增持|减持|卖出|中性)",
        r"(?:研报|研究报告|证券研究报告)",
    ]
    is_financial = any(
        re.search(p, pdf_text, re.IGNORECASE) for p in fin_patterns
    )

    if not is_financial:
        return _normalize_response({
            "domain": "non-financial",
            "answer": "文档中未找到相关金融信息。",
            "entities": {
                "companies": [], "industries": [], "metrics": [],
                "events": [], "opinions": [], "risk_factors": [],
            },
            "relationships": [],
            "synthesis": "文档不属于金融领域。",
            "citations": [],
            "confidence": "high",
        })

    # ── Step 2: Parse frontmatter for broker/company/stock_code/analysts ──
    fm = _parse_frontmatter(pdf_text)
    broker = fm.get("broker", "") or fm.get("研报机构", "") or "研报"
    fm_company = fm.get("company", "") or fm.get("stock_name", "")
    fm_code = fm.get("stock_code", "") or fm.get("code", "")

    # ── Step 3: Extract companies (with names) ──
    companies: list[dict] = []
    industries: list[dict] = []
    metrics: list[dict] = []
    events: list[dict] = []
    opinions: list[dict] = []
    risk_factors: list[dict] = []
    relationships: list[dict] = []

    seen_codes: set[str] = set()
    main_company: dict | None = None
    for m in re.finditer(
        r"\b(?:600|601|603|605|000|001|002|003|300|301|688|689)\d{3}\b",
        pdf_text,
    ):
        code = m.group(0)
        if code in seen_codes:
            continue
        seen_codes.add(code)
        name = _extract_company_name(pdf_text, fm, code) if code == fm_code else ""
        # For non-frontmatter codes, try title pattern only
        if not name:
            m2 = re.search(
                r"([^\s()（）]{2,15})\s*[（(]\s*" + re.escape(code) + r"\s*[)）]",
                pdf_text,
            )
            if m2:
                name = m2.group(1).strip()
        quote = _extract_line_around(pdf_text, m, 80)
        comp = {
            "name": name,
            "code": code,
            "industry": fm.get("sector", "") if code == fm_code else "",
            "exchange": "",
            "verbatim_quote": quote,
            "page_number": 1,
        }
        companies.append(comp)
        if code == fm_code or (not main_company and metrics):
            main_company = comp

    # ── Step 4: Extract rating → opinions ──
    rating_result = _extract_rating(pdf_text)
    rating_canon = ""
    if rating_result:
        rating_canon, rating_quote = rating_result
        opinions.append({
            "source": broker,
            "stance": "rating",
            "date": fm.get("report_date", ""),
            "verbatim_quote": rating_quote,
            "page_number": 1,
        })

    # ── Step 5: Extract target price → metrics ──
    tp_result = _extract_target_price(pdf_text)
    if tp_result:
        tp_value, tp_quote = tp_result
        metrics.append({
            "name": "目标价",
            "value": tp_value,
            "unit": "元",
            "frequency": "",
            "source": broker,
            "verbatim_quote": tp_quote,
            "page_number": 1,
        })

    # ── Step 6: Extract multi-year financial metrics ──
    metrics.extend(_extract_metrics(pdf_text))

    # ── Step 6b: Enrich metrics from structured_extract cache ──
    # The regex-based _extract_metrics() can fail when PDF text format doesn't
    # match patterns, producing empty values (the "营收元" bug). The
    # structured_extract cache has LLM-extracted REAL numbers at temp=0.0.
    # Prefer cache values when regex produced empty or missing values.
    _se_report_date = fm.get("report_date", "") or fm.get("date", "")
    _se_cache = _load_structured_extract_cache(pdf_text, broker, _se_report_date)
    if _se_cache:
        _enrich_metrics_from_cache(metrics, _se_cache, broker)

    # ── Step 7: Extract investment thesis → opinions ──
    opinions.extend(_extract_thesis(pdf_text, broker))

    # ── Step 8: Extract risk factors ──
    risk_factors.extend(_extract_risk_factors(pdf_text))

    # ── Step 9: Extract peer-comparable companies + relationships ──
    main_code = (main_company or {}).get("code", "") or fm_code
    if main_code:
        peers = _extract_peer_companies(pdf_text, main_code)
        for peer in peers:
            companies.append(peer)
            relationships.append({
                "from": f"company:{peer['name']}",
                "relation": "peer_of",
                "to": f"company:{main_code}",
                "verbatim_quote": peer["verbatim_quote"],
                "page_number": 1,
            })

    # ── Step 10: If indicators matched but no entities extractable,
    #             fall back to the "no financial info" answer ──
    if not (companies or metrics or risk_factors
            or industries or events or opinions):
        return _normalize_response({
            "domain": "non-financial",
            "answer": "文档中未找到相关金融信息。",
            "entities": {
                "companies": [], "industries": [], "metrics": [],
                "events": [], "opinions": [], "risk_factors": [],
            },
            "relationships": [],
            "synthesis": "文档不属于金融领域。",
            "citations": [],
            "confidence": "high",
        })

    # ── Step 11: Build rich natural-language answer (200-400 chars) ──
    tp_metric = next((m for m in metrics if m["name"] == "目标价"), None)
    fc_risk = next(
        (r for r in risk_factors if r["category"] == "证伪条件"), None
    )
    company_name = (main_company or {}).get("name", "") or fm_company
    company_label = f"{company_name}({main_code})" if company_name and main_code else (
        company_name or main_code or "标的"
    )

    answer_parts: list[str] = []
    # Opening: broker + rating + target price
    opening = ""
    if tp_metric and rating_canon:
        opening = (
            f"根据{broker}研报，给予{company_label}{rating_canon}评级，"
            f"目标价{tp_metric['value']}元。"
        )
    elif tp_metric:
        opening = f"根据{broker}研报，{company_label}目标价{tp_metric['value']}元。"
    elif rating_canon:
        opening = f"根据{broker}研报，给予{company_label}{rating_canon}评级。"
    if opening:
        answer_parts.append(opening)

    # Key financial metrics summary
    # Guard: skip metrics with empty/falsy values to prevent "营收元" (label+unit
    # with no number). This is the symptom-suppression layer; the root-cause fix
    # is the structured_extract cache enrichment in Step 6b above.
    metric_map = {m["name"]: m for m in metrics}
    metric_summaries: list[str] = []
    if "营收" in metric_map and metric_map["营收"].get("value"):
        m = metric_map["营收"]
        metric_summaries.append(f"营收{m['value']}{m['unit']}")
    if "净利润" in metric_map and metric_map["净利润"].get("value"):
        m = metric_map["净利润"]
        metric_summaries.append(f"归母净利润{m['value']}{m['unit']}")
    if "EPS" in metric_map and metric_map["EPS"].get("value"):
        m = metric_map["EPS"]
        metric_summaries.append(f"EPS {m['value']}元")
    if "PE" in metric_map and metric_map["PE"].get("value"):
        m = metric_map["PE"]
        metric_summaries.append(f"PE {m['value']}倍")
    if "ROE" in metric_map and metric_map["ROE"].get("value"):
        m = metric_map["ROE"]
        metric_summaries.append(f"ROE {m['value']}%")
    if metric_summaries:
        answer_parts.append("关键财务指标：" + "，".join(metric_summaries) + "。")

    # Investment thesis highlight (top 1-2 points)
    thesis_ops = [o for o in opinions if o["stance"] != "rating"]
    if thesis_ops:
        first_thesis = thesis_ops[0]["verbatim_quote"]
        if len(first_thesis) > 80:
            first_thesis = first_thesis[:80]
        answer_parts.append(f"投资逻辑：{first_thesis}。")

    # Key risk factors
    if risk_factors:
        risk_names = [r["name"][:25] for r in risk_factors[:2]]
        answer_parts.append("主要风险：" + "；".join(risk_names) + "。")

    answer = "".join(answer_parts)
    if len(answer) < 100:
        answer += "建议关注公司业务进展及行业景气度变化。"
    if not answer:
        answer = "研报中未提及此问题。"
    answer = answer[:500]

    # Synthesis (~200 chars, no hallucinated content)
    synth_parts: list[str] = []
    if tp_metric:
        synth_parts.append(f"目标价{tp_metric['value']}元")
    if rating_canon:
        synth_parts.append(f"{rating_canon}评级")
    if company_name:
        synth_parts.insert(0, company_name)
    if synth_parts:
        synthesis = "、".join(synth_parts) + "，"
    else:
        synthesis = ""
    # NOTE: metric_summaries are NOT included in the synthesis because they
    # contain numbers that would be sanitized by _sanitize_summary_text(),
    # leaving orphaned unit characters (e.g., "营收19.5亿元" → "营收元" when
    # the regex removes "19.5亿" but leaves "元"). The metrics are stored in
    # entities.metrics for the renderer's metrics section. The synthesis/summary
    # must be qualitative (G3: no digits).
    if companies:
        synthesis += "研报核心观点为投资逻辑与估值分析。"
    else:
        synthesis += "研报核心观点为投资逻辑与估值分析。"
    if fc_risk:
        synthesis += f"关键风险：{fc_risk['name']}。"
    synthesis = synthesis[:400]

    # Citations: mirror extracted verbatim quotes
    citations: list[dict] = []
    if tp_metric:
        citations.append({
            "cited_string": tp_metric["verbatim_quote"],
            "page_number": 1,
            "context": "目标价依据",
        })
    if rating_result:
        citations.append({
            "cited_string": rating_result[1],
            "page_number": 1,
            "context": "评级依据",
        })
    if fc_risk:
        citations.append({
            "cited_string": fc_risk["verbatim_quote"],
            "page_number": 1,
            "context": "证伪条件依据",
        })

    confidence = "high" if (tp_metric and (fc_risk or rating_canon)) else (
        "medium" if (tp_metric or rating_canon or len(metrics) >= 3) else "low"
    )

    return _normalize_response({
        "domain": "financial",
        "answer": answer,
        "entities": {
            "companies": companies,
            "industries": industries,
            "metrics": metrics,
            "events": events,
            "opinions": opinions,
            "risk_factors": risk_factors,
        },
        "relationships": relationships,
        "synthesis": synthesis,
        "citations": citations,
        "confidence": confidence,
    })


# ── SHA256 cache ─────────────────────────────────────────────────────────────


def _cache_key(pdf_text: str, question: str, model: str) -> str:
    """SHA256 of (pdf_text + question + model_name + schema_version).

    Including _SCHEMA_VERSION ensures the cache is invalidated when the output
    schema changes, so old cached results from a previous schema don't get
    used with a new one.
    """
    h = hashlib.sha256()
    h.update(pdf_text.encode("utf-8"))
    h.update(question.encode("utf-8"))
    h.update(model.encode("utf-8"))
    h.update(_SCHEMA_VERSION.encode("utf-8"))
    return h.hexdigest()


def _cache_path(key: str) -> Path:
    """Return the cache file path for a given key, creating the dir if needed."""
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return _CACHE_DIR / f"{key}.json"


def _load_cache(key: str) -> dict | None:
    """Load a cached result. Returns None on miss or parse error."""
    p = _cache_path(key)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _save_cache(key: str, result: dict) -> None:
    """Persist a result to cache. Failures are silent (cache is best-effort)."""
    p = _cache_path(key)
    try:
        p.write_text(
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


# ── LLMClient ────────────────────────────────────────────────────────────────


class LLMClient:
    """OpenAI-compatible LLM client with MOCK MODE fallback and SHA256 cache.

    Parameters
    ----------
    api_key : str | None
        API key. If None or empty, the client operates in MOCK MODE (no API
        calls — uses regex extraction). Set via env var LLM_API_KEY for real
        LLM compilation.
    base_url : str
        OpenAI-compatible base URL. Default: GLM endpoint.
    model : str
        Model name. Default: "glm-4-flash" (permanently free).
    """

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str = _DEFAULT_BASE_URL,
        model: str = _DEFAULT_MODEL,
    ) -> None:
        # Treat empty string as None (MOCK MODE)
        self.api_key = (api_key or "").strip() or None
        self.base_url = base_url.rstrip("/")
        self.model = model

    # ── Construction from env vars ───────────────────────────────────────────

    @classmethod
    def from_env(cls) -> "LLMClient":
        """Create a client from env vars.

        Reads:
          - LLM_API_KEY    (default: "" → MOCK MODE)
          - LLM_BASE_URL   (default: GLM endpoint)
          - LLM_MODEL      (default: "glm-4-flash")
        """
        return cls(
            api_key=os.environ.get("LLM_API_KEY", "").strip() or None,
            base_url=os.environ.get("LLM_BASE_URL", _DEFAULT_BASE_URL).strip()
            or _DEFAULT_BASE_URL,
            model=os.environ.get("LLM_MODEL", _DEFAULT_MODEL).strip()
            or _DEFAULT_MODEL,
        )

    # ── Public API ───────────────────────────────────────────────────────────

    def is_mock_mode(self) -> bool:
        """Return True if the client will operate in MOCK MODE.

        Delegates to llm_client.is_llm_available() so placeholder keys
        (e.g. "PASTE_YOUR_KEY_HERE") are correctly detected as not-configured.
        """
        return not _llm_available()

    def compile(
        self,
        pdf_text: str,
        question: str,
        existing_wiki_context: str = "",
        stage1_hints: dict | None = None,
    ) -> dict:
        """Compile a structured answer from PDF text + a question.

        Returns the canonical schema dict (see module docstring). Uses the
        SHA256 cache; falls back to MOCK MODE on any API/JSON error.
        """
        # 1. Cache check (key includes model name, so switching models
        #    invalidates the cache automatically).
        key = _cache_key(pdf_text, question, self.model)
        cached = _load_cache(key)
        if cached is not None:
            _stderr_log("[LLM] Cache hit, skipping API call")
            return cached

        # 2. MOCK MODE
        if self.is_mock_mode():
            _stderr_log(
                "[LLM] Running in MOCK MODE (no API key set). "
                "Set LLM_API_KEY env var for real LLM compilation."
            )
            result = _mock_compile(pdf_text, question, existing_wiki_context, stage1_hints)
            _save_cache(key, result)
            return result

        # 3. Real LLM call with fallback to MOCK MODE on any failure
        try:
            raw = self._call_llm(pdf_text, question, existing_wiki_context, stage1_hints)
            result = _normalize_response(raw)
            # ── Ingest-mode G7: drop paraphrased citations/entities ──
            # The real LLM (even at temperature=0.0 with strict prompt) still
            # produces paraphrased "citations" that are its own summary, not
            # verbatim source text. _filter_grounded() drops any citation or
            # entity whose verbatim_quote / cited_string is NOT byte-found in
            # pdf_text. This prevents hallucinated content from being written
            # into wiki articles. See the smoke test for evidence.
            result = _filter_grounded(result, pdf_text)
        except _LLMFallbackError as e:
            _stderr_log(f"[LLM] {e}. Falling back to MOCK MODE.")
            result = _mock_compile(pdf_text, question, existing_wiki_context, stage1_hints)
        except Exception as e:  # defensive: never crash the pipeline
            _stderr_log(
                f"[LLM] Unexpected error: {e!r}. Falling back to MOCK MODE."
            )
            result = _mock_compile(pdf_text, question, existing_wiki_context, stage1_hints)

        _save_cache(key, result)
        return result

    # ── Internal: actual API call ────────────────────────────────────────────

    def _call_llm(
        self,
        pdf_text: str,
        question: str,
        existing_wiki_context: str,
        stage1_hints: dict | None,
    ) -> dict:
        """Call the LLM via the shared llm_client.

        Delegates HTTP/retry/JSON-parsing to llm_client.call_llm(), which
        reads the API key from web/.env and handles all error cases. Raises
        _LLMFallbackError if the shared client returns None (any failure),
        so the caller (compile()) falls back to MOCK MODE cleanly.
        """
        user_prompt = _build_user_prompt(
            pdf_text, question, existing_wiki_context, stage1_hints
        )

        raw = _llm_call(
            messages=[
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt},
            ],
            # Temperature 0.0 — extraction must be deterministic. Any
            # sampling drift produces paraphrased quotes or rounded
            # numbers that fail the G7/G9 byte-found anti-hallucination
            # gates. Default in llm_client is already 0.0; explicit here
            # for documentation.
            temperature=0.0,
            response_format={"type": "json_object"},
        )
        if raw is None:
            raise _LLMFallbackError(
                "llm_client.call_llm() returned None "
                "(network/HTTP/JSON error — see stderr)"
            )
        return raw


class _LLMFallbackError(Exception):
    """Raised by _call_llm to signal that the caller should fall back to MOCK MODE."""


# ── Module-level convenience ─────────────────────────────────────────────────


def compile_pdf(
    pdf_text: str,
    question: str,
    existing_wiki_context: str = "",
    stage1_hints: dict | None = None,
) -> dict:
    """Convenience function: create a client from env vars and compile.

    Equivalent to:
        client = LLMClient.from_env()
        return client.compile(pdf_text, question, ...)
    """
    client = LLMClient.from_env()
    return client.compile(
        pdf_text,
        question,
        existing_wiki_context=existing_wiki_context,
        stage1_hints=stage1_hints,
    )
