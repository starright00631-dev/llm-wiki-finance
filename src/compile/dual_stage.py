"""Dual-stage extraction: local 0-token parse + cached LLM semantic extraction.

Borrows graphify's cache.py pattern (content-hash keyed, stat-indexed fastpath,
separate ast/ vs semantic/ cache dirs) and adapts it for financial sources.

Stage 1 — Local parse (0 tokens):
  Parses markdown frontmatter, financial tables, JSON/CSV data, headings,
  and wikilinks using only stdlib. Zero LLM cost. This is the equivalent of
  graphify's tree-sitter AST pass, but for financial documents rather than
  code: most financial structure (metrics tables, frontmatter, ticker maps)
  is deterministic and should never be billed to an LLM.

Stage 2 — Semantic extraction (cached):
  LLM extraction of entities, relationships, tone, risk factors, and
  guidance from unstructured prose (research reports, earnings transcripts,
  news). Results are cached by content hash to cache/semantic/{hash}.json.
  Only changed files are re-processed — same trade-off as graphify's
  stat-indexed fastpath (size + mtime_ns check before full SHA256).

LLM provider is pluggable: Groq (dev/fast), Ollama (sensitive/local),
OpenAI-compatible (Claude/GPT-4 for quality). See LLMProvider below.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from .schema import Entity, Relationship, _slugify

# ── Cache layout (mirrors graphify cache.py) ─────────────────────────────────
#
# cache/
#   semantic/          ← LLM extraction results, keyed by content hash
#     {sha256}.json
#   stat-index.json    ← size+mtime fastpath (skip full hash when unchanged)
#
# The semantic cache is NOT versioned (graphify's ast cache IS versioned
# because extractor code changes invalidate it; our semantic cache is LLM
# output, so invalidating on every release would re-bill unchanged files).

_CACHE_DIR_NAME = "cache"
_SEMANTIC_SUBDIR = "semantic"

# Stat index: maps absolute path → {size, mtime_ns, hash}. Loaded once,
# flushed via atexit. Skips full file reads when size+mtime_ns unchanged.
_stat_index: dict[str, dict] = {}
_stat_index_root: Path | None = None
_stat_index_dirty = False


# ── Stage 1: Local parse (0 tokens) ──────────────────────────────────────────

_FRONTMATTER_DELIM = re.compile(r"^---[ \t]*\r?$", re.MULTILINE)
_WIKILINK_RE = re.compile(r"\[\[([^\]]+)\]\]")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$", re.MULTILINE)
_TABLE_ROW_RE = re.compile(r"^\|(.+)\|\s*$")
_TABLE_SEP_RE = re.compile(r"^\|[\s:|-]+\|\s*$")


@dataclass
class LocalExtraction:
    """Result of Stage 1 (0-token) local parsing.

    `entities` and `relationships` here are only what can be extracted
    deterministically (e.g. company name from frontmatter, ticker from a
    Ticker: field, metrics from a table). Stage 2 enriches these with
    semantic content (tone, risks, guidance).
    """
    source_file: str
    frontmatter: dict[str, Any] = field(default_factory=dict)
    headings: list[str] = field(default_factory=list)
    tables: list[list[list[str]]] = field(default_factory=list)  # list of tables, each a list of rows
    wikilinks: list[str] = field(default_factory=list)
    entities: list[Entity] = field(default_factory=list)
    relationships: list[Relationship] = field(default_factory=list)
    metrics: list[dict[str, str]] = field(default_factory=list)  # extracted financial metrics
    body_text: str = ""
    parse_error: str = ""


def parse_local(path: Path, root: Path | None = None) -> LocalExtraction:
    """Stage 1: Parse a raw source file locally with zero LLM cost.

    Handles markdown (.md), text (.txt), JSON (.json), and CSV (.csv).
    Extracts frontmatter, headings, tables, wikilinks, and any structured
    financial metrics. Returns a LocalExtraction with deterministic entities
    only — semantic enrichment happens in Stage 2.
    """
    root = root or Path(".")
    result = LocalExtraction(source_file=str(path))
    try:
        raw = path.read_bytes()
    except OSError as exc:
        result.parse_error = f"read failed: {exc}"
        return result

    suffix = path.suffix.lower()
    if suffix == ".json":
        _parse_json(raw, result)
    elif suffix == ".csv":
        _parse_csv(raw, result)
    elif suffix in (".md", ".markdown"):
        _parse_markdown(raw, result)
    elif suffix == ".txt":
        _parse_text(raw, result)
    else:
        # Try markdown as a fallback for unknown text types
        _parse_text(raw, result)

    return result


def _split_frontmatter(raw: bytes) -> tuple[dict[str, Any], bytes]:
    """Split YAML frontmatter from markdown body. Returns (frontmatter, body)."""
    text = raw.decode(errors="replace")
    opener = _FRONTMATTER_DELIM.match(text)
    if opener is None:
        return {}, raw
    closer = _FRONTMATTER_DELIM.search(text, opener.end())
    if closer is None:
        return {}, raw
    fm_text = text[opener.end():closer.start()]
    body = text[closer.start() + 3:]
    # Parse simple key: value frontmatter (no nested structures needed for raw sources)
    fm: dict[str, Any] = {}
    for line in fm_text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line:
            key, _, val = line.partition(":")
            key = key.strip()
            val = val.strip()
            # Strip quotes
            if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                val = val[1:-1]
            # Try to parse as list [a, b, c]
            if val.startswith("[") and val.endswith("]"):
                inner = val[1:-1]
                items = [x.strip().strip('"').strip("'") for x in inner.split(",") if x.strip()]
                fm[key] = items
            else:
                fm[key] = val
    return fm, body.encode()


def _parse_markdown(raw: bytes, result: LocalExtraction) -> None:
    """Parse markdown: frontmatter, headings, tables, wikilinks, metrics."""
    fm, body_bytes = _split_frontmatter(raw)
    result.frontmatter = fm
    body = body_bytes.decode(errors="replace")
    result.body_text = body

    # Headings
    for m in _HEADING_RE.finditer(body):
        result.headings.append(m.group(2).strip())

    # Wikilinks
    for m in _WIKILINK_RE.finditer(body):
        result.wikilinks.append(m.group(1).strip())

    # Tables
    result.tables = _extract_tables(body)

    # Extract metrics from tables (Key Metrics tables are common in the prototype)
    result.metrics = _extract_metrics_from_tables(result.tables, fm)

    # Deterministic entity: company from frontmatter
    company = fm.get("company") or fm.get("company_full_name")
    ticker = fm.get("ticker")
    if company:
        from .schema import COMPANY, make_entity
        ent = make_entity(COMPANY, str(company))
        if ticker:
            ent.fields["ticker"] = str(ticker)
            ent.aliases.append(str(ticker))
        for k in ("sector", "industry", "currency", "quarter", "fiscal_year"):
            if k in fm:
                ent.fields[k] = str(fm[k])
        ent.sources.append(result.source_file)
        result.entities.append(ent)


def _parse_text(raw: bytes, result: LocalExtraction) -> None:
    """Parse a plain-text transcript (prototype's raw/*.txt format).

    The prototype saves transcripts with a header block:
      SOURCE: ...
      FETCHED: ...
      COMPANY: ...
      QUARTER: ...
      LENGTH: ...
      ===...
    """
    text = raw.decode(errors="replace")
    result.body_text = text

    # Parse header fields (KEY: value format)
    for line in text.splitlines()[:20]:
        if line.startswith("==="):
            break
        if ":" in line:
            key, _, val = line.partition(":")
            key = key.strip().lower()
            val = val.strip()
            if key in ("source", "fetched", "company", "quarter", "length", "ticker"):
                result.frontmatter[key] = val

    company = result.frontmatter.get("company")
    if company:
        from .schema import COMPANY, make_entity
        ent = make_entity(COMPANY, str(company))
        ent.sources.append(result.source_file)
        if "quarter" in result.frontmatter:
            ent.fields["quarter"] = str(result.frontmatter["quarter"])
        result.entities.append(ent)


def _parse_json(raw: bytes, result: LocalExtraction) -> None:
    """Parse a JSON source (structured financial data)."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        result.parse_error = f"JSON parse failed: {exc}"
        return
    if isinstance(data, dict):
        result.frontmatter = {k: v for k, v in data.items() if not isinstance(v, (list, dict))}
        # If it looks like financial data, extract metrics
        for key in ("revenue", "eps", "gross_margin", "operating_margin", "net_income",
                     "free_cash_flow", "pe_ratio", "market_cap"):
            if key in data and data[key] is not None:
                result.metrics.append({"name": key, "value": str(data[key])})
        company = data.get("company") or data.get("company_name") or data.get("company_full_name")
        if company:
            from .schema import COMPANY, make_entity
            ent = make_entity(COMPANY, str(company))
            if "ticker" in data:
                ent.fields["ticker"] = str(data["ticker"])
            ent.sources.append(result.source_file)
            result.entities.append(ent)
    elif isinstance(data, list):
        # Array of records — treat as a dataset
        result.frontmatter = {"record_count": len(data)}


def _parse_csv(raw: bytes, result: LocalExtraction) -> None:
    """Parse a CSV source (tabular financial data)."""
    text = raw.decode(errors="replace")
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)
    if not rows:
        return
    table = rows
    result.tables.append(table)
    result.frontmatter = {"columns": rows[0] if rows else [], "row_count": len(rows) - 1}
    # If first column looks like a metric name, extract metrics
    if len(rows) > 1:
        for row in rows[1:]:
            if len(row) >= 2:
                result.metrics.append({"name": row[0], "value": row[1]})


