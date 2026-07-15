"""Agent communication protocol — structured JSON messages + JSONL logging.

All inter-agent communication flows through this module. Every message is:
  1. A typed `AgentMessage` dataclass (validated before send).
  2. Serialized to JSON and appended to `logs/agent_communication.jsonl`.
  3. Delivered to the target agent via an asyncio Queue (in-process) — no
     network hop, no extra dep.

Message schema (per INTEGRATION_CONTRACT_B):
  {
    "task_id":     "uuid",            # groups all messages in one user request
    "msg_id":      "uuid",            # unique per message
    "from_agent":  "coordinator",
    "to_agent":    "research_analyst",
    "message_type":"task_assignment", # see MessageType below
    "payload":     { ... },           # type-specific
    "wiki_refs":   ["wiki/entities/aapl.md", ...],  # provenance
    "timestamp":   "2026-06-24T12:00:00.123456",
    "parent_msg_id": "uuid" | null    # for request/response correlation
  }

Design notes:
  - Pure stdlib (json, uuid, datetime, asyncio, threading). Zero deps — the
    LLM-Wiki 零依赖 principle applies to the orchestration layer too.
  - The JSONL log is append-only and thread-safe (a single Lock guards the
    file handle). It is the audit trail: every decision an agent makes is
    traceable to a message. Builder A's compliance_gate.py writes a parallel
    `logs/compliance_audit.jsonl`; this file is `logs/agent_communication.jsonl`.
  - We use asyncio.Queue for in-process delivery. No LangGraph, no broker.
    If a future deploy needs cross-process agents, swap the Queue for an
    asyncio-compatible channel without changing the message schema.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import uuid
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Any


# ── Message types ────────────────────────────────────────────────────────────

class MessageType:
    """Enumerated message types. Kept as string constants (not an Enum) so
    they serialize to JSON natively without a custom encoder."""
    # Coordinator → professional agent
    TASK_ASSIGNMENT = "task_assignment"
    # Professional agent → coordinator
    TASK_RESULT = "task_result"
    # Agent → agent query (e.g. market_analyst asks data_agent for prices)
    QUERY = "query"
    QUERY_RESULT = "query_result"
    # Agent → tool (executed by the orchestrator's tool registry)
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    # Any agent → compliance_agent (gate)
    COMPLIANCE_CHECK = "compliance_check"
    # compliance_agent → requester (approve / block)
    COMPLIANCE_DECISION = "compliance_decision"
    # Coordinator → compiler (Build 2)
    COMPILE_REQUEST = "compile_request"
    COMPILE_REPORT = "compile_report"
    # Error / control
    ERROR = "error"
    HEARTBEAT = "heartbeat"
    # Coordinator → user-facing final answer
    FINAL_ANSWER = "final_answer"


# Message types that the compliance gate must inspect before delivery.
# Anything carrying user-facing synthesis or raw source text is gated.
GATED_TYPES = frozenset({
    MessageType.TASK_RESULT,
    MessageType.FINAL_ANSWER,
    MessageType.COMPILE_REPORT,
})


# ── Message dataclass ────────────────────────────────────────────────────────

@dataclass
class AgentMessage:
    """A single inter-agent message.

    `wiki_refs` is first-class provenance: every claim an agent makes must
    cite the wiki/ or raw/ paths it drew from. The compliance agent audits
    these refs; the orchestrator refuses to deliver a FINAL_ANSWER with
    empty wiki_refs (no explainability → blocked).
    """
    task_id: str
    from_agent: str
    to_agent: str
    message_type: str
    payload: dict[str, Any] = field(default_factory=dict)
    wiki_refs: list[str] = field(default_factory=list)
    msg_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    parent_msg_id: str | None = None
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())

    def validate(self) -> None:
        """Lightweight validation. Raises ValueError on malformed messages."""
        if not self.task_id:
            raise ValueError("task_id is required")
        if not self.from_agent:
            raise ValueError("from_agent is required")
        if not self.to_agent:
            raise ValueError("to_agent is required")
        if not self.message_type:
            raise ValueError("message_type is required")
        if not isinstance(self.payload, dict):
            raise ValueError("payload must be a dict")
        if not isinstance(self.wiki_refs, list):
            raise ValueError("wiki_refs must be a list")

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-safe dict for logging and delivery."""
        self.validate()
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, default=str)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "AgentMessage":
        """Reconstruct from a dict (e.g. read back from the JSONL log)."""
        return cls(
            task_id=data["task_id"],
            from_agent=data["from_agent"],
            to_agent=data["to_agent"],
            message_type=data["message_type"],
            payload=data.get("payload", {}),
            wiki_refs=data.get("wiki_refs", []),
            msg_id=data.get("msg_id", str(uuid.uuid4())),
            parent_msg_id=data.get("parent_msg_id"),
            timestamp=data.get("timestamp", datetime.now().isoformat()),
        )


# ── Factory helpers ──────────────────────────────────────────────────────────

def new_task_id() -> str:
    """Generate a fresh task_id for a new user request."""
    return str(uuid.uuid4())


