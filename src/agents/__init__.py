"""FinWiki Build 3 — Multi-Agent Orchestration Layer.

Three-layer architecture:
  Coordinator → Professional Agents (market/research/risk/data) → Compliance Agent

Key invariant: "parallel ingest safe, parallel compile unsafe."
Search and ingest run in parallel (asyncio); compile runs serially behind a lock.

Built on asyncio (stdlib), NOT LangGraph. See ARCHITECTURE_BUILD2_BUILD3.md
for the justification.
"""
