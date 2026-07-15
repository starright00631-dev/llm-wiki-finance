"""Main compile orchestrator — transforms raw/ sources into wiki/ articles.

Extends the prototype's ingest.py (7-step hybrid flow) with:
  - Typed financial schema (6 entity types)
  - Dual-stage extraction (0-token local + cached LLM semantic)
  - Entity fusion with alias resolution
  - Volatility-based freshness grading

SERIAL COMPILE INVARIANT: only one compile run may write to wiki/ at a time.
This is enforced by a module-level threading.Lock. Parallel ingest is safe
(Builder A can write to raw/ concurrently); parallel compile is NOT (two
compilers writing to the same wiki/ article would corrupt it).

Pipeline:
  1. Survey: scan raw/ for uncompiled sources (compare against wiki/_index.md)
  2. Local parse: Stage 1 extraction (0 tokens) for each source
  3. Semantic extract: Stage 2 cached LLM extraction for each source
  4. Entity fusion: match new entities against existing wiki entities
  5. Write articles: synthesize wiki/ articles with dual-links + frontmatter
  6. Update indexes: regenerate wiki/_index.md, append to log.md
"""
from __future__ import annotations

import json
import os
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from .schema import (
    Entity, Relationship, ENTITY_TYPES, COMPANY, INDUSTRY, METRIC,
    EVENT, OPINION, RISK_FACTOR, CONFIDENCE_LEVELS, _slugify,
    load_schema, validate_entity,
)
from .dual_stage import (
    LocalExtraction, SemanticExtraction, parse_local, extract_semantic,
    LLMProvider, make_provider,
)
from .entity_fusion import (
    AliasIndex, FusionResult, load_aliases, fuse_batch,
)
from .volatility import (
    VolatilityAssessment, classify_entity, classify_source,
    compute_freshness, HOT, WARM, COLD,
)
from .minutes_output import (
    Tier1Minutes, Tier2Batch, Tier3ValuationFrame,
    render_full as render_minutes_full,
)

# ── Serial compile lock ──────────────────────────────────────────────────────
# CRITICAL: "parallel ingest safe, parallel compile unsafe."
# This lock ensures only one compile run writes to wiki/ at a time.
_compile_lock = threading.Lock()


@dataclass
class CompileReport:
    """Summary of a compile run, for logging and the orchestrator."""
    sources_surveyed: int = 0
    sources_compiled: int = 0
    sources_cached: int = 0
    entities_created: int = 0
    entities_merged: int = 0
    entities_updated: int = 0
    conflicts_flagged: int = 0
    articles_written: int = 0
    errors: list[str] = field(default_factory=list)
    elapsed_seconds: float = 0.0


# ── Compiler ─────────────────────────────────────────────────────────────────

