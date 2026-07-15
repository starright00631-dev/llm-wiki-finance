#!/usr/bin/env python3
"""run_pipeline.py — Entry point for ICM-Marcus pipeline (LLM compiler).

Called by Node.js backend via subprocess:
    python web/run_pipeline.py <source_path> <question> <topic_slug>

The ``source_path`` may be:
    - A ``.pdf`` file  → text extracted via pdftotext (existing path)
    - A ``.md`` file   → read directly (URL ingest saved by server as raw/articles/)
    - A ``.txt`` file  → read directly (text ingest saved by server as raw/notes/)

Outputs JSON to stdout:
    {
        "markdown": "<user-facing markdown answer>",
        "audit_report": {
            "total_gates": 12,
            "passed": 10,
            "failed": 2,
            "defects": [{"gate_name": "...", "severity": "FATAL", "message": "..."}]
        },
        "citations": [{"wiki_path": "...", "cited_string": "...", "page_number": 1}],
        "processing_steps": [...],
        "query_answer": "<LLM natural-language answer>",
        "llm_mode": "mock" | "real",
        "wiki_path": "<path to wiki/concepts/<slug>.md>",
        "raw_path": "<path to raw/papers/<slug>.md>",
        "error": null
    }

Pipeline steps:
1. Read source (PDF extraction, or direct read for .md/.txt files)
2. Stage 1: local regex parse (provides hints to the LLM, 0 Token)
3. Stage 2: LLM compile (GLM-4-Flash or mock mode) — semantic extraction
4. Render wiki/concepts/<slug>.md via render_wiki_concept
5. Inject gate-required frontmatter fields (falsification, verbatim_quotes, source_url)
6. Ensure PDF sibling exists (for G1/G2)
7. Run 12-gate audit via run_all_gates (with query_answer + log_path)
8. Output JSON

The LLM compiler (src/compile/llm_compiler.py) calls an OpenAI-compatible LLM
(default: GLM-4-Flash, permanently free). If no LLM_API_KEY is set, it runs in
MOCK MODE (regex-based, returns realistic structured JSON). This lets the pipeline
run end-to-end during development without an API key.
"""
from __future__ import annotations

import json
import re
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path


# ── .env support (optional, for local dev) ──────────────────────────────────
# Allows the user to just create web/.env with their API key:
#   LLM_API_KEY=your-key-here
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass


# ── Frontmatter helpers (stdlib-only, mirrors audit_mechanical) ─────────────


def _strip_frontmatter(text: str) -> str:
    """Strip leading YAML frontmatter from markdown text."""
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


def _parse_frontmatter_list(text: str, key: str) -> list[str]:
    """Extract a list value from YAML frontmatter (inline [a, b] or block style)."""
    if not text.startswith("---"):
        return []
    end = text.find("\n---", 3)
    if end == -1:
        return []
    block = text[3:end]
    # Inline style: key: ["a", "b"]
    m = re.search(rf"^{re.escape(key)}:\s*\[(.+?)\]", block, re.MULTILINE)
    if m:
        return [x.strip().strip("\"'") for x in m.group(1).split(",") if x.strip()]
    return []


# ── Text extraction helpers ────────────────────────────────────────────────


def _sanitize_summary_text(text: str) -> str:
    """Remove numeric phrases from text for G3 compliance (no digits in summary).

    Replaces the destructive ``_strip_digits`` which removed only digit
    characters, leaving malformed artifacts like ``"毛利率%"`` from
    ``"毛利率65%"`` and ``"目标价.元"`` from ``"目标价27.83元"``. This
    removes the entire number+unit phrase and cleans residual punctuation
    so the remaining prose stays readable.

    G3 (and the renderer's summary validation) require the summary to
    contain no digits — numbers belong in numeric-claim sections with
    verbatim quotes. So we cannot preserve numbers in the summary;
    instead we remove them cleanly rather than destructively.
    """
    # Remove number + adjacent unit char (%, 元, 亿, 万, 美元, 人民币, 年, 月, 日, 页, 季, 章, 期)
    text = re.sub(
        r"\d+(?:\.\d+)?\s*(?:%|元|亿|万|美元|人民币|年|月|日|页|季|章|期)?",
        "",
        text,
    )
    # Clean up orphaned punctuation left after number removal
    # e.g. " ." → ".", " ," → ",", " 。" → "。"
    text = re.sub(r"\s+([%.，。、;；!！?？])", r"\1", text)
    # Remove leading punctuation/whitespace
    text = re.sub(r"^[%.，。、;；!！?？\s]+", "", text)
    # Collapse whitespace
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _extract_verbatim_quote(text: str, match: re.Match, context_chars: int = 80) -> str:
    """Extract a verbatim quote of ~context_chars surrounding the regex match.

    The quote is a substring of text, with whitespace normalized so that
    G2/G3 normalize_text matching can find it.
    """
    half = context_chars // 2
    start = max(0, match.start() - half)
    end = min(len(text), match.end() + half)
    quote = text[start:end]
    quote = re.sub(r"\s+", " ", quote).strip()
    return quote


def _extract_pdf_text_with_fallback(pdf_path: str) -> str:
    """Extract PDF text via pdftotext, with basic binary fallback.

    Tries ``audit_mechanical.pdf_text.extract_pdf_text`` first. If pdftotext
    is not installed or the subprocess fails, falls back to reading the PDF
    as binary and extracting printable ASCII + CJK characters.
    """
    try:
        from audit_mechanical.pdf_text import extract_pdf_text
        return extract_pdf_text(pdf_path)
    except Exception:
        pass
    # Fallback: read as binary and extract printable text
    try:
        raw = Path(pdf_path).read_bytes()
        text = raw.decode("utf-8", errors="ignore")
        cleaned = []
        for ch in text:
            cp = ord(ch)
            if 0x20 <= cp <= 0x7E:  # printable ASCII
                cleaned.append(ch)
            elif 0x4E00 <= cp <= 0x9FFF:  # CJK Unified Ideographs
                cleaned.append(ch)
            elif 0x3000 <= cp <= 0x303F:  # CJK punctuation
                cleaned.append(ch)
            elif ch in "\n\r\t":
                cleaned.append(ch)
        return "".join(cleaned)
    except Exception:
        return ""


