#!/usr/bin/env python3
"""retrieval.py — BM25F passage retrieval for the ICM-Marcus wiki.

Replaces the "stuff-the-context" approach in query_pipeline.py with real
retrieval. Walks wiki articles AND raw/papers broker reports, splits each
into sentence-aware overlapping passages, and scores passages against the
query using BM25F (per-field weighted BM25).

Stdlib-only. CJK-aware tokenization:
  - finance-term whole tokens (e.g., "目标价", "增持评级") extracted first,
  - CJK bigrams + trigrams for non-term CJK runs,
  - decimal-preserving alphanumeric tokens (e.g., "27.83", "600353").

Public API:
    retrieve_passages(question, topic_slug, project_root, k=5) -> list[dict]
"""
from __future__ import annotations

import hashlib
import math
import re
from pathlib import Path
from typing import Iterable


# ── Tokenization ────────────────────────────────────────────────────────────

# CJK Unified Ideographs + Extension A + Compatibility Ideographs (single char)
_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]")

# Decimals preserved: 27.83 stays as one token; 600353 stays as one token.
# Matches either a decimal number (\d+\.\d+) or a maximal run of letters.
_ALNUM_RE = re.compile(r"\d+(?:\.\d+)?|[A-Za-z]+")

# Finance terms dictionary — extracted as whole tokens BEFORE n-gramming CJK.
# Longest-first match ordering is enforced by sorting at regex build time.
# This prevents spurious n-grams like "持评" / "持评级" from "增持评级".
_FINANCE_TERMS = [
    # Target price family
    "目标价格", "目标价位", "目标价",
    "合理估值", "估值参考",
    # Rating family
    "增持评级", "买入评级", "中性评级", "减持评级",
    "首次覆盖", "增持", "买入", "减持", "中性",
    # Margins / profitability
    "毛利率", "净利率", "净利",
    "净利润", "营业收入", "营收",
    # Growth
    "同比增长", "环比增长", "同比下降", "环比下降",
    # Risk / falsification
    "风险因子", "催化剂", "证伪",
    # Broader finance
    "市盈率", "市净率", "每股收益",
    "评级", "盈利预测", "财务预测",
]
_FINANCE_TERMS_SORTED = sorted(set(_FINANCE_TERMS), key=len, reverse=True)
_FINANCE_TERMS_RE = re.compile("|".join(re.escape(t) for t in _FINANCE_TERMS_SORTED))


def tokenize(text: str) -> list[str]:
    """Tokenize text in text-order.

    Emits:
      - finance-term whole tokens (e.g., "目标价", "增持评级"),
      - CJK bigrams + trigrams for non-term CJK runs,
      - single CJK chars when a run is just one char (orphan handling),
      - lowercase alphanumeric tokens with decimals preserved (e.g., "27.83",
        "600353").
    """
    if not text:
        return []
    tokens: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        # 1. Finance term (longest match wins via sorted alternation)
        m = _FINANCE_TERMS_RE.match(text, i)
        if m:
            tokens.append(m.group(0))
            i = m.end()
            continue
        # 2. CJK run — bigrams + trigrams (and unigrams for orphans)
        if _CJK_RE.match(text[i]):
            j = i
            while j < n and _CJK_RE.match(text[j]):
                j += 1
            run = text[i:j]
            rlen = len(run)
            if rlen == 1:
                tokens.append(run)
            else:
                if rlen >= 2:
                    for k in range(rlen - 1):
                        tokens.append(run[k:k + 2])
                if rlen >= 3:
                    for k in range(rlen - 2):
                        tokens.append(run[k:k + 3])
            i = j
            continue
        # 3. Alphanumeric (decimals preserved)
        m = _ALNUM_RE.match(text, i)
        if m:
            tokens.append(m.group(0).lower())
            i = m.end()
            continue
        # 4. Whitespace / punctuation — skip
        i += 1
    return tokens


# ── Frontmatter parsing (no external YAML dependency) ───────────────────────


def _split_frontmatter(text: str) -> tuple[str, str]:
    """Split markdown into (frontmatter_block, body). Returns ("", text) if no FM."""
    if not text.startswith("---"):
        return "", text
    end = text.find("\n---", 3)
    if end == -1:
        return "", text
    fm = text[3:end]
    body = text[end + 4:]
    return fm, body