def _extract_tables(body: str) -> list[list[list[str]]]:
    """Extract markdown tables as lists of rows (each row a list of cell strings)."""
    tables: list[list[list[str]]] = []
    lines = body.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if _TABLE_ROW_RE.match(line):
            # Start of a table — collect contiguous table rows
            rows: list[list[str]] = []
            while i < len(lines) and _TABLE_ROW_RE.match(lines[i]):
                row_line = lines[i]
                # Skip separator rows (|---|---|)
                if _TABLE_SEP_RE.match(row_line):
                    i += 1
                    continue
                cells = [c.strip() for c in row_line.strip("|").split("|")]
                rows.append(cells)
                i += 1
            if len(rows) >= 1:
                tables.append(rows)
        else:
            i += 1
    return tables


def _extract_metrics_from_tables(tables: list[list[list[str]]], fm: dict) -> list[dict[str, str]]:
    """Extract financial metrics from markdown tables.

    Looks for tables with headers like 'Metric | Value' or 'Quarter | Revenue'.
    """
    metrics: list[dict[str, str]] = []
    for table in tables:
        if not table:
            continue
        header = [h.lower().strip() for h in table[0]]
        # Metric/Value table
        if "metric" in header and "value" in header:
            mi = header.index("metric")
            vi = header.index("value")
            for row in table[1:]:
                if len(row) > max(mi, vi):
                    metrics.append({"name": row[mi], "value": row[vi]})
        # Quarter/Revenue table (entity timeline)
        elif "quarter" in header and "revenue" in header:
            qi = header.index("quarter")
            ri = header.index("revenue")
            for row in table[1:]:
                if len(row) > max(qi, ri):
                    metrics.append({
                        "name": "revenue",
                        "value": row[ri],
                        "period": row[qi],
                    })
    return metrics