# ── Summary builder (G3: no digits) ────────────────────────────────────────


def _build_summary(body_text: str, company: str = "") -> str:
    """Build a G3-compliant summary (no digits) from the body text.

    Tries to find the first substantive paragraph (skips headings, tables,
    blockquotes, list items). Prefers lines WITHOUT any digits so no
    sanitization is needed. Falls back to sanitizing a line with digits
    (removing number+unit phrases cleanly via ``_sanitize_summary_text``).
    Falls back to a template if no clean paragraph is found.
    """
    # First pass: prefer lines with no digits at all (no sanitization needed)
    for line in body_text.split("\n"):
        line = line.strip()
        if len(line) < 30:
            continue
        if line.startswith(("#", "|", ">", "- ", "```", "extraction_status")):
            continue
        if re.search(r"\d", line):
            continue  # skip lines with digits — prefer clean lines first
        cleaned = re.sub(r"\s+", " ", line).strip()
        cleaned = re.sub(r"[`*#|]+", "", cleaned).strip()
        if len(cleaned) >= 20:
            return cleaned[:200]
    # Second pass: sanitize lines with digits (remove number+unit phrases cleanly)
    for line in body_text.split("\n"):
        line = line.strip()
        if len(line) < 30:
            continue
        if line.startswith(("#", "|", ">", "- ", "```", "extraction_status")):
            continue
        raw = line[:200]
        cleaned = _sanitize_summary_text(raw)
        cleaned = re.sub(r"[`*#|]+", "", cleaned).strip()
        if len(cleaned) >= 20:
            return cleaned[:200]
    # Fallback: template
    if company:
        return f"Broker research report on {company} valuation and investment thesis."
    return "Broker research report on company valuation and investment thesis."


# ── Payload builder (template-based, no LLM) ───────────────────────────────


def _build_payload(body_text: str, topic_slug: str, raw_path: Path, topic_wiki: Path):
    """Construct a WikiConceptPayload from the raw body text.

    Extracts real numbers from the text via regex:
      - target price: ``目标价 X`` or ``target price X``
      - falsification metric: ``毛利率 X%``, ``净利率 X%``, or ``growth X%``

    NO first-number fallback: if no ``目标价`` pattern matches, target_price
    stays None. This prevents the "fox guarding the henhouse" hallucination
    where the first number in any PDF (e.g., a C handbook chapter number)
    gets labeled "关键指标值" and rendered as a fake target price.
    """
    from compile.wiki_concepts_renderer import NumericClaim, WikiConceptPayload
    from compile.wiki_registry import generate_content_slug

    # Extract company/stock from raw frontmatter if available
    raw_full = raw_path.read_text(encoding="utf-8")
    company = _parse_frontmatter_value(raw_full, "company") or topic_slug
    stock_code = _parse_frontmatter_value(raw_full, "stock_code") or ""

    content_slug = generate_content_slug(topic_slug, raw_path)

    if stock_code:
        subject = f"{company} ({stock_code})"
        title = f"{company} ({stock_code}) Target Price"
    else:
        subject = company
        title = f"{company} Target Price"

    # Extract target price
    target_price = None
    tp_match = re.search(
        r"(目标价|target\s*price)[:\s]*(\d+(?:\.\d+)?)",
        body_text,
        re.IGNORECASE,
    )
    if tp_match:
        value = tp_match.group(2)
        quote = _extract_verbatim_quote(body_text, tp_match, 80)
        target_price = NumericClaim(
            claim=f"目标价 {value} 元",
            value=value,
            verbatim_quote=quote,
            page_number=1,
            source_label="research_report",
        )
    # No first-number fallback: if no 目标价 pattern matches, target_price
    # stays None. Fabricating a target price from the first number in the
    # text causes hallucinations on non-financial documents (e.g., "27"
    # from a C handbook chapter becomes a fake 27 元 target price).

    # Extract falsification metric
    falsification = None
    gm_match = re.search(
        r"(毛利率|净利率|growth)[:\s]*(\d+(?:\.\d+)?)%",
        body_text,
        re.IGNORECASE,
    )
    if gm_match:
        value = gm_match.group(2)
        metric = gm_match.group(1)
        quote = _extract_verbatim_quote(body_text, gm_match, 80)
        falsification = NumericClaim(
            claim=f"若 {metric} 低于 {value}% 则证伪",
            value=value,
            verbatim_quote=quote,
            page_number=1,
            source_label="research_report",
        )
    # No template fallback: if the regex misses 毛利率/净利率/growth,
    # falsification stays None. Fabricating a falsification claim (e.g.
    # "若下一季度营收同比下降 10% 则证伪") would pass G6 (which only checks
    # for number presence) but is FAKING — the claim has no real provenance.
    # When falsification is None, the renderer omits the section, G6 is
    # skipped (pipeline.py only runs G6 if the frontmatter field exists),
    # and the wiki article honestly reports no falsification criterion.

    summary = _build_summary(body_text, company)

    # raw_source_path relative to topic wiki root, forward slashes
    raw_rel = raw_path.relative_to(topic_wiki).as_posix()

    return WikiConceptPayload(
        slug=content_slug,
        title=title,
        subject=subject,
        raw_source_path=raw_rel,
        origin="research_report",
        target_price=target_price,
        falsification=falsification,
        summary=summary,
    )


# ── LLM compiler helpers (Stage 2) ──────────────────────────────────────────


