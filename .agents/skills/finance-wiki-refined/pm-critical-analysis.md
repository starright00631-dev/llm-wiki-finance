---
name: pm-critical-analysis
description: "Refined PM toolkit for the llm-wiki-finance project. Combines strategy-red-team, pre-mortem, intended-vs-implemented, prioritize-assumptions, and shipping-artifacts — each adapted to the 600353 旭光电子 real case. Every agent in an agent-loop MUST load this skill and use at least one method. Findings must cite code (file + line) or wiki content (path + quote); hand-wavy findings are rejected."
---

# PM Critical Analysis: Refined Toolkit for the Finance Wiki

Five PM methods, refined for a project where the proposal HTML promises 5 Build modules, 7 engineering gaps, and 3 personas — and the code has 95 .py files, 5 compiled articles, and 13 audit gates. The gap between promise and reality is where this skill operates.

---

## Method 1: Strategy Red-Team — Attack the Load-Bearing Claims

**Use when:** stress-testing the proposal HTML against the actual implementation.

You are a sharp, fair adversary reviewing the project's claims. The goal is a sharper decision, not a longer risk list. Five real kill-assumptions with tests beat twenty generic risks.

### The 5 load-bearing claims to attack (from proposal HTML + audit)

**Claim 1: "Compile once, reuse forever" (value proposition)**
- **Fails if:** the compiled wiki articles are too thin to reuse. Real case: `topics/company-600353/wiki/concepts/_index.md` has 3 articles, all tagged only `target-price, valuation` — no industry, risk-factor, catalyst, or thesis-pillar articles. A senior analyst cannot "reuse forever" 3 target-price stubs.
- **Evidence to get this week:** query the wiki for "氮化铝" (AlN — the core catalyst in the 浙商 report) and count how many articles mention it. If 0, the compile-once promise is broken at the entity level.
- **Kill criterion:** if <50% of the catalysts named in `raw/papers/` appear in `wiki/concepts/`, the value proposition is contradicted.
- **Cheapest test:** `grep -r "氮化铝\|核聚变\|真空灭弧室" topics/company-600353/wiki/` — if these catalyst terms from the raw papers don't appear in the compiled wiki, the compiler is dropping thesis pillars.

**Claim 2: "Decision-grade artifacts" (proposal §value-prop)**
- **Fails if:** the artifacts contain missing values or placeholders. Real case: compiled summaries say "营收元，归母净利润元" — the number between label and unit is missing. This is a defect, not a decision-grade artifact.
- **Evidence to get this week:** read all 3 compiled articles in `topics/company-600353/wiki/concepts/` and count empty/missing numeric fields.
- **Kill criterion:** if any compiled article has a "label + unit with no number" pattern, the decision-grade claim is contradicted for that article.
- **Cheapest test:** `grep -E "(营收|净利润|EPS|PE)元" topics/company-600353/wiki/` — matches indicate missing values.

**Claim 3: "12-gate audit" (proposal Build 4)**
- **Fails if:** the gates don't actually catch fabrication. Real case: the project has 13 gates (g1..g13), but Gate 4 had false positives (now fixed) and the PII gate had a FATAL variable-name mismatch (`decision.pii_hits` vs `GateDecision.hits`) in a prior build.
- **Evidence to get this week:** run `_test_gates.py` and confirm 34/34 pass. Then inject a fabricated number into a test extract and verify the gate catches it.
- **Kill criterion:** if any fabricated number passes all gates, the audit claim is contradicted.
- **Cheapest test:** the existing `test-no-fabricated-data.sh` + `_test_gates.py` — both must pass.

