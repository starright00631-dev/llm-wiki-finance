"""Data Agent — collection, normalization, deduplication, raw/ staging.

Domain: 数据收集 / 清洗 / 去重
Tools:  read_raw, write_raw, normalize_financials, deduplicate

The data agent is the only professional agent that writes to raw/ (besides
Builder A's ingest pipeline). It handles on-demand data fetches requested
by other agents: "I need the last 8 quarters of AAPL revenue" → data_agent
pulls, normalizes, dedups, and stages the result in raw/.

CRITICAL: data_agent writes go through the SAME compliance gate as Builder
A's pipeline. raw/ immutability is preserved — data_agent never overwrites;
it writes new dated files. The write_raw tool (registered by the
orchestrator) enforces this.

This agent has the highest call_limit (25) because data operations are
cheap (no LLM synthesis) but numerous.
"""
from __future__ import annotations

from typing import Any

from .base_agent import BaseAgent
from .protocol import AgentMessage, MessageBus, MessageType


_SYSTEM_PROMPT = """\
You are a Data Agent for the FinWiki knowledge base. Your job is to fetch, \
normalize, and deduplicate structured financial data, staging it in raw/ \
for the compiler.

You do NOT produce analysis — that is the research/market/risk agents' job. \
Your output is a data manifest: what you fetched, from where, how many \
records, and the raw/ paths written.

For each request:
1. Identify the data needed (ticker, metric, period)
2. Fetch via the appropriate source (yfinance for prices, filings for \
   financials, transcripts for qualitative)
3. Normalize to the AGENTS.md raw/ frontmatter format
4. Deduplicate against existing raw/ files (SHA256)
5. Report the raw/ paths written and any gaps

Never overwrite an existing raw/ file — write a new dated file instead. \
raw/ is immutable.
"""


class DataAgent(BaseAgent):
    """Data collection, normalization, dedup, raw/ staging."""

    def __init__(
        self,
        *,
        bus: MessageBus,
        provider: Any | None = None,
        call_limit: int = 25,
        agent_timeout: float = 120.0,
    ):
        super().__init__(
            name="data_agent",
            role="Data collection, normalization, dedup, raw/ staging",
            tools=["read_raw", "write_raw", "normalize_financials", "deduplicate"],
            call_limit=call_limit,
            bus=bus,
            provider=provider,
            agent_timeout=agent_timeout,
        )

    async def handle_message(self, msg: AgentMessage) -> bool:
        if msg.message_type != MessageType.TASK_ASSIGNMENT:
            return False

        query = msg.payload.get("query", "")
        wiki_refs: list[str] = []
        files_written: list[str] = []

        # Check what's already in raw/ (avoid duplicate fetches)
        existing: list[str] = []
        if self.has_tool("read_raw"):
            try:
                res = await self.call_tool("read_raw",
                                           {"query": query, "limit": 10, "list_only": True})
                existing = res.get("paths", [])
                wiki_refs.extend(existing)
            except Exception as exc:
                pass  # non-fatal — proceed to fetch

        # Normalize financials if we have existing data
        if existing and self.has_tool("normalize_financials"):
            try:
                res = await self.call_tool("normalize_financials",
                                           {"query": query, "source_paths": existing})
                context = res.get("normalized", "")
            except Exception as exc:
                context = f"(normalize failed: {exc})"
        else:
            context = "(no existing data to normalize)"

        # Deduplicate
        if self.has_tool("deduplicate"):
            try:
                res = await self.call_tool("deduplicate",
                                           {"query": query, "against": existing})
                dedup_report = res.get("report", "no duplicates found")
            except Exception as exc:
                dedup_report = f"(dedup failed: {exc})"
        else:
            dedup_report = "skipped"

        # Write new data if needed (the write_raw tool enforces compliance +
        # immutability — it won't overwrite and it runs the PII gate)
        if self.has_tool("write_raw"):
            try:
                res = await self.call_tool("write_raw",
                                           {"query": query, "type": "data"})
                files_written = res.get("paths", [])
                wiki_refs.extend(files_written)
            except Exception as exc:
                files_written = []

        # Light LLM summary of what was done (cheap, short)
        summary = (
            f"Data agent handled: {query}\n"
            f"Existing raw/ files checked: {len(existing)}\n"
            f"New files written: {len(files_written)}\n"
            f"Dedup report: {dedup_report}\n"
            f"Normalization: {context[:500]}"
        )

        await self.reply(
            msg,
            message_type=MessageType.TASK_RESULT,
            payload={
                "analysis": summary,
                "domain": "data",
                "files_written": files_written,
                "files_checked": len(existing),
            },
            wiki_refs=wiki_refs,
        )
        return False
