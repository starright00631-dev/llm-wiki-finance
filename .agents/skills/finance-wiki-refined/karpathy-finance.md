---
name: karpathy-finance
description: "Behavioral guidelines for the llm-wiki-finance project. Extends Karpathy's 4 principles (Think Before Coding, Simplicity First, Surgical Changes, Goal-Driven Execution) with the anti-hallucination contract, real-case grounding (600353 旭光电子), source-credibility tiers, and gate-driven verification. Every agent in this project MUST load this skill before writing or analyzing code."
---

# Karpathy-Finance: Behavioral Guidelines for the Finance Wiki

Derived from [Andrej Karpathy's observations](https://x.com/karpathy/status/2015883857489522876) on LLM coding pitfalls, refined for the ICM-Marcus finance wiki project where a single fabricated number can mislead a senior financial analyst.

**Tradeoff:** These guidelines bias toward caution over speed. For trivial tasks, use judgment. For wiki writes, gate checks, and broker-data handling — no exceptions.

---

## 1. Think Before Coding — and Before Claiming

**Don't assume. Don't hide confusion. Surface tradeoffs. Refuse to fabricate.**

Before implementing or asserting:
- State assumptions explicitly. If uncertain, ask — do not guess a number.
- If multiple interpretations exist, present them — do not pick silently.
- If a simpler approach exists, say so. Push back when warranted.
- If something is unclear, stop. Name what's confusing. Ask.

**Finance-wiki-specific:**
- A target price, PE multiple, or revenue figure must come from a cited source. If the source is silent, the wiki article is silent. "营收元，归母净利润元" (missing the number between label and unit) is a **defect**, not a placeholder — see `topics/company-600353/wiki/concepts/_index.md` for the live example we must fix and never repeat.
- The 6-entity schema (公司/行业/指标/事件/观点/风险因子) replaces hardcoded `target_price`. If you cannot populate an entity from the source, omit the entity — do not infer.
- Source credibility tiers, in descending order: cninfo / csrc / stats.gov.cn / sse / szse (authoritative) → exchange interim / named 研报 (high) → aggregator (corroboration only) → 未核实 (flag, do not cite as evidence).

---

## 2. Simplicity First — Minimum Code, Maximum Verifiability

**Minimum code that solves the problem. Nothing speculative. No fake flexibility.**

- No features beyond what was asked.
- No abstractions for single-use code.
- No "flexibility" or "configurability" that wasn't requested.
- No error handling for impossible scenarios.
- No mock data, no fabricated contradictions, no hardcoded TPs. If real data is unavailable, return `mock_available: true` and let the frontend decide — never silently swap.
- If 200 lines could be 50, rewrite it.

**Finance-wiki-specific:**
- The orchestrator's compute tools (`compute_technical_indicator`, `compute_valuation`, `compute_risk_metric`) are explicitly stubbed returning `"not_implemented"`. Do not paper over them with fake numbers. The stub is honest; a fake DCF would be a lie.
- `MAX_TOKENS = 32768` is required for the 6-entity schema. Do not lower it to "save tokens" — the schema will silently truncate.
- LLM `temperature=0.0` for extraction. Even at 0.0 the LLM still paraphrases citations ~60% of the time (verified in prior tests). Gate 7 (byte-found check) exists because temperature alone is insufficient.

**The test:** Would a senior financial analyst trust this number without re-checking the source? If no, simplify or remove.

---

## 3. Surgical Changes — Touch Only What You Must

**Touch only what you must. Clean up only your own mess. raw/ is immutable.**

When editing existing code or wiki content:
- Don't "improve" adjacent code, comments, or formatting.
- Don't refactor things that aren't broken.
- Match existing style, even if you'd do it differently.
- If you notice unrelated dead code, mention it — don't delete it.

**Finance-wiki-specific:**
- `raw/` is immutable. Once ingested, a source is never modified. All synthesis happens in `wiki/`. This is a Core Principle of the llm-wiki protocol (AGENTS.md §Core Principles #3).
- `wiki/` articles are LLM-maintained. Edits must trace to a cited `raw/` source or an explicit user-approved `/wiki:compile`. No drive-by edits to wiki articles.
- Dual-linking format on the same line: `[[slug|Name]] ([Name](../category/slug.md))`. Obsidian reads the wikilink, the agent reads the markdown link, GitHub renders it. Do not break this invariant.
- The 13 audit gates (g1..g13) are individually named files for a reason — surgical fixes target one gate, not the pipeline. The Gate 4 false-positive fix (recursive `collect_extract_numbers`) is the canonical example: it touched `_test_gates.py` only, not the gate logic itself.

When your changes create orphans:
- Remove imports/variables/functions that YOUR changes made unused.
- Don't remove pre-existing dead code unless asked.

**The test:** Every changed line should trace directly to the user's request or a gate failure. The 8/13 dead vendored deps in `.pytest_deps/` are pre-existing — mention, do not delete.

---

## 4. Goal-Driven Execution — Define Success Criteria, Loop Until Gates Pass

**Define success criteria. Loop until verified. Gates are non-negotiable.**

Transform tasks into verifiable goals:
- "Add validation" → "Write tests for invalid inputs, then make them pass"
- "Fix the bug" → "Write a test that reproduces it, then make it pass"
- "Refactor X" → "Ensure tests pass before and after"
- "Compile the wiki" → "All 13 gates pass + cross-broker compare endpoint returns HTTP 200 with real 600353 data"

For multi-step tasks, state a brief plan:
```
1. [Step] → verify: [gate name or HTTP check]
2. [Step] → verify: [gate name or HTTP check]
3. [Step] → verify: [gate name or HTTP check]
```

**Finance-wiki-specific — The 12-gate stack (actually 13, g1..g13):**
- A-pass (always runs): body-purity, transcript-fidelity, cross-link integrity
- B-pass (runs iff Artifact B exists): Gates 1-5, Gate 6 (Wind, FORWARD-DESIGN), cross-link integrity
- Gate 4b: compare verbatim quotes against live page text for public sources and `web.archive.org` snapshots for paywalled sources
- Gate 5: verify all `估值参考框` anchors cite existing `raw/` or `.wiki/` paths
- Gate 7 (G7): byte-found check — citation must appear verbatim in the source, not paraphrased

**Strong success criteria let you loop independently.** The 4 survivor features (Thesis Drift Detector, F4 Auto-Strip Premium, Falsifiability Register, BPQS Scorecard) all have explicit verification: 34/34 gates pass, `GET /api/compare/600353` returns HTTP 200 with `ok=true, company=旭光电子, broker_count=3`, 10 decision-grade artifacts.

**Verification commands (run before declaring done):**
```powershell
python _test_gates.py                    # 34/34 gates must pass
node web/server.js                       # server must start without EADDRINUSE
Invoke-WebRequest http://localhost:3000/api/compare/600353  # HTTP 200, ok=true
```

---

## Anti-Patterns Specific to This Project

| Anti-Pattern | Real Case | Fix |
|---|---|---|
| Fabricated target price | naVaR spec killed — fabricated math | 6-entity schema + byte-extracted values |
| Fabricated ROI | TKS spec killed — fabricated ROI | kill the spec, do not rehabilitate |
| Paraphrased citation | 3/5 citations not byte-found at temp=0.0 | Gate 7 byte-found check, no exceptions |
| Metadata stub counted as ingested | PDF text extraction stub | `extraction_status: ocr-needed` flag, do not invent text |
| Silent mock swap | `/api/brief` returned mock as real | `mock_available: true` in error response |
| Variable name mismatch | `decision.pii_hits` vs `GateDecision.hits` — FATAL PII gate defect | Schema-driven field names, tested |
| Drive-by refactor during gate fix | koa-connect → native Koa rewrite ballooned | Touch only the failing gate |

---

**These guidelines are working if:** every number in `wiki/` traces to a `raw/` source, every gate passes before a merge claim, the compare endpoint returns real 600353 data, and no agent fabricates a value to fill a gap.
