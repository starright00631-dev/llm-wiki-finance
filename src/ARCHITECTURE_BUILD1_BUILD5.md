# Architecture — Build 1 (Pipeline) + Build 5 (Deployment)

> Builder A owns Build 1 (数据采集管道) and Build 5 (部署与运维). This document
> explains how they connect to Build 2 (Builder B's compilation) and how Build 5
> deploys both builders' code. See `src/INTEGRATION_CONTRACT.md` for the
> binding schema details.

## 1. System overview

```
                ┌──────────────────────── Build 1 (Builder A) ────────────────────────┐
                │                                                                     │
  yfinance ──▶  │  adapters ──▶ ingest ──▶ compliance_gate ──▶ dedup ──▶ raw/         │
  exa      ──▶  │      (hard       │         (PII intercept/     (SHA256     (immutable │
  rss      ──▶  │       numbers,   │          masking, audit      cache)     write-only)│
  inbox/   ──▶  │       transcripts│          log)                                      │
                │                  ▼                                                │
                │             scheduler (APScheduler cron) + watchdog (inbox/)        │
                └─────────────────────────────┬───────────────────────────────────────┘
                                              │ writes raw/ + log.md + logs/compliance_audit.jsonl
                                              ▼
                ┌──────────────────────── Build 2 (Builder B) ────────────────────────┐
                │  reads raw/ ──▶ compile ──▶ wiki/ (concepts, topics, references)     │
                │  reads logs/compliance_audit.jsonl ──▶ compliance Lint               │
                └─────────────────────────────────────────────────────────────────────┘
                                              │
                                              ▼
                ┌──────────────────────── Build 5 (Builder A) ────────────────────────┐
                │  Docker (pipeline container) + Ollama container (intranet LLM)       │
                │  healthcheck.py enforces SLOs (99.5% up, <5min latency, 0 leakage)  │
                └─────────────────────────────────────────────────────────────────────┘
```

## 2. How Build 1 connects to Build 2

The **only** contract boundary is `raw/`. Build 1 writes immutable source
files there; Build 2 reads them for compilation.

| Build 1 writes | Build 2 reads | Purpose |
|----------------|---------------|---------|
| `raw/{type}/YYYY-MM-DD-slug.md` | compilation input | source material with frontmatter |
| `log.md` (append) | incremental compile trigger | `ingest` entries signal new raw/ |
| `logs/compliance_audit.jsonl` | compliance Lint | verify gate ran, zero leakage |
| `cache/hashes.json` | (not read by B) | dedup state (A-owned) |

Build 1 **never** touches `wiki/` — that is Build 2's domain. This preserves
the AGENTS.md invariant: raw is immutable, synthesis happens in `wiki/`.

The compliance gate runs **before** any write to `raw/`. A candidate that
fails the gate (intercept verdict) is dropped and never reaches `raw/`. This
is the zero-leakage boundary: Build 2 can trust that anything in `raw/` has
already passed PII screening.

## 3. How Build 5 deploys both builders' code

`src/deploy/` contains the deployment artifacts:

- **Dockerfile** — builds the Build 1 pipeline image. Installs the vendored
  deps from `deps/` (APScheduler, watchdog, yfinance, exa-py, duckdb). Sets
  `PYTHONPATH=/app/src` so `from pipeline...` imports resolve. The CMD starts
  the APScheduler `BackgroundScheduler` which runs the cron jobs + watchdog
  observer in-process.
  <!-- STALE-REF (v4 Build 5): the deps/ list above is the historical Build 1
       manifest. The current runtime image installs only APScheduler, watchdog,
       yfinance, exa-py, groq per sbom.yaml key_deps. duckdb is PRUNED from the
       runtime image (see sbom.yaml §pruned). The deps/ directory is retained
       on disk as an offline vendor snapshot for human inspection only and is
       NOT on PYTHONPATH. Re-verify against sbom.yaml before editing. -->
- **docker-compose.yml** — two services on an `internal: true` network (no
  host egress by default):
  - `finwiki-pipeline` — Build 1 + (Builder B's code, mounted via the same
    image or a sibling image). Volumes persist `wiki/`, `raw/`, `cache/`,
    `logs/`, `inbox/`.
  - `finwiki-ollama` — the local LLM server. Model weights persist in a named
    volume. This is the **only** LLM that touches sensitive data.
- **healthcheck.py** — pure-stdlib SLO probe, used as the Docker
  `HEALTHCHECK`. Checks Ollama reachability, `raw/` writability, dedup cache,
  zero-leakage audit log, and ingest latency < 5min.
- **ollama_config.yaml** — documents the model selection policy: local Ollama
  for sensitive data, cloud LLM permitted only for post-masking non-sensitive
  extraction.

Builder B's compilation code is deployed in the same `finwiki-pipeline`
container (or a sibling container sharing the `wiki/` and `raw/` volumes).
The scheduler triggers Build 2's compile pass after each ingest batch.

## 4. Why DuckDB replaces Elasticsearch

The proposal's core principle is **零依赖** (zero dependencies). Elasticsearch
is a Java/JVM dependency in an all-Python project — it would require:

- A JVM runtime (200+ MB) in every container
- A separate Elasticsearch cluster to operate and back up
- JVM tuning, heap management, GC pauses
- Network ports and a stateful service to secure inside the intranet

**DuckDB** is the correct replacement:

| Criterion | Elasticsearch | DuckDB |
|-----------|--------------|--------|
| Runtime | JVM (Java 17+) | Embedded C++ (no separate process) |
| Footprint | 200+ MB JVM + ES | Single `.duckdb` file, in-process |
| Dependency chain | Java, Lucene, Netty | One `pip install duckdb` (pre-built wheel) |
| Query model | REST/HTTP client | SQL via Python binding (no network) |
| FTS | Built-in | FTS5 extension (bundled) |
| Audit log retrieval | ES query DSL | `SELECT ... FROM audit WHERE ...` |
| Aligns with 零依赖? | ❌ JVM in Python project | ✅ embedded, no JVM |

For audit log retrieval (the proposal's use case), DuckDB FTS5 over the
`logs/compliance_audit.jsonl` file (or a mirrored DuckDB table) gives
full-text search without a single JVM byte. For larger structured financial
queries, DuckDB's columnar engine is purpose-built for the analytical
workloads the wiki performs (revenue timelines, margin comparisons).

If even lighter retrieval is needed, `ripgrep` over the JSONL file is a
zero-dependency fallback (rg is already a dev tool in this repo).

## 5. Ollama (sensitive) vs cloud LLM (non-sensitive)

Proposal §build-b5: *all data storage and LLM inference within the financial-
institution intranet. Only non-sensitive semantic extraction may call cloud
API (after masking).*

The compliance gate verdict determines the LLM routing:

| Gate verdict | Tier | LLM path | Rationale |
|--------------|------|----------|-----------|
| `intercept` | personal | dropped (no LLM) | Raw PII never sent anywhere |
| `mask` | sensitive | **local Ollama** | Masked text may still contain non-public material info — keep intranet |
| `pass` | public | cloud LLM permitted | No PII detected; cloud extraction allowed but local still preferred |

The Ollama server runs as a sibling container (`finwiki-ollama`) on the
internal network. The pipeline talks to it via stdlib `urllib` over
`http://finwiki-ollama:11434` — no Python `ollama` package is needed (the
`deps/ollama/` folder is the Go server source, not a Python client). This is
the most 零依赖 approach: zero extra pip packages for LLM inference.
<!-- STALE-REF (v4 Build 5): deps/ollama/ exists on disk as an offline vendor
     snapshot (the user fetched the deps tree for human inspection). It is NOT
     on PYTHONPATH, NOT bundled into the runtime image, and is NOT consumed at
     runtime — the pipeline still talks to the sibling ollama container via
     stdlib urllib only. Treat deps/ollama/ as reference material. -->

Cloud LLM keys (`GROQ_API_KEY`, `EXA_API_KEY`) are optional. In a pure-intranet
deployment they are left unset and the pipeline falls back to Ollama for all
inference. Exa (transcript search) still requires egress, but only the
**search query** (company name + quarter) leaves the intranet — the transcript
text returns inbound and is screened by the compliance gate before any LLM
sees it.

## 6. Dependency justification summary (for Leader scrutiny)

| Dep | Status | Why it's justified |
|-----|--------|--------------------|
| APScheduler | Production/Stable (5) | Required by proposal for cron scheduling. Lightweight transitive deps (anyio, attrs, tenacity, tzlocal). Rolling our own would re-implement cron parsing + tz + missed-fire recovery. |
| watchdog | Stable | Required by proposal for inbox/ monitoring. OS-native observers; tiny pure-Python fallback. Polling loop alternative burns CPU and misses atomic moves. |
| yfinance | Beta (4) | Required by proposal for hard numbers. Heavy chain (pandas, numpy, bs4, curl_cffi) BUT the alternative — LLM extraction of revenue/EPS — violates the "zero hallucination on hard numbers" principle. Prototype already depends on it. |
| exa-py | — | Required by proposal for transcripts. Pulls httpx + openai (heavier than ideal) but Exa is the prototype's chosen source and transcripts are the core qualitative input. |
| duckdb | — | Replaces Elasticsearch. Embedded C++ analytical DB, no JVM. One pip wheel. Aligns with 零依赖. |
| ollama (server) | — | Go binary in a sibling container. No Python package — we use stdlib urllib to call its REST API. Zero pip deps for LLM inference. |

**Pure-stdlib modules (zero deps):** `compliance_gate.py`, `dedup.py`,
`rss_adapter.py`, `healthcheck.py`, `ingest._load_yaml`. The security-critical
and operational-critical paths have no third-party dependencies.