class Compiler:
    """Main compile orchestrator. Reads raw/, writes wiki/.

    Usage:
        compiler = Compiler(wiki_root=Path("path/to/wiki"))
        report = compiler.compile(provider=groq_provider)
    """

    def __init__(self, wiki_root: Path, config_dir: Path | None = None):
        self.wiki_root = Path(wiki_root)
        self.raw_dir = self.wiki_root / "raw"
        self.wiki_dir = self.wiki_root / "wiki"
        self.config_dir = config_dir or (Path(__file__).resolve().parent.parent / "config")
        self.schema = load_schema(self.config_dir)
        self.alias_index = load_aliases(self.config_dir)
        self._lock = _compile_lock

    def compile(
        self,
        provider: LLMProvider | None = None,
        *,
        force: bool = False,
        source_filter: list[str] | None = None,
    ) -> CompileReport:
        """Run a compile pass. SERIAL — blocks if another compile is running.

        Args:
            provider: LLM provider for semantic extraction. If None, only
                      Stage 1 (local parse) runs — no LLM calls.
            force: bypass the semantic cache (re-extract all sources).
            source_filter: only compile these raw/ filenames (relative paths).

        Returns a CompileReport with counts and any errors.
        """
        report = CompileReport()
        t0 = datetime.now()

        # ACQUIRE SERIAL LOCK — blocks until no other compile is running
        if not self._lock.acquire(blocking=False):
            report.errors.append("Another compile is in progress (serial invariant). Aborting.")
            return report

        try:
            # 1. Survey: find uncompiled sources
            sources = self._survey_sources(source_filter)
            report.sources_surveyed = len(sources)
            if not sources:
                return report

            # Load existing wiki entities for fusion
            existing_entities = self._load_existing_entities()

            all_new_entities: list[Entity] = []
            all_relationships: list[Relationship] = []
            all_extractions: list[tuple[LocalExtraction, SemanticExtraction]] = []

            # 2+3. Dual-stage extraction per source
            for src_path in sources:
                local = parse_local(src_path, root=self.wiki_root)

                # Volatility classification
                vol = classify_source(local.frontmatter, local.body_text, local.headings)

                semantic = SemanticExtraction(source_file=str(src_path))
                if provider is not None:
                    try:
                        semantic = extract_semantic(
                            src_path, local, provider,
                            root=self.wiki_root, force=force,
                        )
                        if semantic.from_cache:
                            report.sources_cached += 1
                        else:
                            report.sources_compiled += 1
                    except Exception as exc:
                        report.errors.append(f"Semantic extraction failed for {src_path.name}: {exc}")
                        report.sources_compiled += 1
                else:
                    # No provider — use local entities only
                    semantic.entities = local.entities
                    report.sources_compiled += 1

                # Apply volatility tier to all entities from this source
                for ent in semantic.entities:
                    ent_vol = classify_entity(ent)
                    ent.volatility = ent_vol.tier
                    ent.fields["volatility"] = ent_vol.tier
                    if vol.source_date:
                        ent.fields["source_date"] = vol.source_date.isoformat()

                all_new_entities.extend(semantic.entities)
                all_relationships.extend(semantic.relationships)
                all_extractions.append((local, semantic))

            # 4. Entity fusion
            to_create, fusion_results = fuse_batch(
                all_new_entities, existing_entities, self.alias_index,
            )
            for fr in fusion_results:
                if fr.action == "create_new":
                    report.entities_created += 1
                elif fr.action == "merge":
                    report.entities_merged += 1
                elif fr.action == "update":
                    report.entities_updated += 1
                elif fr.action == "flag_conflict":
                    report.conflicts_flagged += 1

            # 5. Write wiki articles
            entities_to_write = list(existing_entities) + to_create
            for ent in to_create:
                self._write_entity_article(ent)
                report.articles_written += 1

            # Write/update summary articles for each source
            for local, semantic in all_extractions:
                if semantic.summary or local.body_text:
                    self._write_summary_article(local, semantic)
                    report.articles_written += 1

            # Apply conflicts to entity pages (like prototype's apply_contradictions)
            for fr in fusion_results:
                if fr.action == "flag_conflict" and fr.target:
                    self._flag_conflicts(fr)

            # 6. Update indexes and log
            self._update_index(entities_to_write, all_extractions)
            self._append_log(report)

        finally:
            self._lock.release()

        report.elapsed_seconds = (datetime.now() - t0).total_seconds()
        return report

    # ── Survey ───────────────────────────────────────────────────────────────

    def _survey_sources(self, source_filter: list[str] | None = None) -> list[Path]:
        """Find raw/ source files that haven't been compiled yet.

        A source is "uncompiled" if it doesn't appear in wiki/_index.md's
        source list. If source_filter is given, only those files are considered.
        """
        if not self.raw_dir.exists():
            return []

        # Collect all raw source files
        extensions = {".md", ".txt", ".json", ".csv"}
        sources: list[Path] = []
        for root, dirs, files in os.walk(self.raw_dir):
            # Skip .processed/ and .unknown/ subdirs
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for fname in files:
                p = Path(root) / fname
                if p.suffix.lower() in extensions:
                    if source_filter:
                        rel = str(p.relative_to(self.raw_dir))
                        if rel not in source_filter and fname not in source_filter:
                            continue
                    sources.append(p)

        # Check which are already compiled (listed in _index.md)
        compiled = self._compiled_sources()
        uncompiled = [s for s in sources if str(s.relative_to(self.wiki_root)) not in compiled]
        return uncompiled

    def _compiled_sources(self) -> set[str]:
        """Return the set of raw/ paths already listed in wiki/_index.md."""
        index_path = self.wiki_dir / "_index.md"
        if not index_path.exists():
            return set()
        try:
            content = index_path.read_text(encoding="utf-8")
        except OSError:
            return set()
        # Extract raw/ paths from the index (they appear in source columns)
        return set(re.findall(r"raw/[^\s|)]+\.md", content))

    # ── Load existing entities ───────────────────────────────────────────────

    def _load_existing_entities(self) -> list[Entity]:
        """Load existing wiki entities from wiki/entities/ and wiki/concepts/.

        Maps the prototype's page types to typed entities:
          wiki/entities/*.md  → Company entities
          wiki/concepts/*.md  → Industry / RiskFactor entities
        """
        entities: list[Entity] = []
        # Company entities
        entities_dir = self.wiki_dir / "entities"
        if entities_dir.exists():
            for p in entities_dir.glob("*.md"):
                ent = self._parse_entity_page(p, COMPANY)
                if ent:
                    entities.append(ent)
        # Concept pages → Industry or RiskFactor
        concepts_dir = self.wiki_dir / "concepts"
        if concepts_dir.exists():
            for p in concepts_dir.glob("*.md"):
                # Heuristic: if it mentions "risk", it's a risk factor
                try:
                    content = p.read_text(encoding="utf-8")
                except OSError:
                    continue
                kind = RISK_FACTOR if "risk" in p.stem.lower() else INDUSTRY
                ent = self._parse_entity_page(p, kind)
                if ent:
                    entities.append(ent)
        return entities

    def _parse_entity_page(self, path: Path, kind: str) -> Entity | None:
        """Parse an existing wiki entity page back into an Entity."""
        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            return None
        # Extract title from first heading
        title_match = re.match(r"^#\s+(.+)$", content, re.MULTILINE)
        name = title_match.group(1).strip() if title_match else path.stem
        # Extract ticker from title (e.g. "Alphabet Inc. (GOOGL)")
        ticker_match = re.search(r"\(([A-Z.]+)\)", name)
        fields: dict[str, Any] = {}
        aliases: list[str] = []
        if ticker_match:
            fields["ticker"] = ticker_match.group(1)
            aliases.append(ticker_match.group(1))
            name = re.sub(r"\s*\([A-Z.]+\)\s*", "", name).strip()
        # Extract "Last updated" date
        date_match = re.search(r"Last updated:\s*(\d{4}-\d{2}-\d{2})", content)
        if date_match:
            fields["updated"] = date_match.group(1)
        return Entity(
            kind=kind, name=name, fields=fields, aliases=aliases,
            sources=[str(path.relative_to(self.wiki_root))],
        )

    # ── Write articles ───────────────────────────────────────────────────────

    def _write_entity_article(self, entity: Entity) -> Path:
        """Write a wiki article for an entity.

        Maps entity kind to wiki/ subdirectory:
          company    → wiki/entities/{slug}.md
          industry   → wiki/concepts/{slug}.md
          risk_factor → wiki/concepts/{slug}.md
          metric     → (inline in entity pages, not separate articles)
          event      → wiki/summaries/{slug}.md
          opinion    → (inline in entity/event pages)
        """
        slug = entity.slug
        date_str = datetime.now().strftime("%Y-%m-%d")

        if entity.kind == COMPANY:
            out_dir = self.wiki_dir / "entities"
        elif entity.kind in (INDUSTRY, RISK_FACTOR):
            out_dir = self.wiki_dir / "concepts"
        elif entity.kind == EVENT:
            out_dir = self.wiki_dir / "summaries"
        else:
            # Metrics and opinions are inline — don't write separate articles
            return Path("")

        out_dir.mkdir(parents=True, exist_ok=True)
        filepath = out_dir / f"{slug}.md"

        md = self._render_entity_article(entity, date_str)
        filepath.write_text(md, encoding="utf-8")
        return filepath

    def _render_entity_article(self, entity: Entity, date_str: str) -> str:
        """Render an entity as a wiki article with frontmatter + dual-links.

        Follows the prototype's entity page format (Overview, Financial Timeline,
        Risk Profile, etc.) but with typed frontmatter per INTEGRATION_CONTRACT_B.
        """
        fm = entity.to_frontmatter()
        fm["created"] = fm.get("created") or date_str
        fm["updated"] = date_str

        # Build frontmatter YAML
        fm_lines = ["---"]
        for key, val in fm.items():
            if isinstance(val, list):
                fm_lines.append(f"{key}: [{', '.join(str(v) for v in val)}]")
            else:
                fm_lines.append(f"{key}: {val}")
        fm_lines.append("---\n")

        # Title
        title = entity.name
        ticker = entity.fields.get("ticker")
        if ticker:
            title = f"{entity.name} ({ticker})"
        md = f"# {title}\n\n"
        md += f"> Last updated: {date_str} | Sources: {len(entity.sources)} | Volatility: {entity.volatility}\n\n---\n\n"

        # Overview
        md += "## Overview\n\n"
        desc = entity.fields.get("description") or entity.fields.get("overview_update") or ""
        if desc:
            md += f"{desc}\n\n"
        else:
            sector = entity.fields.get("sector", "")
            industry = entity.fields.get("industry", "")
            if sector or industry:
                md += f"{entity.name} operates in the {industry or sector} sector.\n\n"

        # Type-specific sections
        if entity.kind == COMPANY:
            md += self._render_company_sections(entity)
        elif entity.kind == INDUSTRY:
            md += self._render_industry_sections(entity)
        elif entity.kind == RISK_FACTOR:
            md += self._render_risk_sections(entity)
        elif entity.kind == EVENT:
            md += self._render_event_sections(entity)

        # Sources
        md += "\n## Sources\n\n"
        for src in entity.sources:
            md += f"- [{src}]({src})\n"

        return "".join(fm_lines) + md

    def _render_company_sections(self, entity: Entity) -> str:
        """Render company-specific sections (Financial Timeline, Risk Profile, etc.)."""
        md = ""
        # Financial Timeline
        md += "## Financial Timeline\n\n"
        md += "| Quarter | Revenue | Growth | Margin | Tone | Source |\n"
        md += "|---------|---------|--------|--------|------|--------|\n"
        quarter = entity.fields.get("quarter", "—")
        revenue = entity.fields.get("revenue", "—")
        growth = entity.fields.get("revenue_growth", "—")
        margin = entity.fields.get("gross_margin", "—")
        tone = entity.fields.get("tone", "—")
        if revenue != "—" or quarter != "—":
            md += f"| {quarter} | {revenue} | {growth} | {margin} | {tone} | — |\n"
        md += "\n"

        # Risk Profile
        risks = entity.fields.get("risks", [])
        if risks:
            md += "## Risk Profile\n\n"
            for r in risks:
                md += f"- {r}\n"
            md += "\n"

        # Competitive Position
        competitors = entity.fields.get("competitors", [])
        if competitors:
            md += "## Competitive Position\n\n"
            md += "**Competitors:** " + ", ".join(
                f"[[entities/{_slugify(c)}|{c}]] ([{c}](../entities/{_slugify(c)}.md))" for c in competitors
            ) + "\n\n"

        # Contradictions
        md += "## Contradictions & Changes\n\n"
        md += "*No contradictions detected yet.*\n\n"

        # Related Concepts
        concepts = entity.fields.get("concept_links", [])
        if concepts:
            md += "## Related Concepts\n\n"
            for c in concepts:
                md += f"- [[concepts/{c}|{c.replace('_', ' ').title()}]] ([{c.replace('_', ' ').title()}](../concepts/{c}.md))\n"
            md += "\n"
        return md

    def _render_industry_sections(self, entity: Entity) -> str:
        md = "## Description\n\n"
        desc = entity.fields.get("description", "")
        md += f"{desc}\n\n" if desc else "*Industry description pending compilation.*\n\n"
        md += "## Data Points\n\n| Date | Company | Data | Source |\n|------|---------|------|--------|\n\n"
        md += "## Trend Analysis\n\n*Insufficient data for trend analysis.*\n\n"
        md += "## Related Entities\n\n"
        return md

    def _render_risk_sections(self, entity: Entity) -> str:
        md = "## Description\n\n"
        desc = entity.fields.get("description", "")
        md += f"{desc}\n\n" if desc else f"Risk factor: {entity.name}\n\n"
        severity = entity.fields.get("severity", "medium").upper()
        md += f"**Severity:** {severity}\n\n"
        mitigation = entity.fields.get("mitigation", "")
        if mitigation:
            md += f"**Mitigation:** {mitigation}\n\n"
        md += "## Affected Entities\n\n"
        return md

    def _render_event_sections(self, entity: Entity) -> str:
        md = "## Executive Summary\n\n"
        summary = entity.fields.get("summary") or entity.fields.get("executive_summary", "")
        md += f"{summary}\n\n" if summary else "*Summary pending.*\n\n"
        md += f"**Date:** {entity.fields.get('date', '—')}\n"
        md += f"**Type:** {entity.fields.get('type', '—')}\n"
        md += f"**Impact:** {entity.fields.get('impact', '—')}\n\n"
        md += "## Related Entities\n\n"
        return md

    def _write_summary_article(self, local: LocalExtraction, semantic: SemanticExtraction) -> Path:
        """Write a summary article for a source (one per raw/ file).

        This is the equivalent of the prototype's save_summary() — a per-source
        analysis page that lives in wiki/summaries/.
        """
        slug = _slugify(Path(local.source_file).stem)
        out_dir = self.wiki_dir / "summaries"
        out_dir.mkdir(parents=True, exist_ok=True)
        filepath = out_dir / f"{slug}.md"
        date_str = datetime.now().strftime("%Y-%m-%d")

        # Frontmatter
        company = local.frontmatter.get("company", "")
        ticker = local.frontmatter.get("ticker", "")
        quarter = local.frontmatter.get("quarter", "")

        fm = [
            "---",
            f"title: {company or slug} Summary",
            f"category: summary",
            f"sources: [{local.source_file}]",
            f"confidence: {semantic.confidence}",
            f"volatility: {semantic.entities[0].volatility if semantic.entities else 'warm'}",
            f"created: {date_str}",
            f"updated: {date_str}",
            f"tags: [summary, {semantic.tone or 'unknown'}]",
            f"summary: {(semantic.summary or '')[:200]}",
            "---\n",
        ]

        title = f"{company} — {quarter} Summary" if company and quarter else f"{slug} Summary"
        md = f"# {title}\n\n"
        md += f"> Compiled: {date_str} | Source: `{local.source_file}` | Confidence: {semantic.confidence}\n\n---\n\n"

        if semantic.summary:
            md += f"## Executive Summary\n\n{semantic.summary}\n\n"

        if semantic.tone:
            md += f"## Management Tone\n\n**{semantic.tone.upper()}**\n\n"

        # Key Quotes
        if semantic.key_quotes:
            md += "## Key Quotes\n\n"
            for q in semantic.key_quotes[:5]:
                if isinstance(q, dict):
                    md += f'> *"{q.get("quote", "")}"*\n'
                    md += f'> — **{q.get("speaker", "Unknown")}**, {q.get("role", "")}\n\n'

        # Risk Factors
        if semantic.risk_factors:
            md += "## Risk Factors\n\n"
            for r in semantic.risk_factors:
                if isinstance(r, dict):
                    sev = r.get("severity", "MEDIUM").upper()
                    emoji = "🔴" if sev == "HIGH" else "🟡" if sev == "MEDIUM" else "🟢"
                    md += f"### {emoji} {r.get('name', 'Unknown')} ({sev})\n\n"
                    md += f"{r.get('description', '')}\n\n"

        # Guidance
        if semantic.guidance:
            md += "## Forward Guidance\n\n"
            for k, v in semantic.guidance.items():
                if v and str(v).lower() not in ("none", "null", "n/a"):
                    md += f"- **{k.replace('_', ' ').title()}**: {v}\n"
            md += "\n"

        # Locally extracted metrics
        if local.metrics:
            md += "## Key Metrics\n\n| Metric | Value |\n|--------|-------|\n"
            for m in local.metrics[:15]:
                md += f"| {m.get('name', '—')} | {m.get('value', '—')} |\n"
            md += "\n"

        # Related Entities (dual-links)
        if semantic.entities:
            md += "## Related Entities\n\n"
            for ent in semantic.entities[:10]:
                if ent.kind == COMPANY:
                    md += f"- [[entities/{ent.slug}|{ent.name}]] ([{ent.name}](../entities/{ent.slug}.md))\n"
            md += "\n"

        md += f"\n---\n\n*Compiled {date_str} · FinWiki Build 2*\n"

        filepath.write_text("".join(fm) + md, encoding="utf-8")
        return filepath

    def _flag_conflicts(self, fr: FusionResult) -> None:
        """Add contradiction notices to an entity page (like prototype's apply_contradictions)."""
        if fr.target is None:
            return
        slug = fr.target.slug
        # Find the entity page
        for subdir in ("entities", "concepts"):
            filepath = self.wiki_dir / subdir / f"{slug}.md"
            if filepath.exists():
                break
        else:
            return

        try:
            content = filepath.read_text(encoding="utf-8")
        except OSError:
            return

        date_str = datetime.now().strftime("%Y-%m-%d")
        for c in fr.conflicts:
            notice = (f"- ⚠️ **{date_str}**: {c['field']}: "
                      f"`{c['old_value']}` → `{c['new_value']}` "
                      f"({c.get('severity', 'MEDIUM')})")
            if "*No contradictions detected yet.*" in content:
                content = content.replace("*No contradictions detected yet.*", notice)
            elif "## Contradictions & Changes" in content:
                content = content.replace(
                    "## Contradictions & Changes\n\n",
                    f"## Contradictions & Changes\n\n{notice}\n",
                )
        filepath.write_text(content, encoding="utf-8")

    # ── Index and log ────────────────────────────────────────────────────────

    def _update_index(
        self,
        entities: list[Entity],
        extractions: list[tuple[LocalExtraction, SemanticExtraction]],
    ) -> None:
        """Update wiki/_index.md with current entity and summary counts."""
        self.wiki_dir.mkdir(parents=True, exist_ok=True)
        index_path = self.wiki_dir / "_index.md"
        date_str = datetime.now().strftime("%Y-%m-%d %H:%M")

        # Count by type
        companies = [e for e in entities if e.kind == COMPANY]
        industries = [e for e in entities if e.kind == INDUSTRY]
        risks = [e for e in entities if e.kind == RISK_FACTOR]

        md = f"# FinWiki Index\n\n> Auto-generated by Build 2 compiler. Updated: {date_str}\n\n---\n\n"
        md += "## Statistics\n\n"
        md += f"- Companies: {len(companies)}\n"
        md += f"- Industries/Concepts: {len(industries)}\n"
        md += f"- Risk Factors: {len(risks)}\n"
        md += f"- Summaries: {len(extractions)}\n\n"

        md += "## Entity Pages\n\n| Page | Ticker | Volatility | Updated |\n|------|--------|------------|---------|\n"
        for ent in companies:
            ticker = ent.fields.get("ticker", "—")
            md += f"| [[entities/{ent.slug}|{ent.name}]] | {ticker} | {ent.volatility} | {date_str[:10]} |\n"

        md += "\n## Concept Pages\n\n| Page | Type | Updated |\n|------|------|---------|\n"
        for ent in industries + risks:
            kind_label = "Risk" if ent.kind == RISK_FACTOR else "Industry"
            md += f"| [[concepts/{ent.slug}|{ent.name}]] | {kind_label} | {date_str[:10]} |\n"

        md += "\n## Recent Summaries\n\n| Source | Company | Confidence |\n|--------|---------|------------|\n"
        for local, semantic in extractions[:20]:
            company = local.frontmatter.get("company", "—")
            md += f"| `{local.source_file}` | {company} | {semantic.confidence} |\n"

        index_path.write_text(md, encoding="utf-8")

    def _append_log(self, report: CompileReport) -> None:
        """Append a compile entry to wiki/log.md (append-only)."""
        log_path = self.wiki_dir / "log.md"
        date_str = datetime.now().strftime("%Y-%m-%d")
        detail = (f"Build 2 compile: {report.sources_compiled} compiled, "
                  f"{report.sources_cached} cached, "
                  f"{report.entities_created} created, "
                  f"{report.entities_merged} merged, "
                  f"{report.conflicts_flagged} conflicts")
        pages = f"{report.articles_written} articles"

        if not log_path.exists():
            content = "# FinWiki Operations Log\n\n> Append-only record.\n\n---\n\n"
        else:
            try:
                content = log_path.read_text(encoding="utf-8")
            except OSError:
                content = "# FinWiki Operations Log\n\n> Append-only record.\n\n---\n\n"

        entry = f"## [{date_str}] compile | {detail} | Pages: {pages}\n"
        content = content.rstrip() + "\n" + entry
        log_path.write_text(content, encoding="utf-8")

    # ── Three-tier meeting minutes (v4 G6 + G7) ────────────────────────────

    def render_minutes(
        self,
        tier1: Tier1Minutes,
        tier2: Tier2Batch,
        tier3: Tier3ValuationFrame,
    ) -> dict[str, Any]:
        """Emit the three-tier meeting minutes + 4th cross-meeting wiki layer.

        This is the v4 G6 deliverable:
          - Tier 1 会议口径 / Tier 2 公开数据核实 / Tier 3 估值参考框
          - 4th cross-meeting wiki layer in wiki/topics/cross-meeting-<date>.md

        Writes:
          - output/minutes-<date>.md  (the three-tier document)
          - wiki/topics/cross-meeting-<date>.md  (the 4th wiki layer)

        Returns a dict with paths and tier accounting (see minutes_output.render_full).
        """
        output_dir = self.wiki_root / "output"
        result = render_minutes_full(
            tier1, tier2, tier3,
            output_dir=output_dir,
            wiki_root=self.wiki_root,
        )

        # Append a minutes entry to the wiki log (append-only, per AGENTS.md).
        log_path = self.wiki_dir / "log.md"
        date_str = tier1.date
        if not log_path.exists():
            content = "# FinWiki Operations Log\n\n> Append-only record.\n\n---\n\n"
        else:
            try:
                content = log_path.read_text(encoding="utf-8")
            except OSError:
                content = "# FinWiki Operations Log\n\n> Append-only record.\n\n---\n\n"
        entry = (f"## [{date_str}] output | Three-tier meeting minutes | "
                 f"Tier2: {result['tier2_total']} claims "
                 f"({result['tier2_omitted']} auto-omitted, "
                 f"cross_check_passed={result['tier2_cross_check_passed']}) | "
                 f"Tier3: {result['tier3_active']} active, "
                 f"{result['tier3_omitted']} omitted\n")
        content = content.rstrip() + "\n" + entry
        log_path.write_text(content, encoding="utf-8")

        return result
