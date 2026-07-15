"""Risk Assessor agent — portfolio exposure, industry risk, macro risk.

Domain: 持仓 / 行业 / 宏观风险 / 压力测试
Tools:  query_wiki, read_raw, search_wiki, compute_risk_metric

The risk assessor evaluates downside scenarios: portfolio concentration,
sector exposure, macro risk factors (rates, FX, geopolitical), and stress
tests. It is the agent that flags what could go wrong — the counterpart to
the research_analyst's bull case.

Per agents.yaml llm_routing, when the risk assessor handles actual position
data (sensitive), it routes to Ollama (local) to keep position data
on-machine. The orchestrator injects the appropriate provider.
"""
from __future__ import annotations

from typing import Any

from .base_agent import BaseAgent
from .protocol import AgentMessage, MessageBus, MessageType


_SYSTEM_PROMPT = """\
You are a Risk Assessor for the FinWiki knowledge base. Your domain is \
downside analysis: portfolio exposure, sector concentration, macro risk \
factors (interest rates, FX, geopolitical), and stress testing.

You answer using ONLY the wiki context and raw data provided. Never invent \
exposure figures. If position data is missing, state what is needed and \
decline to estimate exposure.

Structure your answer as:
1. Risk Summary (top 3 risks with severity HIGH/MEDIUM/LOW)
2. Exposure Analysis (concentration by sector/position if data available)
3. Macro Risk Factors (rates, FX, geopolitical — with transmission channel)
4. Stress Test Scenarios (base/bear/severe — with estimated impact)
5. Risk Mitigants (hedges, diversification, stop levels)
6. Confidence & Data Gaps

Mark sensitive data handling clearly. Confidence: high only with verified \
position data and audited financials.
"""


class RiskAssessor(BaseAgent):
    """Risk assessment: exposure, macro, stress testing."""

    def __init__(
        self,
        *,
        bus: MessageBus,
        provider: Any | None = None,
        call_limit: int = 15,
        agent_timeout: float = 120.0,
    ):
        super().__init__(
            name="risk_assessor",
            role="Risk assessment: exposure, industry, macro, stress test",
            tools=["query_wiki", "read_raw", "search_wiki",
                   "compute_risk_metric"],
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

        # query_wiki: pull risk factor concept pages
        if self.has_tool("query_wiki"):
            try:
                res = await self.call_tool("query_wiki",
                                           {"query": query, "limit": 5, "prefer": "concepts"})
                context_parts.append(f"Wiki risk concepts:\n{res.get('snippets', '')}")
                wiki_refs.extend(res.get("paths", []))
            except Exception as exc:
                context_parts.append(f"(query_wiki failed: {exc})")

        # read_raw: pull risk-related filings / news
        if self.has_tool("read_raw"):
            try:
                res = await self.call_tool("read_raw",
                                           {"query": query, "type": "articles", "limit": 3})
                context_parts.append(f"Raw risk articles:\n{res.get('snippets', '')}")
            except Exception as exc:
                context_parts.append(f"(read_raw failed: {exc})")

        # compute_risk_metric: VaR, concentration, beta exposure
        if self.has_tool("compute_risk_metric"):
            try:
                res = await self.call_tool("compute_risk_metric",
                                           {"query": query, "metrics": ["var", "concentration", "beta"]})
                context_parts.append(f"Risk metrics:\n{res.get('metrics', '')}")
            except Exception as exc:
                context_parts.append(f"(compute_risk_metric failed: {exc})")

        # LLM synthesis
        user_msg = f"User query: {query}\n\nContext:\n" + "\n\n".join(context_parts)
        try:
            result = self.llm_call(_SYSTEM_PROMPT, user_msg, max_tokens=3072)
            answer = result.get("content", "")
        except Exception as exc:
            answer = f"Risk assessment failed: {exc}"

        await self.reply(
            msg,
            message_type=MessageType.TASK_RESULT,
            payload={
                "analysis": answer,
                "domain": "risk",
                "metrics_computed": self.session.tool_calls,
            },
            wiki_refs=wiki_refs,
        )
        return False
