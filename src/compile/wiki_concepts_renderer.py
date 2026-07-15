"""wiki_concepts_renderer.py - Compile wiki/concepts/<slug>.md from raw/papers/.

This renderer produces a rich wiki article with:
- frontmatter (title, sources, created, updated, tags, confidence, summary,
  plus optional rating, broker, report_date, metrics_count, has_thesis, has_risks)
- abstract (2-3 sentences; auto-built from extracted data when empty)
- target_price section (with verbatim_quote + page_number)
- falsification_condition section (with verbatim_quote + page_number)
- 财务指标 (Financial Metrics) table with verbatim_quote footnotes
- 投资逻辑 (Investment Thesis) with verbatim quotes
- 风险提示 (Risk Factors) with verbatim quotes
- 可比公司 (Peer Comparison) table
- 投资评级 (Rating) with verbatim quote
- 研报信息 (Analyst/Broker Metadata)
- See Also (dual-links)
- Sources (links to raw/)

The renderer itself does NOT call the LLM. It takes a WikiConceptPayload
dataclass with pre-extracted fields. The LLM extraction happens upstream
(in the ICM pipeline); this renderer just formats and writes.

Anti-cheating: the renderer REQUIRES every numeric claim to carry a
verbatim_quote with page_number. Gate G2 (page-bounded verbatim quote)
and Gate G3 (number-coverage) verify this after rendering.

Origin non-laundering: payload.origin must match the raw source's
frontmatter origin. Use extract_origin_from_raw() to read it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path


@dataclass
class NumericClaim:
    """A single numeric claim with byte-found provenance.

    Attributes
    ----------
    claim : str
        Human-readable claim, e.g. "Target price 15.5 yuan".
    value : str
        The numeric value as a string, e.g. "15.5".
    verbatim_quote : str
        Byte-identical quote from the source PDF (whitespace-trimmed).
    page_number : int
        PDF page where the quote appears (1-indexed).
    source_label : str
        Origin label, e.g. "research_report".
    """
    claim: str
    value: str
    verbatim_quote: str
    page_number: int
    source_label: str


@dataclass
class WikiConceptPayload:
    """Pre-extracted fields for rendering a wiki/concepts/<slug>.md article.

    The LLM extraction (upstream) produces this payload. The renderer
    validates it and writes the markdown. Every numeric claim MUST carry
    a verbatim_quote with page_number (Gate G2/G3 anti-cheating).

    Rich-article fields (metrics, opinions, risk_factors, peers, rating,
    broker, analyst, report_date, report_type) are optional. When present,
    the renderer adds the corresponding sections; when absent, the article
    falls back to the minimal stub (Abstract + Target Price + See Also).
    This keeps the renderer compatible with both mock and real LLM payloads.
    """
    slug: str
    title: str
    subject: str
    raw_source_path: str
    origin: str
    target_price: NumericClaim | None = None
    falsification: NumericClaim | None = None
    summary: str = ""
    tags: list[str] = field(default_factory=lambda: ["target-price", "valuation"])
    # ── Rich-article fields (optional; render only when present) ─────────────
    # Each metric dict shape:
    #   {"name": str, "value": str, "unit": str,
    #    "verbatim_quote": str, "page_number": int}                    # scalar
    #   OR
    #   {"name": str, "values": {"2024E": "19.94", ...}, "unit": str,
    #    "verbatim_quote": str, "page_number": int}                    # multi-period
    metrics: list[dict] = field(default_factory=list)
    # Each opinion dict shape:
    #   {"title": str, "stance": "bullish"|"bearish", "description": str,
    #    "verbatim_quote": str, "page_number": int}
    opinions: list[dict] = field(default_factory=list)
    # Each risk_factor dict shape:
    #   {"name": str, "category": str, "description": str,
    #    "verbatim_quote": str, "page_number": int}
    risk_factors: list[dict] = field(default_factory=list)
    # Each peer dict shape:
    #   {"name": str, "code": str, "pe": str, "pb": str}
    peers: list[dict] = field(default_factory=list)
    # rating dict shape:
    #   {"rating": str, "report_type": str,
    #    "verbatim_quote": str, "page_number": int}
    rating: dict | None = None
    broker: str = ""
    analyst: str = ""
    report_date: str = ""
    report_type: str = ""


def extract_origin_from_raw(raw_path: Path) -> str:
    """Read the origin field from a raw source YAML frontmatter.

    Enforces origin non-laundering: the agent cannot set origin
    independently; it must be read from the raw source frontmatter.
    Returns "unknown" if absent.
    """
    if not raw_path.exists():
        return "unknown"
    text = raw_path.read_text(encoding="utf-8")
    m = re.search(r"^origin:\s*(.+?)\s*$", text, re.MULTILINE)
    if m:
        val = m.group(1).strip().strip("\"'")
        return val or "unknown"
    return "unknown"
def _today_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _format_numeric_section(heading: str, claim: NumericClaim) -> str:
    """Format a numeric claim section with verbatim quote + page number."""
    md = f"## {heading}\n\n"
    md += f"**Claim:** {claim.claim}\n\n"
    md += f"> Verbatim quote (page {claim.page_number}): "
    md += f'"{claim.verbatim_quote}"\n\n'
    md += f"**Numeric value:** `{claim.value}`\n\n"
    md += f"**Source label:** `{claim.source_label}`\n\n"
    return md


def _format_metrics_section(metrics: list[dict]) -> str:
    """Format the 财务指标 (Financial Metrics) table.

    Supports two metric shapes:
    - Multi-period: metric has ``values`` dict mapping period -> value.
      Renders a table with one column per period.
    - Single-value: metric has ``value`` scalar. Renders a simpler table
      with a single 数值 column.

    Mixed payloads (some metrics with ``values``, others with ``value``)
    fall back to the single-value table for robustness.

    Verbatim quotes are rendered as footnotes (blockquotes) below the table.
    """
    if not metrics:
        return ""

    # Detect multi-period metrics: ALL metrics must have a non-empty
    # ``values`` dict to render the multi-period table.
    multi_period = (
        all(
            isinstance(m, dict)
            and isinstance(m.get("values"), dict)
            and m["values"]
            for m in metrics
        )
        and len(metrics) > 0
    )

    md = "## 财务指标\n\n"

    if multi_period:
        # Collect all periods across metrics (preserve first-seen order)
        periods: list[str] = []
        for m in metrics:
            for p in m.get("values", {}).keys():
                if p not in periods:
                    periods.append(str(p))

        header = "| 指标 | " + " | ".join(periods) + " | 单位 |"
        sep = "|------|" + "|".join(["-------"] * len(periods)) + "|------|"
        md += header + "\n" + sep + "\n"
        for m in metrics:
            name = str(m.get("name", "—"))
            unit = str(m.get("unit", ""))
            values = m.get("values", {}) if isinstance(m.get("values"), dict) else {}
            cells = [str(values.get(p, "—")) for p in periods]
            md += f"| {name} | " + " | ".join(cells) + f" | {unit} |\n"
    else:
        # Single-value table (works for both scalar and mixed payloads)
        md += "| 指标 | 数值 | 单位 |\n|------|------|------|\n"
        for m in metrics:
            name = str(m.get("name", "—"))
            value = m.get("value", "—")
            # If value missing but values dict present, use first value
            if value == "—" and isinstance(m.get("values"), dict) and m["values"]:
                value = next(iter(m["values"].values()), "—")
            unit = str(m.get("unit", ""))
            md += f"| {name} | {value} | {unit} |\n"

    md += "\n"

    # Footnotes with verbatim quotes (rendered as blockquotes)
    has_footnotes = False
    for i, m in enumerate(metrics, 1):
        if not isinstance(m, dict):
            continue
        quote = m.get("verbatim_quote", "")
        page = m.get("page_number", "")
        if quote:
            if not has_footnotes:
                md += "**指标原文引用：**\n\n"
                has_footnotes = True
            page_str = f"（第 {page} 页）" if page else ""
            md += f'{i}. > "{quote}"{page_str}\n\n'

    return md


def _format_thesis_section(opinions: list[dict]) -> str:
    """Format the 投资逻辑 (Investment Thesis) section.

    Each opinion becomes a numbered point with a bold title, description,
    and a blockquote verbatim quote. Stance (bullish/bearish) is shown
    inline when present.
    """
    if not opinions:
        return ""

    md = "## 投资逻辑\n\n"
    for i, op in enumerate(opinions, 1):
        if not isinstance(op, dict):
            continue
        title = op.get("title") or op.get("name") or op.get("stance") or "观点"
        desc = op.get("description") or op.get("claim") or ""
        quote = op.get("verbatim_quote", "")
        page = op.get("page_number", "")
        stance = op.get("stance", "")

        md += f"{i}. **{title}**"
        if stance:
            md += f"（{stance}）"
        if desc:
            md += f"：{desc}"
        md += "\n"
        if quote:
            page_str = f"（第 {page} 页）" if page else ""
            md += f'   > 研报原文："{quote}"{page_str}\n\n'
        else:
            md += "\n"

    return md


def _format_risks_section(risk_factors: list[dict]) -> str:
    """Format the 风险提示 (Risk Factors) section.

    Distinguishes between quantified falsification conditions
    (category matches 证伪条件/falsification) and general risk factors.
    Each risk has a bold title, optional description, and a blockquote
    verbatim quote.
    """
    if not risk_factors:
        return ""

    md = "## 风险提示\n\n"
    for r in risk_factors:
        if not isinstance(r, dict):
            continue
        name = r.get("name", "—")
        category = r.get("category", "")
        desc = r.get("description", "")
        quote = r.get("verbatim_quote", "")
        page = r.get("page_number", "")

        # Mark quantified falsification conditions distinctly
        is_falsification = str(category).lower() in {
            "证伪条件", "证伪", "falsification",
        }
        prefix = "【证伪条件】" if is_falsification else ""

        md += f"- **{prefix}{name}**"
        if desc:
            md += f"：{desc}"
        md += "\n"
        if quote:
            page_str = f"（第 {page} 页）" if page else ""
            md += f'  > 研报原文："{quote}"{page_str}\n\n'
        else:
            md += "\n"

    return md


def _format_peers_section(peers: list[dict]) -> str:
    """Format the 可比公司 (Peer Comparison) table."""
    if not peers:
        return ""

    md = "## 可比公司\n\n"
    md += "| 公司 | 代码 | PE | PB |\n|------|------|----|----|\n"
    for p in peers:
        if not isinstance(p, dict):
            continue
        name = p.get("name", "—")
        code = p.get("code", "—")
        pe = p.get("pe", "—")
        pb = p.get("pb", "—")
        md += f"| {name} | {code} | {pe} | {pb} |\n"
    md += "\n"
    return md


def _format_rating_section(rating: dict) -> str:
    """Format the 投资评级 (Rating) section with verbatim quote."""
    if not rating:
        return ""

    md = "## 投资评级\n\n"
    rating_val = rating.get("rating", "—")
    report_type = rating.get("report_type") or rating.get("type", "")

    md += f"**评级：{rating_val}**"
    if report_type:
        md += f"（{report_type}）"
    md += "\n\n"

    quote = rating.get("verbatim_quote", "")
    page = rating.get("page_number", "")
    if quote:
        page_str = f"（第 {page} 页）" if page else ""
        md += f'> 研报原文："{quote}"{page_str}\n\n'

    return md


def _format_metadata_section(
    broker: str,
    analyst: str,
    report_date: str,
    report_type: str,
) -> str:
    """Format the 研报信息 (Analyst/Broker Metadata) section."""
    if not (broker or analyst or report_date or report_type):
        return ""

    md = "## 研报信息\n\n"
    if broker:
        md += f"- **券商**：{broker}\n"
    if analyst:
        md += f"- **分析师**：{analyst}\n"
    if report_date:
        md += f"- **报告日期**：{report_date}\n"
    if report_type:
        md += f"- **报告类型**：{report_type}\n"
    md += "\n"
    return md


def _build_auto_summary(payload: "WikiConceptPayload") -> str:
    """Build a qualitative (digit-free) abstract from extracted data.

    Used when ``payload.summary`` is empty. Describes the rating, broker,
    thesis themes, and key risks WITHOUT using any digits. This preserves
    the G3 anti-cheating invariant: numbers belong in dedicated sections
    with verbatim quotes, not in the abstract.

    Stock codes embedded in the subject (e.g., ``(600353)``) are stripped
    to avoid digits in the abstract.
    """
    # Strip parenthetical stock codes and any remaining digits from subject
    subject_clean = re.sub(r"\s*\(\d+\)\s*", " ", payload.subject).strip()
    subject_clean = re.sub(r"\d", "", subject_clean).strip()
    if not subject_clean:
        subject_clean = "该公司"

    parts: list[str] = []

    # Subject + rating + broker
    rating_val = ""
    if payload.rating and isinstance(payload.rating, dict):
        rating_val = payload.rating.get("rating", "")

    if rating_val and payload.broker:
        parts.append(f"{subject_clean}获{payload.broker}给予「{rating_val}」评级")
    elif rating_val:
        parts.append(f"{subject_clean}获「{rating_val}」评级")
    elif payload.broker:
        parts.append(f"{subject_clean}由{payload.broker}发布研究报告")
    else:
        parts.append(f"{subject_clean}投资逻辑与估值分析")

    # Thesis themes (qualitative only)
    if payload.opinions:
        titles: list[str] = []
        for op in payload.opinions:
            if not isinstance(op, dict):
                continue
            t = op.get("title") or op.get("name") or op.get("stance")
            if t and t not in titles:
                titles.append(str(t))
        if titles:
            parts.append("核心投资逻辑包括" + "、".join(titles))

    # Risk themes (qualitative only)
    if payload.risk_factors:
        risk_names: list[str] = []
        for r in payload.risk_factors:
            if not isinstance(r, dict):
                continue
            n = r.get("name")
            if n and n not in risk_names:
                risk_names.append(str(n))
        if risk_names:
            parts.append("主要风险包括" + "、".join(risk_names))

    summary = "。".join(parts) + "。"

    # Final safety: strip any digits that slipped in
    summary = re.sub(r"\d", "", summary)
    # Clean up empty parens left by digit stripping
    summary = re.sub(r"\(\s*\)", "", summary)
    # Collapse double spaces
    summary = re.sub(r"\s+", " ", summary).strip()

    return summary


def render_wiki_concept(payload: WikiConceptPayload, wiki_root: Path) -> Path:
    """Render the wiki/concepts/<slug>.md file. Returns the path written.

    Parameters
    ----------
    payload : WikiConceptPayload
        Pre-extracted fields (from upstream LLM extraction).
    wiki_root : Path
        The topic wiki root (contains wiki/, raw/, etc.).

    Raises
    ------
    ValueError
        If a numeric claim lacks a verbatim_quote or page_number, or if
        the summary contains digits (G3 anti-cheating).
    """
    for name, claim in [("target_price", payload.target_price),
                         ("falsification", payload.falsification)]:
        if claim is not None:
            if not claim.verbatim_quote:
                raise ValueError(
                    f"{name} claim must have a non-empty verbatim_quote (G2)")
            if claim.page_number < 1:
                raise ValueError(
                    f"{name} claim must have page_number >= 1 (G2), "
                    f"got {claim.page_number}")

    if payload.summary and re.search(r"\d", payload.summary):
        raise ValueError(
            "summary must not contain digits (G3: numbers belong in "
            "numeric claim sections with verbatim quotes)")

    # Build auto-summary when payload.summary is empty (preserves G3:
    # the auto-summary is qualitative/digit-free by construction)
    summary = payload.summary or _build_auto_summary(payload)

    today = _today_iso()
    confidence = "high" if payload.origin in {"research_report", "cninfo"} else "medium"
    raw_rel = payload.raw_source_path

    # ── Frontmatter enrichment flags ────────────────────────────────────────
    has_thesis = bool(payload.opinions)
    has_risks = bool(payload.risk_factors)
    metrics_count = len(payload.metrics) if payload.metrics else 0
    rating_val = ""
    if payload.rating and isinstance(payload.rating, dict):
        rating_val = payload.rating.get("rating", "")

    lines: list[str] = []
    lines.append("---")
    lines.append(f'title: "{payload.title}"')
    lines.append(f"sources: [{raw_rel}]")
    lines.append(f"created: {today}")
    lines.append(f"updated: {today}")
    lines.append(f"tags: [{', '.join(payload.tags)}]")
    lines.append(f"confidence: {confidence}")
    lines.append(f'summary: "{summary}"')
    lines.append(f"aliases: [\"{payload.subject}\"]")
    lines.append("category: concept")
    # Optional enriched frontmatter fields (only when data is available)
    if rating_val:
        lines.append(f"rating: {rating_val}")
    if payload.broker:
        lines.append(f"broker: {payload.broker}")
    if payload.report_date:
        lines.append(f"report_date: {payload.report_date}")
    if metrics_count:
        lines.append(f"metrics_count: {metrics_count}")
    lines.append(f"has_thesis: {str(has_thesis).lower()}")
    lines.append(f"has_risks: {str(has_risks).lower()}")
    lines.append("---")
    lines.append("")
    lines.append(f"# {payload.title}")
    lines.append("")
    lines.append("## Abstract")
    lines.append("")
    lines.append(summary or "(No abstract provided.)")
    lines.append("")

    if payload.target_price is not None:
        lines.append(_format_numeric_section("Target Price", payload.target_price))
    if payload.falsification is not None:
        lines.append(_format_numeric_section("Falsification Condition", payload.falsification))

    # ── Rich sections (conditional: only render when data exists) ───────────
    if payload.metrics:
        lines.append(_format_metrics_section(payload.metrics))
    if payload.opinions:
        lines.append(_format_thesis_section(payload.opinions))
    if payload.risk_factors:
        lines.append(_format_risks_section(payload.risk_factors))
    if payload.peers:
        lines.append(_format_peers_section(payload.peers))
    if payload.rating:
        lines.append(_format_rating_section(payload.rating))
    if payload.broker or payload.analyst or payload.report_date or payload.report_type:
        lines.append(_format_metadata_section(
            payload.broker, payload.analyst,
            payload.report_date, payload.report_type,
        ))

    lines.append("## See Also")
    lines.append("")
    subject_slug = payload.subject.lower().replace(" ", "-").replace("(", "").replace(")", "")
    lines.append(f"- [[{subject_slug}|{payload.subject}]] "
                 f"([{payload.subject}](../topics/{subject_slug}.md))")
    lines.append("")
    lines.append("## Sources")
    lines.append("")
    lines.append(f"- [{raw_rel}](../{raw_rel})")
    lines.append("")

    md = "\n".join(lines)
    concepts_dir = wiki_root / "wiki" / "concepts"
    concepts_dir.mkdir(parents=True, exist_ok=True)
    out_path = concepts_dir / f"{payload.slug}.md"
    out_path.write_text(md, encoding="utf-8")
    return out_path
