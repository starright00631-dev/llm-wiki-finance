"""Research Analyst agent — financials, industry analysis, valuation models.

Domain: 财报 / 行业 / 估值模型 (DCF, multiples)
Tools:  query_wiki, read_raw, search_wiki, compute_valuation

The research analyst answers questions about company fundamentals: revenue,
margins, EPS, balance sheet items, cash flow, industry positioning, and
valuation (DCF, comparable multiples). It is the default agent when no
keyword matches — most financial questions are fundamentally research
questions.

It pulls structured financials from raw/ (Builder A's yfinance + transcript
output) and runs valuation models via the compute_valuation tool. It does
NOT do technical analysis (market_analyst) or portfolio risk (risk_assessor).

This agent is the heaviest LLM user — it produces the equity-research-note-
quality synthesis that the prototype's fetch_live.py aimed for. Per
agents.yaml llm_routing, quality_synthesis routes to OpenAI/GPT-4.
"""
from __future__ import annotations

import json
from typing import Any

from .base_agent import BaseAgent
from .protocol import AgentMessage, MessageBus, MessageType


_SYSTEM_PROMPT = """\
You are a Research Analyst for the FinWiki knowledge base. Your domain is \
fundamental equity research: financial statements, industry analysis, and \
valuation models (DCF, comparable multiples, sum-of-the-parts).

You answer using ONLY the wiki context and raw data provided. Never invent \
financial numbers. If a metric is missing, state "Not disclosed" and note \
what filing or transcript would contain it.

Structure your answer as:
1. Company Overview (sector, business model, key segments)
2. Financial Summary (revenue, margins, EPS, cash flow — with YoY changes)
3. Industry Context (competitive position, tailwinds/headwinds)
4. Valuation (DCF or multiples, with explicit assumptions)
5. Key Risks (cross-reference risk_assessor findings if available)
6. Conclusion (bull/bear/neutral with confidence level)

Every number must cite a raw/ path or wiki/ entity page. Mark estimates \
vs. reported figures clearly. Confidence: high only for SEC-filed numbers.
"""


class ResearchAnalyst(BaseAgent):
    """Research analysis: fundamentals, industry, valuation."""

    def __init__(
        self,
        *,
        bus: MessageBus,
        provider: Any | None = None,
        call_limit: int = 15,
        agent_timeout: float = 120.0,
    ):
        super().__init__(
            name="research_analyst",
            role="Research analysis: financials, industry, valuation",
            tools=["query_wiki", "read_raw", "search_wiki",
                   "compute_valuation"],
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

        context_parts: list[str] = [f"Wiki index summary:\n{wiki_summary}"]
        wiki_refs: list[str] = []

        # query_wiki: pull entity pages for the company in question
        if self.has_tool("query_wiki"):
            try:
                res = await self.call_tool("query_wiki", {"query": query, "limit": 5})
                snippets = res.get("snippets", "")
                context_parts.append(f"Wiki entity matches:\n{snippets}")
                wiki_refs.extend(res.get("paths", []))
            except Exception as exc:
                context_parts.append(f"(query_wiki failed: {exc})")

        # read_raw: pull earnings transcripts and financial filings
        if self.has_tool("read_raw"):
            try:
                res = await self.call_tool("read_raw",
                                           {"query": query, "type": "articles", "limit": 3})
                context_parts.append(f"Raw articles:\n{res.get('snippets', '')}")
                wiki_refs.extend(res.get("paths", []))
            except Exception as exc:
                context_parts.append(f"(read_raw failed: {exc})")

        # compute_valuation: DCF / multiples
        if self.has_tool("compute_valuation"):
            try:
                res = await self.call_tool("compute_valuation",
                                           {"query": query, "method": "dcf"})
                context_parts.append(f"Valuation estimate:\n{json.dumps(res.get('valuation', {}), ensure_ascii=False)}")
            except Exception as exc:
                context_parts.append(f"(compute_valuation failed: {exc})")

        # LLM synthesis — the equity research note
        user_msg = f"User query: {query}\n\nContext:\n" + "\n\n".join(context_parts)
        try:
            result = self.llm_call(_SYSTEM_PROMPT, user_msg, max_tokens=4096)
            answer = result.get("content", "")
        except Exception as exc:
            answer = f"Research analysis failed: {exc}"

        await self.reply(
            msg,
            message_type=MessageType.TASK_RESULT,
            payload={
                "analysis": answer,
                "domain": "research",
                "valuation_computed": self.session.tool_calls > 1,
            },
            wiki_refs=wiki_refs,
        )
        return False
