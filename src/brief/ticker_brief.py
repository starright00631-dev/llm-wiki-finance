"""
Single-ticker multi-broker brief.

Composes three real engines:
1. compute_consensus() — target price + rating distribution
2. run_all_gates() — 12-gate audit per (wiki, raw) pair, aggregated to per-ticker
3. run_query() — LLM synthesis with citations

Plus real-analyst enhancements:
- Financial metrics comparison across brokers (compute_metrics, if available)
- Falsification conditions summary (scanned from raw papers)
- Catalyst timeline (scanned from raw papers)
- Per-broker detail cards (rating, target price, analysts, core logic, risks, audit)

This is the ONE valuable usage: a single-ticker brief that an analyst
would actually use daily.
"""
from __future__ import annotations
import re
import sys
from pathlib import Path

# Resolve imports (project may be invoked from web/server.js subprocess or as module).
# consensus/ and audit_mechanical/ live under src/, so src/ must be on sys.path;
# run_query lives under web/, so web/ must be on sys.path too.
_THIS_DIR = Path(__file__).resolve().parent
_SRC_DIR = _THIS_DIR.parent                  # src/
_PROJECT_ROOT = _SRC_DIR.parent              # project root
for _p in (_SRC_DIR, _PROJECT_ROOT, _PROJECT_ROOT / "web"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from consensus.engine import compute_consensus, _extract_broker
from audit_mechanical.pipeline import run_all_gates
from audit_mechanical import parse_frontmatter
# Import compute_metrics with fallback — another builder is adding this.
# If it doesn't exist yet, the metrics section is skipped gracefully.
try:
    from consensus.engine import compute_metrics
except ImportError:
    compute_metrics = None
# Import run_query with fallback (matches query_pipeline's own import style)
try:
    from query_pipeline import run_query
except ImportError:
    from web.query_pipeline import run_query


def generate_ticker_brief(ticker: str, project_root: str | Path = ".") -> dict:
    """Generate a single-ticker multi-broker brief.

    Returns:
        {
            "ticker": str,
            "name": str,           # from coverage registry
            "field": str,          # from coverage registry
            "consensus": {...},    # from compute_consensus
            "audit": {
                "per_report": [...],   # one entry per broker report
                "aggregate_verdict": "supported"|"weakened"|"contradicted"|"unresolved",
                "report_count": int,
            },
            "metrics": {...}|None,     # from compute_metrics (None if unavailable)
            "falsifications": [...],   # scanned from raw papers
            "catalysts": [...],        # scanned from raw papers
            "broker_details": [...],   # per-broker detail cards
            "synthesis": {
                "question": str,
                "answer": str,      # LLM-synthesized with citations
                "articles_used": [...],
                "answer_chars": int,
            },
            "errors": [str, ...],   # any non-fatal errors
        }
    """
    project_root = Path(project_root).resolve()
    topic_slug = f"company-{ticker}"
    topic_dir = project_root / "topics" / topic_slug

    errors: list[str] = []

    # 1. Look up name + field from coverage registry
    name, field = _lookup_coverage(ticker, project_root)

    # 2. Real consensus
    try:
        consensus = compute_consensus(str(project_root), ticker)
    except Exception as e:
        consensus = {}
        errors.append(f"consensus_error: {e}")

    # 3. Real per-ticker audit (aggregate per-file audits)
    audit = _audit_ticker(ticker, topic_dir, errors)

    # 4. Financial metrics comparison (graceful skip if compute_metrics unavailable)
    metrics = None
    if compute_metrics is not None:
        try:
            metrics = compute_metrics(str(project_root), ticker)
        except Exception as e:
            errors.append(f"metrics_error: {e}")
            metrics = None

    # 5. Falsification conditions (scanned from raw papers)
    falsifications = _extract_falsifications(topic_dir)

    # 6. Catalyst timeline (scanned from raw papers)
    catalysts = _extract_catalysts(topic_dir)

    # 7. Per-broker detail cards
    broker_details = _extract_broker_details(topic_dir, consensus, audit)

    # 8. Real LLM synthesis — ask a focused question
    question = f"基于{ticker}的多份券商研报，综合分析目标价、评级、核心逻辑与风险点"
    try:
        # use_retrieval=True so BM25F picks the most relevant passages.
        # run_query expects project_root as a Path (it does project_root / "src").
        envelope = run_query(question, topic_slug, project_root, use_retrieval=True)
        synthesis = {
            "question": question,
            "answer": envelope.get("query_answer", ""),
            "articles_used": envelope.get("articles_used", []),
            "answer_chars": len(envelope.get("markdown", "") or ""),
            "llm_mode": envelope.get("llm_mode", ""),
        }
    except Exception as e:
        synthesis = {
            "question": question,
            "answer": "",
            "articles_used": [],
            "answer_chars": 0,
            "error": str(e),
        }
        errors.append(f"synthesis_error: {e}")

    return {
        "ticker": ticker,
        "name": name,
        "field": field,
        "consensus": consensus,
        "audit": audit,
        "metrics": metrics,
        "falsifications": falsifications,
        "catalysts": catalysts,
        "broker_details": broker_details,
        "synthesis": synthesis,
        "errors": errors,
    }


def _lookup_coverage(ticker: str, project_root: Path) -> tuple[str, str]:
    """Look up name + field from _coverage.json. Returns (name, field)."""
    import json
    coverage_path = project_root / "topics" / "_coverage.json"
    if not coverage_path.exists():
        return (ticker, "unknown")
    try:
        data = json.loads(coverage_path.read_text(encoding="utf-8"))
        for entry in data.get("covered_names", []):
            if entry.get("ticker") == ticker:
                return (entry.get("name", ticker), entry.get("field", "unknown"))
    except Exception:
        pass
    return (ticker, "unknown")


def _derive_verdict(report) -> str:
    """Derive a per-ticker verdict from an AuditReport.

    Prefers the new gate-name-criticality based verdict exported by
    ``src.audit_mechanical.pipeline.derive_verdict_from_report`` (G2/G7 FATAL
    defects -> "contradicted" regardless of failure count). Falls back to the
    legacy count-based mapping when that helper is unavailable (e.g. an older
    audit_mechanical build that hasn't been updated yet).

    Legacy count-based mapping (fallback only):
      total_gates == 0 -> "unresolved"  (gates couldn't run)
      failed == 0      -> "supported"   (all gates pass)
      failed in 1..2   -> "weakened"    (1-2 gates fail)
      failed >= 3      -> "contradicted" (3+ gates fail)
    """
    try:
        # Use the new gate-name-criticality based verdict (G2/G7 FATAL ->
        # "contradicted"). Matches four_pass._compute_verdict so the per-file
        # verdict stays consistent with the audit pipeline.
        from src.audit_mechanical.pipeline import derive_verdict_from_report
        return derive_verdict_from_report(report)
    except ImportError:
        # Fallback to old count-based logic when the new helper is unavailable.
        total = int(getattr(report, "total_gates", 0) or 0)
        failed = int(getattr(report, "failed", 0) or 0)
        if total == 0:
            return "unresolved"
        if failed == 0:
            return "supported"
        if failed <= 2:
            return "weakened"
        return "contradicted"


def _audit_ticker(ticker: str, topic_dir: Path, errors: list) -> dict:
    """Run 12-gate audit on each (wiki_article, broker_report) pair.

    Aggregates per-file verdicts into a per-ticker verdict:
      - any "contradicted" -> "contradicted"
      - else any "weakened" -> "weakened"
      - else all "supported" -> "supported"
      - else "unresolved"
    """
    papers_dir = topic_dir / "raw" / "papers"
    wiki_dir = topic_dir / "wiki"

    if not papers_dir.exists() or not wiki_dir.exists():
        return {
            "per_report": [],
            "aggregate_verdict": "unresolved",
            "report_count": 0,
            "note": "no papers or wiki articles",
        }

    wiki_files = list(wiki_dir.rglob("*.md"))
    paper_files = sorted(papers_dir.glob("*.md"))

    if not wiki_files or not paper_files:
        return {
            "per_report": [],
            "aggregate_verdict": "unresolved",
            "report_count": len(paper_files),
            "note": "wiki or papers empty",
        }

    per_report: list[dict] = []
    verdicts: list[str] = []

    for paper_path in paper_files:
        wiki_path = _find_matching_wiki(paper_path, wiki_files, ticker)
        if not wiki_path:
            per_report.append({
                "paper": paper_path.name,
                "wiki": None,
                "verdict": "unresolved",
                "note": "no matching wiki article",
            })
            verdicts.append("unresolved")
            continue
        try:
            report = run_all_gates(str(wiki_path), str(paper_path))
            verdict = _derive_verdict(report)
            # AuditReport has no .gates list; surface defects (gate_name + severity)
            defects_summary = [
                {
                    "gate": getattr(d, "gate_name", ""),
                    "severity": getattr(d, "severity", ""),
                    "message": getattr(d, "message", ""),
                }
                for d in (getattr(report, "defects", []) or [])
            ]
            per_report.append({
                "paper": paper_path.name,
                "wiki": str(wiki_path.relative_to(topic_dir)).replace("\\", "/"),
                "verdict": verdict,
                "total_gates": getattr(report, "total_gates", 0),
                "passed": getattr(report, "passed", 0),
                "failed": getattr(report, "failed", 0),
                "defects": defects_summary,
            })
            verdicts.append(verdict)
        except Exception as e:
            per_report.append({
                "paper": paper_path.name,
                "wiki": str(wiki_path.relative_to(topic_dir)).replace("\\", "/"),
                "verdict": "unresolved",
                "error": str(e),
            })
            verdicts.append("unresolved")
            errors.append(f"audit_error({paper_path.name}): {e}")

    if "contradicted" in verdicts:
        aggregate = "contradicted"
    elif "weakened" in verdicts:
        aggregate = "weakened"
    elif verdicts and all(v == "supported" for v in verdicts):
        aggregate = "supported"
    else:
        aggregate = "unresolved"

    return {
        "per_report": per_report,
        "aggregate_verdict": aggregate,
        "report_count": len(paper_files),
    }


def _find_matching_wiki(paper_path: Path, wiki_files: list, ticker: str) -> Path | None:
    """Find the wiki article compiled from this paper.

    Each paper should be audited against its OWN compiled wiki article, not a
    shared consensus anchor. Matching strategy (in order):

    (a) Parse ``sources:`` in the wiki article frontmatter and match the paper
        filename. This is the canonical link written by wiki_concepts_renderer.
    (b) Fall back to filename hash suffix: the wiki slug embeds the first 8
        chars of SHA256(raw_bytes) (see wiki_registry.generate_content_slug),
        so we compute the same hash for the paper and look for it in any wiki
        filename.
    (c) If still no match, return None — honest empty. Do NOT force-match to
        the target-price article (that would audit every paper against the
        same article, defeating per-report auditing).
    """
    paper_name = paper_path.name

    # (a) Match via sources: frontmatter
    for w in wiki_files:
        try:
            content = w.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        fm = parse_frontmatter(content)
        sources = fm.get("sources", [])
        if isinstance(sources, str):
            sources = [sources]
        if not isinstance(sources, list):
            continue
        for src in sources:
            if not isinstance(src, str):
                continue
            # sources: entries are wiki-relative paths like
            # "raw/papers/2026-05-21_国泰海通_旭光电子-600353.md"
            if src.endswith(paper_name) or src == paper_name:
                return w

    # (b) Fall back to filename hash suffix (first 8 chars of sha256(raw_bytes))
    try:
        import hashlib
        raw_hash8 = hashlib.sha256(paper_path.read_bytes()).hexdigest()[:8]
    except OSError:
        raw_hash8 = ""
    if raw_hash8:
        for w in wiki_files:
            # wiki slug format: {topic}-{stem}-{hash8}.md — match the hash as a
            # trailing token before .md so short hashes don't collide mid-slug
            stem = w.stem
            if stem.endswith("-" + raw_hash8) or stem.endswith("_" + raw_hash8):
                return w

    # (c) No match — honest empty
    return None


# ---------------------------------------------------------------------------
# Section extraction helpers (for falsifications, catalysts, broker details)
# ---------------------------------------------------------------------------

def _extract_section_body(text: str, heading_patterns: list[str]) -> str:
    """Extract the body of a markdown section whose heading matches any pattern.

    Searches for a heading (## / ### / ####) whose title contains any of the
    given patterns (case-insensitive). Returns the body text up to the next
    heading of the same or higher level, or end of document.
    """
    lines = text.split("\n")
    in_section = False
    section_level = 0
    body_lines: list[str] = []

    for line in lines:
        heading_match = re.match(r"^(#{1,6})\s+(.+)$", line)
        if heading_match:
            level = len(heading_match.group(1))
            title = heading_match.group(2).strip()

            if in_section:
                # End of section: same or higher level heading
                if level <= section_level:
                    break
                # Otherwise it's a sub-heading, include in body
                body_lines.append(line)
            else:
                # Check if this matches our patterns
                for pat in heading_patterns:
                    if pat.lower() in title.lower():
                        in_section = True
                        section_level = level
                        break
        elif in_section:
            body_lines.append(line)

    return "\n".join(body_lines)


# ---------------------------------------------------------------------------
# Falsification conditions extraction (FIX 2)
# ---------------------------------------------------------------------------

# Threshold patterns: percentages, currency amounts, multipliers, signed deltas
_THRESHOLD_RE = re.compile(
    r"(\d+(?:\.\d+)?%|"                          # 25%, 5.20%
    r"\d+(?:\.\d+)?(?:万亿|亿元|百万|万元|元)|"   # 3.7亿元, 4万亿
    r"\d+(?:\.\d+)?x|"                           # 38x
    r"[+-]\d+(?:\.\d+)?%?)"                      # +51%, -10%
)

# Falsification item: matches "1. **Risk** — falsification: description" or
# "- Risk — falsification: description"
_FALSIFICATION_ITEM_RE = re.compile(
    r"(?:^|\n)\s*(?:\d+\.\s*|[-*]\s*)"             # list marker
    r"\*?\*?(.+?)\*?\*?\s*"                        # risk name (possibly bold)
    r"(?:—|:|-)\s*"                                # separator
    r"(?:\*\*)?"                                    # possible bold start
    r"(?:falsification(?:\s+trigger)?\s*[:：]\s*)"  # falsification keyword
    r"(.+?)"                                        # description
    r"(?=\n\s*(?:\d+\.\s*|[-*]\s*)|\n#|\Z)",       # until next item/heading/EOF
    re.DOTALL,
)


def _extract_falsifications(topic_dir: Path) -> list[dict]:
    """Extract falsification conditions from raw papers.

    Returns a list of {broker, condition, threshold, quote} dicts.
    Scans for "Risk factors" / "风险提示" sections and looks for
    "falsification" / "证伪" / "若.*低于" patterns.
    """
    papers_dir = topic_dir / "raw" / "papers"
    if not papers_dir.exists():
        return []

    results: list[dict] = []

    for paper in sorted(papers_dir.glob("*.md")):
        try:
            text = paper.read_text(encoding="utf-8")
        except OSError:
            continue

        broker = _extract_broker(text)

        # Find the risk section
        risk_section = _extract_section_body(
            text,
            ["Risk factors", "风险提示", "风险因素", "风险"],
        )
        if not risk_section:
            continue

        # Try structured extraction: items with "falsification" keyword
        items = _FALSIFICATION_ITEM_RE.findall(risk_section)

        if items:
            for risk_name, desc in items:
                risk_name = risk_name.strip().strip("*").strip()
                desc = desc.strip()
                desc_first_line = desc.split("\n")[0].strip()

                # Extract threshold (first quantified value found)
                threshold_match = _THRESHOLD_RE.search(desc_first_line)
                threshold = threshold_match.group(1) if threshold_match else "未量化"

                # Build verbatim quote (truncate long descriptions)
                quote = desc_first_line[:120]
                if len(desc_first_line) > 120:
                    quote += "..."

                results.append({
                    "broker": broker,
                    "condition": risk_name,
                    "threshold": threshold,
                    "quote": quote,
                })
        else:
            # Fallback: look for "证伪" / "若.*低于" / "若.*下降" patterns
            for line in risk_section.split("\n"):
                line = line.strip()
                if not line:
                    continue
                if re.search(r"证伪|若.*低于|若.*下降|若.*不及", line):
                    # Clean the line
                    clean = re.sub(r"^\d+\.\s*|^[-*]\s*", "", line).strip()
                    clean = clean.strip("*").strip()

                    threshold_match = _THRESHOLD_RE.search(clean)
                    threshold = threshold_match.group(1) if threshold_match else "未量化"

                    quote = clean[:120]
                    if len(clean) > 120:
                        quote += "..."

                    # Extract a condition name (first clause before separator)
                    condition = clean.split("—")[0].split(":")[0].split("：")[0].strip()
                    if len(condition) > 40:
                        condition = condition[:40] + "..."

                    results.append({
                        "broker": broker,
                        "condition": condition,
                        "threshold": threshold,
                        "quote": quote,
                    })

    return results


# ---------------------------------------------------------------------------
# Catalyst extraction (FIX 3)
# ---------------------------------------------------------------------------

# Timing patterns inside parentheses: (present), (2025), (2025年2月推出), (forward)
_CATALYST_TIMING_RE = re.compile(
    r"\(("
    r"present|past|forward|ongoing|undated|进行中|未明确|"
    r"\d{4}年?(?:\d{1,2}月?)?(?:H[12])?(?:[上下]半年)?[^)]*"
    r")\)",
    re.IGNORECASE,
)


def _extract_catalysts(topic_dir: Path) -> list[dict]:
    """Extract catalyst events from raw papers.

    Returns a list of {event, timing, broker, quote} dicts.
    Scans for "Catalyst list" / "催化剂" sections.
    """
    papers_dir = topic_dir / "raw" / "papers"
    if not papers_dir.exists():
        return []

    results: list[dict] = []

    for paper in sorted(papers_dir.glob("*.md")):
        try:
            text = paper.read_text(encoding="utf-8")
        except OSError:
            continue

        broker = _extract_broker(text)

        # Find catalyst section
        catalyst_section = _extract_section_body(
            text,
            ["Catalyst list", "Catalyst", "催化剂", "催化"],
        )
        if not catalyst_section:
            continue

        for line in catalyst_section.split("\n"):
            line = line.strip()
            if not line or not (line.startswith("-") or line.startswith("*")):
                continue

            content = line.lstrip("-* ").strip()
            if not content or content.lower().startswith("note:"):
                continue

            # Extract category from bold prefix
            category = ""
            cat_match = re.match(r"\*\*(.+?)\*\*\s*[:：]", content)
            if cat_match:
                category = cat_match.group(1).strip()
                content = content[cat_match.end():].strip()
            else:
                cat_match = re.match(r"([^:：]{2,30})\s*[:：]\s*", content)
                if cat_match:
                    category = cat_match.group(1).strip()
                    content = content[cat_match.end():].strip()

            # Split by ; to get individual events
            events = re.split(r"[;；]", content)
            for event in events:
                event = event.strip()
                if not event or len(event) < 3:
                    continue

                # Extract timing marker from parentheses
                timing = "未明确"
                timing_match = _CATALYST_TIMING_RE.search(event)
                if timing_match:
                    timing = timing_match.group(1).strip()
                    event = event[:timing_match.start()] + event[timing_match.end():]
                    event = event.strip().rstrip("-— ")

                # Look for trailing "— forward, ..." pattern
                tail_match = re.search(
                    r"[—-]\s*(forward|undated|past|present|ongoing|进行中).*$",
                    event,
                    re.IGNORECASE,
                )
                if tail_match:
                    if timing == "未明确":
                        timing = tail_match.group(1).strip()
                    event = event[:tail_match.start()].strip()

                if not event:
                    continue
                if len(event) > 80:
                    event = event[:80] + "..."

                quote = (category + ": " if category else "") + event
                if len(quote) > 120:
                    quote = quote[:120] + "..."

                results.append({
                    "event": event,
                    "timing": timing,
                    "broker": broker,
                    "quote": quote,
                })

    return results


# ---------------------------------------------------------------------------
# Per-broker detail cards (FIX 5)
# ---------------------------------------------------------------------------

def _summarize_bullets(section_text: str, max_items: int = 3, max_len: int = 200) -> str:
    """Extract bullet points from a section and join into a short summary."""
    if not section_text:
        return ""

    bullets: list[str] = []
    for line in section_text.split("\n"):
        stripped = line.strip()
        if not stripped:
            continue
        # Match bullet points: "- ", "* ", or numbered "1. "
        if re.match(r"^[-*]\s+", stripped) or re.match(r"^\d+\.\s+", stripped):
            clean = re.sub(r"^[-*]\s+", "", stripped)
            clean = re.sub(r"^\d+\.\s+", "", clean)
            clean = clean.strip()
            if clean:
                bullets.append(clean)

    if not bullets:
        # No bullets found; take first non-empty, non-heading line
        for line in section_text.split("\n"):
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                bullets.append(stripped)
                break

    summary = " | ".join(bullets[:max_items])
    if len(summary) > max_len:
        summary = summary[:max_len] + "..."
    return summary


def _extract_broker_details(topic_dir: Path, consensus: dict, audit: dict) -> list[dict]:
    """Extract per-broker detail card data from raw papers + consensus + audit.

    Returns a list of dicts with: broker, date, analysts, rating, target_price,
    core_logic, risks, audit, paper.
    """
    papers_dir = topic_dir / "raw" / "papers"
    if not papers_dir.exists():
        return []

    # Build lookup from consensus by_broker
    broker_consensus: dict[str, dict] = {}
    cons_tp = (consensus or {}).get("target_price", {}) or {}
    for b in cons_tp.get("by_broker", []) or []:
        broker_name = b.get("broker", "")
        if broker_name:
            broker_consensus[broker_name] = b

    # Build lookup from audit per_report by paper filename
    paper_audit: dict[str, dict] = {}
    for r in (audit or {}).get("per_report", []) or []:
        paper_name = r.get("paper", "")
        if paper_name:
            paper_audit[paper_name] = r

    details: list[dict] = []

    for paper in sorted(papers_dir.glob("*.md")):
        try:
            text = paper.read_text(encoding="utf-8")
        except OSError:
            continue

        broker = _extract_broker(text)
        fm = parse_frontmatter(text)

        # Analysts from frontmatter
        analysts = fm.get("analysts", [])
        if isinstance(analysts, str):
            analysts = [analysts]
        elif not isinstance(analysts, list):
            analysts = []

        date = fm.get("report_date", "unknown")

        # Rating + target price from consensus
        cons_data = broker_consensus.get(broker, {})
        rating = cons_data.get("rating", "未明确")

        tp_low = cons_data.get("target_price_low")
        tp_high = cons_data.get("target_price_high")
        if tp_low is not None and tp_high is not None and tp_low != tp_high:
            tp_str = f"¥{tp_low} - ¥{tp_high}"
        elif tp_low is not None:
            tp_str = f"¥{tp_low}"
        else:
            tp_str = "未明确"

        # Audit result
        audit_data = paper_audit.get(paper.name, {})
        total_gates = audit_data.get("total_gates", 0)
        passed = audit_data.get("passed", 0)
        verdict = audit_data.get("verdict", "unresolved")
        if total_gates:
            audit_str = f"{passed}/{total_gates} 门控通过（{verdict}）"
        else:
            audit_str = "未审计"

        # Core logic from "Investment thesis" section
        core_logic_section = _extract_section_body(
            text,
            ["Investment thesis", "核心投资逻辑", "投资要点", "投资逻辑"],
        )
        core_logic = _summarize_bullets(core_logic_section, max_items=3, max_len=200)

        # Risks from "Risk factors" section
        risk_section = _extract_section_body(
            text,
            ["Risk factors", "风险提示", "风险因素"],
        )
        risks = _summarize_bullets(risk_section, max_items=3, max_len=200)

        details.append({
            "broker": broker,
            "date": date,
            "analysts": analysts,
            "rating": rating,
            "target_price": tp_str,
            "core_logic": core_logic or "未提取",
            "risks": risks or "未提取",
            "audit": audit_str,
            "paper": paper.name,
        })

    return details


# ---------------------------------------------------------------------------
# Markdown rendering
# ---------------------------------------------------------------------------

def _format_metrics_md(metrics) -> str:
    """Render financial metrics comparison as markdown tables.

    Handles the actual structure returned by ``compute_metrics`` in
    ``src/consensus/engine.py``:

        {
            "ticker": "600353",
            "metrics": {
                "revenue": [
                    {"broker": "...", "year_label": "2024E", "value": 19.94,
                     "unit": "亿元", "verbatim_quote": "...", "raw_path": "..."},
                    ...
                ],
                "net_profit": [...],
                ...
            }
        }

    Each metric renders as a separate table with broker rows × year columns.
    Falls back to the legacy dict-of-dicts shape if a metric_info is a dict
    with ``by_broker``/``data``/``brokers``/``values`` (kept for forward/back
    compatibility — not the current engine shape).
    """
    if not metrics or not isinstance(metrics, dict):
        return ""

    # Find the metrics container
    metrics_data = None
    for key in ("metrics", "by_metric", "data"):
        if key in metrics and isinstance(metrics[key], dict):
            metrics_data = metrics[key]
            break
    if metrics_data is None:
        # Maybe metrics IS the dict of metric names
        metrics_data = metrics

    if not metrics_data or not isinstance(metrics_data, dict):
        return ""

    # Detect list-of-dicts shape (the actual compute_metrics output).
    # If ANY metric value is a list, we treat the whole container as
    # list-of-dicts and skip the legacy dict-of-dicts branch.
    list_shape = any(isinstance(v, list) for v in metrics_data.values())
    if not list_shape:
        # Legacy dict-of-dicts shape — only render if at least one metric
        # has a recognized broker-data sub-key.
        has_legacy = any(
            isinstance(v, dict)
            and any(bk in v for bk in ("by_broker", "data", "brokers", "values"))
            for v in metrics_data.values()
        )
        if not has_legacy:
            return ""

    # ---- List-of-dicts path (canonical) ----
    if list_shape:
        # Map metric_name -> (unit, {broker: {year_label: value}})
        pivoted: dict[str, tuple[str, dict[str, dict[str, float]]]] = {}
        for metric_name, items in metrics_data.items():
            if not isinstance(items, list):
                continue
            unit = ""
            broker_year: dict[str, dict[str, float]] = {}
            for entry in items:
                if not isinstance(entry, dict):
                    continue
                broker = str(entry.get("broker", "未知"))
                year_label = str(entry.get("year_label", ""))
                value = entry.get("value")
                if not broker or not year_label or value is None:
                    continue
                if not unit:
                    unit = str(entry.get("unit", ""))
                try:
                    num_value = float(value)
                except (ValueError, TypeError):
                    num_value = value  # keep raw if not numeric
                broker_year.setdefault(broker, {})[year_label] = num_value
            if broker_year:
                pivoted[metric_name] = (unit, broker_year)

        if not pivoted:
            return ""

        # Collect all years across all metrics+brokers for column alignment
        all_years: set[str] = set()
        for _unit, broker_year in pivoted.values():
            for year_vals in broker_year.values():
                all_years.update(year_vals.keys())

        def _year_sort_key(y):
            m = re.match(r"(\d+)", y)
            return (int(m.group(1)) if m else 0, y)

        years = sorted(all_years, key=_year_sort_key)

        lines: list[str] = ["## 财务指标对比", ""]
        for metric_name, (unit, broker_year) in pivoted.items():
            heading = f"### {metric_name}"
            if unit:
                heading += f"（{unit}）"
            lines.append(heading)
            lines.append("")

            header = "| 券商 | " + " | ".join(years) + " |"
            sep = "|------|" + "|".join(["-------"] * len(years)) + "|"
            lines.append(header)
            lines.append(sep)

            for broker in sorted(broker_year.keys()):
                year_vals = broker_year[broker]
                row_vals = []
                for y in years:
                    v = year_vals.get(y)
                    if v is None or v == "":
                        row_vals.append("-")
                    else:
                        try:
                            row_vals.append(f"{float(v):.2f}")
                        except (ValueError, TypeError):
                            row_vals.append(str(v))
                lines.append(f"| {broker} | " + " | ".join(row_vals) + " |")

            lines.append("")

        return "\n".join(lines)

    # ---- Legacy dict-of-dicts path (fallback) ----
    all_years: set[str] = set()
    for metric_info in metrics_data.values():
        if not isinstance(metric_info, dict):
            continue
        broker_data = None
        for bk in ("by_broker", "data", "brokers", "values"):
            if bk in metric_info and isinstance(metric_info[bk], dict):
                broker_data = metric_info[bk]
                break
        if not broker_data:
            continue
        for year_vals in broker_data.values():
            if isinstance(year_vals, dict):
                for y in year_vals.keys():
                    all_years.add(str(y))

    if not all_years:
        return ""

    def _year_sort_key(y):
        m = re.match(r"(\d+)", y)
        return (int(m.group(1)) if m else 0, y)

    years = sorted(all_years, key=_year_sort_key)

    lines = ["## 财务指标对比", ""]

    for metric_name, metric_info in metrics_data.items():
        if not isinstance(metric_info, dict):
            continue
        unit = metric_info.get("unit", "")
        broker_data = None
        for bk in ("by_broker", "data", "brokers", "values"):
            if bk in metric_info and isinstance(metric_info[bk], dict):
                broker_data = metric_info[bk]
                break
        if not broker_data:
            continue

        heading = f"### {metric_name}"
        if unit:
            heading += f"（{unit}）"
        lines.append(heading)
        lines.append("")

        header = "| 券商 | " + " | ".join(years) + " |"
        sep = "|------|" + "|".join(["-------"] * len(years)) + "|"
        lines.append(header)
        lines.append(sep)

        for broker, year_vals in broker_data.items():
            if not isinstance(year_vals, dict):
                continue
            row_vals = []
            for y in years:
                v = year_vals.get(y) or year_vals.get(str(y))
                if v is None or v == "":
                    row_vals.append("-")
                else:
                    try:
                        row_vals.append(f"{float(v):.2f}")
                    except (ValueError, TypeError):
                        row_vals.append(str(v))
            lines.append(f"| {broker} | " + " | ".join(row_vals) + " |")

        lines.append("")

    return "\n".join(lines)


def _format_brief_md(brief: dict) -> str:
    """Format the brief as markdown for display."""
    lines: list[str] = []
    lines.append(f"# {brief['name']} ({brief['ticker']})")
    lines.append(f"行业: {brief.get('field', 'unknown')}")
    lines.append("")

    # --- Consensus ---
    cons = brief.get("consensus", {}) or {}
    if cons:
        lines.append("## 共识")
        tp = cons.get("target_price") or {}
        if tp:
            mean = tp.get("mean")
            median = tp.get("median")
            high = tp.get("high")
            low = tp.get("low")
            count = tp.get("count", 0)

            def _fmt_num(v):
                if v is None:
                    return "N/A"
                try:
                    return f"{float(v):.2f}"
                except (ValueError, TypeError):
                    return str(v)

            lines.append(
                f"- 目标价: 高 {_fmt_num(high)} / "
                f"低 {_fmt_num(low)} / "
                f"均值 {_fmt_num(mean)} / "
                f"中位数 {_fmt_num(median)}"
            )
            lines.append(
                f"- 含目标价报告数: {count} / 总报告数: {cons.get('report_count', 0)}"
            )

        rating = cons.get("rating_distribution") or {}
        if rating and isinstance(rating, dict):
            lines.append("")
            lines.append("**评级分布：**")
            lines.append("")
            lines.append("| 评级 | 报告数 |")
            lines.append("|------|--------|")
            for label, count in rating.items():
                lines.append(f"| {label} | {count} |")

        # by_broker table
        by_broker = tp.get("by_broker", []) if tp else []
        if by_broker:
            lines.append("")
            lines.append("**各券商目标价与评级：**")
            lines.append("")
            lines.append("| 券商 | 日期 | 目标价 | 评级 |")
            lines.append("|------|------|--------|------|")
            for b in by_broker:
                tp_low = b.get("target_price_low")
                tp_high = b.get("target_price_high")
                if tp_low is not None and tp_high is not None and tp_low != tp_high:
                    tp_display = f"¥{tp_low} - ¥{tp_high}"
                elif tp_low is not None:
                    tp_display = f"¥{tp_low}"
                else:
                    tp_display = "未明确"
                lines.append(
                    f"| {b.get('broker', '')} | {b.get('date', '')} | "
                    f"{tp_display} | {b.get('rating', '未明确')} |"
                )
        lines.append("")

    # --- Financial metrics comparison (FIX 1) ---
    metrics = brief.get("metrics")
    if metrics:
        metrics_md = _format_metrics_md(metrics)
        if metrics_md:
            lines.append(metrics_md)
            lines.append("")

    # --- Falsification conditions (FIX 2) ---
    falsifications = brief.get("falsifications", [])
    if falsifications:
        lines.append("## 证伪条件汇总")
        lines.append("")
        lines.append("| 券商 | 证伪条件 | 阈值 | 原文引用 |")
        lines.append("|------|---------|------|---------|")
        for f in falsifications:
            quote = str(f.get("quote", "")).replace("|", "\\|").replace("\n", " ")
            condition = str(f.get("condition", "")).replace("|", "\\|")
            threshold = str(f.get("threshold", "未量化")).replace("|", "\\|")
            lines.append(
                f"| {f.get('broker', '')} | {condition} | {threshold} | \"{quote}\" |"
            )
        lines.append("")

    # --- Catalysts (FIX 3) ---
    catalysts = brief.get("catalysts", [])
    if catalysts:
        lines.append("## 催化剂")
        lines.append("")
        lines.append("| 事件 | 时间 | 券商 | 原文引用 |")
        lines.append("|------|------|------|---------|")
        for c in catalysts:
            quote = str(c.get("quote", "")).replace("|", "\\|").replace("\n", " ")
            event = str(c.get("event", "")).replace("|", "\\|")
            timing = str(c.get("timing", "未明确")).replace("|", "\\|")
            lines.append(
                f"| {event} | {timing} | {c.get('broker', '')} | \"{quote}\" |"
            )
        lines.append("")

    # --- Audit ---
    audit = brief.get("audit", {}) or {}
    if audit:
        lines.append("## 审计判决")
        lines.append(f"- 综合判决: **{audit.get('aggregate_verdict', 'unresolved')}**")
        lines.append(f"- 报告数: {audit.get('report_count', 0)}")

        per_report = audit.get("per_report", [])
        if per_report:
            lines.append("")
            lines.append("**各报告审计结果：**")
            lines.append("")
            lines.append("| 报告 | 判决 | 通过/总数 | 缺陷 |")
            lines.append("|------|------|-----------|------|")
            for r in per_report:
                verdict = r.get("verdict", "unresolved")
                total = r.get("total_gates", 0)
                passed = r.get("passed", 0)
                gate_str = f"{passed}/{total}" if total else "N/A"

                defects = r.get("defects", []) or []
                if defects:
                    defect_parts = []
                    for d in defects[:3]:
                        gate = str(d.get("gate", "")).replace("|", "\\|")
                        sev = str(d.get("severity", "")).replace("|", "\\|")
                        msg = (
                            str(d.get("message", ""))[:50]
                            .replace("|", "\\|")
                            .replace("\n", " ")
                        )
                        defect_parts.append(f"{gate}({sev}): {msg}")
                    defect_summary = "; ".join(defect_parts)
                    if len(defects) > 3:
                        defect_summary += f"; +{len(defects) - 3} more"
                else:
                    defect_summary = "无"

                paper_name = str(r.get("paper", "")).replace("|", "\\|")
                lines.append(
                    f"| {paper_name} | {verdict} | {gate_str} | {defect_summary} |"
                )
        lines.append("")

    # --- Per-broker detail cards (FIX 5) ---
    broker_details = brief.get("broker_details", [])
    if broker_details:
        lines.append("## 各券商详情")
        lines.append("")
        for d in broker_details:
            lines.append(f"### {d.get('broker', '')}（{d.get('date', 'unknown')}）")
            lines.append("")
            lines.append(f"- **评级**：{d.get('rating', '未明确')}")
            lines.append(f"- **目标价**：{d.get('target_price', '未明确')}")

            analysts = d.get("analysts", [])
            if isinstance(analysts, list):
                analysts_str = ", ".join(analysts) if analysts else "未明确"
            else:
                analysts_str = str(analysts) if analysts else "未明确"
            lines.append(f"- **分析师**：{analysts_str}")

            core_logic = str(d.get("core_logic", "未提取")).replace("\n", " ")
            lines.append(f"- **核心逻辑**：{core_logic}")

            risks = str(d.get("risks", "未提取")).replace("\n", " ")
            lines.append(f"- **风险提示**：{risks}")

            lines.append(f"- **审计结果**：{d.get('audit', '未审计')}")
            lines.append("")

    # --- Synthesis ---
    syn = brief.get("synthesis", {}) or {}
    if syn and syn.get("answer"):
        lines.append("## 综合分析")
        lines.append(syn["answer"])
        if syn.get("articles_used"):
            lines.append("")
            lines.append("### 引用文章")
            for a in syn["articles_used"]:
                lines.append(f"- {a}")
        lines.append("")

    # --- Errors ---
    errs = brief.get("errors", [])
    if errs:
        lines.append("## 错误")
        for e in errs:
            lines.append(f"- {e}")

    return "\n".join(lines)


if __name__ == "__main__":
    import argparse
    import json

    ap = argparse.ArgumentParser()
    ap.add_argument("ticker", help="Ticker code, e.g., 600353")
    ap.add_argument("--project-root", default=".")
    ap.add_argument("--format", choices=["json", "markdown"], default="json")
    args = ap.parse_args()

    brief = generate_ticker_brief(args.ticker, args.project_root)
    if args.format == "markdown":
        print(_format_brief_md(brief))
    else:
        print(json.dumps(brief, ensure_ascii=False, indent=2))
