"""FinWiki Build 2 — Knowledge Compilation Engine.

Transforms raw sources (Builder A's output in raw/) into synthesized wiki
articles (wiki/). Extends the prototype's ingest.py / SCHEMA.md with a
typed financial schema, dual-stage extraction (0-token local parse + cached
LLM semantic extraction), entity fusion with alias resolution, and
volatility-based freshness grading.

Serial-compile invariant: only one compile run may write to wiki/ at a time.
Parallel ingest is safe; parallel compile is NOT.
"""
