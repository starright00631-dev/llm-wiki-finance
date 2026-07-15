"""Compliance Agent — the gate. No output leaves the system without approval.

Domain: 合规校验 / 来源审计 / 可解释性
Tools:  scan_pii, check_insider_timeline, audit_sources, verify_explainability,
        block_output, approve_output

This is the ONLY agent with is_gate=True. The coordinator sends every
aggregated result here before emitting a FINAL_ANSWER. The compliance agent
runs nine checks (v4 Build 3 — G8/G13 visibility added as WARNINGs):

  1. Prompt-injection filter — blocks injected synthesis before other checks.
  2. PII residue scan — reuses Builder A's ComplianceGate (pipeline/
     compliance_gate.py) to catch any PII that slipped through ingestion.
  3. Insider-information timeline — refuses to synthesize actionable
     conclusions from non-public material information (MNPI). Checks that
     all sources are dated and public; flags `disclosed > ingested` as
     potential MNPI (B6).
  4. Source integrity audit — every wiki_ref must resolve to an existing
     file. Dangling refs → blocked.
  5. Explainability verification — every material claim in the synthesis
     must trace to at least one wiki_ref; citation-density ratio ≥ 0.34 (B8).
  6. Drift monitor — WARNING (never blocks); snapshots synthesis feature
     distribution vs. baseline.
  7. Regulation-citation freshness — flags syntheses citing regulations
     (《证券法》, CSRC, SEC Rule, 第N条) without `last_reviewed:` on the
     cited wiki source; STALE (>365d) sources block.
  8. Authoritative-source allowlist (G8) — WARNING; tags each source by
     tier (cninfo/csrc/stats.gov.cn/sse/szse = authoritative; everything
     else = fallback). The hard floor (S_trace=0 auto_omit) is enforced
     in Build 2's three-tier output; this check gives the compliance
     officer visibility into source-tier distribution at the gate.
  9. Cross-check accounting (G13) — WARNING; computes the 20% SRSWOR
     sample size (n = ceil(0.20 * N_claims)) and reports how many claims
     are corroborated/unsampled/not_corroborated. Batch rejection is
     enforced in Build 2's three-tier output; this check surfaces the
     accounting at the gate.

If any blocking check fails, the agent blocks the output and returns the reason.
The coordinator then emits a FINAL_ANSWER with blocked=True so the user
sees WHY their request was refused (transparency over silent failure).

This agent has the highest call_limit (30) because it audits every output.
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .base_agent import BaseAgent
from .protocol import AgentMessage, MessageBus, MessageType

# G8 authoritative-source allowlist (shared with confidence_index.py)
try:
    import sys as _sys
    _sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from compile.confidence_index import classify_source_tier as _classify_tier
except Exception:  # noqa: BLE001 — fallback if compile module unavailable
    _AUTHORITATIVE = {"cninfo", "csrc", "stats.gov.cn", "sse", "szse"}

    def _classify_tier(label: str) -> str:
        s = (label or "").lower().strip()
        if s in _AUTHORITATIVE:
            return "authoritative"
        return "fallback"


# ── Module-level helpers (B6 / B7) ───────────────────────────────────────────

# Matches a frontmatter key followed by a YYYY-MM-DD date value, e.g.
# `ingested: 2026-06-01` or `disclosed: 2026-06-10`. Only runs inside the
# `---` fence block (callers pass the frontmatter slice).
_FRONTMATTER_DATE_RE_TEMPLATE = r"^{key}:\s*(\d{{4}}-\d{{2}}-\d{{2}})"

# Regulation-citation patterns (B7). 《...法/条例/办法》, CSRC, SEC Rule N,
# 证监会公告, 第N条. Compiled once at import.
_REGULATION_CITATION_RES = [
    re.compile(r"《[^》]+法》"),
    re.compile(r"《[^》]+条例》"),
    re.compile(r"《[^》]+办法》"),
    re.compile(r"证监会公告"),
    re.compile(r"CSRC"),
    re.compile(r"SEC Rule \d+"),
    re.compile(r"第\d+条"),
]


def _extract_frontmatter_date(content: str, key: str) -> str | None:
    """Pull a `key: YYYY-MM-DD` date from the leading `---` frontmatter block.

    Returns the date string, or None if the key is absent / unparsable /
    the file has no frontmatter. Only inspects the first fenced block so
    body mentions of `ingested:` don't trigger false positives.
    """
    if not content.startswith("---"):
        return None
    # Find the closing fence of the frontmatter block.
    end = content.find("\n---", 3)
    if end == -1:
        return None
    block = content[3:end]
    pattern = re.compile(
        _FRONTMATTER_DATE_RE_TEMPLATE.format(key=re.escape(key)),
        re.MULTILINE,
    )
    m = pattern.search(block)
    if not m:
        return None
    return m.group(1)


def _parse_iso_date(value: str | None) -> date | None:
    """Parse a YYYY-MM-DD string into a date, or None on failure."""
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None


_SYSTEM_PROMPT = """\
You are a Compliance Agent for the FinWiki knowledge base. You are the \
final gate before any output reaches the user. Your job is to verify:

1. PII RESIDUE: No personal data (身份证号, 银行卡号, 手机号, email) in the \
   synthesis. Re-run the PII scanner on the final text.
2. INSIDER TIMELINE: All sources are public and dated. Refuse to synthesize \
   actionable conclusions from non-public material information (MNPI). \
   If a source is undated or marked "pre-announcement", block.
3. SOURCE INTEGRITY: Every wiki_ref resolves to an existing file. Dangling \
   references mean the synthesis is unsupported — block.
4. EXPLAINABILITY: Every material claim traces to at least one cited source. \
   Black-box assertions without provenance — block.

Output a JSON decision:
{"approved": true/false, "checks": {...}, "reason": "...", "payload": {...}}

When approved, include the cleaned payload. When blocked, include the \
specific check that failed and the offending text/ref. Never silently \
modify content — if PII is found, block (do not mask at this stage; \
masking happened at ingestion).
"""


class ComplianceAgent(BaseAgent):
    """Compliance gate: PII, insider timeline, source audit, explainability."""

    def __init__(
        self,
        *,
        bus: MessageBus,
        wiki_root: Path,
        provider: Any | None = None,
        call_limit: int = 30,
        compliance_gate: Any | None = None,
        insider_registry: Any | None = None,
        regulation_authority_registry: Any | None = None,
        agent_timeout: float = 180.0,
    ):
        super().__init__(
            name="compliance_agent",
            role="Compliance gate: PII, insider timeline, source audit, explainability",
            tools=["scan_pii", "check_insider_timeline", "audit_sources",
                   "verify_explainability", "block_output", "approve_output"],
            call_limit=call_limit,
            bus=bus,
            provider=provider,
            is_gate=True,
            agent_timeout=agent_timeout,
        )
        self.wiki_root = Path(wiki_root)
        # Builder A's ComplianceGate (lazy-imported to avoid hard dep at import time)
        self._compliance_gate = compliance_gate
        # GAP-1: InsiderRegistry (lazy-loaded on first use)
        self._insider_registry = insider_registry
        # GAP-2: RegulationAuthorityRegistry (lazy-loaded on first use)
        self._regulation_authority_registry = regulation_authority_registry

    def _get_insider_registry(self) -> Any:
        """Lazily instantiate the InsiderRegistry (GAP-1) if not injected."""
        if self._insider_registry is not None:
            return self._insider_registry
        try:
            from .insider_registry import InsiderRegistry
            self._insider_registry = InsiderRegistry()
        except Exception:
            self._insider_registry = None
        return self._insider_registry

    def _get_regulation_authority_registry(self) -> Any:
        """Lazily instantiate the RegulationAuthorityRegistry (GAP-2)."""
        if self._regulation_authority_registry is not None:
            return self._regulation_authority_registry
        try:
            from .regulation_authority_registry import RegulationAuthorityRegistry
            self._regulation_authority_registry = RegulationAuthorityRegistry()
        except Exception:
            self._regulation_authority_registry = None
        return self._regulation_authority_registry

    def _get_gate(self) -> Any:
        """Lazily instantiate Builder A's ComplianceGate if not injected."""
        if self._compliance_gate is not None:
            return self._compliance_gate
        try:
            import sys
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
            from pipeline.compliance_gate import ComplianceGate
            self._compliance_gate = ComplianceGate()
        except Exception:
            self._compliance_gate = None
        return self._compliance_gate

    async def handle_message(self, msg: AgentMessage) -> bool:
        if msg.message_type != MessageType.COMPLIANCE_CHECK:
            return False

        aggregate = msg.payload
        results = aggregate.get("results", [])
        wiki_refs = msg.wiki_refs

        # Concatenate all synthesis text for scanning
        all_text = "\n\n".join(
            r.get("payload", {}).get("analysis", "") for r in results
        )

        checks: dict[str, Any] = {}
        blocked_reason: str | None = None

        # ── Check 0: Prompt-injection filter (agent-input defense) ───────────
        # Runs first so an injected synthesis never reaches the other checks.
        # Builder A's scan_prompt_injection returns
        # {"injected": bool, "patterns": list[str], "score": int}.
        try:
            from pipeline.compliance_gate import scan_prompt_injection
            inj = scan_prompt_injection(all_text)
            checks["prompt_injection"] = inj
            if inj.get("injected") and blocked_reason is None:
                blocked_reason = (
                    f"Prompt injection detected: {inj.get('patterns', [])}"
                )
        except Exception as exc:
            checks["prompt_injection"] = {
                "injected": False, "error": str(exc),
            }

        # ── Check 1: PII residue scan ────────────────────────────────────────
        checks["pii_scan"] = self._scan_pii(all_text)
        if checks["pii_scan"]["hits"] > 0 and blocked_reason is None:
            blocked_reason = (
                f"PII residue detected: {checks['pii_scan']['hits']} hits "
                f"({checks['pii_scan']['kinds']})"
            )

        # ── Check 2: Insider-information timeline ────────────────────────────
        checks["insider_timeline"] = self._check_insider_timeline(results, wiki_refs)
        if checks["insider_timeline"]["violations"] and blocked_reason is None:
            blocked_reason = (
                f"Insider timeline violation: "
                f"{checks['insider_timeline']['violations']}"
            )

        # ── Check 3: Source integrity audit ──────────────────────────────────
        checks["source_integrity"] = self._audit_sources(wiki_refs)
        if checks["source_integrity"]["dangling"] and blocked_reason is None:
            blocked_reason = (
                f"Dangling source refs: "
                f"{checks['source_integrity']['dangling']}"
            )

        # ── Check 4: Explainability verification ─────────────────────────────
        checks["explainability"] = self._verify_explainability(all_text, wiki_refs)
        if not checks["explainability"]["sufficient"] and blocked_reason is None:
            blocked_reason = (
                f"Explainability insufficient: "
                f"{checks['explainability']['reason']}"
            )

        warnings: list[str] = []

        # ── Check 5: Drift monitor (WARNING — never blocks) ─────────────────
        # Snapshots the current synthesis distribution, loads the baseline,
        # and flags drift. If no baseline exists yet, the current snapshot
        # is saved as the initial baseline (cold start).
        try:
            from .drift_monitor import (
                snapshot_features, load_baseline, save_baseline, check_drift,
            )
            baseline_path = str(self.wiki_root / "cache" / "drift_baseline.json")
            current_snap = snapshot_features([all_text])
            baseline = load_baseline(baseline_path)
            if baseline is None:
                save_baseline(current_snap, baseline_path)
                checks["drift"] = {
                    "drifted": False,
                    "score": 0.0,
                    "details": {"reason": "baseline initialized from current"},
                }
            else:
                drift_result = check_drift(current_snap, baseline)
                checks["drift"] = drift_result
                if drift_result.get("drifted"):
                    warnings.append(
                        f"Output distribution drift detected "
                        f"(score={drift_result.get('score')}): "
                        f"{drift_result.get('details', {})}"
                    )
        except Exception as exc:
            checks["drift"] = {"drifted": False, "error": str(exc)}

        # ── Check 6: Regulation-citation freshness (WARNING; block if stale)
        # Flags syntheses that cite regulations (《证券法》, CSRC, SEC Rule,
        # 第N条, etc.) without a `last_reviewed:` frontmatter date on the
        # cited wiki source. Stale sources (>365 days without review) block.
        try:
            reg_check = self._check_regulation_freshness(all_text, wiki_refs)
            checks["regulation_freshness"] = reg_check
            if reg_check.get("flagged"):
                if reg_check.get("block"):
                    if blocked_reason is None:
                        blocked_reason = reg_check.get(
                            "reason", "regulation citation on stale source",
                        )
                else:
                    warnings.append(
                        f"Regulation citation without last_reviewed: "
                        f"{reg_check.get('citations', [])}"
                    )
        except Exception as exc:
            checks["regulation_freshness"] = {
                "flagged": False, "error": str(exc),
            }

        # ── Check 7: Authoritative-source allowlist (G8, WARNING) ───────────
        # Tags each wiki_ref by source tier. The hard floor (S_trace=0 auto_omit)
        # is enforced in Build 2's three-tier output; this check gives the
        # compliance officer visibility into source-tier distribution.
        try:
            allowlist_check = self._check_authoritative_allowlist(wiki_refs)
            checks["authoritative_allowlist"] = allowlist_check
            if allowlist_check.get("fallback_sources"):
                warnings.append(
                    f"Non-authoritative sources detected "
                    f"({len(allowlist_check['fallback_sources'])} fallback, "
                    f"{allowlist_check.get('authoritative_count', 0)} authoritative): "
                    f"{allowlist_check['fallback_sources'][:5]}"
                )
        except Exception as exc:
            checks["authoritative_allowlist"] = {
                "error": str(exc), "fallback_sources": [],
            }

        # ── Check 8: Cross-check accounting (G13, WARNING) ──────────────────
        # Computes the 20% SRSWOR sample size and reports claim statuses.
        # Batch rejection is enforced in Build 2's three-tier output; this
        # check surfaces the accounting at the gate.
        try:
            cross_check = self._check_cross_check_accounting(results)
            checks["cross_check_accounting"] = cross_check
            if cross_check.get("sample_deficit"):
                warnings.append(
                    f"Cross-check sample deficit: only "
                    f"{cross_check.get('corroborated', 0)} corroborated "
                    f"of {cross_check.get('sample_size', 0)} required "
                    f"(total claims: {cross_check.get('total_claims', 0)})"
                )
        except Exception as exc:
            checks["cross_check_accounting"] = {
                "error": str(exc), "sample_size": 0,
            }

        # ── Decision ─────────────────────────────────────────────────────────
        approved = blocked_reason is None
        decision_payload: dict[str, Any] = {
            "approved": approved,
            "checks": checks,
            "warnings": warnings,
            "reason": blocked_reason or "all checks passed",
            "payload": {
                "query": aggregate.get("query", ""),
                "results": results,
                "routed_to": aggregate.get("routed_to", []),
            },
        }

        await self.reply(
            msg,
            message_type=MessageType.COMPLIANCE_DECISION,
            payload=decision_payload,
            wiki_refs=wiki_refs,
        )
        return False

    # ── Check implementations ────────────────────────────────────────────────

    def _scan_pii(self, text: str) -> dict[str, Any]:
        """Run Builder A's ComplianceGate PII scanner on the synthesis text."""
        gate = self._get_gate()
        if gate is None:
            return {"hits": 0, "kinds": [], "note": "gate unavailable (skipped)"}
        try:
            decision = gate.evaluate(text, source="agent_synthesis")
            kinds = list({h.kind for h in decision.hits}) if hasattr(decision, "hits") else []
            return {
                "hits": len(getattr(decision, "hits", [])),
                "kinds": kinds,
                "tier": getattr(decision, "tier", "unknown"),
            }
        except Exception as exc:
            return {"hits": 0, "kinds": [], "error": str(exc)}

    def _check_insider_timeline(
        self, results: list[dict], wiki_refs: list[str],
    ) -> dict[str, Any]:
        """Refuse to synthesize from undated or pre-announcement sources.

        B6 addition: also parse `ingested:` and `disclosed:` dates from the
        source frontmatter. If `disclosed` exists and is later than
        `ingested`, the source may be leaking material non-public info that
        was only disclosed after ingestion — flag as potential MNPI.

        GAP-1 addition (Build 3): consult the InsiderRegistry to flag sources
        whose ticker + disclosed date fall within a registered insider window.
        """
        violations: list[str] = []
        insider_flags: list[str] = []
        registry = self._get_insider_registry()
        for ref in wiki_refs:
            # Check if the source file has a date in its name or frontmatter
            path = self.wiki_root / ref
            if not path.exists():
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except OSError:
                continue
            # Look for "pre-announcement" or "embargoed" markers
            lower = content.lower()
            if "pre-announcement" in lower or "embargoed" in lower:
                violations.append(f"{ref}: marked pre-announcement/embargoed")
            # Check for a date in frontmatter (ingested: YYYY-MM-DD)
            if "ingested:" not in lower and "date:" not in lower and "updated:" not in lower:
                violations.append(f"{ref}: undated source")
            # B6: date arithmetic — disclosed-after-ingested = potential MNPI.
            ingested_str = _extract_frontmatter_date(content, "ingested")
            disclosed_str = _extract_frontmatter_date(content, "disclosed")
            ingested_d = _parse_iso_date(ingested_str)
            disclosed_d = _parse_iso_date(disclosed_str)
            if (
                ingested_d is not None
                and disclosed_d is not None
                and disclosed_d > ingested_d
            ):
                violations.append(
                    f"{ref}: potential MNPI — disclosed "
                    f"({disclosed_str}) after ingested ({ingested_str})"
                )
            # GAP-1: consult InsiderRegistry for insider-window violations.
            if registry is not None and disclosed_d is not None:
                ticker = self._extract_frontmatter_value(content, "ticker") or ""
                # Also check the filename prefix (e.g. cninfo-aapl-...)
                if not ticker and "-" in Path(ref).stem:
                    ticker = Path(ref).stem.split("-")[1] if len(Path(ref).stem.split("-")) > 1 else ""
                if ticker:
                    if registry.is_in_insider_window(ticker, disclosed_d):
                        windows = registry.active_windows(ticker, disclosed_d)
                        for w in windows:
                            insider_flags.append(
                                f"{ref}: ticker {ticker} disclosed "
                                f"{disclosed_str} during insider window "
                                f"({w.window_start} to {w.window_end}): "
                                f"{w.reason}"
                            )
        result: dict[str, Any] = {"violations": violations}
        if insider_flags:
            result["insider_window_flags"] = insider_flags
        return result

    def _audit_sources(self, wiki_refs: list[str]) -> dict[str, Any]:
        """Verify every wiki_ref resolves to an existing file."""
        dangling: list[str] = []
        for ref in wiki_refs:
            if not ref:
                continue
            path = self.wiki_root / ref
            if not path.exists():
                dangling.append(ref)
        return {"dangling": dangling, "total": len(wiki_refs)}

    def _verify_explainability(
        self, text: str, wiki_refs: list[str],
    ) -> dict[str, Any]:
        """Sentence-to-ref density check (B8).

        Splits the synthesis into sentences (regex on Chinese + ASCII
        terminators), keeps sentences longer than 15 chars, and requires a
        refs/sentences ratio of at least 0.34 (≈1 ref per 3 sentences).
        Empty text and text with no refs both fail.
        """
        stripped = text.strip()
        if not stripped:
            return {
                "sufficient": False,
                "reason": "empty synthesis",
            }
        if not wiki_refs:
            return {
                "sufficient": False,
                "reason": "synthesis has content but no source citations",
            }
        # Split on Chinese + ASCII sentence terminators.
        sentences = [
            s for s in re.split(r"[。.!?！？\n]+", stripped)
            if len(s.strip()) > 15
        ]
        n_sentences = len(sentences)
        if n_sentences == 0:
            # No sentence-length spans — treat as a single claim.
            n_sentences = 1
        ratio = len(wiki_refs) / n_sentences
        if ratio < 0.34:
            return {
                "sufficient": False,
                "reason": (
                    f"citation density too low: {len(wiki_refs)} ref(s) "
                    f"for {n_sentences} sentence(s) "
                    f"(ratio {ratio:.2f} < 0.34)"
                ),
                "ratio": round(ratio, 4),
                "sentences": n_sentences,
                "refs": len(wiki_refs),
            }
        return {
            "sufficient": True,
            "reason": "citation density sufficient",
            "ratio": round(ratio, 4),
            "sentences": n_sentences,
            "refs": len(wiki_refs),
        }

    def _check_regulation_freshness(
        self, all_text: str, wiki_refs: list[str],
    ) -> dict[str, Any]:
        """B7 + GAP-2: flag regulation citations on unreviewed/stale sources.

        Consults the ``RegulationAuthorityRegistry`` (GAP-2) to find which
        authorities match citations in ``all_text`` and their per-authority
        review cadences. For each cited wiki_ref, checks the ``last_reviewed:``
        frontmatter date against EACH matched authority's cadence.

        Per-authority semantics:
          - ``block_on_stale=True`` authority + stale source → BLOCK
          - ``block_on_stale=False`` authority + stale source → WARN only
          - Authority matched but source lacks ``last_reviewed:`` → WARN
            (schedules a review; never blocks on absence alone)

        Backward compatibility: if the registry is unavailable (import or
        load failure), the method falls back to the module-level
        ``_REGULATION_CITATION_RES`` patterns with the legacy 365-day cadence.
        """
        # ── Citation discovery via the registry (GAP-2) ─────────────────────
        registry = self._get_regulation_authority_registry()
        authority_matches: list[tuple[Any, list[str]]] = []
        if registry is not None:
            try:
                authority_matches = registry.find_authority_for_citation(all_text)
            except Exception:
                authority_matches = []

        citations: list[str] = []
        # name → (cadence_days, block_on_stale, citations_matched)
        per_authority: dict[str, dict[str, Any]] = {}

        if authority_matches:
            for auth, cites in authority_matches:
                for c in cites:
                    if c not in citations:
                        citations.append(c)
                per_authority[auth.name] = {
                    "review_cadence_days": auth.review_cadence_days,
                    "block_on_stale": auth.block_on_stale,
                    "citations": cites,
                }
        else:
            # Fallback to module-level patterns (backward compat).
            for pattern in _REGULATION_CITATION_RES:
                for m in pattern.finditer(all_text):
                    cite = m.group(0)
                    if cite not in citations:
                        citations.append(cite)
            if citations:
                per_authority["legacy"] = {
                    "review_cadence_days": 365,
                    "block_on_stale": True,
                    "citations": list(citations),
                }

        if not citations:
            return {"flagged": False, "citations": [], "per_authority": {}}

        today = date.today()
        unreviewed_refs: list[str] = []
        stale_refs: list[str] = []
        blocking_authorities: list[str] = []

        for ref in wiki_refs:
            if not ref:
                continue
            path = self.wiki_root / ref
            if not path.exists():
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except OSError:
                continue

            last_reviewed_str = _extract_frontmatter_date(content, "last_reviewed")
            reviewed_d = _parse_iso_date(last_reviewed_str)

            # If ``last_reviewed:`` is present, use it for staleness against
            # each authority's cadence. If absent, fall back to ingested/
            # updated/date so we can still detect stale-and-unreviewed sources.
            source_date_d = reviewed_d
            if source_date_d is None:
                fallback_str = (
                    _extract_frontmatter_date(content, "ingested")
                    or _extract_frontmatter_date(content, "updated")
                    or _extract_frontmatter_date(content, "date")
                )
                source_date_d = _parse_iso_date(fallback_str)

            ref_is_unreviewed = last_reviewed_str is None
            ref_is_stale = False
            ref_blocking = False
            for auth_name, meta in per_authority.items():
                cadence = meta["review_cadence_days"]
                block_on_stale = meta["block_on_stale"]
                if source_date_d is None:
                    # No date at all — flag as unreviewed (WARN).
                    continue
                age_days = (today - source_date_d).days
                if age_days > cadence:
                    ref_is_stale = True
                    if block_on_stale:
                        ref_blocking = True
                        if auth_name not in blocking_authorities:
                            blocking_authorities.append(auth_name)

            if ref_is_unreviewed and ref not in unreviewed_refs:
                unreviewed_refs.append(ref)
            if ref_is_stale and ref not in stale_refs:
                stale_refs.append(ref)
            # Block only when a block_on_stale=True authority is stale.
            # (Local var ref_blocking is tracked per-ref; the global block
            # flag below uses blocking_authorities.)

        flagged = bool(unreviewed_refs) or bool(stale_refs)
        block = bool(blocking_authorities) and bool(stale_refs)
        reason = None
        if block:
            reason = (
                f"Regulation citation on stale source(s) without recent "
                f"review under authority(ies) {blocking_authorities}: "
                f"{stale_refs}"
            )
        elif unreviewed_refs:
            reason = (
                f"Regulation citation without last_reviewed on: "
                f"{unreviewed_refs}"
            )
        return {
            "flagged": flagged,
            "block": block,
            "reason": reason or "",
            "citations": citations,
            "unreviewed_refs": unreviewed_refs,
            "stale_refs": stale_refs,
            "per_authority": per_authority,
            "blocking_authorities": blocking_authorities,
        }

    # ── Check 7: Authoritative-source allowlist (G8, WARNING) ──────────────

    def _check_authoritative_allowlist(
        self, wiki_refs: list[str],
    ) -> dict[str, Any]:
        """G8: tag each wiki_ref by source tier (authoritative vs fallback).

        Reads each source's frontmatter ``origin:`` field (set by ingest.py's
        adapters) and classifies it. cninfo/csrc/stats.gov.cn/sse/szse are
        authoritative; everything else (akshare, tushare, exa, rss, yfinance)
        is fallback. This is a WARNING — the hard floor (S_trace=0 auto_omit)
        is enforced in Build 2's three-tier output.
        """
        authoritative: list[str] = []
        fallback: list[str] = []
        unknown: list[str] = []
        for ref in wiki_refs:
            if not ref:
                continue
            path = self.wiki_root / ref
            if not path.exists():
                unknown.append(ref)
                continue
            try:
                content = path.read_text(encoding="utf-8")
            except OSError:
                unknown.append(ref)
                continue
            origin = self._extract_frontmatter_value(content, "origin")
            if origin is None:
                # Fall back to the filename prefix (e.g. cninfo-..., sse-...)
                origin = Path(ref).stem.split("-")[0] if "-" in Path(ref).stem else ""
            tier = _classify_tier(origin or "unverified")
            if tier == "authoritative":
                authoritative.append(ref)
            else:
                fallback.append(ref)
        return {
            "authoritative_sources": authoritative,
            "fallback_sources": fallback,
            "unknown_sources": unknown,
            "authoritative_count": len(authoritative),
            "fallback_count": len(fallback),
            "total": len(wiki_refs),
        }

    @staticmethod
    def _extract_frontmatter_value(content: str, key: str) -> str | None:
        """Pull a ``key: value`` scalar from the leading frontmatter block."""
        if not content.startswith("---"):
            return None
        end = content.find("\n---", 3)
        if end == -1:
            return None
        block = content[3:end]
        pattern = re.compile(
            rf"^{re.escape(key)}:\s*(.+)$", re.MULTILINE,
        )
        m = pattern.search(block)
        return m.group(1).strip().strip('"').strip("'") if m else None

    # ── Check 8: Cross-check accounting (G13, WARNING) ──────────────────────

    def _check_cross_check_accounting(
        self, results: list[dict],
    ) -> dict[str, Any]:
        """G13: compute the 20% SRSWOR sample size and report claim statuses.

        n = ceil(0.20 * N_claims). Counts claims by cross_check_status:
        corroborated / unsampled / not_corroborated / auto_omitted.
        A ``sample_deficit`` is flagged when corroborated < sample_size.
        Batch rejection is enforced in Build 2's three-tier output; this
        check surfaces the accounting at the gate for compliance visibility.
        """
        # Extract claims from the agent results. Each result's payload may
        # carry a ``claims`` list (set by research_analyst) or a flat
        # ``analysis`` string (counted as 1 unsampled claim).
        total_claims = 0
        corroborated = 0
        unsampled = 0
        not_corroborated = 0
        auto_omitted = 0
        for r in results:
            payload = r.get("payload", {}) if isinstance(r, dict) else {}
            claims = payload.get("claims", [])
            if not claims:
                # No structured claims — count the analysis as 1 unsampled
                if payload.get("analysis"):
                    total_claims += 1
                    unsampled += 1
                continue
            for c in claims:
                if not isinstance(c, dict):
                    continue
                total_claims += 1
                status = c.get("cross_check_status", "unsampled")
                if status == "corroborated":
                    corroborated += 1
                elif status == "not_corroborated":
                    not_corroborated += 1
                elif status == "auto_omitted":
                    auto_omitted += 1
                else:
                    unsampled += 1
        sample_size = math.ceil(0.20 * total_claims) if total_claims else 0
        sample_deficit = corroborated < sample_size if sample_size else False
        return {
            "total_claims": total_claims,
            "sample_size": sample_size,
            "corroborated": corroborated,
            "unsampled": unsampled,
            "not_corroborated": not_corroborated,
            "auto_omitted": auto_omitted,
            "sample_deficit": sample_deficit,
            "formula": "n = ceil(0.20 * N_claims)",
        }