def _parse_title(fm: str) -> str:
    m = re.search(r"^title:\s*(.+)$", fm, re.MULTILINE)
    if m:
        return m.group(1).strip().strip("\"'")
    return ""


def _parse_tags(fm: str) -> list[str]:
    """Parse the tags field from YAML frontmatter (inline flow or block list)."""
    if not fm:
        return []
    # Inline flow list: tags: [a, b, c]
    m = re.search(r"^tags:\s*\[([^\]]*)\]", fm, re.MULTILINE)
    if m:
        inner = m.group(1).strip()
        if not inner:
            return []
        return [
            t.strip().strip("\"'") for t in inner.split(",") if t.strip()
        ]
    # Block list: tags:\n  - a\n  - b
    m = re.search(r"^tags:[ \t]*\n((?:[ \t]+-[ \t].+\n?)+)", fm, re.MULTILINE)
    if m:
        items = re.findall(r"^[ \t]+-[ \t]+(.+)$", m.group(1), re.MULTILINE)
        return [t.strip().strip("\"'") for t in items if t.strip()]
    return []


# ── Passage splitting ───────────────────────────────────────────────────────

_PASSAGE_SIZE = 500
_PASSAGE_OVERLAP = 100

# Sentence terminators: Chinese full stops / exclamation / question,
# Latin .!?, and newlines. Consecutive terminators collapse to one boundary.
_SENTENCE_END_RE = re.compile(r"[。！？!?\n]+")


def _split_sentences(body: str) -> list[tuple[int, int]]:
    """Split body into (start, end) sentence spans on sentence terminators.

    The terminator is included in the span. Whitespace-only spans are skipped.
    """
    spans: list[tuple[int, int]] = []
    start = 0
    for m in _SENTENCE_END_RE.finditer(body):
        end = m.end()
        if body[start:end].strip():
            spans.append((start, end))
        start = end
    if start < len(body) and body[start:].strip():
        spans.append((start, len(body)))
    return spans


def _split_passages(
    body: str,
    size: int = _PASSAGE_SIZE,
    overlap: int = _PASSAGE_OVERLAP,
) -> list[tuple[int, int, str]]:
    """Sentence-aware passage split. Returns list of (start, end, text).

    Splits on sentence boundaries first (。！？!?\\n), then groups sentences
    into passages of approximately `size` chars. Passages overlap by
    approximately `overlap` chars (rewinding sentences to create overlap).
    Passages never start or end mid-sentence when sentences are available.

    Falls back to a fixed-window char split if the body has no sentence
    terminators (rare for raw broker PDF extractions that lost punctuation).
    """
    body = body or ""
    if not body.strip():
        return []
    n = len(body)
    if n <= size:
        return [(0, n, body)]

    sentence_spans = _split_sentences(body)

    # Fallback: no sentence boundaries in a long body — char-window split.
    if len(sentence_spans) <= 1:
        step = max(1, size - overlap)
        passages: list[tuple[int, int, str]] = []
        start = 0
        while start < n:
            end = min(start + size, n)
            chunk = body[start:end]
            if chunk.strip():
                passages.append((start, end, chunk))
            if end >= n:
                break
            start += step
        return passages

    # Sentence-aware grouping with sentence-overlap.
    passages: list[tuple[int, int, str]] = []
    i = 0
    total = len(sentence_spans)
    while i < total:
        p_start = sentence_spans[i][0]
        p_end = sentence_spans[i][1]
        j = i + 1
        while j < total and sentence_spans[j][1] - p_start <= size:
            p_end = sentence_spans[j][1]
            j += 1
        chunk = body[p_start:p_end]
        if chunk.strip():
            passages.append((p_start, p_end, chunk))
        if j >= total:
            break
        # Overlap: rewind to the latest sentence that starts at or before
        # (p_end - overlap) but is strictly after p_start (so we make progress).
        target = p_end - overlap
        next_i = j  # default: no overlap, start at next sentence
        for k in range(j - 1, i, -1):
            s_start = sentence_spans[k][0]
            if s_start > p_start and s_start <= target:
                next_i = k
                break
        if next_i <= i:
            next_i = i + 1
        i = next_i
    return passages


