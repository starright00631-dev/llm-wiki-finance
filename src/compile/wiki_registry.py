"""wiki_registry.py — Wiki accumulation registry ("compile once, reuse forever").

Tracks which raw sources have been compiled, generates content-based slugs
to prevent overwrites, and maintains _index.md files.

Registry file: topics/<slug>/.compiled.json

Implements the accumulation principle: a raw source is compiled exactly once.
Subsequent pipeline runs detect the cache hit via SHA256(raw) and skip the
LLM stage, loading the existing wiki article directly.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path


# ── Content hashing ────────────────────────────────────────────────────────


def compute_raw_hash(raw_path: Path) -> str:
    """SHA256 of raw file content — used for dedup and cache.

    Returns the first 16 hex chars (64-bit) — enough for collision safety
    across a topic wiki's lifetime while keeping slugs/registry keys short.
    """
    return hashlib.sha256(raw_path.read_bytes()).hexdigest()[:16]


def generate_content_slug(topic_slug: str, raw_path: Path, question: str = "") -> str:
    """Generate a content-based slug that won't collide across different PDFs.

    Format: {topic_slug}-{raw_stem_without_date}-{hash8}
    Example: company-600353-国泰海通_旭光电子-600353-a1b2c3d4

    This replaces the hardcoded ``f"{topic_slug}-target-price"`` which
    overwrote the same file every run, defeating accumulation.

    The slug is stable: the same raw file always produces the same slug
    (content hash is deterministic). Different raw files produce different
    slugs (different content hash).
    """
    stem = raw_path.stem
    # Remove leading date prefix: "2026-05-21_国泰海通_..." -> "国泰海通_..."
    stem = re.sub(r"^\d{4}-\d{2}-\d{2}[_-]", "", stem)
    # Sanitize: keep word chars, CJK, hyphens; collapse other chars to hyphens
    stem = re.sub(r"[^\w\u4e00-\u9fff\-]", "-", stem)
    stem = re.sub(r"-+", "-", stem).strip("-")
    # Truncate to 40 chars (keeps slug readable, under OS path limits)
    stem = stem[:40]
    # 8-char hash suffix for uniqueness guarantee
    raw_hash = compute_raw_hash(raw_path)[:8]
    return f"{topic_slug}-{stem}-{raw_hash}"


# ── Registry load/save ────────────────────────────────────────────────────


def _registry_path(topic_wiki: Path) -> Path:
    return topic_wiki / ".compiled.json"


def _load_registry(topic_wiki: Path) -> dict:
    p = _registry_path(topic_wiki)
    if not p.exists():
        return {"compiled_sources": {}, "last_updated": ""}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {"compiled_sources": {}, "last_updated": ""}
        data.setdefault("compiled_sources", {})
        data.setdefault("last_updated", "")
        return data
    except (json.JSONDecodeError, OSError):
        return {"compiled_sources": {}, "last_updated": ""}


def _save_registry(topic_wiki: Path, registry: dict) -> None:
    p = _registry_path(topic_wiki)
    registry["last_updated"] = datetime.now(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%S"
    )
    p.write_text(
        json.dumps(registry, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


# ── Cache check / mark ────────────────────────────────────────────────────


def is_compiled(topic_wiki: Path, raw_path: Path) -> bool:
    """Check if a raw source has already been compiled.

    Returns True if the raw file's SHA256 is a key in the registry's
    ``compiled_sources`` dict.
    """
    registry = _load_registry(topic_wiki)
    raw_hash = compute_raw_hash(raw_path)
    return raw_hash in registry.get("compiled_sources", {})


def get_compiled_wiki_path(topic_wiki: Path, raw_path: Path) -> Path | None:
    """Return the wiki article path for an already-compiled raw source.

    Returns None if not compiled or the registry entry is malformed.
    Used by the pipeline on cache hit to load the existing article.
    """
    registry = _load_registry(topic_wiki)
    raw_hash = compute_raw_hash(raw_path)
    entry = registry.get("compiled_sources", {}).get(raw_hash)
    if not isinstance(entry, dict):
        return None
    wiki_rel = entry.get("wiki_path", "")
    if not wiki_rel:
        return None
    return topic_wiki / wiki_rel


def mark_compiled(
    topic_wiki: Path,
    raw_path: Path,
    wiki_article_path: Path,
    question: str = "",
    llm_mode: str = "mock",
) -> None:
    """Mark a raw source as compiled in the registry.

    Registry format (topics/<slug>/.compiled.json)::

        {
          "compiled_sources": {
            "<raw_hash>": {
              "raw_path": "raw/papers/2026-05-21_国泰海通_旭光电子-600353.md",
              "wiki_path": "wiki/concepts/company-600353-国泰海通_旭光电子-a1b2c3d4.md",
              "compiled_at": "2026-07-04T10:30:00",
              "question": "目标价是多少？",
              "llm_mode": "mock"
            }
          },
          "last_updated": "2026-07-04T10:30:00"
        }
    """
    registry = _load_registry(topic_wiki)
    raw_hash = compute_raw_hash(raw_path)
    raw_rel = raw_path.relative_to(topic_wiki).as_posix()
    wiki_rel = wiki_article_path.relative_to(topic_wiki).as_posix()
    registry.setdefault("compiled_sources", {})[raw_hash] = {
        "raw_path": raw_rel,
        "wiki_path": wiki_rel,
        "compiled_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
        "question": question,
        "llm_mode": llm_mode,
    }
    _save_registry(topic_wiki, registry)


# ── _index.md regeneration ────────────────────────────────────────────────


def _parse_frontmatter_simple(text: str) -> dict:
    """Minimal frontmatter parser: key: value and inline [a, b] lists.

    Mirrors the audit_mechanical.parse_frontmatter logic but stays local
    to avoid a cross-package import.
    """
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end == -1:
        return {}
    block = text[3:end]
    result: dict = {}
    for line in block.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if value.startswith("[") and value.endswith("]"):
            inner = value[1:-1]
            items = [
                v.strip().strip('"').strip("'")
                for v in inner.split(",")
                if v.strip()
            ]
            result[key] = items
        elif value:
            result[key] = value.strip('"').strip("'")
    return result


def regenerate_index(topic_wiki: Path) -> None:
    """Regenerate ``_index.md`` after a new article is compiled.

    Reads all ``wiki/concepts/*.md`` files, extracts frontmatter
    (title, updated, confidence, summary), and writes ``_index.md``.

    Format follows the AGENTS.md _index.md spec.
    """
    concepts_dir = topic_wiki / "wiki" / "concepts"
    articles: list[dict] = []
    if concepts_dir.exists():
        for md_file in sorted(concepts_dir.glob("*.md")):
            if md_file.name == "_index.md":
                continue
            try:
                text = md_file.read_text(encoding="utf-8")
            except OSError:
                continue
            fm = _parse_frontmatter_simple(text)
            articles.append({
                "name": md_file.name,
                "title": fm.get("title", md_file.stem),
                "confidence": fm.get("confidence", ""),
                "updated": fm.get("updated", ""),
                "summary": fm.get("summary", ""),
                "tags": fm.get("tags", []),
            })

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    lines: list[str] = []
    lines.append("# Wiki Index")
    lines.append("")
    lines.append("> Compiled knowledge articles")
    lines.append("")
    lines.append(f"Last updated: {today}")
    lines.append("")
    lines.append("## Contents")
    lines.append("")
    if articles:
        lines.append("| File | Title | Confidence | Updated |")
        lines.append("|------|-------|------------|---------|")
        for a in articles:
            title = a["title"].replace("|", "\\|")
            lines.append(
                f"| [{a['name']}]({a['name']}) | {title} | "
                f"{a['confidence']} | {a['updated']} |"
            )
    else:
        lines.append("_(no articles yet)_")
    lines.append("")
    lines.append("## Statistics")
    lines.append("")
    lines.append(f"- Total articles: {len(articles)}")
    lines.append("")

    index_path = topic_wiki / "_index.md"
    index_path.write_text("\n".join(lines), encoding="utf-8")


def list_compiled_articles(topic_wiki: Path) -> list[dict]:
    """List all compiled wiki articles with metadata.

    Returns a list of dicts: ``{path, title, confidence, updated, summary, slug}``.
    Used by the wiki browser UI.
    """
    concepts_dir = topic_wiki / "wiki" / "concepts"
    articles: list[dict] = []
    if not concepts_dir.exists():
        return articles
    for md_file in sorted(concepts_dir.glob("*.md")):
        if md_file.name == "_index.md":
            continue
        try:
            text = md_file.read_text(encoding="utf-8")
        except OSError:
            continue
        fm = _parse_frontmatter_simple(text)
        articles.append({
            "path": str(md_file),
            "title": fm.get("title", md_file.stem),
            "confidence": fm.get("confidence", ""),
            "updated": fm.get("updated", ""),
            "summary": fm.get("summary", ""),
            "slug": md_file.stem,
        })
    return articles
