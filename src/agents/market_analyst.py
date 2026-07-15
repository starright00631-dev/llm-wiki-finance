"""Market Analyst agent — price action, capital flows, technical indicators.

Domain: 行情 / 资金流 / 技术指标 / 板块轮动
Tools:  query_wiki, read_raw, search_wiki, compute_technical_indicator

The market analyst answers questions about price movement, trading volume,
capital flows, sector rotation, and technical indicators (MA, RSI, MACD,
Bollinger Bands). It pulls hard numbers from raw/ (Builder A's yfinance
adapter output) and qualitative context from wiki/ (compiled entity pages).

It does NOT do fundamental valuation (that's research_analyst) or portfolio
risk (that's risk_assessor). The coordinator routes based on keywords.
"""
from __future__ import annotations

from typing import Any

from .base_agent import BaseAgent
from .protocol import AgentMessage, MessageBus, MessageType


_SYSTEM_PROMPT = """\
You are a Market Analyst for the FinWiki knowledge base. Your domain is \
market microstructure and technical analysis: price action, volume, capital \
flows, sector rotation, and technical indicators (MA, RSI, MACD, Bollinger).

You answer using ONLY the wiki context and raw data provided to you. \
Never invent prices or numbers. If the data is missing, say so explicitly \
and note what should be ingested.

Structure your answer as:
1. Price Action Summary (with specific numbers and dates)
2. Volume & Capital Flow Analysis
3. Technical Indicator Readings (MA, RSI, MACD as available)
4. Sector Rotation Context (if applicable)
5. Key Levels to Watch

Cite every number with a wiki_refs or raw/ path. Confidence: high only if \
the underlying data is from a primary source (exchange feed, yfinance pull).
"""


class MarketAnalyst(BaseAgent):
    """Market analysis: price, flows, technicals."""

    def __init__(
        self,
        *,
        bus: MessageBus,
        provider: Any | None = None,
        call_limit: int = 15,
        agent_timeout: float = 120.0,
    ):
        super().__init__(
            name="market_analyst",
            role="Market analysis: price action, capital flows, technicals",
            tools=["query_wiki", "read_raw", "search_wiki",
                   "compute_technical_indicator"],
            call_limit=call_limit,
            bus=bus,
            provider=provider,
            agent_timeout=agent_timeout,
        )

    async def handle_message(self, msg: AgentMessage) -> bool:
        if msg.message_type != MessageType.TASK_ASSIGNMENT:
            return False

        query = msg.payload.get("query", "")
        wiki_summary = msg.payload.get("wiki_summary", "")

        # Gather context using whitelisted tools
        context_parts: list[str] = [f"Wiki index summary:\n{wiki_summary}"]

        # query_wiki: pull relevant entity pages
        if self.has_tool("query_wiki"):
            try:
                res = await self.call_tool("query_wiki", {"query": query, "limit": 5})
                context_parts.append(f"Wiki matches: {res.get('snippets', '')}")
            except Exception as exc:
                context_parts.append(f"(query_wiki failed: {exc})")

        # read_raw: pull recent market data files
        if self.has_tool("read_raw"):
            try:
                res = await self.call_tool("read_raw",
                                           {"query": query, "type": "data", "limit": 3})
                context_parts.append(f"Raw data: {res.get('snippets', '')}")
            except Exception as exc:
                context_parts.append(f"(read_raw failed: {exc})")

        # compute_technical_indicator: if price data is available
        if self.has_tool("compute_technical_indicator"):
            try:
                res = await self.call_tool("compute_technical_indicator",
                                           {"query": query, "indicators": ["ma20", "rsi", "macd"]})
                context_parts.append(f"Technical indicators: {res.get('indicators', '')}")
            except Exception as exc:
                context_parts.append(f"(compute_technical_indicator failed: {exc})")

        # LLM synthesis
        user_msg = f"User query: {query}\n\nContext:\n" + "\n\n".join(context_parts)
        wiki_refs: list[str] = []
        try:
            result = self.llm_call(_SYSTEM_PROMPT, user_msg, max_tokens=2048)
            answer = result.get("content", "")
        except Exception as exc:
            answer = f"Market analysis failed: {exc}"

        await self.reply(
            msg,
            message_type=MessageType.TASK_RESULT,
            payload={
                "analysis": answer,
                "domain": "market",
                "indicators_computed": self.session.tool_calls,
            },
            wiki_refs=wiki_refs,
        )
        return False