# ── Stage 2: Cached LLM semantic extraction ──────────────────────────────────

@dataclass
class SemanticExtraction:
    """Result of Stage 2 (LLM) semantic extraction.

    Enriches the LocalExtraction with entities/relationships that require
    language understanding: tone, risk factors, guidance, opinions,
    cross-company relationships.
    """
    source_file: str
    entities: list[Entity] = field(default_factory=list)
    relationships: list[Relationship] = field(default_factory=list)
    tone: str = ""
    risk_factors: list[dict] = field(default_factory=list)
    guidance: dict[str, str] = field(default_factory=dict)
    key_quotes: list[dict] = field(default_factory=list)
    summary: str = ""
    confidence: str = "medium"
    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    from_cache: bool = False


class LLMProvider(Protocol):
    """Pluggable LLM provider interface.

    Implementations: GroqProvider, OllamaProvider, OpenAICompatProvider.
    The compiler selects a provider based on agents.yaml llm_routing config
    and data sensitivity (sensitive data → Ollama/local).
    """

    def call(self, system_prompt: str, user_message: str, *, max_tokens: int = 4096,
             temperature: float = 0.1) -> dict:
        """Return {content, input_tokens, output_tokens, model}."""
        ...


class GroqProvider:
    """Groq cloud LLM provider (fast, non-sensitive data).

    Uses the groq package from deps/groq-python. Lazy-imported so the core
    compiles without groq installed.
    """

    def __init__(self, api_key: str | None = None, model: str = "llama-3.3-70b-versatile"):
        self._api_key = api_key or os.environ.get("GROQ_API_KEY", "")
        self._model = model
        self._client = None

    def _ensure_client(self):
        if self._client is None:
            from groq import Groq  # type: ignore
            self._client = Groq(api_key=self._api_key)
        return self._client

    def call(self, system_prompt: str, user_message: str, *, max_tokens: int = 4096,
             temperature: float = 0.1) -> dict:
        client = self._ensure_client()
        resp = client.chat.completions.create(
            model=self._model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
        )
        content = resp.choices[0].message.content or ""
        return {
            "content": content,
            "input_tokens": resp.usage.prompt_tokens if resp.usage else 0,
            "output_tokens": resp.usage.completion_tokens if resp.usage else 0,
            "model": self._model,
        }


