# Integration Contract — Build 1 (Pipeline) ↔ Build 2 (Compilation)

> This file is the **binding contract** between Builder A (Build 1: data
> collection pipeline + Build 5: deployment) and Builder B (Build 2: wiki
> compilation). Builder A writes; Builder B reads. Any change to a schema
> below MUST be coordinated between both builders.

## 1. Contract boundary: `raw/`

Builder A **writes** to `raw/` (after compliance gate + dedup). Builder B
**reads** from `raw/` for compilation. `raw/` is **immutable** — once written,
a source file is never modified (AGENTS.md invariant).

### 1.1 Raw source file naming

Per AGENTS.md: `YYYY-MM-DD-descriptive-slug.md` (lowercase, hyphens, no special
chars, max 60 chars). The pipeline's `_slugify()` enforces this.

Examples:
```
raw/data/2026-06-24-aapl-hard-numbers.md
raw/articles/2026-06-24-apple-transcript.md
raw/articles/2026-06-24-rss-apple-q3-earnings-2026-06-24.md
raw/notes/2026-06-24-inbox-analyst-note-2026-06-24.md
```

### 1.2 Raw source frontmatter (Builder B reads these fields)

Every raw file written by `pipeline/ingest.py` has this YAML frontmatter:

```yaml
---
title: "Apple Q3 2026 Earnings Transcript"
source: "https://example.com/transcript"      # URL, filepath, or "yfinance:AAPL"
type: articles                                  # articles | papers | repos | notes | data
ingested: 2026-06-24                            # YYYY-MM-DD (UTC) — when the pipeline fetched it
disclosed: 2026-06-23                          # YYYY-MM-DD — when the issuer formally disclosed it
tags: [transcript, exa, apple]
summary: "Earnings call transcript for Apple via Exa."
sha256: "a1b2c3..."                             # 64-char hex — dedup digest
origin: exa                                     # yfinance | exa | rss | inbox | cninfo | sse | szse | akshare | tushare
compliance: passed                              # always "passed" (intercepted files never reach raw/)
---

# Disclosed-date semantics (v4 B-3 fix):
# - `disclosed:` is the date the issuer formally published the document on a
#   public disclosure channel (cninfo announcement date, exchange interim
#   filing date, official press-release date). For non-disclosed sources
#   (transcripts fetched via Exa, RSS news, inbox notes) `disclosed:` equals
#   `ingested:` — there is no separate issuer-disclosure event.
# - Build 3's compliance_agent reads `disclosed:` (via `_extract_frontmatter_date`)
#   to enforce the insider-timeline check: if `disclosed > ingested`, the source
#   may be leaking material non-public info that was only disclosed after
#   ingestion — flagged as potential MNPI and blocked.
# - Adapters that fetch from cninfo/sse/szse MUST emit `disclosed:` (the
#   upstream API returns it). Adapters without an upstream disclosure date
#   fall back to `disclosed: <ingested>`.
```

**Required fields Builder B must handle:** `title`, `source`, `type`,
`ingested`, `disclosed`, `tags`, `summary`. These match the AGENTS.md raw
source schema (`ingested`) plus the pipeline disclosure-date extension
(`disclosed`).

**Pipeline-specific fields** (`sha256`, `origin`, `compliance`): Builder B may
use these for provenance but they are not part of the AGENTS.md canonical
schema. `compliance: passed` is always present — if a candidate failed the
compliance gate it was intercepted and never written.

### 1.3 Raw body

The body is the **compliance-gated, dedup-checked** payload:
- `type: data` (yfinance) → JSON string of the hard-numbers dict
- `type: articles` (exa/rss) → plain text (transcript or announcement)
- `type: notes` (inbox) → decoded file contents

Masked PII appears as `[REDACTED:mobile]` / `[REDACTED:email]` tokens. Builder
B should treat these tokens as opaque — never attempt to reverse them.

## 2. Compliance audit log: `logs/compliance_audit.jsonl`

Builder B's **compliance Lint** reads this file. It is append-only JSONL — one
JSON object per line. Builder A appends one row per compliance decision.

### 2.1 JSONL schema