# ── Index ───────────────────────────────────────────────────────────────────

# Per-process cache: {topic_root_str: index_dict}
_INDEX_CACHE: dict[str, dict] = {}


def _topic_paths_for(
    topic_slug: str, project_root: str
) -> tuple[Path | None, Path | None, Path | None]:
    """Resolve (wiki_dir, raw_papers_dir, topic_wiki_root).

    Returns (None, None, None) if neither a topic wiki nor a local .wiki
    exists. Tries <project_root>/topics/<slug>/ first, then
    <project_root>/.wiki/ for local wikis.
    """
    pr = Path(project_root)
    if topic_slug:
        tw = pr / "topics" / topic_slug
        if (tw / "wiki").exists():
            return (tw / "wiki", tw / "raw" / "papers", tw)
    lw = pr / ".wiki"
    if (lw / "wiki").exists():
        return (lw / "wiki", lw / "raw" / "papers", lw)
    return (None, None, None)


def _dir_signature(*paths: Path) -> float:
    """Max mtime across the given paths and all .md files under them.

    Used as a cheap change-detector for the per-process cache.
    """
    mtimes: list[float] = []
    for p in paths:
        if p is None:
            continue
        try:
            if p.is_dir():
                mtimes.append(p.stat().st_mtime)
                for md in p.rglob("*.md"):
                    try:
                        mtimes.append(md.stat().st_mtime)
                    except OSError:
                        continue
            elif p.exists():
                mtimes.append(p.stat().st_mtime)
        except OSError:
            continue
    return max(mtimes) if mtimes else 0.0


def _iter_wiki_files(wiki_dir: Path) -> Iterable[Path]:
    """Yield .md files under wiki_dir (recursive), skipping _index.md."""
    for md in sorted(wiki_dir.rglob("*.md")):
        if md.name == "_index.md":
            continue
        yield md


def _iter_raw_paper_files(raw_papers_dir: Path) -> Iterable[Path]:
    """Yield .md files directly under raw/papers/. Skips _index.md if present.

    Only scans the top level of raw/papers/ (one file per broker report).
    """
    if not raw_papers_dir.exists():
        return
    for md in sorted(raw_papers_dir.glob("*.md")):
        if md.name == "_index.md":
            continue
        yield md


def _body_hash(body: str) -> str:
    """Stable hash of passage body for deduplication."""
    return hashlib.md5(body.strip().encode("utf-8")).hexdigest()