class OpenAICompatProvider:
    """OpenAI-compatible provider (works with OpenAI, Ollama, vLLM, etc.).

    For Ollama (sensitive data): base_url=http://localhost:11434/v1
    For OpenAI (quality): default base_url
    """

    def __init__(self, api_key: str | None = None, model: str = "gpt-4o",
                 base_url: str | None = None):
        self._api_key = api_key or os.environ.get("OPENAI_API_KEY") or os.environ.get("OLLAMA_API_KEY") or "ollama"
        self._model = model
        self._base_url = base_url
        self._client = None

    def _ensure_client(self):
        if self._client is None:
            from openai import OpenAI  # type: ignore
            kwargs = {"api_key": self._api_key, "timeout": 600.0}
            if self._base_url:
                kwargs["base_url"] = self._base_url
            self._client = OpenAI(**kwargs)
        return self._client

    def call(self, system_prompt: str, user_message: str, *, max_tokens: int = 4096,
             temperature: float = 0.1) -> dict:
        client = self._ensure_client()
        kwargs: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_message},
            ],
            "max_tokens": max_tokens,
        }
        if temperature is not None:
            kwargs["temperature"] = temperature
        # Ollama needs num_ctx sized to the prompt or it silently truncates
        if self._base_url and "localhost:11434" in self._base_url:
            est_tokens = len(user_message) // 4 + 400
            kwargs["extra_body"] = {"options": {"num_ctx": min(est_tokens + max_tokens + 2000, 131072)}}
        resp = client.chat.completions.create(**kwargs)
        content = resp.choices[0].message.content or ""
        return {
            "content": content,
            "input_tokens": resp.usage.prompt_tokens if resp.usage else 0,
            "output_tokens": resp.usage.completion_tokens if resp.usage else 0,
            "model": self._model,
        }


