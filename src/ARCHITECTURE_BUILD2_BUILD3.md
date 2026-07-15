# Architecture — Build 2 (Compilation) + Build 3 (Agents)

> Engineering reference for the knowledge compilation engine and multi-agent
> orchestration layer of the FinWiki financial vertical. Extends the prototype
> (`deps/llm-wiki-finance-prototype/`) and graphify (`deps/graphify/`).

## 1. System overview

```
                        ┌─────────────────────────────────────┐
                        │          Orchestrator               │
                        │  (asyncio event loop, tool registry)│
                        └──────┬────────────────────┬─────────┘
                               │                    │
                    run(query) │                    │ compile()
                               ▼                    ▼
                    ┌──────────────────┐   ┌────────────────┐
                    │   Coordinator    │   │   Compiler     │
                    │ (decompose/route)│   │  (Build 2)     │
                    └───────┬──────────┘   │  serial lock   │
                            │              └───────┬────────┘
              ┌─────────────┼─────────────┐        │
              ▼             ▼             ▼        │
     ┌──────────────┐ ┌──────────┐ ┌──────────┐    │
     │Market Analyst│ │Research  │ │Risk      │    │
     │              │ │Analyst   │ │Assessor  │    │
     └──────┬───────┘ └────┬─────┘ └────┬─────┘    │
            │              │            │          │
            └──────────────┴────────────┘          │
                           │                       │
                    ┌──────▼──────┐                 │
                    │Data Agent   │                 │
                    │(raw/ staging)│                │
                    └─────────────┘                 │
                           │                       │
                    ┌──────▼──────┐                 │
                    │Compliance   │                 │
                    │Agent (GATE) │                 │
                    └─────────────┘                 │
                                                    ▼
                              raw/ ──compile──▶ wiki/
```

## 2. Build 2 — Knowledge Compilation Engine

### 2.1 Module map