def make_message(
    *,
    task_id: str,
    from_agent: str,
    to_agent: str,
    message_type: str,
    payload: dict[str, Any] | None = None,
    wiki_refs: list[str] | None = None,
    parent_msg_id: str | None = None,
) -> AgentMessage:
    """Convenience factory. Validates before returning."""
    msg = AgentMessage(
        task_id=task_id,
        from_agent=from_agent,
        to_agent=to_agent,
        message_type=message_type,
        payload=payload or {},
        wiki_refs=wiki_refs or [],
        parent_msg_id=parent_msg_id,
    )
    msg.validate()
    return msg


def reply_to(
    original: AgentMessage,
    *,
    message_type: str,
    payload: dict[str, Any] | None = None,
    wiki_refs: list[str] | None = None,
) -> AgentMessage:
    """Build a response message that flips from/to and sets parent_msg_id."""
    return make_message(
        task_id=original.task_id,
        from_agent=original.to_agent,
        to_agent=original.from_agent,
        message_type=message_type,
        payload=payload or {},
        wiki_refs=wiki_refs or [],
        parent_msg_id=original.msg_id,
    )


# ── JSONL logger (append-only, thread-safe) ──────────────────────────────────

class MessageLogger:
    """Append-only JSONL logger for all agent communication.

    Thread-safe via a single Lock. One line per message, no rewriting.
    This is the audit trail — compliance investigations and post-hoc
    debugging both read this file.
    """

    def __init__(self, log_path: str | Path = "logs/agent_communication.jsonl"):
        self.log_path = Path(log_path)
        self._lock = threading.Lock()
        self._ensure_dir()

    def _ensure_dir(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)

    def log(self, msg: AgentMessage) -> None:
        """Append a message to the JSONL log. Thread-safe."""
        line = msg.to_json()
        with self._lock:
            with self.log_path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")

    def read_all(self) -> list[dict[str, Any]]:
        """Read the entire log back as a list of dicts. For auditing."""
        if not self.log_path.exists():
            return []
        results: list[dict[str, Any]] = []
        with self._lock:
            with self.log_path.open("r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        results.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        return results

    def filter(
        self,
        *,
        task_id: str | None = None,
        from_agent: str | None = None,
        to_agent: str | None = None,
        message_type: str | None = None,
    ) -> list[dict[str, Any]]:
        """Filter the log by any combination of fields."""
        rows = self.read_all()
        out = []
        for r in rows:
            if task_id and r.get("task_id") != task_id:
                continue
            if from_agent and r.get("from_agent") != from_agent:
                continue
            if to_agent and r.get("to_agent") != to_agent:
                continue
            if message_type and r.get("message_type") != message_type:
                continue
            out.append(r)
        return out


# ── In-process message bus (asyncio) ─────────────────────────────────────────

class MessageBus:
    """In-process async message bus. One Queue per agent.

    Why asyncio.Queue and not LangGraph / a broker:
      - All agents run in the same process (the orchestrator's event loop).
      - No network hop means no serialization cost for large payloads.
      - stdlib only — preserves the 零依赖 principle.
      - If a future deploy needs cross-process agents, the message schema
        is already JSON-serializable; swap Queue for an async channel.

    The bus is the ONLY delivery path. Every send is also logged to the
    JSONL audit trail via MessageLogger.
    """

    def __init__(self, logger: MessageLogger | None = None):
        self._queues: dict[str, asyncio.Queue[AgentMessage]] = {}
        self._lock = threading.Lock()
        self.logger = logger or MessageLogger()

    def register(self, agent_name: str) -> asyncio.Queue[AgentMessage]:
        """Register an agent and return its inbound queue."""
        with self._lock:
            if agent_name not in self._queues:
                self._queues[agent_name] = asyncio.Queue()
            return self._queues[agent_name]

    def is_registered(self, agent_name: str) -> bool:
        return agent_name in self._queues

    async def send(self, msg: AgentMessage) -> None:
        """Log + deliver a message to the target agent's queue.

        Raises KeyError if the target agent isn't registered.
        """
        msg.validate()
        # Audit log first — if delivery fails, we still have the record.
        self.logger.log(msg)
        with self._lock:
            queue = self._queues.get(msg.to_agent)
        if queue is None:
            raise KeyError(f"Agent not registered: {msg.to_agent}")
        await queue.put(msg)

    async def receive(self, agent_name: str, timeout: float | None = None) -> AgentMessage:
        """Block until a message arrives for `agent_name`."""
        with self._lock:
            queue = self._queues.get(agent_name)
        if queue is None:
            raise KeyError(f"Agent not registered: {agent_name}")
        if timeout is None:
            return await queue.get()
        return await asyncio.wait_for(queue.get(), timeout=timeout)

    def queue_depth(self, agent_name: str) -> int:
        with self._lock:
            q = self._queues.get(agent_name)
        return q.qsize() if q else 0


# ── Module-level convenience (for simple scripts / tests) ────────────────────

_default_logger: MessageLogger | None = None
_default_logger_lock = threading.Lock()


def get_default_logger() -> MessageLogger:
    """Lazily create a process-wide default logger.

    Log path can be overridden via FINWIKI_AGENT_LOG env var; otherwise
    defaults to logs/agent_communication.jsonl relative to CWD.
    """
    global _default_logger
    with _default_logger_lock:
        if _default_logger is None:
            path = os.environ.get(
                "FINWIKI_AGENT_LOG",
                "logs/agent_communication.jsonl",
            )
            _default_logger = MessageLogger(path)
        return _default_logger