def make_provider(provider_name: str, config: dict | None = None) -> LLMProvider:
    """Factory: create an LLM provider by name from agents.yaml config.

    provider_name: "groq" | "ollama" | "openai"
    config: the provider's config dict from agents.yaml llm_routing.providers
    """
    config = config or {}
    if provider_name == "groq":
        return GroqProvider(
            api_key=os.environ.get(config.get("env_key", "GROQ_API_KEY")),
            model=config.get("model", "llama-3.3-70b-versatile"),
        )
    if provider_name == "ollama":
        return OpenAICompatProvider(
            api_key=os.environ.get(config.get("env_key", "OLLAMA_API_KEY"), "ollama"),
            model=config.get("model", "qwen2.5:14b"),
            base_url=config.get("base_url", "http://localhost:11434/v1"),
        )
    if provider_name == "openai":
        return OpenAICompatProvider(
            api_key=os.environ.get(config.get("env_key", "OPENAI_API_KEY")),
            model=config.get("model", "gpt-4o"),
        )
    raise ValueError(f"Unknown provider: {provider_name}")


# ── Semantic extraction prompt ───────────────────────────────────────────────

_SEMANTIC_SYSTEM = """\
You are a financial knowledge extraction agent. Extract structured entities \
and relationships from the financial source provided. Output ONLY valid JSON.

Extract these entity types:
- company: name, ticker, sector, industry, currency
- metric: name, value, unit, period, yoy_change (financial data points)
- event: title, date, type (earnings/ma/regulatory/product/macro), impact, summary
- opinion: author, role, stance (bullish/bearish/neutral), claim, evidence
- risk_factor: name, severity (high/medium/low), category, description, mitigation

Also extract:
- tone: overall management tone (bullish/optimistic/cautious/neutral/bearish)
- guidance: forward-looking statements (revenue/earnings/margin/capex)
- key_quotes: notable quotes with speaker and role
- summary: 2-3 sentence executive summary

Output schema:
{"entities":[{"kind":"company","name":"...","fields":{...},"aliases":[...]}],"relationships":[{"source":"...","target":"...","relation":"belongs_to|reports|affects|exposed_to|about|participates_in"}],"tone":"...","risk_factors":[{"name":"...","severity":"...","category":"...","description":"..."}],"guidance":{"revenue":"...","earnings":"...","margin":"..."},"key_quotes":[{"speaker":"...","role":"...","quote":"..."}],"summary":"...","confidence":"high|medium|low"}

Rules:
- Use EXTRACTED for explicit statements, INFERRED for reasonable deductions.
- Never invent numbers — only extract what is in the source.
- If a field is not present, omit it rather than guessing.
- Confidence: high (SEC filing/official source), medium (reputable analysis), low (speculative).
"""


def extract_semantic(
    path: Path,
    local: LocalExtraction,
    provider: LLMProvider,
    *,
    root: Path | None = None,
    force: bool = False,
) -> SemanticExtraction:
    """Stage 2: LLM semantic extraction with content-hash caching.

    Checks cache/semantic/{hash}.json first. If the file's content hash
    matches a cached entry, returns the cached result (0 LLM cost).
    Otherwise calls the LLM, caches the result, and returns it.

    `force=True` bypasses the cache (re-extracts regardless).
    """
    root = root or Path(".")
    result = SemanticExtraction(source_file=str(path))

    # Check cache
    if not force:
        cached = _load_semantic_cache(path, root)
        if cached is not None:
            result.entities = _deserialize_entities(cached.get("entities", []))
            result.relationships = _deserialize_relationships(cached.get("relationships", []))
            result.tone = cached.get("tone", "")
            result.risk_factors = cached.get("risk_factors", [])
            result.guidance = cached.get("guidance", {})
            result.key_quotes = cached.get("key_quotes", [])
            result.summary = cached.get("summary", "")
            result.confidence = cached.get("confidence", "medium")
            result.model = cached.get("model", "")
            result.from_cache = True
            return result

    # Build the LLM prompt from the local extraction + body text
    body = local.body_text[:20000]  # cap to avoid context overflow
    fm_summary = json.dumps(local.frontmatter, default=str, ensure_ascii=False)
    metrics_summary = json.dumps(local.metrics, default=str, ensure_ascii=False)

    user_msg = (
        f"Source file: {path.name}\n"
        f"Frontmatter: {fm_summary}\n"
        f"Locally extracted metrics: {metrics_summary}\n"
        f"Locally extracted entities: {[e.name for e in local.entities]}\n\n"
        f"--- SOURCE BODY ---\n{body}\n--- END SOURCE BODY ---\n\n"
        f"Extract entities, relationships, tone, risks, guidance, and summary."
    )

    try:
        resp = provider.call(_SEMANTIC_SYSTEM, user_msg, max_tokens=4096, temperature=0.1)
    except Exception as exc:
        result.summary = f"Semantic extraction failed: {exc}"
        result.confidence = "low"
        return result

    parsed = _parse_llm_json(resp["content"])
    result.entities = _deserialize_entities(parsed.get("entities", []))
    result.relationships = _deserialize_relationships(parsed.get("relationships", []))
    result.tone = parsed.get("tone", "")
    result.risk_factors = parsed.get("risk_factors", [])
    result.guidance = parsed.get("guidance", {})
    result.key_quotes = parsed.get("key_quotes", [])
    result.summary = parsed.get("summary", "")
    result.confidence = parsed.get("confidence", "medium")
    result.model = resp.get("model", "")
    result.input_tokens = resp.get("input_tokens", 0)
    result.output_tokens = resp.get("output_tokens", 0)

    # Merge local entities (deterministic) with semantic entities
    # Local entities take precedence for fields like ticker
    local_names = {e.name.lower() for e in local.entities}
    for sem_e in result.entities:
        if sem_e.name.lower() not in local_names:
            sem_e.sources.append(str(path))
    for loc_e in local.entities:
        result.entities.append(loc_e)

    # Save to cache
    _save_semantic_cache(path, result, root)

    return result