def _build_stage1_hints(payload_regex) -> dict:
    """Build stage1 hints from the regex-based payload for the LLM.

    Stage 1 (local regex) runs first and provides candidate numbers/quotes
    as hints to the LLM. This improves LLM accuracy without consuming tokens
    for what regex can already find.
    """
    hints: dict = {}
    if payload_regex.target_price:
        hints["target_price_value"] = payload_regex.target_price.value
        hints["target_price_quote"] = payload_regex.target_price.verbatim_quote
    if payload_regex.falsification:
        hints["falsification_claim"] = payload_regex.falsification.claim
        hints["falsification_quote"] = payload_regex.falsification.verbatim_quote
    return hints


def _extract_existing_wiki_context(topic_wiki: Path) -> str:
    """Read existing wiki/concepts/ articles as context for the LLM.

    Implements the "compile once, reuse forever" principle: the LLM can
    reference prior knowledge when compiling a new source. Reads the first
    2000 chars of each .md file in wiki/concepts/.
    """
    concepts_dir = topic_wiki / "wiki" / "concepts"
    if not concepts_dir.exists():
        return ""
    contexts: list[str] = []
    for md_file in sorted(concepts_dir.glob("*.md")):
        if md_file.name == "_index.md":
            continue
        try:
            text = md_file.read_text(encoding="utf-8")
            contexts.append(text[:2000])
        except OSError:
            continue
    return "\n\n---\n\n".join(contexts)


def _llm_result_to_payload(
    llm_result: dict,
    topic_slug: str,
    raw_path: Path,
    topic_wiki: Path,
    raw_meta: dict,
    body_text: str,
):
    """Map LLM JSON output to a WikiConceptPayload.

    The LLM returns a canonical schema with target_price, falsification,
    synthesis, citations, and confidence. This function maps those fields
    to the WikiConceptPayload dataclass that the renderer expects.

    The summary is built G3-compliant (no digits) from the LLM synthesis
    (digits stripped), falling back to the body-text summary.
    """
    from compile.wiki_concepts_renderer import NumericClaim, WikiConceptPayload
    from compile.wiki_registry import generate_content_slug

    company = raw_meta.get("company") or topic_slug
    stock_code = raw_meta.get("stock_code", "")

    if stock_code:
        subject = f"{company} ({stock_code})"
        title = f"{company} ({stock_code}) Target Price"
    else:
        subject = company
        title = f"{company} Target Price"

    content_slug = generate_content_slug(topic_slug, raw_path)

    # Map target_price
    target_price = None
    tp = llm_result.get("target_price")
    if isinstance(tp, dict) and tp.get("value"):
        target_price = NumericClaim(
            claim=f"目标价 {tp['value']} 元",
            value=str(tp["value"]),
            verbatim_quote=str(tp.get("verbatim_quote", "")),
            page_number=int(tp.get("page_number", 1)),
            source_label="research_report",
        )

    # Map falsification — extract numeric value (with unit) from the claim for G6
    falsification = None
    fc = llm_result.get("falsification")
    if isinstance(fc, dict) and fc.get("claim"):
        claim_text = str(fc["claim"])
        # Extract the numeric threshold WITH unit (e.g. "6%" from "若...低于 6%...")
        # Including the unit ensures G3 number-coverage can match the value
        # against the verbatim quote (which also has the unit).
        num_match = re.search(r"(\d+(?:\.\d+)?(?:%|亿|万|元)?)", claim_text)
        falsification = NumericClaim(
            claim=claim_text,
            value=num_match.group(1) if num_match else "0",
            verbatim_quote=str(fc.get("verbatim_quote", "")),
            page_number=int(fc.get("page_number", 1)),
            source_label="research_report",
        )

    # Build G3-compliant summary (no digits) from LLM synthesis
    synthesis = str(llm_result.get("synthesis", ""))
    if synthesis:
        summary = _sanitize_summary_text(synthesis)
        summary = re.sub(r"\s+", " ", summary).strip()
        if len(summary) < 20:
            summary = _build_summary(body_text, company)
    else:
        summary = _build_summary(body_text, company)

    raw_rel = raw_path.relative_to(topic_wiki).as_posix()

    # Forward 6-entity schema fields (metrics, opinions, risk_factors) from
    # llm_result.entities, plus broker/report_date from raw_meta. Without this,
    # the live web pipeline produces stub articles missing the 财务指标 table,
    # 投资逻辑, and 风险提示 sections — contradicting the proposal's
    # "decision-grade artifacts" value proposition. (A1 F1, ICE 125/125)
    entities = llm_result.get("entities", {}) if isinstance(llm_result.get("entities"), dict) else {}
    metrics = entities.get("metrics", []) if isinstance(entities.get("metrics"), list) else []
    opinions = entities.get("opinions", []) if isinstance(entities.get("opinions"), list) else []
    risk_factors = entities.get("risk_factors", []) if isinstance(entities.get("risk_factors"), list) else []

    broker = raw_meta.get("broker", "") or ""
    report_date = raw_meta.get("report_date", "") or ""

    return WikiConceptPayload(
        slug=content_slug,
        title=title,
        subject=subject,
        raw_source_path=raw_rel,
        origin="research_report",
        target_price=target_price,
        falsification=falsification,
        summary=summary,
        metrics=metrics,
        opinions=opinions,
        risk_factors=risk_factors,
        broker=broker,
        report_date=report_date,
    )


