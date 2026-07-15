"""Base agent — shared lifecycle, LLM calls, tool whitelist, call counting.

All professional agents (coordinator, market_analyst, research_analyst,
risk_assessor, data_agent, compliance_agent) extend BaseAgent. This keeps
the per-agent files focused on their domain logic (prompts, tool bindings)
rather than reimplementing the message loop 6 times.

Responsibilities:
  - Hold the agent's name, role, tool whitelist, call limit (from agents.yaml).
  - Provide `llm_call()` — a thin wrapper over the pluggable LLMProvider that
    enforces the call limit and records token usage.
  - Provide `run()` — the async message loop: receive → handle → reply.
  - Enforce tool whitelist: `call_tool()` refuses tools not in the whitelist.
  - Track per-session call counts to bound cost and prevent runaway loops.

The serial-compile invariant is NOT enforced here — it lives in the
orchestrator and the Compiler's own threading.Lock. BaseAgent is agnostic
to compile safety.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .protocol import (
    AgentMessage, MessageBus, MessageType, make_message, reply_to,
)
from compile.dual_stage import LLMProvider


# ── Tool registry type ───────────────────────────────────────────────────────
# A tool is an async callable: (agent, params_dict) -> result_dict.
# Tools are registered by the orchestrator (which owns the wiki root, raw/,
# and the compiler). Agents only see tools in their whitelist.
ToolCallable = Callable[["BaseAgent", dict[str, Any]], Awaitable[dict[str, Any]]]


@dataclass
class AgentSession:
    """Per-task session state. Reset when a new task_id arrives."""
    task_id: str = ""
    calls_made: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    tool_calls: int = 0
    errors: list[str] = field(default_factory=list)


class BaseAgent:
    """Shared base for all agents.

    Subclasses override `handle_message(msg)` to implement domain logic.
    The base class handles: queue registration, the receive loop, call-limit
    enforcement, LLM calls, and tool dispatch.
    """

    def __init__(
        self,
        *,
        name: str,
        role: str,
        tools: list[str],
        call_limit: int,
        bus: MessageBus,
        provider: LLMProvider | None = None,
        is_gate: bool = False,
        agent_timeout: float = 120.0,
    ):
        self.name = name
        self.role = role
        self.tools = set(tools)
        self.call_limit = call_limit
        self.bus = bus
        self.provider = provider
        self.is_gate = is_gate
        self.agent_timeout = agent_timeout
        self.inbox = bus.register(name)
        self.session = AgentSession()
        # Tool registry: name -> callable. Populated by the orchestrator.
        self._tool_registry: dict[str, ToolCallable] = {}

    # ── Tool registration (called by orchestrator) ──────────────────────────

    def register_tool(self, tool_name: str, fn: ToolCallable) -> None:
        """Register a tool implementation. Only whitelisted tools are usable."""
        if tool_name not in self.tools:
            raise PermissionError(
                f"Agent {self.name} cannot register tool {tool_name!r}: "
                f"not in whitelist {sorted(self.tools)}"
            )
        self._tool_registry[tool_name] = fn

    def has_tool(self, tool_name: str) -> bool:
        return tool_name in self.tools and tool_name in self._tool_registry

    # ── Call-limit guard ─────────────────────────────────────────────────────

    def _check_call_limit(self) -> bool:
        """Return True if the agent may make another decision/call."""
        return self.session.calls_made < self.call_limit

    def _bump_call(self) -> None:
        self.session.calls_made += 1

    # ── LLM call (thin wrapper with accounting) ──────────────────────────────

    def llm_call(
        self, system_prompt: str, user_message: str, *,
        max_tokens: int = 4096, temperature: float = 0.1,
    ) -> dict[str, Any]:
        """Call the LLM provider, accounting tokens and enforcing the limit.

        Returns the provider's dict: {content, input_tokens, output_tokens, model}.
        Raises RuntimeError if no provider is configured or the call limit is hit.
        """
        if self.provider is None:
            raise RuntimeError(f"Agent {self.name} has no LLM provider")
        if not self._check_call_limit():
            raise RuntimeError(
                f"Agent {self.name} hit call limit ({self.call_limit})"
            )
        self._bump_call()
        result = self.provider.call(
            system_prompt, user_message,
            max_tokens=max_tokens, temperature=temperature,
        )
        self.session.tokens_in += result.get("input_tokens", 0)
        self.session.tokens_out += result.get("output_tokens", 0)
        return result

    # ── Tool dispatch ────────────────────────────────────────────────────────

    async def call_tool(self, tool_name: str, params: dict[str, Any]) -> dict[str, Any]:
        """Invoke a whitelisted tool. Refuses non-whitelisted tools."""
        if tool_name not in self.tools:
            raise PermissionError(
                f"Agent {self.name} attempted disallowed tool {tool_name!r}"
            )
        fn = self._tool_registry.get(tool_name)
        if fn is None:
            raise KeyError(f"Tool {tool_name!r} not registered for {self.name}")
        if not self._check_call_limit():
            raise RuntimeError(
                f"Agent {self.name} hit call limit during tool call"
            )
        self._bump_call()
        self.session.tool_calls += 1
        return await fn(self, params)

    # ── Send helpers ─────────────────────────────────────────────────────────

    async def send(self, msg: AgentMessage) -> None:
        await self.bus.send(msg)

    async def reply(
        self, original: AgentMessage, *, message_type: str,
        payload: dict[str, Any] | None = None, wiki_refs: list[str] | None = None,
    ) -> None:
        await self.bus.send(reply_to(
            original, message_type=message_type,
            payload=payload or {}, wiki_refs=wiki_refs or [],
        ))

    # ── Message loop ─────────────────────────────────────────────────────────

    async def run(self, stop_event: asyncio.Event | None = None) -> None:
        """Main loop: receive messages and dispatch to handle_message().

        Runs until `stop_event` is set OR a FINAL_ANSWER / ERROR terminates
        the task. Subclasses normally don't override this — they override
        handle_message().
        """
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            try:
                msg = await self.inbox.get()
            except asyncio.CancelledError:
                break
            if msg.message_type == MessageType.HEARTBEAT:
                continue
            # Reset session on a new task_id
            if msg.task_id != self.session.task_id:
                self.session = AgentSession(task_id=msg.task_id)
            try:
                # Per-agent timeout: a single handle_message call that exceeds
                # self.agent_timeout is converted to an ERROR reply so the
                # coordinator can recover. The loop continues (should_stop=False)
                # because a slow message shouldn't kill the whole agent.
                should_stop = await asyncio.wait_for(
                    self.handle_message(msg),
                    timeout=self.agent_timeout,
                )
                if should_stop:
                    break
            except asyncio.TimeoutError:
                timeout_err = (
                    f"Agent {self.name} timed out after "
                    f"{self.agent_timeout}s on message {msg.msg_id}"
                )
                self.session.errors.append(timeout_err)
                await self.reply(
                    msg,
                    message_type=MessageType.ERROR,
                    payload={
                        "error": timeout_err,
                        "agent": self.name,
                        "failed_msg_type": msg.message_type,
                        "timed_out": True,
                    },
                )
            except Exception as exc:
                self.session.errors.append(str(exc))
                # Send an error back to the coordinator so it can recover.
                err_payload = {"error": str(exc), "agent": self.name,
                               "failed_msg_type": msg.message_type}
                await self.reply(msg, message_type=MessageType.ERROR,
                                 payload=err_payload)
            finally:
                self.inbox.task_done()

    async def handle_message(self, msg: AgentMessage) -> bool:
        """Override in subclasses. Return True to stop the loop."""
        raise NotImplementedError(f"{self.name} does not implement handle_message")