# ── Cache helpers (adapted from graphify cache.py) ───────────────────────────

def _file_hash(path: Path, root: Path) -> str:
    """SHA256 of file body content (frontmatter stripped for .md) + relative path.

    Uses a stat-based fastpath (size + mtime_ns) to skip full reads when
    the file hasn't changed — same trade-off as graphify's stat index.
    """
    global _stat_index_dirty
    _ensure_stat_index(root)
    abs_key = str(path.resolve())
    try:
        st = path.stat()
        entry = _stat_index.get(abs_key)
        if entry and entry.get("size") == st.st_size and entry.get("mtime_ns") == st.st_mtime_ns:
            return entry["hash"]
    except OSError:
        pass

    raw = path.read_bytes()
    # For markdown, hash only the body (frontmatter changes shouldn't invalidate)
    content = _body_content(raw) if path.suffix.lower() == ".md" else raw
    h = hashlib.sha256()
    h.update(content)
    h.update(b"\x00")
    try:
        rel = path.resolve().relative_to(root.resolve())
        h.update(rel.as_posix().lower().encode())
    except ValueError:
        h.update(path.resolve().as_posix().lower().encode())
    digest = h.hexdigest()

    try:
        st = path.stat()
        _stat_index[abs_key] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "hash": digest}
        _stat_index_dirty = True
    except OSError:
        pass
    return digest


def _body_content(raw: bytes) -> bytes:
    """Strip YAML frontmatter from markdown — only body is hashed."""
    text = raw.decode(errors="replace")
    opener = _FRONTMATTER_DELIM.match(text)
    if opener is None:
        return raw
    closer = _FRONTMATTER_DELIM.search(text, opener.end())
    if closer is None:
        return raw
    return text[closer.start() + 3:].encode()


def _cache_dir(root: Path) -> Path:
    d = root / _CACHE_DIR_NAME / _SEMANTIC_SUBDIR
    d.mkdir(parents=True, exist_ok=True)
    return d


def _stat_index_path(root: Path) -> Path:
    return root / _CACHE_DIR_NAME / "stat-index.json"


def _ensure_stat_index(root: Path) -> None:
    global _stat_index, _stat_index_root, _stat_index_dirty
    if _stat_index_root is not None:
        return
    _stat_index_root = root.resolve()
    p = _stat_index_path(_stat_index_root)
    if p.exists():
        try:
            _stat_index = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            _stat_index = {}
    else:
        _stat_index = {}
    import atexit
    atexit.register(_flush_stat_index)