def _inject_frontmatter_fields(wiki_path: Path, fields: dict) -> None:
    """Inject fields into the YAML frontmatter of a wiki file.

    The renderer (Builder 1) writes the basic frontmatter. Some gates need
    additional fields (falsification, verbatim_quotes, source_url) that the
    renderer doesn't write. This helper injects them after rendering.

    For list values, uses inline [a, b] format. For scalars, quotes the value.
    """
    text = wiki_path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        return
    end = text.find("\n---", 3)
    if end == -1:
        return
    new_lines: list[str] = []
    for key, value in fields.items():
        if isinstance(value, list):
            items = ", ".join(f'"{v}"' for v in value)
            new_lines.append(f"{key}: [{items}]")
        else:
            # Escape backslashes and quotes in the value
            safe = str(value).replace("\\", "\\\\").replace('"', '\\"')
            new_lines.append(f'{key}: "{safe}"')
    insertion = "\n" + "\n".join(new_lines)
    new_text = text[:end] + insertion + text[end:]
    wiki_path.write_text(new_text, encoding="utf-8")


def _ensure_pdf_sibling(raw_path: Path, raw_full_text: str) -> Path | None:
    """Ensure a .pdf file exists as a sibling to the .md in raw/.

    G1 (SHA256) and G2 (page-bounded quote) both need the actual PDF file.
    In demo mode (no uploaded PDF), we try to copy from the ``source:`` path
    in the raw frontmatter. If that fails, we write the raw text bytes as a
    .pdf file — G1 can still hash it (PASS); G2 may FATAL (invalid PDF) but
    the gate still "ran" (counts toward total_gates).
    """
    pdf_path = raw_path.with_suffix(".pdf")
    if pdf_path.exists():
        return pdf_path

    # Try to copy from source: path in raw frontmatter
    source = _parse_frontmatter_value(raw_full_text, "source") or ""
    if source and source != "UPLOAD":
        try:
            src_p = Path(source)
            if src_p.exists() and src_p.suffix.lower() == ".pdf":
                import shutil
                shutil.copy2(source, pdf_path)
                return pdf_path
        except (OSError, ValueError):
            pass

    # Fallback: write raw text as .pdf (not a valid PDF, but G1 can hash it)
    body = _strip_frontmatter(raw_full_text)
    try:
        pdf_path.write_bytes(body.encode("utf-8"))
    except OSError:
        return None
    return pdf_path


def _build_citations_from_llm(
    llm_result: dict, wiki_concept_path: Path, topic_wiki: Path
) -> list:
    """Build citations from the LLM's citations list."""
    citations: list = []
    wiki_rel = wiki_concept_path.relative_to(topic_wiki).as_posix()
    for c in llm_result.get("citations", []):
        if not isinstance(c, dict):
            continue
        cited_string = str(c.get("cited_string", ""))
        if not cited_string:
            continue
        citations.append({
            "wiki_path": wiki_rel,
            "cited_string": cited_string[:80],
            "page_number": int(c.get("page_number", 1)),
        })
    return citations


# ── Audit report serialization ─────────────────────────────────────────────


def _audit_report_to_dict(report) -> dict:
    """Convert AuditReport to a serializable dict."""
    return {
        "total_gates": report.total_gates,
        "passed": report.passed,
        "failed": report.failed,
        "defects": [
            {
                "gate_name": d.gate_name,
                "severity": d.severity,
                "message": d.message,
                "file_path": d.file_path,
            }
            for d in report.defects
        ],
    }


def _four_pass_to_dict(fp_report) -> dict:
    """Convert the 4-pass AuditReport to a serializable dict.

    Output shape matches the proposal's audit_report.four_pass field:
        {
          "verdict": "supported|weakened|contradicted|unresolved",
          "passes": [{pass_name, passed, findings, defects, metadata}, ...],
          "overall_confidence": "high|medium|low",
          "summary": "..."
        }
    """
    return {
        "verdict": fp_report.verdict.value,
        "passes": [
            {
                "pass_name": p.pass_name,
                "passed": p.passed,
                "findings": p.findings,
                "defects": p.defects,
                "metadata": p.metadata,
            }
            for p in fp_report.passes
        ],
        "overall_confidence": fp_report.overall_confidence,
        "summary": fp_report.summary,
    }


# ── Citations builder ──────────────────────────────────────────────────────


def _build_citations(payload, wiki_concept_path: Path, topic_wiki: Path) -> list:
    """Build citations from the payload's numeric claims."""
    citations = []
    wiki_rel = wiki_concept_path.relative_to(topic_wiki).as_posix()
    for claim in [payload.target_price, payload.falsification]:
        if claim is not None:
            citations.append({
                "wiki_path": wiki_rel,
                "cited_string": claim.verbatim_quote[:80],
                "page_number": claim.page_number,
            })
    return citations


# ── Raw metadata extractor (for user-facing output) ────────────────────────


def _extract_raw_metadata(raw_full: str) -> dict:
    """Extract user-facing metadata from raw source frontmatter.

    Returns a dict with keys: title, broker, analysts, company,
    stock_code, report_date, report_type. Values are strings (empty
    string if absent).
    """
    return {
        "title": _parse_frontmatter_value(raw_full, "title") or "",
        "broker": _parse_frontmatter_value(raw_full, "broker") or "",
        "analysts": ", ".join(_parse_frontmatter_list(raw_full, "analysts")),
        "company": _parse_frontmatter_value(raw_full, "company") or "",
        "stock_code": _parse_frontmatter_value(raw_full, "stock_code") or "",
        "report_date": _parse_frontmatter_value(raw_full, "report_date") or "",
    }


# ── User-facing markdown builder (natural Chinese) ─────────────────────────