**Claim 4: "Multi-agent orchestration" (proposal Build 3)**
- **Fails if:** the agents cannot actually compute. Real case: `orchestrator.py` lines 22-25 explicitly state compute tools are stubs returning `"not_implemented"`. The agents can read and write, but cannot value a company.
- **Evidence to get this week:** attempt to compute a DCF or PE ratio through the agent layer.
- **Kill criterion:** if 0/3 compute tools return real values, the orchestration claim is contradicted for the "投资论点验证" high-fit scenario.
- **Cheapest test:** grep for `not_implemented` in `src/agents/` — every hit is a deferred capability.

**Claim 5: "Real-time data" (proposal §gap, HIGH severity)**
- **Fails if:** no streaming or push ingestion exists. Real case: all 8 adapters are batch/scheduled pull. `watchdog_monitor.py` watches the local filesystem only.
- **Evidence to get this week:** search for WebSocket, SSE ingestion, or push subscriptions in `src/pipeline/`.
- **Kill criterion:** if 0 push-based ingestion paths exist, the real-time claim is contradicted. (Note: this is a known gap — the question is whether it blocks the MVP.)
- **Cheapest test:** `grep -rE "websocket|sse|EventSource|push" src/pipeline/` — empty result confirms the gap.

### Output format (make it screenshot-native)

```
## Red-Team: [claim in one line]

### Top Kill-Assumptions (ranked)
For each (3-5 max):
- **Claim:** [the load-bearing assertion]
- **Fails if:** [concrete, falsifiable condition]
- **Evidence to get this week:** [specific file, line, or grep]
- **Kill criterion:** [threshold]
- **Cheapest test:** [smallest experiment]

### What's Well-Reasoned
[State explicitly what holds up — and why. Don't manufacture doubt.]

### What I Couldn't Assess
[Gaps where the plan didn't give enough to judge.]
```

---

## Method 2: Pre-Mortem — Tigers, Paper Tigers, Elephants

**Use when:** preparing for launch or stress-testing the current state.

### Tigers (real risks, based on 600353 evidence)

1. **Metadata bug undermines decision-grade claim.** `topics/company-600353/wiki/concepts/_index.md` contains "营收元，归母净利润元" — missing numbers. **Launch-blocking.** Mitigation: fix the structured extractor to populate numeric fields, or regenerate the index. Owner: compile module. Due: immediately.

2. **Knowledge base is 1% of roadmap target.** 5 compiled articles vs 500-article Month-3 milestone. **Launch-blocking for "research report compilation" scenario.** Mitigation: this is operational (ingest more), not code. But the compiler must be proven to scale. Owner: pipeline. Due: before claiming "compiled knowledge base."

3. **No requirements.txt / pyproject.toml.** Python deps unpinned. A new contributor cannot reproduce the environment. **Fast-follow.** Mitigation: generate `requirements.txt` from imports. Owner: dev. Due: within 30 days.

### Paper Tigers (overblown concerns)

1. **"Only 1 ticker ingested."** The architecture is ticker-agnostic (`cross_broker.py` takes N extracts). 600353 is a valid beachhead (3 brokers, 3 dates, real catalysts). Scaling to more tickers is operational, not architectural. **Track, don't block.**

2. **"LLM provider mismatch (Claude absent)."** The proposal names Claude/GPT-4/Ollama; the code uses groq/ollama/openai/GLM-4-Flash. GLM-4-Flash works for extraction at temp=0.0. Provider swap is a config change, not an architectural risk. **Track.**

### Elephants (unspoken, needs investigation)

1. **The numerical compute engine is deferred indefinitely.** The orchestrator docstring says "Build 4+ scope" but Build 4 (compliance) is the most complete module. When does "Build 4+" arrive? Two of the four high-fit scenarios ("投资论点验证", "知识新鲜度管理") depend on compute. **Investigate:** is there a roadmap for compute, or is the project permanently a "compile + audit" tool without valuation?

2. **No project-level README.** The top-level `README.md` is the upstream `nvk/llm-wiki` v0.12.0 README. A senior analyst visiting the repo cannot tell what ICM-Marcus is. **Investigate:** is this intentional (the project is a pretotype) or an oversight?

