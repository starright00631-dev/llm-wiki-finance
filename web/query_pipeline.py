#!/usr/bin/env python3
"""query_pipeline.py — Query mode for the ICM-Marcus wiki.

Called by the Node.js backend via subprocess:
    python web/query_pipeline.py <question> [topic_slug]

Outputs JSON to stdout with the same envelope schema as ingest mode:
    {
        "markdown": "<user-facing markdown answer>",
        "query_answer": "<natural-language answer>",
        "citations": [
            {"wiki_path": "...", "cited_string": "...", "page_number": null}
        ],
        "llm_mode": "mock" | "real",
        "articles_used": ["wiki/concepts/article1.md", ...],
        "error": null,
        "grounded": true | false,
        "validation_errors": ["..."]
    }

The ``grounded`` and ``validation_errors`` fields are populated by the
G7/G9 anti-hallucination gates (see _run_g7_g9_validation). G7 checks
that each citation's cited_string is ≥20 chars AND byte-found in the
cited wiki file; G9 checks that every numeric token in the answer is
byte-found in at least one cited wiki file. ``grounded=False`` signals
that the answer may contain hallucinated or mis-attributed content.

Pipeline:
  1. Resolve topic wiki under ``<project_root>/topics/<topic_slug>/``.
  2. Read every wiki article from wiki/concepts/*.md, wiki/topics/*.md,
     and wiki/references/*.md (skip _index.md).
  3. For each article, strip YAML frontmatter and keep the body.
  4. Build a context string combining all article bodies, each prefixed
     with its title (frontmatter title or filename stem) and wiki_path.
  5. Call an OpenAI-compatible LLM (default: GLM-4-Flash) with a
     QUERY-specific system prompt that ALLOWS synthesis across articles.
  6. Map the LLM's JSON output to the ingest-mode citation schema and
     build a user-facing markdown answer.

This is SEPARATE from ingest mode (run_pipeline.py). The system prompt
in llm_compiler.py FORBIDS using accumulated knowledge (correct for
ingest). The query prompt here does the opposite: it instructs the LLM
to SYNTHESIZE across all wiki articles. Anti-hallucination is preserved
by requiring every claim to cite a real wiki_path, and by grounding the
LLM strictly in the provided article bodies.

If no LLM_API_KEY is set, runs in MOCK MODE (keyword matching across
article bodies, returns the most relevant snippets as the answer).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path


# ── .env support (optional, mirrors run_pipeline.py) ────────────────────────
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

# ── Shared LLM client (reads .env, provides call_llm with retry/timeout) ────
# llm_client.py lives in the same web/ directory. It auto-loads web/.env on
# import and exposes is_llm_available() / call_llm() / get_config().
try:
    from llm_client import is_llm_available as _llm_available, call_llm as _llm_call, get_config as _llm_config
except ImportError:
    # Fallback when run as web.query_pipeline (package import) — add web/ to path
    import sys as _sys
    _web_dir = str(Path(__file__).resolve().parent)
    if _web_dir not in _sys.path:
        _sys.path.insert(0, _web_dir)
    from llm_client import is_llm_available as _llm_available, call_llm as _llm_call, get_config as _llm_config


# ── Defaults ─────────────────────────────────────────────────────────────────

_API_TIMEOUT_SECONDS = 45
_CACHE_DIR = Path("cache") / "query"
# Cache TTL: cached query results expire after 24 hours. Stale entries are
# treated as misses so the LLM is re-queried (and re-validated by G7/G9).
_CACHE_TTL_SECONDS = 24 * 60 * 60


# ── Anti-hallucination QUERY prompt ─────────────────────────────────────────
# DIFFERENT from llm_compiler._SYSTEM_PROMPT (which forbids external knowledge
# for ingest). This prompt ALLOWS synthesis across multiple wiki articles.

_QUERY_SYSTEM_PROMPT = (
    "你是一个金融知识库查询引擎（query engine），不是分析师，"
    "不是搜索引擎，也不是对话助手。你的任务是基于下方「知识库文章」"
    "中已有的 Wiki 文章正文，跨文章综合回答用户的问题。\n\n"
    "你与 ingest 模式的区别：你不是从一份 PDF 中提取信息，"
    "而是跨多篇已编译的 Wiki 文章进行综合。但你的综合仅限于"
    "「在文章间对比、并置、指出一致或分歧」——不是「生成新观点」"
    "或「补全文章未说的内容」。\n\n"
    "严格规则（违反任意一条即为失败，将导致整批输出被丢弃）：\n"
    "1. 只能使用下方「知识库文章」正文中提供的信息。"
    "禁止使用任何外部知识、训练数据、行业惯例、市场常识或推断。\n"
    "2. 每个论断必须标注来源文章的 wiki_path（如 wiki/concepts/xxx.md）。"
    "若该论断在多篇文章中出现，列出全部来源。\n"
    "3. cited_string 必须是文章正文的逐字复制（byte-for-byte copy），"
    "禁止改写、同义替换、补全标点、调整语序或合并句子。"
    "若原文为「目标价 27.83 元」，引用必须为「目标价 27.83 元」，"
    "不得变为「目标价约27.83元」或「目标价为27.83元」。\n"
    "4. 所有数字必须与原文完全一致，禁止四舍五入、单位换算或近似。"
    "若原文为「27.83元」，不得输出「27.8元」「约28元」或「28元」。\n"
    "5. 若知识库文章中没有相关信息，必须回答"
    "「知识库中未找到相关信息」，citations 设为空 []，"
    "禁止推断、猜测或调用外部知识补全。\n"
    "6. 不得给出投资建议、不得做价值判断、不得预测未来走势。"
    "本工具定位为信息整理与溯源，不是投资顾问。\n"
    "7. 当多篇文章观点一致时，明确说明一致点并列出每篇的引用；"
    "当观点冲突或互补时，明确指出分歧与互补之处，"
    "保留各方数字与原文引用，禁止选其一、求平均或自我裁断。\n"
    "8. 若问题模糊或与知识库无关，回答"
    "「知识库中未找到相关信息」，禁止主动联想或扩展。\n"
    "9. 输出必须是合法 JSON（不要 markdown 代码块、不要注释、"
    "不要前后缀文字）。所有字符串字段使用双引号。\n"
    "10. cited_string 长度必须 ≥ 20 个字符（短于 20 字的引用将被"
    "G7 反幻觉门拒绝）。\n"
)


def _build_user_prompt(question: str, context: str) -> str:
    """Build the user-message prompt with the wiki context and question.

    The context is delimited by ``---`` lines so the LLM can clearly
    distinguish it from instructions.
    """
    return f"""知识库文章：
