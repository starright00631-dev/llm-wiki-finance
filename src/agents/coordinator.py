"""Coordinator agent — decomposes user requests and routes subtasks.

The coordinator is the entry point of the agent layer. It:
  1. Reads wiki/_index.md and config.md to understand the wiki's current state.
  2. Decomposes a user request into subtasks.
  3. Assigns each subtask to the appropriate professional agent
     (market_analyst, research_analyst, risk_assessor, data_agent).
  4. Aggregates the subtask results.
  5. Sends the aggregate to the compliance_agent for gating.
  6. On approval, emits a FINAL_ANSWER back to the orchestrator.

The coordinator NEVER writes to wiki/ (can_compile: false) and NEVER calls
the LLM for synthesis — it only routes. Synthesis is the professional agents'
job. This separation keeps the coordinator cheap and auditable.

Decomposition strategy (v4 Build 3 — two-stage routing):
  - Stage 1 (keyword pass, fast + exact): the coordinator matches the query
    against per-agent keyword sets:
      "price" / "行情" / "技术"      → market_analyst
      "财报" / "估值" / "DCF" / "industry" → research_analyst
      "风险" / "risk" / "持仓" / "exposure" → risk_assessor
      "数据" / "data" / "fetch" / "拉取"   → data_agent
    If a request spans multiple domains, it fans out to several agents in
    parallel (asyncio.gather) and aggregates.
  - Stage 2 (semantic fallback, deterministic): when keyword routing returns
    NO matches, the coordinator scores the query against broader per-agent
    domain dictionaries (_SEMANTIC_DOMAINS, ~30 terms each, EN+CN) by
    absolute term-frequency count. Agents whose match count meets or exceeds
    _SEMANTIC_THRESHOLD (=2) are routed. This catches queries that use
    domain-specific vocabulary the keyword set doesn't enumerate (e.g.
    "bollinger bands", "sharpe ratio", "去重") without invoking the LLM.
  - Stage 3 (default fallback): if both stages return no matches, the
    research_analyst handles the request.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from .base_agent import BaseAgent
from .protocol import (
    AgentMessage, MessageBus, MessageType, make_message, new_task_id,
)


# ── Routing rules (keyword → agent) ──────────────────────────────────────────
# Order matters: first match wins. Kept as a list of (keywords, agent) tuples
# so the routing is transparent and auditable in the JSONL log.

_ROUTING_RULES: list[tuple[set[str], str]] = [
    # Market analyst: price action, flows, technicals
    ({"price", "行情", "技术", "technical", "capital flow", "资金流",
      "sector rotation", "板块", "momentum", "趋势", "volume", "成交量"},
     "market_analyst"),
    # Research analyst: fundamentals, valuation, industry
    ({"财报", "earnings", "估值", "valuation", "dcf", "industry", "行业",
      "fundamental", "基本面", "multiple", "倍数", "margin", "利润率",
      "revenue", "收入", "eps", "guidance", "指引"},
     "research_analyst"),
    # Risk assessor: risk, exposure, stress test
    ({"风险", "risk", "持仓", "exposure", "position", "stress", "压力",
      "macro", "宏观", "volatility", "波动", "drawdown", "回撤"},
     "risk_assessor"),
    # Data agent: fetch, normalize, dedup
    ({"数据", "data", "fetch", "拉取", "获取", "normalize", "清洗",
      "dedup", "去重", "collect", "收集"},
     "data_agent"),
]

_DEFAULT_AGENT = "research_analyst"

# v4 Build 3: semantic-routing fallback threshold. When keyword routing
# returns no matches, the semantic router scores the query against broader
# domain dictionaries. If the absolute match count meets or exceeds this
# threshold, the query is routed to that agent. Below the threshold, the
# default agent (research_analyst) handles it. This keeps routing
# deterministic and auditable — no LLM call, no randomness, just
# term-frequency counting. A threshold of 2 means the query must mention
# at least 2 domain-specific terms to be routed via the semantic fallback.
_SEMANTIC_THRESHOLD = 2


# ── Semantic domain dictionaries (Build 3) ─────────────────────────────────
# Broader than the keyword rules above. Used ONLY when keyword routing
# returns no matches. Each dictionary is a set of terms that semantically
# belong to the agent's domain. Scoring is normalized overlap (matched /
# domain_size) so larger dictionaries don't dominate.

_SEMANTIC_DOMAINS: dict[str, set[str]] = {
    "market_analyst": {
        # Price action, flows, technicals — broader synonyms
        "trend", "trending", "breakout", "support", "resistance",
        "moving average", "rsi", "macd", "bollinger", "stochastic",
        "overbought", "oversold", "bullish", "bearish", "sentiment",
        "flow", "inflow", "outflow", "liquidity", "bid", "ask",
        "spread", "depth", "order book", "level 2", "tape",
        "relative strength", "outperform", "underperform",
        "rotation", "cyclical", "defensive", "growth", "value",
        "篮子", "配置", "调仓", "建仓", "减仓", "加仓",
        "趋势线", "支撑位", "阻力位", "突破", "回调",
    },
    "research_analyst": {
        # Fundamentals, valuation, industry — broader synonyms
        "income statement", "balance sheet", "cash flow",
        "ebitda", "ebit", "net income", "gross profit", "operating income",
        "shareholders equity", "return on equity", "roa", "roe", "roic",
        "wacc", "discount rate", "terminal value", "perpetuity",
        "comparable", "comp", "peer", "benchmark", "multiple expansion",
        "margin compression", "margin expansion", "operating leverage",
        "same store sales", "sss", "arpu", "churn", "retention",
        "tam", "sam", "som", "market size", "market share",
        "指引", "业绩", "营收", "净利", "毛利", "营业利润",
        "现金流", "资产负债表", "利润表", "估值模型", "可比公司",
        "市盈率", "市净率", "市销率", "企业价值", "终值",
    },
    "risk_assessor": {
        # Risk, exposure, stress test — broader synonyms
        "var", "value at risk", "expected shortfall", "es", "tail risk",
        "black swan", "grey rhino", "concentration", "correlation",
        "beta", "alpha", "sharpe", "sortino", "max drawdown", "mdd",
        "volatility skew", "vol smile", "implied vol", "realized vol",
        "duration", "convexity", "dv01", "key rate",
        "stress scenario", "adverse", "shock", "tail event",
        "limit", "breach", "utilization", "threshold",
        "回撤", "最大回撤", "在险价值", "尾部风险", "压力测试",
        "集中度", "相关性", "久期", "凸性", "风险敞口",
    },
    "data_agent": {
        # Fetch, normalize, dedup — broader synonyms
        "pull", "scrape", "crawl", "download", "export", "import",
        "csv", "json", "parquet", "feather", "arrow",
        "schema", "column", "row", "dtype", "index",
        "merge", "join", "concat", "groupby", "pivot",
        "missing", "null", "nan", "impute", "interpolate",
        "outlier", "anomaly", "normalize", "standardize", "scale",
        "duplicate", "unique", "nunique", "value counts",
        "抓取", "爬取", "下载", "导出", "导入",
        "合并", "连接", "去重", "缺失值", "异常值", "标准化",
    },
}


def _semantic_route(query: str) -> list[str]:
    """Semantic-routing fallback (Build 3).

    Scores the query against broader domain dictionaries by counting
    domain-specific term matches. Returns agents whose absolute match count
    meets or exceeds ``_SEMANTIC_THRESHOLD``. Deterministic and auditable —
    no LLM, no randomness, just term-frequency counting.

    Only runs when keyword routing (``route_request``) returns no matches.
    The match counts are logged in the routing audit trail so the operator
    can see why a query was routed to a particular agent.
    """
    q = query.lower()
    scored: list[tuple[str, int]] = []
    for agent, domain in _SEMANTIC_DOMAINS.items():
        matched_count = sum(1 for term in domain if term in q)
        if matched_count >= _SEMANTIC_THRESHOLD:
            scored.append((agent, matched_count))
    # Sort by match count descending (most specific domain first)
    scored.sort(key=lambda x: x[1], reverse=True)
    return [agent for agent, _ in scored]


def route_request(query: str) -> list[str]:
    """Determine which agent(s) should handle a request.

    Two-stage routing (v4 Build 3):
      1. Keyword pass (fast, exact) — checks ``_ROUTING_RULES``.
      2. Semantic fallback (deterministic) — if no keyword matches, scores
         the query against ``_SEMANTIC_DOMAINS`` and routes to agents
         whose normalized overlap exceeds ``_SEMANTIC_THRESHOLD``.

    Returns a list of agent names (may be >1 for multi-domain queries).
    Falls back to ``_DEFAULT_AGENT`` (research_analyst) only if both stages
    return no matches.
    """
    q = query.lower()
    matched: list[str] = []
    # Stage 1: keyword pass (exact substring match)
    for keywords, agent in _ROUTING_RULES:
        if any(kw.lower() in q for kw in keywords):
            if agent not in matched:
                matched.append(agent)
    if matched:
        return matched
    # Stage 2: semantic fallback (deterministic term-frequency scoring)
    semantic_matched = _semantic_route(query)
    if semantic_matched:
        return semantic_matched
    # Stage 3: default fallback
    return [_DEFAULT_AGENT]


# ── Coordinator ──────────────────────────────────────────────────────────────

class Coordinator(BaseAgent):
    """Decomposes requests, routes subtasks, aggregates results.

    The coordinator's `handle_message` expects:
      - TASK_ASSIGNMENT from the orchestrator (the user query in payload["query"])
    It emits:
      - TASK_ASSIGNMENT to each routed professional agent (parallel)
      - COMPLIANCE_CHECK to compliance_agent with the aggregated result
      - FINAL_ANSWER to the orchestrator (sender) on approval
    """

    def __init__(
        self,
        *,
        bus: MessageBus,
        wiki_root: Path,
        provider: Any | None = None,
        call_limit: int = 20,
        agent_timeout: float = 120.0,
    ):
        super().__init__(
            name="coordinator",
            role="Decomposes requests, routes subtasks, aggregates results",
            tools=["read_wiki_index", "read_wiki_config", "read_raw_index",
                   "assign_task", "aggregate_results"],
            call_limit=call_limit,
            bus=bus,
            provider=provider,
            agent_timeout=agent_timeout,
        )
        self.wiki_root = Path(wiki_root)
        self._pending: dict[str, asyncio.Future[AgentMessage]] = {}

    async def handle_message(self, msg: AgentMessage) -> bool:
        if msg.message_type == MessageType.TASK_ASSIGNMENT:
            return await self._handle_user_request(msg)
        if msg.message_type == MessageType.TASK_RESULT:
            return await self._handle_subtask_result(msg)
        if msg.message_type == MessageType.COMPLIANCE_DECISION:
            return await self._handle_compliance_decision(msg)
        if msg.message_type == MessageType.ERROR:
            # A sub-agent errored. If we were waiting on it, resolve the future.
            fut = self._pending.pop(msg.parent_msg_id, None) if msg.parent_msg_id else None
            if fut and not fut.done():
                fut.set_exception(RuntimeError(msg.payload.get("error", "sub-agent error")))
            return False
        return False

    # ── Step 1: decompose + dispatch ─────────────────────────────────────────

    async def _handle_user_request(self, msg: AgentMessage) -> bool:
        query = msg.payload.get("query", "")
        if not query:
            await self.reply(msg, message_type=MessageType.ERROR,
                             payload={"error": "empty query"})
            return False

        # Read wiki index for context (cheap, deterministic)
        wiki_summary = self._read_wiki_index_summary()

        # Route
        targets = route_request(query)

        # Fan out subtasks in parallel
        subtask_payload = {
            "query": query,
            "wiki_summary": wiki_summary,
            "parent_task_id": msg.task_id,
        }
        futures: list[asyncio.Future[AgentMessage]] = []
        for agent_name in targets:
            sub = make_message(
                task_id=msg.task_id,
                from_agent=self.name,
                to_agent=agent_name,
                message_type=MessageType.TASK_ASSIGNMENT,
                payload=subtask_payload,
                parent_msg_id=msg.msg_id,
            )
            fut: asyncio.Future[AgentMessage] = asyncio.get_event_loop().create_future()
            self._pending[sub.msg_id] = fut
            futures.append(fut)
            await self.send(sub)

        # Aggregate as results arrive
        results: list[dict[str, Any]] = []
        wiki_refs: list[str] = []
        for fut in futures:
            try:
                result_msg = await asyncio.wait_for(fut, timeout=120.0)
                results.append({
                    "agent": result_msg.from_agent,
                    "payload": result_msg.payload,
                })
                wiki_refs.extend(result_msg.wiki_refs)
            except asyncio.TimeoutError:
                results.append({"agent": "unknown", "payload": {"error": "timeout"}})
            except Exception as exc:
                results.append({"agent": "unknown", "payload": {"error": str(exc)}})

        # Step 2: send aggregate to compliance gate
        aggregate = {
            "query": query,
            "results": results,
            "routed_to": targets,
        }
        compliance_msg = make_message(
            task_id=msg.task_id,
            from_agent=self.name,
            to_agent="compliance_agent",
            message_type=MessageType.COMPLIANCE_CHECK,
            payload=aggregate,
            wiki_refs=wiki_refs,
            parent_msg_id=msg.msg_id,
        )
        # Stash the original requester so we know where to send FINAL_ANSWER
        self._final_requester = msg.from_agent
        self._final_task_id = msg.task_id
        self._final_parent = msg.msg_id
        await self.send(compliance_msg)
        return False  # keep running; wait for compliance decision

    # ── Step 2b: receive subtask results (resolve futures) ───────────────────

    async def _handle_subtask_result(self, msg: AgentMessage) -> bool:
        fut = self._pending.pop(msg.parent_msg_id, None) if msg.parent_msg_id else None
        if fut and not fut.done():
            fut.set_result(msg)
        return False

    # ── Step 3: compliance decision → final answer ──────────────────────────

    async def _handle_compliance_decision(self, msg: AgentMessage) -> bool:
        approved = msg.payload.get("approved", False)
        requester = getattr(self, "_final_requester", "orchestrator")
        task_id = getattr(self, "_final_task_id", msg.task_id)
        parent = getattr(self, "_final_parent", msg.parent_msg_id)

        if approved:
            final = make_message(
                task_id=task_id,
                from_agent=self.name,
                to_agent=requester,
                message_type=MessageType.FINAL_ANSWER,
                payload=msg.payload.get("payload", {}),
                wiki_refs=msg.wiki_refs,
                parent_msg_id=parent,
            )
        else:
            final = make_message(
                task_id=task_id,
                from_agent=self.name,
                to_agent=requester,
                message_type=MessageType.FINAL_ANSWER,
                payload={
                    "blocked": True,
                    "reason": msg.payload.get("reason", "compliance gate blocked output"),
                    "compliance_report": msg.payload,
                },
                wiki_refs=[],
                parent_msg_id=parent,
            )
        await self.send(final)
        return True  # task complete — stop the loop

    # ── Wiki index reader (deterministic, no LLM) ───────────────────────────

    def _read_wiki_index_summary(self) -> str:
        """Read the first ~40 lines of wiki/_index.md for routing context."""
        idx = self.wiki_root / "wiki" / "_index.md"
        if not idx.exists():
            return "(wiki index not yet created)"
        try:
            lines = idx.read_text(encoding="utf-8").splitlines()
            return "\n".join(lines[:40])
        except OSError:
            return "(wiki index unreadable)"