---

## Method 3: Intended vs. Implemented — Audit the Gap

**Use when:** documented intent exists (proposal HTML, AGENTS.md, CLAUDE.md, config yamls) and you need to find where code diverges.

### Method

1. **Establish intent.** Read the proposal HTML, AGENTS.md, CLAUDE.md, and `src/config/*.yaml` as claims to verify.
2. **Gather implementation evidence.** Cite file + line. "It's probably handled upstream" is not evidence.
3. **Compare claim to code, one boundary at a time.**
4. **Classify each mismatch by whether it matters.** A mismatch matters when crossing it lets a real actor reach data, money, or a fabricated claim.
5. **Avoid hand-wavy findings.** Every finding names: documented intent (quote), implemented reality (cite code), attacker/victim (who is misled), concrete fix.

### The 5 audits to run on this project

**Audit A: Gates vs. compliance_rules.yaml**
- **Intent:** `src/config/compliance_rules.yaml` declares the rules.
- **Implementation evidence:** `src/audit_mechanical/g1_*.py` through `g13_*.py` enforce them.
- **Check:** does every rule in the yaml have a corresponding gate? Does every gate cite its rule?

**Audit B: Adapters vs. sources.yaml**
- **Intent:** `src/config/sources.yaml` declares the data sources.
- **Implementation evidence:** `src/pipeline/adapters/cninfo.py`, `szse.py`, `sse.py`, `tushare.py`, `akshare.py`, `yfinance.py`, `rss.py`, `exa.py`.
- **Check:** does every declared source have an adapter? Does every adapter cite its source? Are the cninfo/sse/szse adapters extracting real PDF text (per project_memory constraint) or writing metadata stubs?

**Audit C: Orchestrator vs. agents.yaml**
- **Intent:** `src/config/agents.yaml` declares roles, tool whitelists, call limits, llm_routing.
- **Implementation evidence:** `src/agents/orchestrator.py` loads it and instantiates agents.
- **Check:** are all declared agents instantiated? Are tool whitelists enforced? Is the serial-compile invariant (threading.Lock) actually held during compile?

**Audit D: Web routes vs. proposal API promises**
- **Intent:** proposal HTML §build-5 implies a multi-user API.
- **Implementation evidence:** `web/server.js` has 11 routes.
- **Check:** does every proposal-promised endpoint exist? Are there documented-but-unenforced routes (e.g., admin endpoints without auth)?

**Audit E: Wiki content vs. raw sources (the canonical audit)**
- **Intent:** AGENTS.md §Core Principles #4 — "Articles are synthesized, not copied."
- **Implementation evidence:** `topics/company-600353/wiki/concepts/*.md` vs. `topics/company-600353/raw/papers/*.md`.
- **Check:** does every claim in a wiki article trace to a raw source? Are there fabricated numbers? Are catalysts (氮化铝, 核聚变, 真空灭弧室) from the raw papers represented in the wiki?

### What counts as a finding

- **Intent:** a documented rule, boundary, scope, or claim in proposal/AGENTS/CLAUDE/config.
- **Implementation evidence:** a cited enforcement point (or its provable absence) in the code.
- **A mismatch that matters:** doc says one thing, code does another, and the difference crosses a trust, cost, data, or fabrication boundary.

**Documented-but-unenforced is a finding on its own.** Undocumented-but-enforced is usually fine (flag for doc update). Never fabricate intent to manufacture a gap.

---

## Method 4: Prioritize Assumptions — ICE × Risk Matrix

**Use when:** you have a list of refinements to prioritize.

### ICE Framework (adapted for this project)

For each proposed refinement, score:
- **Impact** (1-10): How much does this advance the proposal's high-fit scenarios? (research report compilation, investment thesis verification, knowledge freshness, compliance audit)
- **Confidence** (1-10): How certain are we that this refinement is correct and will work?
- **Ease** (1-10): How cheap is it to implement and verify? (1 = multi-week refactor, 10 = one-line fix)