def _build_index(
    wiki_dir: Path,
    raw_papers_dir: Path | None,
    topic_wiki_root: Path,
) -> dict:
    """Build the passage index from wiki_dir and (if present) raw_papers_dir.

    Each passage is a "document" with three fields: title, tags, body.
    Wiki passages get source_type="wiki"; raw paper passages get
    source_type="raw" and are scored at a lower weight.

    Passages are deduplicated by body hash: byte-identical bodies (after
    strip()) keep only the first occurrence. Wiki is indexed first so wiki
    passages win over raw passages when both have the same body.
    """
    passages: list[dict] = []
    seen_bodies: set[str] = set()
    max_mtime = 0.0

    # --- Wiki passages (source_type="wiki") ---
    for md in _iter_wiki_files(wiki_dir):
        try:
            mtime = md.stat().st_mtime
            if mtime > max_mtime:
                max_mtime = mtime
            raw = md.read_text(encoding="utf-8")
        except OSError:
            continue
        fm, body = _split_frontmatter(raw)
        title = _parse_title(fm) or md.stem
        tags = _parse_tags(fm)
        body = body.strip()
        rel = md.relative_to(topic_wiki_root).as_posix()

        title_tokens = tokenize(title)
        tags_tokens: list[str] = []
        for t in tags:
            tags_tokens.extend(tokenize(t))

        for start, end, chunk in _split_passages(body):
            bh = _body_hash(chunk)
            if bh in seen_bodies:
                continue
            seen_bodies.add(bh)
            body_tokens = tokenize(chunk)
            passage_id = f"{rel}:{start}:{end}"
            passages.append({
                "passage_id": passage_id,
                "wiki_path": rel,
                "title": title,
                "body": chunk,
                "title_tokens": title_tokens,
                "tags_tokens": tags_tokens,
                "body_tokens": body_tokens,
                "source_type": "wiki",
            })

    # --- Raw paper passages (source_type="raw") ---
    if raw_papers_dir is not None and raw_papers_dir.exists():
        for md in _iter_raw_paper_files(raw_papers_dir):
            try:
                mtime = md.stat().st_mtime
                if mtime > max_mtime:
                    max_mtime = mtime
                raw = md.read_text(encoding="utf-8")
            except OSError:
                continue
            fm, body = _split_frontmatter(raw)
            title = _parse_title(fm) or md.stem
            tags = _parse_tags(fm)
            body = body.strip()
            rel = md.relative_to(topic_wiki_root).as_posix()

            title_tokens = tokenize(title)
            tags_tokens: list[str] = []
            for t in tags:
                tags_tokens.extend(tokenize(t))

            for start, end, chunk in _split_passages(body):
                bh = _body_hash(chunk)
                if bh in seen_bodies:
                    continue
                seen_bodies.add(bh)
                body_tokens = tokenize(chunk)
                passage_id = f"{rel}:{start}:{end}"
                passages.append({
                    "passage_id": passage_id,
                    "wiki_path": rel,
                    "title": title,
                    "body": chunk,
                    "title_tokens": title_tokens,
                    "tags_tokens": tags_tokens,
                    "body_tokens": body_tokens,
                    "source_type": "raw",
                })

    # Per-field corpus stats
    N = len(passages)
    df_title: dict[str, int] = {}
    df_tags: dict[str, int] = {}
    df_body: dict[str, int] = {}
    sum_len_title = 0
    sum_len_tags = 0
    sum_len_body = 0
    for p in passages:
        for t in set(p["title_tokens"]):
            df_title[t] = df_title.get(t, 0) + 1
        for t in set(p["tags_tokens"]):
            df_tags[t] = df_tags.get(t, 0) + 1
        for t in set(p["body_tokens"]):
            df_body[t] = df_body.get(t, 0) + 1
        sum_len_title += len(p["title_tokens"])
        sum_len_tags += len(p["tags_tokens"])
        sum_len_body += len(p["body_tokens"])

    return {
        "topic_root": str(topic_wiki_root),
        "signature": max_mtime,
        "passages": passages,
        "N": N,
        "avgdl_title": (sum_len_title / N) if N else 0.0,
        "avgdl_tags": (sum_len_tags / N) if N else 0.0,
        "avgdl_body": (sum_len_body / N) if N else 0.0,
        "df_title": df_title,
        "df_tags": df_tags,
        "df_body": df_body,
    }


def _get_index(topic_slug: str, project_root: str) -> dict | None:
    """Get or build the passage index, using the per-process mtime cache.

    Returns None if neither wiki/ nor raw/papers/ exists.
    """
    wiki_dir, raw_papers_dir, topic_root = _topic_paths_for(topic_slug, project_root)
    if topic_root is None or wiki_dir is None or not wiki_dir.exists():
        return None
    key = str(topic_root)
    cached = _INDEX_CACHE.get(key)
    if cached is not None:
        try:
            current_sig = _dir_signature(wiki_dir, raw_papers_dir)
        except OSError:
            return None
        if cached["signature"] == current_sig:
            return cached
    index = _build_index(wiki_dir, raw_papers_dir, topic_root)
    _INDEX_CACHE[key] = index
    return index


# ── BM25F scoring ───────────────────────────────────────────────────────────

_K1 = 1.5
_B = 0.75
_W_TITLE = 3.0
_W_TAGS = 2.0
_W_BODY = 1.0
# Raw paper passages are weighted lower than wiki passages (which are
# synthesized, deduplicated, and curated). Wiki weight is 1.0 (default).
_W_SOURCE_RAW = 0.5


def _idf(N: int, df: int) -> float:
    """BM25 IDF with +1 inside log to keep it non-negative."""
    if df <= 0:
        return 0.0
    return math.log(1.0 + (N - df + 0.5) / (df + 0.5))