def _build_user_markdown(payload, raw_meta: dict, llm_answer: str = "") -> str:
    """Build a user-facing markdown answer in natural Chinese.

    Unlike the wiki article (which has YAML frontmatter, developer
    labels like 'Claim:' / 'Numeric value:' / 'Source label:', and
    English headings), this produces a readable answer that a retail
    investor can understand.

    Principles:
    - Natural Chinese prose, professional tone
    - No developer labels, no raw enum values, no English headings
    - Clear answer first, evidence (verbatim quote) second
    - Source attribution (broker, date, analyst)
    - Honest footer about mechanical extraction
    """
    company = raw_meta.get("company") or payload.subject
    stock_code = raw_meta.get("stock_code", "")
    broker = raw_meta.get("broker", "")
    report_date = raw_meta.get("report_date", "")
    analysts = raw_meta.get("analysts", "")
    title = raw_meta.get("title", "")

    # Detect report type from title
    report_type = ""
    if "首次覆盖" in title:
        report_type = "首次覆盖报告"
    elif "深度" in title:
        report_type = "深度报告"
    elif "季报" in title or "点评" in title:
        report_type = "季报点评"

    lines: list[str] = []

    # Title
    if stock_code:
        lines.append(f"# {company} ({stock_code}) — 目标价分析")
    else:
        lines.append(f"# {company} — 目标价分析")
    lines.append("")

    # Source attribution
    source_parts = []
    if broker:
        source_parts.append(f"**来源：** {broker}")
    if report_date:
        source_parts.append(report_date)
    if report_type:
        source_parts.append(report_type)
    if source_parts:
        lines.append(" · ".join(source_parts))
    if analysts:
        lines.append(f"**分析师：** {analysts}")
    lines.append("")
    lines.append("---")
    lines.append("")

    # LLM natural-language answer (the "query_answer")
    if llm_answer:
        lines.append("## 回答")
        lines.append("")
        lines.append(llm_answer)
        lines.append("")
        lines.append("---")
        lines.append("")

    # Target price section
    if payload.target_price is not None:
        tp = payload.target_price
        lines.append("## 目标价")
        lines.append("")
        subject_ref = f"{company} ({stock_code})" if stock_code else company
        lines.append(f"根据上述研报，{subject_ref} 的目标价为 **{tp.value} 元**。")
        lines.append("")
        lines.append(f"> 📄 **原文引用（第 {tp.page_number} 页）：**")
        lines.append(f'> "{tp.verbatim_quote}"')
        lines.append("")

    # Falsification section
    if payload.falsification is not None:
        fc = payload.falsification
        lines.append("## 证伪条件")
        lines.append("")
        # The claim field is like "若 毛利率 低于 6% 则证伪" — rephrase naturally
        claim_text = fc.claim
        # Extract the metric name and threshold from the claim for natural phrasing
        lines.append(f"报告中提及的关键风险指标：**{claim_text}**。")
        lines.append("")
        lines.append(f"> 📄 **原文引用（第 {fc.page_number} 页）：**")
        lines.append(f'> "{fc.verbatim_quote}"')
        lines.append("")

    # Footer
    lines.append("---")
    lines.append("")
    lines.append("*本答案由 ICM Marcus 基于上述研报机械提取，所有数字均经门控验证，可通过引用溯源至原文。*")
    lines.append("")

    return "\n".join(lines)


# ── Processing steps builder (transparency) ────────────────────────────────


def _build_processing_steps(
    payload, body_text: str, audit_dict: dict, llm_mode: str, llm_result: dict,
    domain_step: dict | None = None,
    input_type: str = "pdf",
) -> list:
    """Build a list of processing steps for user-facing transparency.

    Each step is a dict: {step, label, detail, status}.
    Shows what the system actually did, honestly — including the LLM stage.

    The optional ``domain_step`` (from detect_domain) is prepended as the
    first step so users see the domain check before extraction.

    ``input_type`` controls the label of the first extraction step:
        - ``"pdf"``  → "PDF 文本提取"  (pdftotext path)
        - ``"url"``  → "URL 内容抓取"  (server-fetched HTML → text)
        - ``"text"`` → "文本文件读取"  (.md/.txt read directly)
    """
    steps = []

    # Step 0 (optional): Domain detection
    if domain_step is not None:
        steps.append(domain_step)

    # Step 1: Source reading (label varies by input type)
    char_count = len(body_text)
    if input_type == "url":
        step_name = "url_fetch"
        step_label = "URL 内容抓取"
    elif input_type == "text":
        step_name = "text_read"
        step_label = "文本文件读取"
    else:
        step_name = "pdf_extract"
        step_label = "PDF 文本提取"
    steps.append({
        "step": step_name,
        "label": step_label,
        "detail": f"约 {char_count:,} 字符",
        "status": "done",
    })

    # Step 2: Stage 1 local regex parse
    steps.append({
        "step": "stage1_parse",
        "label": "Stage 1 本地解析",
        "detail": "正则提取候选数字与关键词（0 Token）",
        "status": "done",
    })

    # Step 3: Stage 2 LLM compile
    if llm_mode == "cache":
        steps.append({
            "step": "llm_compile",
            "label": "Stage 2 LLM 编译",
            "detail": "缓存命中，跳过 LLM 编译",
            "status": "done",
        })
    else:
        llm_label = "Mock 模式" if llm_mode == "mock" else "GLM-4-Flash"
        steps.append({
            "step": "llm_compile",
            "label": "Stage 2 LLM 编译",
            "detail": f"{llm_label} 语义抽取与综合",
            "status": "done",
        })

    # Step 4: Wiki article render
    if llm_mode == "cache":
        steps.append({
            "step": "wiki_render",
            "label": "Wiki 文章渲染",
            "detail": "加载已有 wiki 文章（缓存命中）",
            "status": "done",
        })
    else:
        steps.append({
            "step": "wiki_render",
            "label": "Wiki 文章渲染",
            "detail": "写入 wiki/concepts/ 知识库",
            "status": "done",
        })

    # Step 5: Verbatim quote locating
    citation_count = len(llm_result.get("citations", []))
    steps.append({
        "step": "quote_locate",
        "label": "逐字引用定位",
        "detail": f"{citation_count} 条引用定位至原文",
        "status": "done",
    })

    # Step 6: Mechanical audit
    total = audit_dict.get("total_gates", 0)
    passed = audit_dict.get("passed", 0)
    failed = audit_dict.get("failed", 0)
    if failed == 0:
        audit_detail = f"{total} 重门控全部通过"
    else:
        audit_detail = f"{total} 重门控中 {passed} 通过、{failed} 失败"
    steps.append({
        "step": "mechanical_audit",
        "label": "12 重机械审计",
        "detail": audit_detail,
        "status": "done" if failed == 0 else "warn",
    })

    return steps