**ICE Score = Impact × Confidence × Ease**

### Risk = (1 - Confidence) × Effort

Categorize each refinement:
- **Low Impact, Low Risk → Defer** until higher-priority items are addressed.
- **High Impact, Low Risk → Proceed** (implement now).
- **Low Impact, High Risk → Reject** (not worth the investment).
- **High Impact, High Risk → Experiment** (design a test first).

### The current refinement queue (pre-scored from the audit)

| Refinement | Impact | Confidence | Ease | ICE | Risk | Verdict |
|---|---|---|---|---|---|---|
| Fix "营收元" metadata bug | 9 | 9 | 8 | 648 | 0.18 | **Proceed** |
| Add project README | 6 | 9 | 9 | 486 | 0.11 | **Proceed** |
| Add requirements.txt | 7 | 9 | 9 | 567 | 0.11 | **Proceed** |
| Implement compute engine | 10 | 4 | 2 | 80 | 5.40 | **Experiment** (big refinement — needs clear reason) |
| Expand knowledge base to 500 articles | 8 | 8 | 3 | 192 | 0.75 | **Defer** (operational, not code) |
| Add Claude as LLM provider | 5 | 8 | 6 | 240 | 0.25 | **Defer** (GLM-4-Flash works for MVP) |
| Add real-time data ingestion | 8 | 3 | 2 | 48 | 7.00 | **Reject** for MVP (huge refinement, low confidence) |

---

## Method 5: Shipping Artifacts — The Docs That Make This Reviewable

**Use when:** documenting the codebase for handoff or audit.

### Core docs this project needs (current state)

| Doc | Status | Action |
|---|---|---|
| `architecture.md` | **Missing** (4 inline `ARCHITECTURE_*.md` in `src/` exist but no top-level doc) | Write a top-level `docs/architecture.md` that references the inline docs |
| `flows.md` | **Missing** | Document the upload → pipeline → wiki flow with authz checks |
| `permissions.md` | **Missing** (only `rate_limiter.js` exists) | Document: who can upload, who can query, who can compile |
| `variables.md` | **Missing** (`.env.example` exists) | Map LLM_API_KEY, LLM_BASE_URL, PORT to risk |
| `tests.md` | **Missing** | Map the 26 test files to the rules they verify |

### Conditional docs

| Doc | Status | Action |
|---|---|---|
| `cron.md` | **Applies** (`scheduler.py` exists) | Document the scheduled ingest jobs |
| `automation.md` | **Applies** (13 agents, LLM workflows) | Document each agent's trigger, tools, output contract, kill switch |
| `emails.md` | **Does not apply** | One line in architecture.md: "No email — no emails.md." |
| `seo.md` | **Does not apply** | One line: "Internal tool — no seo.md." |

---

## Notes for Agent-Loop Operation

- **Every agent in a loop loads this skill** and uses at least one method.
- **Every finding cites code** (file + line) or wiki content (path + quote). Hand-wavy findings are rejected by the reviewer.
- **The reviewer tightens gates:** a finding without a cited file is a question, not a finding.
- **Memory layer:** shared findings go into a synthesis doc; do not re-derive what another agent already established.
- **Anti-fabrication:** if you cannot verify a claim against the code, say "I couldn't assess" — do not invent evidence.

---

### Further Reading

- [Strategy Red-Team original](https://www.productcompass.pm/p/how-to-manage-risks-as-a-product-manager)
- [Pre-Mortem original](https://www.productcompass.pm/p/how-to-run-pre-mortem-template)
- [Assumption Prioritization Canvas](https://www.productcompass.pm/p/assumption-prioritization-canvas)
- Project-specific: `AGENTS.md` (llm-wiki protocol), `CLAUDE.md` (dev guide), `llm-wiki-finance-proposal.html` (the contract)