def _bm25_field(
    tf: int,
    dl: float,
    avgdl: float,
    idf: float,
    k1: float = _K1,
    b: float = _B,
) -> float:
    """Standard BM25 score contribution for one term in one field."""
    if tf <= 0 or idf <= 0:
        return 0.0
    if avgdl <= 0:
        norm = 1.0
    else:
        norm = 1.0 - b + b * (dl / avgdl)
    denom = tf + k1 * norm
    if denom <= 0:
        return 0.0
    return idf * (tf * (k1 + 1.0)) / denom


def _source_weight(passage: dict) -> float:
    """Per-passage source-type weight multiplier (wiki=1.0, raw=0.5)."""
    if passage.get("source_type") == "raw":
        return _W_SOURCE_RAW
    return 1.0


def _score_passage(query_tokens: list[str], passage: dict, index: dict) -> float:
    """BM25F score: weighted sum of per-field BM25 scores over query terms.

    Multiplied by a per-passage source-type weight (wiki=1.0, raw=0.5).
    """
    N = index["N"]
    if N == 0:
        return 0.0
    avgdl_t = index["avgdl_title"]
    avgdl_g = index["avgdl_tags"]
    avgdl_b = index["avgdl_body"]
    df_t = index["df_title"]
    df_g = index["df_tags"]
    df_b = index["df_body"]

    # Passage field term frequencies
    pf_t: dict[str, int] = {}
    for t in passage["title_tokens"]:
        pf_t[t] = pf_t.get(t, 0) + 1
    pf_g: dict[str, int] = {}
    for t in passage["tags_tokens"]:
        pf_g[t] = pf_g.get(t, 0) + 1
    pf_b: dict[str, int] = {}
    for t in passage["body_tokens"]:
        pf_b[t] = pf_b.get(t, 0) + 1

    dl_t = len(passage["title_tokens"])
    dl_g = len(passage["tags_tokens"])
    dl_b = len(passage["body_tokens"])

    # Dedupe query terms (BM25 sums over unique terms, not repeated)
    seen_terms = set(query_tokens)

    score = 0.0
    for term in seen_terms:
        idf_t = _idf(N, df_t.get(term, 0))
        idf_g = _idf(N, df_g.get(term, 0))
        idf_b = _idf(N, df_b.get(term, 0))
        s_t = _bm25_field(pf_t.get(term, 0), dl_t, avgdl_t, idf_t)
        s_g = _bm25_field(pf_g.get(term, 0), dl_g, avgdl_g, idf_g)
        s_b = _bm25_field(pf_b.get(term, 0), dl_b, avgdl_b, idf_b)
        score += _W_TITLE * s_t + _W_TAGS * s_g + _W_BODY * s_b
    return score * _source_weight(passage)


# ── Public API ──────────────────────────────────────────────────────────────


def retrieve_passages(
    question: str,
    topic_slug: str,
    project_root: str,
    k: int = 5,
) -> list[dict]:
    """Retrieve top-k passages from wiki articles and raw papers for the given
    question.

    Returns list of dicts with keys:
        {wiki_path, title, body, score, passage_id, source_type}
    Returns [] when nothing matches (honest empty state).
    """
    if not question or not question.strip():
        return []
    index = _get_index(topic_slug, project_root)
    if index is None or index["N"] == 0:
        return []
    query_tokens = tokenize(question)
    if not query_tokens:
        return []

    passages = index["passages"]
    scored: list[tuple[float, dict]] = []
    for p in passages:
        s = _score_passage(query_tokens, p, index)
        if s > 0:
            scored.append((s, p))

    if not scored:
        return []

    scored.sort(key=lambda x: x[0], reverse=True)
    top_score = scored[0][0]
    # Don't return garbage: filter below max(0.5, 5% of top score)
    threshold = max(0.5, 0.05 * top_score)

    results: list[dict] = []
    for s, p in scored[:k]:
        if s < threshold:
            continue
        results.append({
            "wiki_path": p["wiki_path"],
            "title": p["title"],
            "body": p["body"],
            "score": s,
            "passage_id": p["passage_id"],
            "source_type": p.get("source_type", "wiki"),
        })
    return results