---
{context}
---

用户问题：{question}

请输出严格的JSON格式（不要markdown代码块，不要解释，直接输出JSON）：
{{
  "answer": "对用户问题的自然语言回答（中文，200-600字）。跨文章综合时请说明一致点与分歧点",
  "citations": [
    {{
      "wiki_path": "wiki/concepts/xxx.md",
      "cited_string": "文章正文中的逐字引用片段，长度不少于二十个字符"
    }}
  ],
  "synthesis": "对所用文章观点的综合摘要（200字以内），注明一致点与分歧点",
  "confidence": "high|medium|low"
}}

如果知识库中未找到相关信息：
{{"answer": "知识库中未找到相关信息。", "citations": [], "synthesis": "", "confidence": "low"}}"""


# ── Helpers ──────────────────────────────────────────────────────────────────


def _stderr_log(msg: str) -> None:
    """Log to stderr (so stdout JSON is not polluted)."""
    print(msg, file=sys.stderr)


def _strip_frontmatter(text: str) -> str:
    """Strip leading YAML frontmatter from markdown text.

    Mirrors the helper in run_pipeline.py / audit_mechanical.
    """
    if not text.startswith("---"):
        return text
    end = text.find("\n---", 3)
    if end == -1:
        return text
    return text[end + 4:]


def _parse_frontmatter_value(text: str, key: str) -> str | None:
    """Extract a scalar value from YAML frontmatter."""
    if not text.startswith("---"):
        return None
    end = text.find("\n---", 3)
    if end == -1:
        return None
    block = text[3:end]
    m = re.search(rf"^{re.escape(key)}:\s*(.+)$", block, re.MULTILINE)
    if m:
        return m.group(1).strip().strip("\"'")
    return None


def _strip_markdown_codeblock(content: str) -> str:
    """Strip a wrapping ```json ... ``` code block if the LLM added one.

    Mirrors the helper in llm_compiler.py.
    """
    s = content.strip()
    if s.startswith("```"):
        first_nl = s.find("\n")
        if first_nl != -1:
            s = s[first_nl + 1:]
        if s.rstrip().endswith("```"):
            s = s.rstrip()
            s = s[: s.rfind("```")]
    return s.strip()


# ── Article loading ─────────────────────────────────────────────────────────


def _load_articles(topic_wiki: Path) -> list[dict]:
    """Read all wiki articles for a topic.

    Scans ``wiki/concepts/*.md``, ``wiki/topics/*.md``, and
    ``wiki/references/*.md``. Skips ``_index.md``. Returns a list of
    dicts: ``{wiki_path, title, body}`` where ``wiki_path`` is relative
    to the topic wiki root (forward slashes) and ``body`` has frontmatter
    stripped.
    """
    articles: list[dict] = []
    wiki_root = topic_wiki / "wiki"
    if not wiki_root.exists():
        return articles

    for subdir in ("concepts", "topics", "references"):
        d = wiki_root / subdir
        if not d.exists():
            continue
        for md_file in sorted(d.glob("*.md")):
            if md_file.name == "_index.md":
                continue
            try:
                raw = md_file.read_text(encoding="utf-8")
            except OSError as e:
                _stderr_log(f"[query] skip unreadable {md_file}: {e}")
                continue
            title = _parse_frontmatter_value(raw, "title") or md_file.stem
            body = _strip_frontmatter(raw).strip()
            if not body:
                continue
            rel = md_file.relative_to(topic_wiki).as_posix()
            articles.append({
                "wiki_path": rel,
                "title": title,
                "body": body,
            })
    return articles


def _build_context(articles: list[dict], max_chars_per_article: int = 4000) -> str:
    """Build a context string combining all article bodies.

    Each article is rendered as:

        === 文章：{title} ({wiki_path}) ===
        {body}

    Bodies are truncated to ``max_chars_per_article`` to stay within
    typical context windows (4000 chars × N articles is manageable for
    GLM-4-Flash at the default 8K context).
    """
    parts: list[str] = []
    for a in articles:
        body = a["body"]
        if len(body) > max_chars_per_article:
            body = body[:max_chars_per_article] + "\n…（已截断）"
        parts.append(
            f"=== 文章：{a['title']} ({a['wiki_path']}) ===\n{body}"
        )
    return "\n\n".join(parts)


# ── SHA256 cache (mirrors llm_compiler) ─────────────────────────────────────


def _cache_key(question: str, context_hash: str, model: str) -> str:
    """SHA256 of (question + context_hash + model_name)."""
    h = hashlib.sha256()
    h.update(question.encode("utf-8"))
    h.update(context_hash.encode("utf-8"))
    h.update(model.encode("utf-8"))
    return h.hexdigest()


def _cache_path(key: str) -> Path:
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return _CACHE_DIR / f"{key}.json"


def _load_cache(key: str) -> dict | None:
    p = _cache_path(key)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def _save_cache(key: str, result: dict) -> None:
    p = _cache_path(key)
    try:
        p.write_text(
            json.dumps(result, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:
        pass


# ── MOCK MODE: keyword matching ─────────────────────────────────────────────


def _mock_query(articles: list[dict], question: str) -> dict:
    """Keyword-based mock query. Used when no API key is set or API fails.

    Splits the question into CJK / alphanumeric keywords, scores each
    article by total keyword hits in its body, and returns the top
    article's snippet as the answer. If no keywords match, returns the
    "未找到" sentinel.

    Anti-hallucination invariant: every cited_string is a real substring
    of an article body, and every wiki_path points to a real article.
    """
    # Extract keywords: sequences of 2+ CJK chars or 2+ alphanumerics
    keywords = re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z0-9]{2,}", question)
    # Filter generic stopwords
    stopwords = {"的目标价是多少", "是什么", "有哪些", "如何", "什么", "条件",
                 "风险", "业务", "财务", "核心", "主要", "目标价"}
    keywords = [k for k in keywords if k not in stopwords]
    if not keywords:
        return {
            "answer": "知识库中未找到相关信息。",
            "citations": [],
            "synthesis": "",
            "confidence": "low",
        }

    scored: list[tuple[int, dict]] = []
    for a in articles:
        body_lower = a["body"].lower()
        score = sum(body_lower.count(k.lower()) for k in keywords)
        if score > 0:
            scored.append((score, a))
    scored.sort(key=lambda x: x[0], reverse=True)

    if not scored:
        return {
            "answer": "知识库中未找到相关信息。",
            "citations": [],
            "synthesis": "",
            "confidence": "low",
        }

    top = scored[0][1]
    # Extract a snippet of ~160 chars around the first keyword hit
    body = top["body"]
    snippet = ""
    for kw in keywords:
        idx = body.lower().find(kw.lower())
        if idx != -1:
            start = max(0, idx - 60)
            end = min(len(body), idx + len(kw) + 100)
            # NOTE: do NOT collapse whitespace here. The snippet is reused as
            # the citation's cited_string and must be byte-found in the wiki
            # file body to pass the G7 anti-hallucination gate. Whitespace
            # normalization (re.sub(r"\s+", " ", ...)) would break that
            # byte-found invariant. The markdown renderer splits on newlines
            # so original whitespace is fine for display too.
            snippet = body[start:end].strip()
            break
    if not snippet:
        snippet = body[:160].strip()

    answer = (
        f"（Mock 模式·关键词匹配）在文章《{top['title']}》中找到相关信息：\n"
        f"{snippet}"
    )
    return {
        "answer": answer,
        "citations": [
            {
                "wiki_path": top["wiki_path"],
                "cited_string": snippet[:160],
            }
        ],
        "synthesis": f"基于关键词匹配，最相关的文章为《{top['title']}》。",
        "confidence": "medium",
    }


# ── LLM call ────────────────────────────────────────────────────────────────


def _call_llm(
    api_key: str,
    base_url: str,
    model: str,
    question: str,
    context: str,
) -> dict:
    """Call the OpenAI-compatible chat/completions endpoint.

    Raises RuntimeError on any failure so the caller can fall back to
    MOCK MODE cleanly.
    """
    user_prompt = _build_user_prompt(question, context)
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": _QUERY_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.2,  # low temperature for faithful synthesis
        "response_format": {"type": "json_object"},  # GLM JSON mode
    }

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/chat/completions",
        data=data,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=_API_TIMEOUT_SECONDS) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"API HTTP error {e.code}: {e.reason}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"API network error: {e.reason}")
    except TimeoutError:
        raise RuntimeError(f"API timeout after {_API_TIMEOUT_SECONDS}s")

    try:
        envelope = json.loads(body)
        content = envelope["choices"][0]["message"]["content"]
    except (json.JSONDecodeError, KeyError, IndexError, TypeError) as e:
        raise RuntimeError(f"API response parse error: {e!r}")

    content = _strip_markdown_codeblock(content)
    try:
        raw = json.loads(content)
    except json.JSONDecodeError as e:
        raise RuntimeError(
            f"LLM output JSON parse error: {e!r} (content preview: "
            f"{content[:200]!r})"
        )
    if not isinstance(raw, dict):
        raise RuntimeError(
            f"LLM output is not a JSON object (got {type(raw).__name__})"
        )
    return raw


def _normalize_llm_response(raw: dict) -> dict:
    """Normalize the LLM output to the canonical query schema."""
    answer = str(raw.get("answer", "")).strip()
    synthesis = str(raw.get("synthesis", "")).strip()
    conf = str(raw.get("confidence", "medium")).strip().lower()
    if conf not in ("high", "medium", "low"):
        conf = "medium"

    citations: list[dict] = []
    raw_cites = raw.get("citations")
    if isinstance(raw_cites, list):
        for c in raw_cites:
            if not isinstance(c, dict):
                continue
            wiki_path = str(c.get("wiki_path", "")).strip()
            cited_string = str(c.get("cited_string", "")).strip()
            if not wiki_path or not cited_string:
                continue
            citations.append({
                "wiki_path": wiki_path,
                "cited_string": cited_string[:200],
            })

    return {
        "answer": answer,
        "citations": citations,
        "synthesis": synthesis,
        "confidence": conf,
    }


# ── User-facing markdown ────────────────────────────────────────────────────


def _build_user_markdown(
    question: str,
    answer: str,
    citations: list[dict],
    synthesis: str,
    confidence: str,
    articles_used: list[str],
    llm_mode: str,
) -> str:
    """Build a user-facing markdown answer.

    Mirrors the natural-Chinese style of run_pipeline._build_user_markdown
    but adapted for query mode (multiple articles, synthesis, no target
    price / falsification sections).
    """
    lines: list[str] = []

    lines.append("# 知识库查询结果")
    lines.append("")
    lines.append(f"**问题：** {question}")
    lines.append("")

    # Confidence badge (text-only, no emojis per anti-spam style)
    conf_label = {"high": "高", "medium": "中", "low": "低"}.get(confidence, confidence)
    lines.append(f"**置信度：** {conf_label}　·　**LLM 模式：** {llm_mode}")
    lines.append("")
    lines.append("---")
    lines.append("")

    lines.append("## 回答")
    lines.append("")
    lines.append(answer if answer else "知识库中未找到相关信息。")
    lines.append("")

    if synthesis:
        lines.append("---")
        lines.append("")
        lines.append("## 综合")
        lines.append("")
        lines.append(synthesis)
        lines.append("")

    if citations:
        lines.append("---")
        lines.append("")
        lines.append("## 引用")
        lines.append("")
        for i, c in enumerate(citations, 1):
            lines.append(f"**[{i}]** `{c['wiki_path']}`")
            lines.append("")
            # Blockquote the cited string, escape nothing (markdown handles it)
            cited = c["cited_string"]
            # Render each cited string as a blockquote, single line
            for line in cited.split("\n"):
                if line.strip():
                    lines.append(f"> {line.strip()}")
            lines.append("")

    if articles_used:
        lines.append("---")
        lines.append("")
        lines.append("## 参考文章")
        lines.append("")
        for p in articles_used:
            lines.append(f"- `{p}`")
        lines.append("")

    lines.append("---")
    lines.append("")
    lines.append(
        "*本答案由 ICM Marcus 基于知识库 Wiki 文章综合生成，"
        "所有引用均可溯源至原文。不构成投资建议。*"
    )
    lines.append("")

    return "\n".join(lines)


# ── G7/G9 anti-hallucination validation ─────────────────────────────────────
#
# The query pipeline delegates to src/query/cited_answer.py for the
# anti-hallucination gates. That module is the read-only validation surface
# shared with the test-suite (see src/tests/test_icm_pipeline.py
# CitedAnswerValidationTest). Two gates are enforced:
#
#   G7 (citation grounding): each citation's cited_string must be at least
#       MIN_CITATION_LEN (20) chars AND must be byte-found in the cited
#       wiki file's text. This prevents the LLM from inventing short or
#       paraphrased "quotes" that do not appear verbatim in the wiki.
#
#   G9 (numeric grounding): every numeric token in the answer (matched by
#       r"\d+(?:\.\d+)?%?") must appear in at least one cited wiki file's
#       text. This prevents the LLM from fabricating target prices, margins,
#       or other figures that are not grounded in the cited sources.
#
# If validation fails, the envelope's `grounded` field is set to False and
# `validation_errors` lists the per-gate failures so the frontend can surface
# a warning. The answer/citations are still returned (not stripped) — the
# caller decides whether to display ungrounded content.


def _run_g7_g9_validation(
    question: str,
    result: dict,
    topic_wiki: Path,
) -> tuple[bool, list[str]]:
    """Run the G7/G9 anti-hallucination gates on a query result.

    Builds a :class:`CitedAnswerPayload` from ``result`` (answer + citations)
    and validates it against the wiki files under ``topic_wiki`` using
    :meth:`CitedAnswer.from_payload`.

    Parameters
    ----------
    question : str
        The user's original question.
    result : dict
        Normalized query result with ``answer`` and ``citations`` keys.
        ``citations`` is a list of ``{wiki_path, cited_string}`` dicts.
    topic_wiki : Path
        The topic wiki root (contains ``wiki/``, ``raw/``, etc.). Wiki
        paths in citations are resolved relative to this root.

    Returns
    -------
    tuple[bool, list[str]]
        ``(grounded, validation_errors)``. ``grounded`` is True iff both
        G7 and G9 pass. ``validation_errors`` is empty when grounded.
        On import failure (cited_answer module unavailable), returns
        ``(True, [])`` — fails open so a missing module does not block
        queries, but logs a warning to stderr.
    """
    try:
        # src/ is on sys.path (inserted in run_query), so we import as
        # query.cited_answer — the same path used by the test-suite.
        from query.cited_answer import (
            Citation,
            CitedAnswer,
            CitedAnswerPayload,
        )
    except ImportError as e:
        _stderr_log(
            f"[query] cited_answer import failed: {e!r} — "
            "G7/G9 not enforced (fails open)"
        )
        return True, []

    payload = CitedAnswerPayload(
        question=question,
        answer=result.get("answer", ""),
        citations=[
            Citation(
                wiki_path=c["wiki_path"],
                cited_string=c["cited_string"],
                page_number=0,
            )
            for c in result.get("citations", [])
        ],
    )
    validation = CitedAnswer.from_payload(payload, topic_wiki)
    if not validation.grounded:
        _stderr_log(
            f"[query] G7/G9 validation failed: {validation.validation_errors}"
        )
    return validation.grounded, validation.validation_errors


# ── Structured query dispatcher (consensus engine) ─────────────────────────
#
# Common analyst questions (target price, rating, metrics, broker list) are
# answered DIRECTLY from the consensus engine — no LLM call, no wiki
# retrieval. This runs BEFORE the retrieval/LLM path so structured questions
# get fast, accurate, fully-grounded answers even when wiki articles are
# empty. Non-structured questions fall through to the LLM/mock path.
#
# Citations point into raw/papers/ (the broker reports), not wiki/. The
# cited_string is a verbatim quote (>=20 chars) extracted from the paper so
# it passes G7 (byte-found) and the answer's numbers pass G9 (byte-found in
# cited papers).

_CONSENSUS_AVAILABLE = False
try:
    _SRC_DIR_CONSENSUS = Path(__file__).resolve().parent.parent / "src"
    if str(_SRC_DIR_CONSENSUS) not in sys.path:
        sys.path.insert(0, str(_SRC_DIR_CONSENSUS))
    from consensus.engine import compute_consensus, compute_metrics  # noqa: E402
    _CONSENSUS_AVAILABLE = True
except ImportError as _consensus_err:
    _stderr_log(
        f"[query] consensus.engine import failed: {_consensus_err!r} — "
        "structured queries disabled"
    )


_TICKER_RE = re.compile(r"(?:600|601|000|002|300|688)\d{3}")


def _extract_ticker(question: str, topic_slug: str) -> str | None:
    if topic_slug:
        m = re.match(r"company-(\d{6})", topic_slug)
        if m:
            return m.group(1)
    m = _TICKER_RE.search(question)
    if m:
        return m.group(0)
    return None


def _read_paper(topic_wiki: Path, raw_path: str) -> str | None:
    full_path = topic_wiki / raw_path
    if not full_path.exists():
        return None
    try:
        return full_path.read_text(encoding="utf-8")
    except OSError:
        return None


def _verbatim_window(text: str, pattern: str, pre: int = 15, post: int = 45) -> str | None:
    m = re.search(pattern, text)
    if not m:
        return None
    start = max(0, m.start() - pre)
    end = min(len(text), m.end() + post)
    snippet = text[start:end].strip()
    if len(snippet) < 20:
        start = max(0, start - 30)
        end = min(len(text), end + 30)
        snippet = text[start:end].strip()
    return snippet if len(snippet) >= 20 else None


def _build_target_price_answer(ticker: str, topic_wiki: Path, project_root: Path) -> dict | None:
    consensus = compute_consensus(project_root, ticker)
    if not isinstance(consensus, dict) or consensus.get("error"):
        return None
    tp = consensus.get("target_price", {})
    count = tp.get("count", 0)
    if not count:
        return None
    by_broker = tp.get("by_broker", [])
    brokers_with_tp = [b for b in by_broker if b.get("target_price") is not None]
    citations: list[dict] = []
    for b in brokers_with_tp:
        text = _read_paper(topic_wiki, b["raw_path"])
        if not text:
            continue
        price_str = str(b["target_price"])
        snippet = _verbatim_window(
            text,
            r"(?:目标价(?:格|位)?|合理估?值|合理价|估值区间)(?:为)?[：:\s]*[¥￥]?\s*" + re.escape(price_str),
        )
        if not snippet:
            snippet = _verbatim_window(text, re.escape(price_str), pre=30, post=30)
        if snippet:
            citations.append({"wiki_path": b["raw_path"], "cited_string": snippet})
    mean = tp.get("mean")
    median = tp.get("median")
    high = tp.get("high")
    low = tp.get("low")
    lines: list[str] = []
    lines.append(f"{ticker} 共识目标价 ¥{mean} 元")
    lines.append(f"（中位数 ¥{median}，最高 ¥{high}，最低 ¥{low}，共 {count} 家券商给出目标价）")
    lines.append("")
    lines.append("各券商目标价：")
    for b in brokers_with_tp:
        lines.append(f"- {b['broker']}（{b['date']}，{b['rating']}）：目标价 ¥{b['target_price']} 元")
    answer = "\n".join(lines)
    articles_used = list({b["raw_path"] for b in brokers_with_tp})
    confidence = "high" if count >= 2 else "medium"
    return {
        "answer": answer,
        "citations": citations,
        "synthesis": f"基于 {count} 家券商目标价的共识计算。",
        "confidence": confidence,
        "articles_used": articles_used,
    }


def _build_rating_answer(ticker: str, topic_wiki: Path, project_root: Path) -> dict | None:
    consensus = compute_consensus(project_root, ticker)
    if not isinstance(consensus, dict) or consensus.get("error"):
        return None
    dist = consensus.get("rating_distribution", {})
    by_broker = consensus.get("target_price", {}).get("by_broker", [])
    if not by_broker:
        return None
    citations: list[dict] = []
    for b in by_broker:
        text = _read_paper(topic_wiki, b["raw_path"])
        if not text:
            continue
        rating = b.get("rating", "")
        snippet = _verbatim_window(text, r"Rating\s*[:：]\s*" + re.escape(rating), pre=5, post=50)
        if not snippet:
            snippet = _verbatim_window(text, r"(?:首次覆盖|给予|维持|上调|下调)[^\n]*" + re.escape(rating), pre=5, post=50)
        if snippet:
            citations.append({"wiki_path": b["raw_path"], "cited_string": snippet})
    lines: list[str] = []
    lines.append(f"{ticker} 评级分布（共 {len(by_broker)} 篇研报）：")
    lines.append("")
    for rating, cnt in sorted(dist.items(), key=lambda x: -x[1]):
        brokers = [b["broker"] for b in by_broker if b.get("rating") == rating]
        lines.append(f"- {rating}：{cnt} 家（{', '.join(brokers)}）")
    answer = "\n".join(lines)
    articles_used = list({b["raw_path"] for b in by_broker})
    confidence = "high" if len(by_broker) >= 2 else "medium"
    return {
        "answer": answer,
        "citations": citations,
        "synthesis": f"基于 {len(by_broker)} 家券商研报的评级分布。",
        "confidence": confidence,
        "articles_used": articles_used,
    }


# ── Metric keyword map ──────────────────────────────────────────────────────
# Maps question keywords (lowercase substrings) to metric keys in the
# compute_metrics() return dict. Order matters: more specific keys first.
_METRIC_KEYWORD_MAP = [
    ("营收", "revenue"),
    ("收入", "revenue"),
    ("revenue", "revenue"),
    ("净利润", "net_profit"),
    ("net_profit", "net_profit"),
    ("利润", "net_profit"),
    ("eps", "eps"),
    ("每股收益", "eps"),
    ("市盈率", "pe"),
    ("pe", "pe"),
    ("roe", "roe"),
    ("净资产收益率", "roe"),
]

_METRIC_LABELS = {
    "revenue": "营收预测",
    "net_profit": "净利润预测",
    "eps": "每股收益（EPS）",
    "pe": "市盈率（PE）",
    "roe": "净资产收益率（ROE）",
}


def _build_metrics_answer(
    ticker: str,
    topic_wiki: Path,
    project_root: Path,
    question: str,
) -> dict | None:
    metrics_data = compute_metrics(project_root, ticker)
    if not isinstance(metrics_data, dict) or metrics_data.get("error"):
        return None
    metrics = metrics_data.get("metrics", {})
    # Detect which metric(s) the question asks about.
    q_lower = question.lower()
    target_keys: list[str] = []
    for kw, key in _METRIC_KEYWORD_MAP:
        if kw in q_lower and key not in target_keys:
            target_keys.append(key)
    if not target_keys:
        # No specific metric keyword — fall through (not a metrics question).
        return None
    citations: list[dict] = []
    lines: list[str] = []
    articles_used: list[str] = []
    any_rows = False
    for key in target_keys:
        rows = metrics.get(key, [])
        if not rows:
            continue
        any_rows = True
        label = _METRIC_LABELS.get(key, key)
        lines.append(f"### {label}")
        lines.append("")
        # Group by broker, then list year/value pairs.
        by_broker: dict[str, list[dict]] = {}
        for r in rows:
            by_broker.setdefault(r["broker"], []).append(r)
        for broker, broker_rows in by_broker.items():
            year_vals = [
                f"{r['year_label']}: {r['value']}{r['unit']}" for r in broker_rows
            ]
            lines.append(f"- {broker}：{', '.join(year_vals)}")
            # Citation: use the verbatim_quote (already byte-found in paper).
            first = broker_rows[0]
            quote = first.get("verbatim_quote", "")
            if quote and len(quote) >= 20:
                citations.append(
                    {"wiki_path": first["raw_path"], "cited_string": quote}
                )
            if first["raw_path"] not in articles_used:
                articles_used.append(first["raw_path"])
        lines.append("")
    if not any_rows:
        return None
    answer = "\n".join(lines).strip()
    confidence = "high" if len(citations) >= 2 else "medium"
    return {
        "answer": answer,
        "citations": citations,
        "synthesis": f"基于 {len(citations)} 家券商研报的财务预测。",
        "confidence": confidence,
        "articles_used": articles_used,
    }


def _build_broker_list_answer(
    ticker: str,
    topic_wiki: Path,
    project_root: Path,
) -> dict | None:
    consensus = compute_consensus(project_root, ticker)
    if not isinstance(consensus, dict) or consensus.get("error"):
        return None
    by_broker = consensus.get("target_price", {}).get("by_broker", [])
    if not by_broker:
        return None
    citations: list[dict] = []
    for b in by_broker:
        text = _read_paper(topic_wiki, b["raw_path"])
        if not text:
            continue
        # Quote a window around the broker name as verbatim citation.
        broker = b.get("broker", "")
        snippet = _verbatim_window(text, re.escape(broker), pre=5, post=60)
        if snippet:
            citations.append({"wiki_path": b["raw_path"], "cited_string": snippet})
    lines: list[str] = []
    lines.append(f"{ticker} 共有 {len(by_broker)} 家券商覆盖：")
    lines.append("")
    for b in by_broker:
        rating = b.get("rating") or "未明确"
        date = b.get("date") or "未知日期"
        target = b.get("target_price")
        target_str = f"，目标价 ¥{target} 元" if target else "，未给出目标价"
        lines.append(f"- {b['broker']}（{date}，评级：{rating}{target_str}）")
    answer = "\n".join(lines)
    articles_used = list({b["raw_path"] for b in by_broker})
    confidence = "high" if len(by_broker) >= 2 else "medium"
    return {
        "answer": answer,
        "citations": citations,
        "synthesis": f"基于 {len(by_broker)} 家券商研报的覆盖统计。",
        "confidence": confidence,
        "articles_used": articles_used,
    }


# Pattern detection for the structured query dispatcher.
_TARGET_PRICE_PATTERNS = [
    "目标价",
    "target price",
    "合理价",
    "合理估值",
    "估值区间",
]
_RATING_PATTERNS = [
    "评级",
    "投资评级",
    "rating",
]
_BROKER_LIST_PATTERNS = [
    "券商覆盖",
    "有哪些券商",
    "覆盖券商",
    "哪些券商",
    "券商名单",
    "覆盖列表",
]


def _try_structured_query(
    question: str,
    topic_slug: str,
    project_root: Path,
) -> dict | None:
    """Dispatch common analyst questions to the consensus engine.

    Returns a result dict (answer, citations, synthesis, confidence,
    articles_used) if the question is a structured query AND the consensus
    engine has data for the ticker. Returns None otherwise, signaling the
    caller to fall through to the retrieval/LLM path.
    """
    if not _CONSENSUS_AVAILABLE:
        return None
    ticker = _extract_ticker(question, topic_slug)
    if not ticker:
        return None
    topic_wiki = project_root / "topics" / f"company-{ticker}"
    if not topic_wiki.exists():
        return None
    q_lower = question.lower()
    # Target price
    for pat in _TARGET_PRICE_PATTERNS:
        if pat in q_lower:
            return _build_target_price_answer(ticker, topic_wiki, project_root)
    # Rating distribution
    for pat in _RATING_PATTERNS:
        if pat in q_lower:
            return _build_rating_answer(ticker, topic_wiki, project_root)
    # Broker list
    for pat in _BROKER_LIST_PATTERNS:
        if pat in q_lower:
            return _build_broker_list_answer(ticker, topic_wiki, project_root)
    # Metrics (revenue, net_profit, eps, pe, roe)
    for kw, _key in _METRIC_KEYWORD_MAP:
        if kw in q_lower:
            return _build_metrics_answer(ticker, topic_wiki, project_root, question)
    return None


# ── Main pipeline ───────────────────────────────────────────────────────────


def run_query(
    question: str,
    topic_slug: str,
    project_root: Path,
    use_retrieval: bool = True,
) -> dict:
    """Run the query pipeline. Returns the result envelope dict.

    Steps:
      1. Resolve topic wiki under ``<project_root>/topics/<topic_slug>/``.
      2. When ``use_retrieval`` (default): retrieve top-k passages via BM25F
         (see retrieval.py). Otherwise, load all wiki articles as fallback.
      3. If the wiki is empty, return the empty-wiki sentinel.
      4. Build the context string (from retrieved passages, or all articles).
      5. Call LLM (or MOCK MODE if no API key) with the QUERY system prompt.
      6. Normalize, build markdown, return envelope.

    ``use_retrieval=True`` (default) uses BM25F passage retrieval so only the
    most relevant passages are sent to the LLM. ``use_retrieval=False`` falls
    back to the original "stuff-the-context" behavior (all articles, each
    truncated to 4000 chars) via ``_load_articles`` + ``_build_context``.
    """
    # Add src/ to sys.path so we can import cited_answer (G7/G9 gates)
    src_dir = project_root / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))

    topic_wiki = project_root / "topics" / topic_slug
    if not topic_wiki.exists():
        return {
            "markdown": "知识库为空。请先上传文档进行编译。",
            "query_answer": "知识库为空。请先上传文档进行编译。",
            "citations": [],
            "llm_mode": "mock",
            "articles_used": [],
            "error": None,
        }

    # ── Structured query dispatch (consensus engine) ─────────────────────
    # Common analyst questions (target price, rating, metrics, broker list)
    # get DIRECT answers from the consensus engine — no LLM call, no wiki
    # retrieval. Runs BEFORE retrieval so structured questions are answered
    # even when wiki articles are empty. Returns None for non-structured
    # questions, signaling fallthrough to the retrieval/LLM path.
    structured = _try_structured_query(question, topic_slug, project_root)
    if structured is not None:
        result = structured
        llm_mode = "structured"
        articles_used = structured.get("articles_used", [])
        # G7/G9 validation: citations must be byte-found in cited papers.
        grounded, validation_errors = _run_g7_g9_validation(
            question=question,
            result=result,
            topic_wiki=topic_wiki,
        )
        result["grounded"] = grounded
        result["validation_errors"] = validation_errors
        # Build user-facing markdown.
        markdown = _build_user_markdown(
            question=question,
            answer=result.get("answer", ""),
            citations=result.get("citations", []),
            synthesis=result.get("synthesis", ""),
            confidence=result.get("confidence", "medium"),
            articles_used=articles_used,
            llm_mode=llm_mode,
        )
        # Convert citations to the ingest-mode envelope schema (page_number: null).
        envelope_citations = [
            {
                "wiki_path": c["wiki_path"],
                "cited_string": c["cited_string"],
                "page_number": None,
            }
            for c in result.get("citations", [])
        ]
        return {
            "markdown": markdown,
            "query_answer": result.get("answer", ""),
            "citations": envelope_citations,
            "llm_mode": llm_mode,
            "articles_used": articles_used,
            "error": None,
            "grounded": grounded,
            "validation_errors": validation_errors,
        }

    if use_retrieval:
        # Works both when run as a script (web/ on sys.path) and when
        # imported as a module (web.query_pipeline).
        try:
            from retrieval import retrieve_passages
        except ImportError:
            from web.retrieval import retrieve_passages
        passages = retrieve_passages(question, topic_slug, str(project_root), k=5)
        if passages:
            context = "\n\n".join([
                f"=== 文章：{p['title']} ({p['wiki_path']}) ===\n{p['body']}"
                for p in passages
            ])
            # Deduped wiki_paths of retrieved passages (preserves order)
            seen: set[str] = set()
            articles_used: list[str] = []
            for p in passages:
                if p["wiki_path"] not in seen:
                    seen.add(p["wiki_path"])
                    articles_used.append(p["wiki_path"])
        else:
            # Honest empty: distinguish truly-empty wiki from no-match.
            wiki_dir = topic_wiki / "wiki"
            if not wiki_dir.exists() or not any(wiki_dir.rglob("*.md")):
                return {
                    "markdown": "知识库为空。请先上传文档进行编译。",
                    "query_answer": "知识库为空。请先上传文档进行编译。",
                    "citations": [],
                    "llm_mode": "mock",
                    "articles_used": [],
                    "error": None,
                }
            # Wiki has articles but none matched — honest empty context.
            context = ""
            articles_used = []
        # Passages share the {wiki_path, title, body} schema; reuse for mock.
        articles = passages
    else:
        articles = _load_articles(topic_wiki)
        if not articles:
            return {
                "markdown": "知识库为空。请先上传文档进行编译。",
                "query_answer": "知识库为空。请先上传文档进行编译。",
                "citations": [],
                "llm_mode": "mock",
                "articles_used": [],
                "error": None,
            }
        articles_used = [a["wiki_path"] for a in articles]
        context = _build_context(articles)

    # Detect LLM mode via the shared llm_client (reads web/.env). We use
    # is_llm_available() to decide mock vs real, and get_config()["model"]
    # for cache keying (so changing models invalidates the cache).
    llm_available = _llm_available()
    llm_mode = "real" if llm_available else "mock"
    _model_name = _llm_config()["model"]

    # Cache key based on question + context hash + model
    context_hash = hashlib.sha256(context.encode("utf-8")).hexdigest()[:16]
    key = _cache_key(question, context_hash, _model_name)
    cached = _load_cache(key)
    if cached is not None:
        # Cache TTL: treat as miss if the cache file is older than
        # _CACHE_TTL_SECONDS (24h). This ensures stale cached answers are
        # re-queried and re-validated by the G7/G9 anti-hallucination gates.
        cache_file = _cache_path(key)
        try:
            cache_age = time.time() - os.path.getmtime(cache_file)
            if cache_age < _CACHE_TTL_SECONDS:
                _stderr_log("[query] Cache hit, skipping LLM call")
                # cached already matches the envelope schema
                return cached
            _stderr_log(
                f"[query] Cache stale ({cache_age:.0f}s > "
                f"{_CACHE_TTL_SECONDS}s), treating as miss"
            )
        except OSError as e:
            _stderr_log(
                f"[query] Cache mtime check failed: {e!r}, treating as miss"
            )

    if not llm_available:
        _stderr_log(
            "[query] Running in MOCK MODE (no API key set). "
            "Set LLM_API_KEY in web/.env for real LLM query."
        )
        result = _mock_query(articles, question)
    else:
        raw = _llm_call(
            messages=[
                {"role": "system", "content": _QUERY_SYSTEM_PROMPT},
                {"role": "user", "content": _build_user_prompt(question, context)},
            ],
            # Temperature 0.0 — synthesis must be deterministic. Higher
            # temperatures allow paraphrased quotes and rounded numbers,
            # both of which fail the G7/G9 byte-found anti-hallucination
            # gates. The default in llm_client is already 0.0; we pass it
            # explicitly here for documentation.
            temperature=0.0,
            response_format={"type": "json_object"},
        )
        if raw is None:
            # LLM call failed (network, HTTP, JSON parse) — fall back to mock
            _stderr_log(
                "[query] LLM call returned None (see stderr above). "
                "Falling back to MOCK MODE."
            )
            llm_mode = "mock"
            result = _mock_query(articles, question)
        else:
            result = _normalize_llm_response(raw)
            # Anti-hallucination guard: filter citations whose wiki_path
            # does not match a real article. This prevents the LLM from
            # inventing wiki paths.
            valid_paths = set(articles_used)
            result["citations"] = [
                c for c in result["citations"]
                if c["wiki_path"] in valid_paths
            ]

    # ── G7/G9 anti-hallucination validation ──────────────────────────────
    # Run the cited_answer gates against the (already normalized) result.
    # This applies to BOTH the real-LLM path and the mock path: mock
    # citations are real article substrings, so byte-found can still be
    # checked. G7 = each cited_string ≥20 chars AND byte-found in the
    # cited wiki file; G9 = every number in the answer is byte-found in
    # at least one cited wiki file. Failures are surfaced as
    # grounded=False + validation_errors in the envelope; the answer and
    # citations are still returned so the frontend can warn the user.
    grounded, validation_errors = _run_g7_g9_validation(
        question=question,
        result=result,
        topic_wiki=topic_wiki,
    )
    result["grounded"] = grounded
    result["validation_errors"] = validation_errors

    answer = result.get("answer", "")
    citations = result.get("citations", [])
    synthesis = result.get("synthesis", "")
    confidence = result.get("confidence", "medium")

    markdown = _build_user_markdown(
        question=question,
        answer=answer,
        citations=citations,
        synthesis=synthesis,
        confidence=confidence,
        articles_used=articles_used,
        llm_mode=llm_mode,
    )

    # Convert citations to the ingest-mode envelope schema (page_number: null)
    envelope_citations = [
        {
            "wiki_path": c["wiki_path"],
            "cited_string": c["cited_string"],
            "page_number": None,
        }
        for c in citations
    ]

    envelope = {
        "markdown": markdown,
        "query_answer": answer,
        "citations": envelope_citations,
        "llm_mode": llm_mode,
        "articles_used": articles_used,
        "error": None,
        # G7/G9 anti-hallucination gate results. `grounded` is True iff
        # every citation is byte-found in its wiki file (G7) AND every
        # numeric token in the answer is byte-found in a cited wiki file
        # (G9). `validation_errors` lists per-gate failures (empty when
        # grounded=True). The frontend may display a warning when
        # grounded=False. Defaults to True/[] for backward compatibility
        # with cached envelopes written before these fields existed.
        "grounded": result.get("grounded", True),
        "validation_errors": result.get("validation_errors", []),
    }

    _save_cache(key, envelope)
    return envelope


def main() -> int:
    """CLI entry point: parse argv, run query, output JSON to stdout."""
    if len(sys.argv) < 2:
        result = {
            "error": "Usage: python web/query_pipeline.py <question> [topic_slug]",
            "markdown": None,
            "query_answer": None,
            "citations": [],
            "llm_mode": None,
            "articles_used": [],
        }
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
        return 1

    question = sys.argv[1]
    topic_slug = sys.argv[2] if len(sys.argv) > 2 else ""

    if not question.strip():
        result = {
            "error": "Question must not be empty",
            "markdown": None,
            "query_answer": None,
            "citations": [],
            "llm_mode": None,
            "articles_used": [],
        }
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
        return 1

    # Default topic slug if not provided
    if not topic_slug:
        topics_dir = Path(__file__).resolve().parent.parent / "topics"
        if topics_dir.exists():
            candidates = sorted(
                p.name for p in topics_dir.iterdir()
                if p.is_dir() and not p.name.startswith(".")
            )
            if candidates:
                topic_slug = candidates[0]

    if not topic_slug:
        result = {
            "markdown": "知识库为空。请先上传文档进行编译。",
            "query_answer": "知识库为空。请先上传文档进行编译。",
            "citations": [],
            "llm_mode": "mock",
            "articles_used": [],
            "error": None,
        }
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
        return 0

    project_root = Path.cwd()
    try:
        result = run_query(question, topic_slug, project_root)
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
        return 0
    except Exception as e:
        error_result = {
            "error": str(e),
            "traceback": traceback.format_exc(),
            "markdown": None,
            "query_answer": None,
            "citations": [],
            "llm_mode": None,
            "articles_used": [],
        }
        json.dump(error_result, sys.stdout, ensure_ascii=False, indent=2)
        return 1


if __name__ == "__main__":
    sys.exit(main())