```json
{
  "candidate_id": "uuid4-string",
  "source": "exa",
  "verdict": "mask",
  "tier": "sensitive",
  "reason": "2 sensitive span(s) masked",
  "timestamp": "2026-06-24T12:34:56.789+00:00",
  "hit_count": 2,
  "hit_kinds": ["email", "mobile"],
  "hit_snippets": ["13********8", "a****@b.com"]
}
```

| Field | Type | Values |
|-------|------|--------|
| `candidate_id` | string | UUID v4 — unique per decision |
| `source` | string | `yfinance` \| `exa` \| `rss` \| `inbox` \| `unknown` |
| `verdict` | string | `intercept` \| `mask` \| `pass` |
| `tier` | string | `personal` \| `sensitive` \| `public` |
| `reason` | string | human-readable explanation |
| `timestamp` | string | ISO-8601 UTC |
| `hit_count` | int | number of PII spans detected |
| `hit_kinds` | string[] | sorted unique kinds: `id_card`, `bank_card`, `mobile`, `email` |
| `hit_snippets` | string[] | **masked** snippets only — raw PII NEVER appears here |

### 2.2 Lint expectations for Builder B

- `verdict: intercept` rows indicate the gate **blocked** a candidate (good —
  zero leakage). The candidate never reached `raw/`.
- `verdict: mask` rows indicate PII was masked; the masked text reached `raw/`.
- `verdict: pass` rows indicate no PII detected.
- A missing or unparseable audit log is a **compliance failure** — the gate
  cannot prove it ran. Builder B's Lint should flag this.
- `hit_snippets` must NEVER contain raw PII. If Builder B's Lint finds a raw
  身份证号 / 银行卡号 / 手机号 pattern in any `hit_snippets` value, that is a
  critical security defect.

## 3. Dedup cache: `cache/hashes.json`

Builder B does **not** read this file directly, but Builder B's agents may
share the `cache/` directory. The structure:

```json
{
  "<sha256-hex>": {
    "path": "raw/articles/2026-06-24-apple-transcript.md",
    "source": "exa",
    "ts": "2026-06-24T12:34:56.789+00:00"
  }
}
```

## 4. Shared semantic cache: `cache/semantic/`

Builder B's compilation agents MAY use `cache/semantic/` for their own
embeddings / intermediate artifacts. Builder A does not write here. The
directory is created lazily by Builder B. Suggested layout (Builder B owns):

```
cache/
├── hashes.json              # Builder A (dedup)
└── semantic/                # Builder B (compilation) — NOT written by Build 1
    ├── embeddings/          # per-source embedding cache
    └── extractions/         # per-source LLM extraction cache
```

## 5. Activity log: `log.md`

Builder A appends to `log.md` in the AGENTS.md format:

```
## [2026-06-24] ingest | exa: Apple Q3 transcript -> raw/articles/2026-06-24-apple-transcript.md (pages: raw/articles/2026-06-24-apple-transcript.md)
```

Builder B may read `log.md` to discover recently-ingested sources for
incremental compilation. The `ingest` operation tag is the signal that new
`raw/` content is available.

## 6. What Builder A does NOT do

- Builder A does **not** write to `wiki/` — that is Builder B's domain
  (compilation).
- Builder A does **not** create `_index.md` files in `raw/` subdirectories —
  Builder B's Lint (`--fix`) handles index regeneration per AGENTS.md.
- Builder A does **not** call the LLM for compilation — only the optional
  `llm_classifier` hook in the compliance gate, which runs on the **local
  Ollama** LLM (never cloud) for sensitive narrative classification.

## 7. Environment variables

| Variable | Used by | Purpose |
|----------|---------|---------|
| `EXA_API_KEY` | exa_adapter | Exa transcript/news search |
| `GROQ_API_KEY` | (optional) cloud LLM | Post-masking non-sensitive extraction only |
| `OLLAMA_HOST` | healthcheck, deploy | Ollama server hostname (default `localhost`) |
| `OLLAMA_PORT` | healthcheck, deploy | Ollama server port (default `11434`) |
| `FINWIKI_ROOT` | ingest, healthcheck | Wiki root path (default `.`) |