| File | Responsibility |
|------|----------------|
| `compile/schema.py` | 6 entity types (Company, Industry, Metric, Event, Opinion, RiskFactor), `Entity`/`Relationship` dataclasses, minimal stdlib YAML loader, validation |
| `compile/dual_stage.py` | Stage 1 (0-token local parse) + Stage 2 (cached LLM semantic extraction). Pluggable `LLMProvider` (Groq, OpenAI-compat/Ollama). Content-hash cache (borrows graphify's `cache.py` pattern) |
| `compile/entity_fusion.py` | Alias resolution (bilingual), confidence-thresholded merge (≥0.90 auto, ≥0.75 flag, <0.75 create), conflict detection |
| `compile/volatility.py` | Hot/warm/cold grading (7d/90d/365d half-lives), exponential decay freshness, replaces prototype's flat 30-day cutoff |
| `compile/compiler.py` | Main orchestrator: survey → parse → extract → fuse → write articles → update index → append log. Serial lock enforced |

### 2.2 Dual-stage extraction (borrows from graphify)

graphify's `cache.py` pattern: content-hash keyed cache with a stat-indexed
fastpath (check size + mtime_ns before computing full SHA256). We adapt this:

| graphify | FinWiki Build 2 |
|----------|-----------------|
| Tree-sitter AST (code) | Frontmatter + tables + headings (financial docs) |
| `cache/ast/` (versioned) | (not used — financial structure is deterministic) |
| `cache/semantic/` (LLM output) | `cache/semantic/{sha256}.json` (same pattern) |
| Stat-indexed fastpath | Same — skip full hash when size+mtime unchanged |
| `atexit` flush | Same |

Stage 1 (local parse) is **0 tokens** — it extracts frontmatter, headings,
tables, wikilinks, and structured metrics using only stdlib. This is the
financial equivalent of graphify's tree-sitter pass: most financial structure
(metrics tables, ticker maps, frontmatter) is deterministic and should never
be billed to an LLM.

Stage 2 (semantic extraction) uses the LLM for unstructured prose (tone, risk
factors, guidance, entity relationships). Results are cached by content hash.

### 2.3 Entity fusion

Alias resolution uses `config/aliases.yaml` (bilingual: 新能源汽车=NEV=新能源车).
Matching confidence:

| Score | Action |
|-------|--------|
| ≥ 0.90 | `merge` — auto-merge into existing entity |
| ≥ 0.75 | `update` — update existing entity fields |
| < 0.75 | `create_new` — create a new entity page |
| conflict detected | `flag_conflict` — add contradiction notice to entity page |

Conflicts are detected on high-signal fields (revenue, EPS, ticker). The
compiler writes contradiction notices to entity pages (like the prototype's
`apply_contradictions` function).

### 2.4 Volatility grading

Replaces the prototype's flat 30-day staleness cutoff with tiered decay:

| Tier | Half-life | Signals (EN + CN) |
|------|-----------|-------------------|
| hot | 7 days | 突发/快讯/breaking/news |
| warm | 90 days | 财报/季报/earnings/quarterly |
| cold | 365 days | 历史/成立/history/founded |

Freshness score: `100 * 0.5^(days / half_life)` (exponential decay).

### 2.5 Serial-compile invariant

```python
_compile_lock = threading.Lock()

def compile(self, ...):
    if not self._lock.acquire(blocking=False):
        report.errors.append("Another compile is in progress")
        return report
    try:
        # ... pipeline ...
    finally:
        self._lock.release()
```

Non-blocking acquire: a second compile **aborts immediately** rather than
blocking. This prevents deadlock when the orchestrator triggers compile from
within the event loop.

## 3. Build 3 — Multi-Agent Orchestration

### 3.1 Why asyncio, not LangGraph

LangGraph was listed as OPTIONAL ("LangGraph / 自研编排框架"). We chose
stdlib `asyncio` for these reasons:

1. **Zero-dep principle.** LLM-Wiki's core is 零依赖. Adding LangGraph
   pulls in `langchain-core`, `langgraph`, and their transitive deps.
   The orchestration layer doesn't need LangGraph's graph-state machinery
   — our agent flow is a simple fan-out/fan-in (coordinator → N agents →
   compliance gate → answer).
2. **No graph state to checkpoint.** LangGraph's value is checkpointed
   graph state for resumable workflows. Our agents are stateless per
   request (session state resets on new `task_id`). If we need resumability
   later, the JSONL log is the checkpoint.
3. **asyncio.Queue is sufficient.** One queue per agent, `asyncio.gather`
   for parallel fan-out. ~50 lines of message-bus code vs. LangGraph's
   full abstraction.
4. **LangGraph is available in `deps/langgraph/`** if a future need arises
   (e.g., complex conditional routing, human-in-the-loop breakpoints).
   The message schema is already JSON-serializable, so swapping the bus
   for a LangGraph graph would not change the protocol.
   <!-- STALE-REF (v4 Build 5): deps/langgraph/ exists on disk as an offline
        vendor snapshot fetched by the user. It is NOT on PYTHONPATH, NOT
        bundled into the runtime image, and NOT imported anywhere in src/.
        The current orchestrator uses stdlib asyncio only (see coordinator.py
        two-stage routing — keyword pass + deterministic semantic fallback).
        Treat this paragraph as historical context for the LangGraph-not-adopted
        decision; do not assume deps/langgraph/ is on the import path. -->

### 3.2 Module map

| File | Responsibility |
|------|----------------|
| `agents/protocol.py` | `AgentMessage` dataclass, `MessageBus` (asyncio queues), `MessageLogger` (JSONL audit trail) |
| `agents/base_agent.py` | `BaseAgent`: LLM call wrapper, tool whitelist enforcement, call-limit guard, async message loop |
| `agents/coordinator.py` | `Coordinator`: keyword routing, parallel fan-out, aggregation, compliance gate dispatch |
| `agents/market_analyst.py` | Price/flows/technicals (行情) |
| `agents/research_analyst.py` | Fundamentals/valuation (财报/估值) — default agent |
| `agents/risk_assessor.py` | Exposure/macro/stress (风险) — routes to Ollama for sensitive data |
| `agents/data_agent.py` | Collection/normalization/dedup (数据) — only agent that stages raw/ |
| `agents/compliance_agent.py` | PII scan + insider timeline + source audit + explainability (合规门) |
| `agents/orchestrator.py` | `Orchestrator`: config loading, agent construction, tool registration, `run()` + `compile()` entry points |

### 3.3 Message flow (happy path)

```
1. Orchestrator.run("AAPL revenue trend")
2. → coordinator: TASK_ASSIGNMENT {query}
3. coordinator reads wiki/_index.md (deterministic, no LLM)
4. coordinator routes → research_analyst (keyword "revenue")
5. → research_analyst: TASK_ASSIGNMENT {query, wiki_summary}
6. research_analyst: query_wiki + read_raw + run_duckdb_query + LLM synthesis
   <!-- STALE-REF (v4 Build 5): run_duckdb_query is NOT a registered tool in
        the current codebase — duckdb was pruned from the runtime image per
        sbom.yaml §pruned. The research_analyst's actual tool whitelist is in
        src/config/agents.yaml; the duckdb query stub referenced here was a
        Build 1 placeholder that has since been removed. Replace this line with
        the current research_analyst tool list when refreshing the docs. -->
7. ← coordinator: TASK_RESULT {analysis, wiki_refs}
8. → compliance_agent: COMPLIANCE_CHECK {aggregate, wiki_refs}
9. compliance_agent: PII scan + insider timeline + source audit + explainability
10. ← coordinator: COMPLIANCE_DECISION {approved: true}
11. → orchestrator: FINAL_ANSWER {payload, wiki_refs}
12. Orchestrator returns payload to caller
```

Every step is logged to `logs/agent_communication.jsonl`.

### 3.4 Tool whitelist enforcement

Each agent's tool list is loaded from `agents.yaml`. The `BaseAgent.call_tool()`
method refuses any tool not in the whitelist:

```python
async def call_tool(self, tool_name, params):
    if tool_name not in self.tools:
        raise PermissionError(f"Agent {self.name} attempted disallowed tool")
```

The orchestrator registers tool implementations; an agent can only call tools
that are both whitelisted AND registered. This is defense-in-depth: a
misconfigured whitelist or a missing registration both block the call.

### 3.5 Call-limit guard

Each agent has a per-session call limit (from `agents.yaml`). Both `llm_call()`
and `call_tool()` increment the counter and refuse when exceeded:

| Agent | Limit | Rationale |
|-------|-------|-----------|
| coordinator | 20 | Routing decisions (cheap) |
| market_analyst | 15 | Tool calls + 1 LLM synthesis |
| research_analyst | 15 | Tool calls + 1 heavy LLM synthesis |
| risk_assessor | 15 | Tool calls + 1 LLM synthesis |
| data_agent | 25 | Many cheap data ops, no synthesis |
| compliance_agent | 30 | Audits every output |
| compiler | 1 | Serial — one compile at a time |

### 3.6 Degraded mode

If an LLM provider's API key is unset, the orchestrator sets that agent's
provider to `None`. The agent runs in degraded mode: tool calls still work,
but `llm_call()` raises `RuntimeError`. Agents catch this and return a
partial result (tool output only) rather than failing the whole request.

This means the system boots and answers basic queries (wiki lookups, raw
reads) without any LLM configured. LLM synthesis is a quality enhancement,
not a boot requirement.

## 4. Data flow: raw/ → wiki/

```
Build 1 (ingest)          Build 2 (compile)           Build 3 (agents)
────────────────          ──────────────────          ────────────────
adapters                  parse_local()               query_wiki()
  yfinance ──┐            (Stage 1, 0 tokens)         read_raw()
  exa ───────┤            ↓                           search_wiki()
  rss ───────┤            extract_semantic()          ↓
  inbox ─────┘            (Stage 2, cached LLM)       LLM synthesis
       │                        ↓                          ↓
compliance_gate           entity_fusion()             compliance_gate
       │                        ↓                          ↓
   raw/ ───────────────▶  wiki/  ◀────────────────  FINAL_ANSWER
  (immutable)           (synthesized)               (gated)
```

## 5. File layout (Build 2 + 3)

```
src/
├── compile/                      # Build 2
│   ├── __init__.py
│   ├── schema.py                 # 6 entity types, YAML loader, validation
│   ├── dual_stage.py             # Stage 1 + Stage 2, LLMProvider, cache
│   ├── entity_fusion.py          # Alias resolution, confidence matching
│   ├── volatility.py             # Hot/warm/cold grading, decay
│   └── compiler.py               # Main orchestrator, serial lock
├── agents/                       # Build 3
│   ├── __init__.py
│   ├── protocol.py               # AgentMessage, MessageBus, MessageLogger
│   ├── base_agent.py             # BaseAgent: LLM, tools, call limit, loop
│   ├── coordinator.py            # Decompose + route + aggregate
│   ├── market_analyst.py         # 行情
│   ├── research_analyst.py       # 财报/估值 (default)
│   ├── risk_assessor.py          # 风险 (Ollama for sensitive)
│   ├── data_agent.py             # 数据 (raw/ staging)
│   ├── compliance_agent.py       # 合规门 (gate)
│   └── orchestrator.py           # Entry point: run() + compile()
├── config/
│   ├── schema.yaml               # 6 entity types + fields + relationships
│   ├── aliases.yaml              # Bilingual alias map
│   └── agents.yaml               # Agent roles, tools, limits, LLM routing
├── INTEGRATION_CONTRACT.md       # Build 1 ↔ Build 2 (Builder A)
├── INTEGRATION_CONTRACT_B.md     # Build 2 ↔ Build 3 (this module)
└── ARCHITECTURE_BUILD2_BUILD3.md # This file
```

## 6. Key invariants preserved

| Invariant | Source | Enforcement |
|-----------|--------|-------------|
| raw/ immutable | AGENTS.md | Build 1 writes once; Build 2/3 only read |
| wiki/ synthesized | AGENTS.md | Only Compiler writes; agents read-only |
| Dual-linking | AGENTS.md | Compiler emits `[[slug|Name]] ([Name](path))` |
| Append-only log | AGENTS.md | Compiler appends to `log.md`, never edits |
| Serial compile | Task spec | `threading.Lock` in compiler.py (non-blocking) |
| Parallel ingest safe | Task spec | No lock on raw/ writes (Build 1) |
| Compliance gate | Task spec | No FINAL_ANSWER without compliance approval |
| Tool whitelist | agents.yaml | BaseAgent.call_tool() refuses non-whitelisted |
| Call limit | agents.yaml | BaseAgent._check_call_limit() per session |
| Zero-dep core | LLM-Wiki principle | stdlib only; groq/openai lazy-imported |

## 7. Integration concerns for Builder A

1. **write_raw delegation:** Build 3's `data_agent` has a `write_raw` tool
   that currently returns an empty result with a status message. To make it
   functional, it should delegate to `pipeline.ingest.IngestOrchestrator`.
   Builder A: please expose a stable async entry point on IngestOrchestrator
   that takes `(query, type)` and returns `{paths: [...]}`.

2. **Compliance gate reuse:** Build 3's `compliance_agent` lazy-imports
   `pipeline.compliance_gate.ComplianceGate`. If Builder A refactors that
   module, the import path in `compliance_agent.py:_get_gate()` must update.

3. **Shared cache directory:** Both Build 1 (`cache/hashes.json`) and
   Build 2 (`cache/semantic/`) use `cache/`. No conflict (different files),
   but the directory must be writable by both.

4. **Log paths:** Build 1 writes `logs/compliance_audit.jsonl`; Build 3
   writes `logs/agent_communication.jsonl`. Both are append-only. Ensure
   the `logs/` directory is created by whichever runs first.

5. **Config loading:** Build 3's orchestrator loads `config/agents.yaml`
   using Build 2's `_load_yaml` (from `schema.py`), which tries PyYAML then
   falls back to a minimal stdlib parser. If Builder A adds config files,
   use the same loader for consistency.