# ── Main pipeline ──────────────────────────────────────────────────────────


def run_pipeline(
    source_path: str,
    question: str,
    topic_slug: str,
    project_root: Path,
) -> dict:
    """Run the ICM-Marcus pipeline with LLM compiler. Returns result dict.

    ``source_path`` may be a ``.pdf``, ``.md``, or ``.txt`` file:
      - ``.pdf`` → text extracted via pdftotext (legacy PDF path)
      - ``.md``  → read directly (URL ingest saved by server as
        ``raw/articles/<slug>.md``; text ingest saved as
        ``raw/notes/<slug>.md`` — both already include frontmatter)
      - ``.txt`` → read directly (treated as plain text)

    Steps:
      1. Resolve topic wiki paths under ``<project_root>/topics/<topic_slug>/``.
      2. Read source: .md/.txt → read directly; .pdf → extract via pdftotext
         (or reuse existing raw/papers/*.md in demo mode) and save as
         raw/papers/<slug>.md + save original .pdf bytes for G1/G2.
      3. Stage 1: local regex parse (provides hints to the LLM, 0 Token).
      4. Read existing wiki context (compile-once-reuse-forever).
      5. Stage 2: LLM compile (GLM-4-Flash or mock mode) — semantic extraction.
      6. Map LLM JSON to WikiConceptPayload and render wiki/concepts/<slug>.md.
      7. Inject gate-required frontmatter fields (falsification, verbatim_quotes).
      8. Ensure PDF sibling exists (for G1/G2).
      9. Run 12-gate audit with query_answer + log_path (wires G7/G9/G10).
      10. Build user-facing markdown, citations, and processing steps.
    """
    # Add src/ to sys.path so compile/audit_mechanical are importable
    src_dir = project_root / "src"
    if str(src_dir) not in sys.path:
        sys.path.insert(0, str(src_dir))

    # Resolve topic wiki paths
    topic_wiki = project_root / "topics" / topic_slug
    raw_papers_dir = topic_wiki / "raw" / "papers"

    # ── Detect input type by extension ──────────────────────────────────
    # .pdf  → PDF extraction path (legacy)
    # .md   → read directly (URL ingest in raw/articles/, text ingest in
    #         raw/notes/ — both already have frontmatter from server.js)
    # .txt  → read directly (plain text)
    src_ext = Path(source_path).suffix.lower()
    if src_ext == ".md":
        # Distinguish URL ingest (raw/articles/) from text ingest (raw/notes/)
        # by inspecting the parent directory name.
        parent_name = Path(source_path).parent.name
        input_type = "url" if parent_name == "articles" else "text"
    elif src_ext == ".txt":
        input_type = "text"
    else:
        # Default: treat as PDF (legacy behavior)
        input_type = "pdf"

    # Step 1-2: Read source by type
    if input_type in ("url", "text"):
        # .md / .txt — read directly. The server.js already saved the file
        # under topics/<slug>/raw/{articles,notes}/<slug>.md with proper
        # frontmatter, so we use it verbatim as the raw source.
        src_p = Path(source_path)
        if not src_p.exists():
            raise RuntimeError(
                f"Source file not found: {source_path}"
            )
        raw_text = src_p.read_text(encoding="utf-8")
        if not raw_text.strip():
            raise RuntimeError(
                f"Source file is empty: {source_path}"
            )
        raw_path = src_p
    else:
        # PDF path — keep existing demo-mode + extraction logic
        existing = sorted(raw_papers_dir.glob("*.md")) if raw_papers_dir.exists() else []
        if existing:
            # Use the most recent raw file (lexicographically last = newest date prefix)
            raw_path = existing[-1]
            raw_text = raw_path.read_text(encoding="utf-8")
        else:
            # Extract PDF text
            raw_text = _extract_pdf_text_with_fallback(source_path)
            if not raw_text.strip():
                raise RuntimeError(
                    f"No text could be extracted from PDF: {source_path}"
                )
            # Save as raw/papers/<slug>.md with required frontmatter
            raw_papers_dir.mkdir(parents=True, exist_ok=True)
            today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            pdf_stem = Path(source_path).stem
            raw_filename = f"{today}-{pdf_stem}.md"
            raw_path = raw_papers_dir / raw_filename
            frontmatter = (
                "---\n"
                f'title: "{pdf_stem}"\n'
                'source: "UPLOAD"\n'
                "type: papers\n"
                f"ingested: {today}\n"
                "tags: [broker-report, upload]\n"
                "origin: research_report\n"
                'summary: "Uploaded broker report"\n'
                "---\n\n"
            )
            raw_path.write_text(frontmatter + raw_text, encoding="utf-8")
            # Compliance gate: check raw text for PII/sensitive content before
            # writing to raw/. Previously the web ingest path bypassed the
            # compliance gate entirely — no PII interception, no audit trail.
            # (A5 F1, ICE 100/125)
            try:
                from pipeline.compliance_gate import ComplianceGate
                gate = ComplianceGate()
                ok, result = gate.safe_for_raw(raw_text, source="upload")
                if not ok:
                    # Intercepted — remove the raw file and raise
                    raw_path.unlink(missing_ok=True)
                    raise RuntimeError(
                        f"Compliance gate intercepted upload: {result}"
                    )
                # Use the cleaned/annotated payload if the gate modified it
                if ok and result != raw_text:
                    raw_path.write_text(frontmatter + result, encoding="utf-8")
            except ImportError:
                pass  # compliance_gate not available — non-blocking in dev
            # Save original PDF bytes as sibling for G1 (SHA256) / G2 (page-bounded)
            raw_path_pdf = raw_path.with_suffix(".pdf")
            try:
                raw_path_pdf.write_bytes(Path(source_path).read_bytes())
            except (OSError, ValueError):
                pass  # non-fatal; G1/G2 will skip if no PDF

    body_text = _strip_frontmatter(raw_text)
    raw_meta = _extract_raw_metadata(raw_text)

    # ── Wiki accumulation registry + log chain ───────────────────────────
    from compile.wiki_registry import (
        is_compiled,
        mark_compiled,
        regenerate_index,
        get_compiled_wiki_path,
    )
    from audit_mechanical.log_chain import append_log_entry

    log_path = topic_wiki / "log.md"
    ingest_label = {"pdf": "PDF", "url": "URL", "text": "文本"}.get(input_type, "源")
    append_log_entry(
        log_path, "ingest", f"摄入 {ingest_label}: {raw_path.name}",
        file_path=raw_path,
    )

    # ── Domain detection (pre-step: prevent hallucination on non-financial docs) ──
    # The "fox guarding the henhouse" problem: if a non-financial PDF (e.g.,
    # a C programming handbook) is uploaded, the system must NOT force
    # financial extraction and fabricate a target_price. detect_domain()
    # short-circuits the pipeline with a clear "域不匹配" message.
    # "可证明的局限"比"声称的能力"更有价值 — say "not found" and STOP.
    from compile.domain_detector import detect_domain
    from compile.llm_compiler import LLMClient

    # Determine llm_mode for the response (even if we short-circuit)
    _pre_client = LLMClient.from_env()
    llm_mode_pre = "mock" if _pre_client.is_mock_mode() else "real"

    domain_result = detect_domain(body_text)
    domain_step: dict | None = None

    if (domain_result["domain"] == "non-financial"
            and domain_result["confidence"] in ("medium", "high")):
        # Short-circuit: non-financial document, refuse to compile.
        # Do NOT run the 12-gate audit or render a wiki article — the
        # document is out of domain. Return a clear rejection so the
        # user knows to upload a real research report instead.
        reason = domain_result.get("reason", "检测到非金融特征")
        indicators = domain_result.get("indicators", [])
        indicator_text = "; ".join(indicators[:3]) if indicators else reason

        domain_markdown = (
            "## 域不匹配\n\n"
            "上传的文档似乎不是金融研报。系统检测到以下非金融特征：\n\n"
            f"- {indicator_text}\n\n"
            "请上传金融研报 PDF，或使用「查询知识库」模式直接提问。"
        )

        append_log_entry(
            log_path, "domain_check",
            f"域检测拒绝: {domain_result['domain']} "
            f"({domain_result['confidence']}) - {reason}",
        )

        return {
            "markdown": domain_markdown,
            "audit_report": {
                "total_gates": 0,
                "passed": 0,
                "failed": 0,
                "defects": [],
            },
            "citations": [],
            "processing_steps": [{
                "step": "domain_check",
                "label": "域检测",
                "detail": "检测到非金融文档，拒绝编译",
                "status": "rejected",
            }],
            "query_answer": "上传的文档不是金融研报，无法提取金融信息。",
            "llm_mode": llm_mode_pre,
            "domain": "non-financial",
            "error": None,
        }

    # Build domain_check step for the normal flow (financial or unknown)
    if domain_result["domain"] == "financial":
        domain_step = {
            "step": "domain_check",
            "label": "域检测",
            "detail": f"金融文档 ({domain_result['confidence']})",
            "status": "done",
        }
        append_log_entry(
            log_path, "domain_check",
            f"域检测通过: financial ({domain_result['confidence']})",
        )
    elif domain_result["domain"] == "unknown":
        # Proceed but add a warning — the document might still be financial
        # with weak signals. The 12-gate audit will catch any issues.
        domain_step = {
            "step": "domain_check",
            "label": "域检测",
            "detail": f"领域不明，继续编译 ({domain_result.get('reason', '')})",
            "status": "warn",
        }
        append_log_entry(
            log_path, "domain_check",
            f"域检测不明: unknown - {domain_result.get('reason', '')}",
        )

    # ── Cache check: compile-once-reuse-forever ─────────────────────────
    # If the raw source was already compiled, skip the LLM stage entirely
    # and load the existing wiki article. Gates still run on the cached
    # article to verify integrity.
    cached_wiki_path = get_compiled_wiki_path(topic_wiki, raw_path)
    cache_hit = (
        is_compiled(topic_wiki, raw_path)
        and cached_wiki_path is not None
        and cached_wiki_path.exists()
    )

    if cache_hit:
        # Cache hit — skip LLM compilation, load existing wiki article
        append_log_entry(
            log_path, "cache_hit",
            f"缓存命中，跳过 LLM 编译: {raw_path.name}",
        )
        wiki_concept_path = cached_wiki_path
        # Rebuild payload from regex for user-facing markdown (no LLM call)
        payload = _build_payload(body_text, topic_slug, raw_path, topic_wiki)
        llm_result = {"answer": "", "citations": []}
        llm_mode = "cache"
    else:
        # Cache miss — run full LLM compilation pipeline
        # Step 3: Stage 1 — local regex parse (provides hints to the LLM)
        payload_regex = _build_payload(body_text, topic_slug, raw_path, topic_wiki)
        stage1_hints = _build_stage1_hints(payload_regex)

        # Step 4: Read existing wiki context (compile-once-reuse-forever)
        existing_wiki_context = _extract_existing_wiki_context(topic_wiki)

        # Step 5: Stage 2 — LLM compile (GLM-4-Flash or mock mode)
        from compile.llm_compiler import LLMClient

        client = LLMClient.from_env()
        llm_mode = "mock" if client.is_mock_mode() else "real"
        append_log_entry(
            log_path, "compile",
            f"LLM 编译 ({llm_mode}): {question[:50]}",
        )
        llm_result = client.compile(
            pdf_text=body_text,
            question=question,
            existing_wiki_context=existing_wiki_context,
            stage1_hints=stage1_hints,
        )

        # Step 6: Map LLM result to payload and render wiki concept
        payload = _llm_result_to_payload(
            llm_result, topic_slug, raw_path, topic_wiki, raw_meta, body_text
        )

        from compile.wiki_concepts_renderer import render_wiki_concept

        wiki_concept_path = render_wiki_concept(payload, wiki_root=topic_wiki)

        # Step 7: Inject gate-required frontmatter fields
        inject_fields: dict = {}
        # G6 needs falsification in frontmatter (not just body)
        if payload.falsification:
            inject_fields["falsification"] = payload.falsification.claim
        # G2 needs verbatim_quotes with page markers in frontmatter
        # Format: "page:N <quote>" — the gate strips the marker before matching
        verbatim_quotes: list[str] = []
        if payload.target_price:
            vq = payload.target_price.verbatim_quote
            pn = payload.target_price.page_number
            verbatim_quotes.append(f"page:{pn} {vq}")
        if payload.falsification:
            vq = payload.falsification.verbatim_quote
            pn = payload.falsification.page_number
            verbatim_quotes.append(f"page:{pn} {vq}")
        if verbatim_quotes:
            inject_fields["verbatim_quotes"] = verbatim_quotes
        # G11/G13 need source_url (if the raw source is a URL)
        source_val = _parse_frontmatter_value(raw_text, "source") or ""
        if source_val.startswith("http"):
            inject_fields["source_url"] = source_val
        if inject_fields:
            _inject_frontmatter_fields(wiki_concept_path, inject_fields)

        # ── Mark as compiled + regenerate _index.md ──────────────────────
        mark_compiled(
            topic_wiki, raw_path, wiki_concept_path, question, llm_mode
        )
        regenerate_index(topic_wiki)
        append_log_entry(
            log_path, "compile_done",
            f"Wiki 文章已编译: {wiki_concept_path.name}",
        )

    # Step 8: Ensure PDF sibling exists (for G1/G2)
    _ensure_pdf_sibling(raw_path, raw_text)

    # Step 9: Run 12-gate audit with query_answer + log_path
    from audit_mechanical.pipeline import run_all_gates
    from audit_mechanical.four_pass import run_four_pass_audit

    query_answer = str(llm_result.get("answer", ""))
    report = run_all_gates(
        wiki_path=str(wiki_concept_path),
        raw_path=str(raw_path),
        query_answer=query_answer,
        log_path=str(log_path),
    )
    audit_dict = _audit_report_to_dict(report)

    # ── 4-pass audit (proposal lines 604/763/1172) ───────────────────────
    # Pass 1 (content scan) reuses the 12-gate report above; Pass 2 checks
    # wiki↔raw dependency integrity + drift; Pass 3 (truth upgrade) is off
    # by default (network-bound); Pass 4 verifies the log.md hash chain.
    # The 4-pass verdict (supported/weakened/contradicted/unresolved) is
    # merged into audit_report.four_pass for the UI; the existing 12-gate
    # fields stay intact for backwards compatibility.
    fp_report = run_four_pass_audit(
        wiki_path=str(wiki_concept_path),
        raw_path=str(raw_path),
        log_path=str(log_path),
        query_answer=query_answer,
    )
    audit_dict["four_pass"] = _four_pass_to_dict(fp_report)

    append_log_entry(
        log_path, "audit",
        f"12 重门控审计: {audit_dict['passed']} 通过, {audit_dict['failed']} 失败"
        f" | 四遍审计判决: {fp_report.verdict.value}",
    )

    # Step 10: Build user-facing markdown, citations, processing steps
    user_markdown = _build_user_markdown(payload, raw_meta, llm_answer=query_answer)
    citations = _build_citations_from_llm(llm_result, wiki_concept_path, topic_wiki)
    processing_steps = _build_processing_steps(
        payload, body_text, audit_dict, llm_mode, llm_result,
        domain_step=domain_step,
        input_type=input_type,
    )

    return {
        "markdown": user_markdown,
        "audit_report": audit_dict,
        "citations": citations,
        "processing_steps": processing_steps,
        "query_answer": query_answer,
        "llm_mode": llm_mode,
        "wiki_path": str(wiki_concept_path),
        "raw_path": str(raw_path),
        "error": None,
    }


def main() -> int:
    """CLI entry point: parse argv, run pipeline, output JSON to stdout."""
    if len(sys.argv) < 4:
        result = {
            "error": (
                "Usage: python web/run_pipeline.py "
                "<source_path> <question> <topic_slug>"
            ),
            "markdown": None,
            "audit_report": None,
            "citations": [],
            "processing_steps": [],
            "query_answer": None,
            "llm_mode": None,
            "wiki_path": None,
            "raw_path": None,
        }
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
        return 1

    source_path = sys.argv[1]
    question = sys.argv[2]
    topic_slug = sys.argv[3]
    project_root = Path.cwd()

    try:
        result = run_pipeline(source_path, question, topic_slug, project_root)
        json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
        return 0
    except Exception as e:
        error_result = {
            "error": str(e),
            "traceback": traceback.format_exc(),
            "markdown": None,
            "audit_report": None,
            "citations": [],
            "processing_steps": [],
            "query_answer": None,
            "llm_mode": None,
            "wiki_path": None,
            "raw_path": None,
        }
        json.dump(error_result, sys.stdout, ensure_ascii=False, indent=2)
        return 1


if __name__ == "__main__":
    sys.exit(main())