def _flush_stat_index() -> None:
    global _stat_index_dirty, _stat_index_root
    if not _stat_index_dirty or _stat_index_root is None:
        return
    p = _stat_index_path(_stat_index_root)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(_stat_index, separators=(",", ":")), encoding="utf-8")
    except OSError:
        pass
    _stat_index_dirty = False


def _load_semantic_cache(path: Path, root: Path) -> dict | None:
    """Return cached semantic extraction if hash matches, else None."""
    try:
        h = _file_hash(path, root)
    except OSError:
        return None
    entry = _cache_dir(root) / f"{h}.json"
    if entry.exists():
        try:
            return json.loads(entry.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
    return None


def _save_semantic_cache(path: Path, result: SemanticExtraction, root: Path) -> None:
    """Save semantic extraction result to cache, keyed by content hash."""
    try:
        h = _file_hash(path, root)
    except OSError:
        return
    entry = _cache_dir(root) / f"{h}.json"
    payload = {
        "entities": _serialize_entities(result.entities),
        "relationships": _serialize_relationships(result.relationships),
        "tone": result.tone,
        "risk_factors": result.risk_factors,
        "guidance": result.guidance,
        "key_quotes": result.key_quotes,
        "summary": result.summary,
        "confidence": result.confidence,
        "model": result.model,
        "cached_at": datetime.now().isoformat(),
    }
    try:
        entry.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _serialize_entities(entities: list[Entity]) -> list[dict]:
    return [
        {"kind": e.kind, "name": e.name, "fields": e.fields,
         "sources": e.sources, "aliases": e.aliases,
         "confidence": e.confidence, "volatility": e.volatility}
        for e in entities
    ]


def _deserialize_entities(data: list[dict]) -> list[Entity]:
    result: list[Entity] = []
    for d in data:
        result.append(Entity(
            kind=d.get("kind", "company"),
            name=d.get("name", "unknown"),
            fields=d.get("fields", {}),
            sources=d.get("sources", []),
            aliases=d.get("aliases", []),
            confidence=d.get("confidence", "medium"),
            volatility=d.get("volatility", "warm"),
        ))
    return result


def _serialize_relationships(rels: list[Relationship]) -> list[dict]:
    return [
        {"source": r.source, "target": r.target, "relation": r.relation,
         "confidence": r.confidence, "source_file": r.source_file}
        for r in rels
    ]


def _deserialize_relationships(data: list[dict]) -> list[Relationship]:
    return [
        Relationship(
            source=d.get("source", ""),
            target=d.get("target", ""),
            relation=d.get("relation", ""),
            confidence=d.get("confidence", "EXTRACTED"),
            source_file=d.get("source_file", ""),
        )
        for d in data
    ]


def _parse_llm_json(raw: str) -> dict:
    """Parse LLM JSON output, stripping markdown fences and extracting the
    first balanced JSON object. Adapted from graphify's _parse_llm_json."""
    if not raw:
        return {}
    stripped = raw.strip()
    # Strip markdown fences
    fence_start = stripped.find("```")
    if fence_start != -1:
        after = stripped[fence_start + 3:]
        nl = after.find("\n")
        if nl != -1 and after[:nl].strip().lower() in {"json", "javascript", "js", ""}:
            after = after[nl + 1:]
        fence_end = after.rfind("```")
        if fence_end != -1:
            stripped = after[:fence_end].strip()
        else:
            stripped = after.strip()
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    # Extract first balanced JSON object
    start = stripped.find("{")
    if start != -1:
        depth = 0
        in_string = False
        escape = False
        for i in range(start, len(stripped)):
            ch = stripped[i]
            if escape:
                escape = False
                continue
            if ch == "\\":
                escape = True
                continue
            if ch == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        parsed = json.loads(stripped[start:i + 1])
                        if isinstance(parsed, dict):
                            return parsed
                    except json.JSONDecodeError:
                        break
    return {}
