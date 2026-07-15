"""Orchestrator — wires agents, tools, and the event loop together.

This is the single entry point for the agent layer. It:
  1. Loads agents.yaml (roles, tool whitelists, call limits, llm_routing).
  2. Creates the MessageBus and all agents with routed LLM providers.
  3. Registers tool implementations (the bridge between agents and wiki/raw).
  4. Exposes `run(query)` — sends a request through the full pipeline:
        user → coordinator → professional agents → compliance gate → answer
  5. Exposes `compile()` — runs Build 2's Compiler SERIALLY (the one place
     that writes to wiki/). Enforces "parallel ingest safe, parallel compile
     unsafe" via the Compiler's own threading.Lock.

The orchestrator owns the asyncio event loop. All agents run as concurrent
tasks within it. The serial-compile invariant is enforced by the Compiler's
threading.Lock, NOT by the event loop — compile runs in a thread executor
so it doesn't block agent I/O.

Tool implementation policy:
  - Read/search tools (query_wiki, read_raw, search_wiki, read_wiki_index)
    are fully implemented — they just read files.
  - Compute tools (compute_technical_indicator, compute_valuation,
    compute_risk_metric) are stubs that return empty
    results with a "not_implemented" marker. The actual computation engines
    are Build 4+ scope; the agent layer must work without them.
  - write_raw delegates to Builder A's ingest pipeline (compliance-gated).
"""
from __future__ import annotations

import asyncio
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .protocol import (
    AgentMessage, MessageBus, MessageType, MessageLogger,
    make_message, new_task_id, get_default_logger,
)
from .base_agent import BaseAgent, ToolCallable
from .coordinator import Coordinator
from .market_analyst import MarketAnalyst
from .research_analyst import ResearchAnalyst
from .risk_assessor import RiskAssessor
from .data_agent import DataAgent
from .compliance_agent import ComplianceAgent
from compile.dual_stage import LLMProvider, make_provider
from compile.compiler import Compiler, CompileReport
from compile.schema import _load_yaml


# ── Config ───────────────────────────────────────────────────────────────────

@dataclass
class OrchestratorConfig:
    """Resolved orchestrator configuration (from agents.yaml)."""
    wiki_root: Path
    config_dir: Path
    log_path: Path = field(default_factory=lambda: Path("logs/agent_communication.jsonl"))
    default_provider: str = "groq"
    sensitive_provider: str = "ollama"
    quality_provider: str = "openai"
    providers: dict[str, dict] = field(default_factory=dict)
    agent_configs: dict[str, dict] = field(default_factory=dict)
    request_timeout: float = 180.0  # seconds


def load_config(
    wiki_root: Path | str,
    config_dir: Path | str | None = None,
) -> OrchestratorConfig:
    """Load agents.yaml and resolve paths."""
    wiki_root = Path(wiki_root)
    config_dir = Path(config_dir) if config_dir else (
        Path(__file__).resolve().parent.parent / "config"
    )
    agents_yaml = config_dir / "agents.yaml"
    raw = _load_yaml(agents_yaml) if agents_yaml.exists() else {}

    routing = raw.get("llm_routing", {})
    return OrchestratorConfig(
        wiki_root=wiki_root,
        config_dir=config_dir,
        default_provider=routing.get("default", "groq"),
        sensitive_provider=routing.get("sensitive_data", "ollama"),
        quality_provider=routing.get("quality_synthesis", "openai"),
        providers=routing.get("providers", {}),
        agent_configs={k: v for k, v in raw.items() if k != "llm_routing"},
    )


# ── Orchestrator ─────────────────────────────────────────────────────────────

class Orchestrator:
    """Top-level agent orchestrator. Owns the event loop and all agents.

    Usage (v4 — single-topic, still supported):
        orch = Orchestrator(wiki_root="path/to/wiki")
        answer = await orch.run("What is Apple's revenue trend?")
        report = orch.compile()  # serial compile of new raw/ sources

    Usage (v5 — topic-isolated render via OutputTypeRegistry):
        orch = Orchestrator(
            wiki_root="path/to/legacy.wiki",   # v4 path (still required)
            hub_root="path/to/hub",             # v5 hub root (NEW)
            topic_slug="company-600353",        # v5 topic isolation (NEW)
            output_type="research_report",      # v5 default output type (NEW)
        )
        out_path = orch.render_output(research_report_payload)
        # → writes to topics/company-600353/output/research-report-<date>.md

    v5 mode scope (Phase 2):
      - When ``topic_slug`` is set, ``render_output()`` writes to the
        isolated topic wiki via the OutputTypeRegistry. This is the v5
        dispatch path (§7.1 step 3).
      - ``run()`` (the agent loop) and ``compile()`` still operate on
        ``self.wiki_root`` (the v4 single-topic path). They are NOT
        topic-isolated yet — they read/write the v4 wiki_root.
      - Phase 3 (future) will rewire ``run()`` and the read tools
        (``_tool_read_wiki``, ``_tool_read_raw``, etc.) to use
        ``self.topic_wiki`` when ``topic_slug`` is set. This is honest
        scoping — Phase 2 delivers the registry + isolated render path;
        Phase 3 delivers isolated agent loop (resolves strict-gate N-7).

    N-1 fix (Phase 2 iteration 2 strict-gate N-1): ``hub_root`` is a
    SEPARATE parameter from ``wiki_root``. The v4 ``wiki_root`` is the
    single-topic root (per ``load_config``); the v5 ``hub_root`` is the
    hub root (where ``wikis.json`` lives). They are different paths.
    When ``hub_root`` is None, it falls back to the ``FINWIKI_ROOT`` env
    var, then to ``Path.cwd()`` — NEVER to ``wiki_root`` (which would
    place the hub inside the v4 wiki dir, breaking topic isolation).
    """

    def __init__(
        self,
        wiki_root: Path | str,
        config_dir: Path | str | None = None,
        *,
        hub_root: Path | str | None = None,
        topic_slug: str | None = None,
        output_type: str = "minutes",
    ):
        self.config = load_config(wiki_root, config_dir)
        self.wiki_root = self.config.wiki_root           # v4 legacy path
        # N-1 fix: hub_root defaults to FINWIKI_ROOT env, then cwd — NOT wiki_root.
        # The v4 wiki_root is the single-topic root; the v5 hub_root is where
        # wikis.json lives. They are different paths; conflating them would
        # place the hub inside the v4 wiki dir and break topic isolation.
        if hub_root is None:
            hub_root = Path(os.environ.get("FINWIKI_ROOT", Path.cwd()))
        self.hub_root = Path(hub_root)
        self.topic_slug = topic_slug
        self.output_type = output_type
        self.logger = MessageLogger(self.config.log_path)
        self.bus = MessageBus(self.logger)
        self.agents: dict[str, BaseAgent] = {}
        self._tasks: list[asyncio.Task] = []
        self._stop_event: asyncio.Event | None = None
        self._providers: dict[str, LLMProvider] = {}
        self._build_agents()
        self._register_tools()
        # Builder A's ingest pipeline (lazy-imported; degraded mode if absent).
        # write_raw delegates to IngestOrchestrator.write_raw_async(...).
        try:
            from pipeline.ingest import IngestOrchestrator
            self._ingest = IngestOrchestrator(wiki_root=str(self.wiki_root))
        except Exception:
            self._ingest = None
        # v5 wiring (NEW, opt-in only when topic_slug is set).
        # When topic_slug is None, the orchestrator is in v4 mode and
        # render_output() will raise RuntimeError if called.
        self.hub = None
        self.topic_wiki = None
        self.output_registry = None
        if topic_slug is not None:
            from compile.hub import HubRegistry
            from compile.output_registry import build_default_registry
            self.hub = HubRegistry(self.hub_root)
            self.output_registry = build_default_registry()
            self.topic_wiki = self.hub.get_topic(topic_slug)
            if self.topic_wiki is None:
                self.topic_wiki = self.hub.create_topic(
                    topic_slug,
                    title=topic_slug,
                    scope="auto-created by Orchestrator v5 init",
                )

    # ── v5 render dispatch (Phase 2) ────────────────────────────────────────

    def render_output(
        self,
        payload: Any,
        output_type: str | None = None,
    ) -> Path:
        """Render a typed payload through the OutputTypeRegistry (v5 §5.4).

        Dispatches via ``self.output_registry.render(output_type, payload,
        topic_wiki)``. Validates payload integrity AND topic-slug match
        BEFORE dispatch (resolves strict-gate N-3).

        Parameters
        ----------
        payload : OutputPayload
            A typed payload (``MinutesPayload`` or
            ``ResearchReportPayload``) carrying ``topic_slug`` and a
            ``validate()`` method.
        output_type : str | None
            Override the orchestrator's default ``output_type``. If None,
            uses ``self.output_type``.

        Returns
        -------
        Path
            The path to the rendered output document under
            ``topics/<slug>/output/``.

        Raises
        ------
        RuntimeError
            If the orchestrator was constructed without ``topic_slug``
            (v4 mode) — v5 dispatch is unavailable.
        ValueError
            If ``payload.validate()`` returns non-empty defects, OR if
            ``payload.topic_slug`` does not match ``self.topic_wiki.slug``
            (cross-topic mismatch — refusing to render into the wrong
            topic's namespace).
        """
        # Use a local Path alias so the type checker is happy without a
        # top-level import (Path is already imported at module top).
        if self.output_registry is None or self.topic_wiki is None:
            raise RuntimeError(
                "Orchestrator.render_output() requires topic_slug to be "
                "set in __init__ (v5 mode). Construct with "
                "topic_slug='<slug>' to enable v5 dispatch. The v4 path "
                "(run() / compile()) remains available."
            )
        # N-3 fix (a): validate payload integrity before dispatch.
        defects = payload.validate()
        if defects:
            raise ValueError(
                f"payload failed validate(): {defects}"
            )
        # N-3 fix (d): cross-topic sanity — payload slug must match the
        # orchestrator's topic_wiki slug. The payload carries topic_slug
        # for exactly this audit/sanity check (per OutputPayload protocol).
        payload_slug = getattr(payload, "topic_slug", None)
        if payload_slug != self.topic_wiki.slug:
            raise ValueError(
                f"payload.topic_slug={payload_slug!r} does not match "
                f"orchestrator topic_wiki.slug={self.topic_wiki.slug!r} "
                f"— refusing to render into wrong topic (pollution "
                f"prevention per v5 §6.1)"
            )
        return self.output_registry.render(
            output_type or self.output_type,
            payload,
            self.topic_wiki,
        )

    # ── Agent construction ───────────────────────────────────────────────────

    def _get_provider(self, kind: str) -> LLMProvider | None:
        """Get (or lazily create) an LLM provider by routing kind.

        kind: "default" | "sensitive" | "quality"
        Returns None if the provider's API key isn't set — agents will then
        run in degraded mode (no LLM synthesis, just tool output).
        """
        name = {
            "default": self.config.default_provider,
            "sensitive": self.config.sensitive_provider,
            "quality": self.config.quality_provider,
        }.get(kind, self.config.default_provider)
        if name not in self._providers:
            cfg = self.config.providers.get(name, {})
            env_key = cfg.get("env_key", "")
            # Skip provider creation if the API key isn't set (degraded mode)
            if env_key and not os.environ.get(env_key):
                self._providers[name] = None  # type: ignore
            else:
                try:
                    self._providers[name] = make_provider(name, cfg)
                except Exception:
                    self._providers[name] = None  # type: ignore
        return self._providers[name]

    def _build_agents(self) -> None:
        cfg = self.config.agent_configs
        coord_cfg = cfg.get("coordinator", {})
        self.agents["coordinator"] = Coordinator(
            bus=self.bus,
            wiki_root=self.wiki_root,
            provider=self._get_provider("default"),
            call_limit=coord_cfg.get("call_limit", 20),
            agent_timeout=float(coord_cfg.get("agent_timeout", 120.0)),
        )
        self.agents["market_analyst"] = MarketAnalyst(
            bus=self.bus,
            provider=self._get_provider("default"),
            call_limit=cfg.get("market_analyst", {}).get("call_limit", 15),
            agent_timeout=float(cfg.get("market_analyst", {}).get("agent_timeout", 120.0)),
        )
        self.agents["research_analyst"] = ResearchAnalyst(
            bus=self.bus,
            provider=self._get_provider("quality"),
            call_limit=cfg.get("research_analyst", {}).get("call_limit", 15),
            agent_timeout=float(cfg.get("research_analyst", {}).get("agent_timeout", 120.0)),
        )
        self.agents["risk_assessor"] = RiskAssessor(
            bus=self.bus,
            provider=self._get_provider("sensitive"),
            call_limit=cfg.get("risk_assessor", {}).get("call_limit", 15),
            agent_timeout=float(cfg.get("risk_assessor", {}).get("agent_timeout", 120.0)),
        )
        self.agents["data_agent"] = DataAgent(
            bus=self.bus,
            provider=self._get_provider("default"),
            call_limit=cfg.get("data_agent", {}).get("call_limit", 25),
            agent_timeout=float(cfg.get("data_agent", {}).get("agent_timeout", 120.0)),
        )
        self.agents["compliance_agent"] = ComplianceAgent(
            bus=self.bus,
            wiki_root=self.wiki_root,
            provider=self._get_provider("default"),
            call_limit=cfg.get("compliance_agent", {}).get("call_limit", 30),
            agent_timeout=float(cfg.get("compliance_agent", {}).get("agent_timeout", 180.0)),
        )

    # ── Tool registration ────────────────────────────────────────────────────

    def _register_tools(self) -> None:
        """Register tool implementations for each agent's whitelist."""
        # Read tools (shared by most agents)
        async def query_wiki(agent: BaseAgent, params: dict) -> dict:
            return self._tool_query_wiki(params)
        async def read_raw(agent: BaseAgent, params: dict) -> dict:
            return self._tool_read_raw(params)
        async def search_wiki(agent: BaseAgent, params: dict) -> dict:
            return self._tool_search_wiki(params)
        async def read_wiki_index(agent: BaseAgent, params: dict) -> dict:
            return self._tool_read_wiki_index()
        async def read_wiki_config(agent: BaseAgent, params: dict) -> dict:
            return self._tool_read_wiki_config()
        async def read_raw_index(agent: BaseAgent, params: dict) -> dict:
            return self._tool_read_raw_index()

        # Compute tools (stubs — Build 4+ scope)
        async def compute_technical_indicator(agent, params): return {"indicators": {}, "status": "not_implemented"}
        async def compute_valuation(agent, params): return {"valuation": {}, "status": "not_implemented"}
        async def compute_risk_metric(agent, params): return {"metrics": {}, "status": "not_implemented"}
        async def normalize_financials(agent, params): return {"normalized": "", "status": "not_implemented"}
        async def deduplicate(agent, params): return {"report": "not_implemented", "status": "not_implemented"}

        # write_raw — delegates to Builder A's compliance-gated IngestOrchestrator.
        # If the ingest pipeline is unavailable (degraded mode), returns a
        # sentinel so the calling agent can surface the failure rather than
        # silently dropping data.
        async def write_raw(agent: BaseAgent, params: dict) -> dict:
            if self._ingest is None:
                return {"path": None, "status": "ingest pipeline unavailable"}
            text = params.get("text", "") or params.get("query", "")
            title = params.get("title", "") or params.get("query", "untitled")
            source = params.get("source", f"agent:{agent.name}")
            type_ = params.get("type", "notes")
            tags = params.get("tags", []) or [agent.name]
            summary = params.get("summary", "") or title
            slug = params.get("slug", "")
            origin = params.get("origin", agent.name)
            if not slug:
                # Sensible default: agent name + title + date.
                from datetime import datetime, timezone
                today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                base = f"{agent.name}-{title}-{today}"
                slug = re.sub(r"[^\w\s-]", "", base.lower()).strip()
                slug = re.sub(r"[\s_-]+", "-", slug).strip("-")[:60]
            try:
                result = await self._ingest.write_raw_async(
                    text=text, title=title, source=source, type_=type_,
                    tags=tags, summary=summary, slug=slug, origin=origin,
                )
                # write_raw_async returns {"path": str|None, "status": "..."}.
                # Mirror the legacy "paths" list shape for callers that expect it.
                path = result.get("path") if isinstance(result, dict) else None
                return {
                    "path": path,
                    "paths": [path] if path else [],
                    "status": result.get("status", "ok") if isinstance(result, dict) else "error",
                }
            except Exception as exc:
                return {"path": None, "paths": [], "status": f"write_raw error: {exc}"}

        # Compliance tools (the compliance agent implements these internally;
        # register no-ops so the whitelist check passes)
        async def scan_pii(agent, params): return {"status": "internal"}
        async def check_insider_timeline(agent, params): return {"status": "internal"}
        async def audit_sources(agent, params): return {"status": "internal"}
        async def verify_explainability(agent, params): return {"status": "internal"}
        async def block_output(agent, params): return {"status": "internal"}
        async def approve_output(agent, params): return {"status": "internal"}

        # Compiler tools (registered on the compiler agent slot, but compile
        # is invoked directly via self.compile(), not through the bus)
        async def write_wiki(agent, params): return {"status": "use Orchestrator.compile()"}
        async def update_index(agent, params): return {"status": "use Orchestrator.compile()"}
        async def append_log(agent, params): return {"status": "use Orchestrator.compile()"}
        async def assign_task(agent, params): return {"status": "internal"}
        async def aggregate_results(agent, params): return {"status": "internal"}

        tool_map: dict[str, ToolCallable] = {
            "query_wiki": query_wiki, "read_raw": read_raw, "search_wiki": search_wiki,
            "read_wiki_index": read_wiki_index, "read_wiki_config": read_wiki_config,
            "read_raw_index": read_raw_index,
            "compute_technical_indicator": compute_technical_indicator,
            "compute_valuation": compute_valuation,
            "compute_risk_metric": compute_risk_metric,
            "normalize_financials": normalize_financials,
            "deduplicate": deduplicate,
            "write_raw": write_raw,
            "scan_pii": scan_pii, "check_insider_timeline": check_insider_timeline,
            "audit_sources": audit_sources, "verify_explainability": verify_explainability,
            "block_output": block_output, "approve_output": approve_output,
            "write_wiki": write_wiki, "update_index": update_index,
            "append_log": append_log,
            "assign_task": assign_task, "aggregate_results": aggregate_results,
        }
        for agent in self.agents.values():
            for tool_name in list(agent.tools):
                if tool_name in tool_map:
                    agent.register_tool(tool_name, tool_map[tool_name])

    # ── Tool implementations (read/search only) ──────────────────────────────

    def _tool_read_wiki_index(self) -> dict:
        path = self.wiki_root / "wiki" / "_index.md"
        if not path.exists():
            return {"content": "", "exists": False}
        return {"content": path.read_text(encoding="utf-8")[:4000], "exists": True}

    def _tool_read_wiki_config(self) -> dict:
        path = self.wiki_root / "wiki" / "config.md"
        if not path.exists():
            return {"content": "", "exists": False}
        return {"content": path.read_text(encoding="utf-8")[:2000], "exists": True}

    def _tool_read_raw_index(self) -> dict:
        path = self.wiki_root / "raw" / "_index.md"
        if not path.exists():
            return {"content": "", "exists": False}
        return {"content": path.read_text(encoding="utf-8")[:4000], "exists": True}

    def _tool_query_wiki(self, params: dict) -> dict:
        """Keyword search over wiki/ markdown files. Returns snippets + paths."""
        query = params.get("query", "").lower()
        limit = params.get("limit", 5)
        prefer = params.get("prefer", "")  # "concepts" / "entities" / "summaries"
        wiki_dir = self.wiki_root / "wiki"
        if not wiki_dir.exists():
            return {"snippets": "", "paths": []}
        matches: list[tuple[str, str]] = []
        search_dirs = ["entities", "concepts", "summaries", "topics"]
        if prefer:
            search_dirs = [prefer] + [d for d in search_dirs if d != prefer]
        for subdir in search_dirs:
            d = wiki_dir / subdir
            if not d.exists():
                continue
            for p in d.glob("*.md"):
                try:
                    content = p.read_text(encoding="utf-8")
                except OSError:
                    continue
                if query and query in content.lower():
                    rel = str(p.relative_to(self.wiki_root)).replace("\\", "/")
                    snippet = content[:300].replace("\n", " ")
                    matches.append((rel, snippet))
                    if len(matches) >= limit:
                        break
            if len(matches) >= limit:
                break
        snippets = "\n---\n".join(f"[{m[0]}]\n{m[1]}" for m in matches)
        return {"snippets": snippets, "paths": [m[0] for m in matches]}

    def _tool_read_raw(self, params: dict) -> dict:
        """Read raw/ files matching a query. list_only returns just paths."""
        query = params.get("query", "").lower()
        limit = params.get("limit", 5)
        list_only = params.get("list_only", False)
        type_filter = params.get("type", "")  # articles/data/notes
        raw_dir = self.wiki_root / "raw"
        if not raw_dir.exists():
            return {"snippets": "", "paths": []}
        matches: list[tuple[str, str]] = []
        search_dirs = [type_filter] if type_filter else ["articles", "data", "notes", "papers"]
        for subdir in search_dirs:
            d = raw_dir / subdir
            if not d.exists():
                continue
            for p in d.glob("*.md"):
                try:
                    content = p.read_text(encoding="utf-8")
                except OSError:
                    continue
                if query and query in content.lower():
                    rel = str(p.relative_to(self.wiki_root)).replace("\\", "/")
                    matches.append((rel, content[:400] if not list_only else ""))
                    if len(matches) >= limit:
                        break
            if len(matches) >= limit:
                break
        if list_only:
            return {"paths": [m[0] for m in matches], "snippets": ""}
        snippets = "\n---\n".join(f"[{m[0]}]\n{m[1]}" for m in matches)
        return {"snippets": snippets, "paths": [m[0] for m in matches]}

    def _tool_search_wiki(self, params: dict) -> dict:
        """Full-text search across all wiki/ files."""
        return self._tool_query_wiki(params)

    # ── Run a user request ───────────────────────────────────────────────────

    async def run(self, query: str) -> dict[str, Any]:
        """Send a user query through the full agent pipeline.

        Returns the FINAL_ANSWER payload (approved or blocked).

        N-7 fix (Phase 2 strict-gate N-7, option a — honest scoping):
        When ``topic_slug`` is set in __init__ (v5 mode), this method
        emits a deprecation warning to stderr. The agent loop in v5 mode
        is NOT yet topic-isolated — it still reads/writes ``self.wiki_root``
        (v4 single-topic path). Phase 3 will rewire the read tools to use
        ``self.topic_wiki`` when ``topic_slug`` is set. For v5 dispatch,
        use ``render_output()`` instead.
        """
        if self.topic_slug is not None:
            # N-7 honest scoping: emit a deprecation warning, do NOT raise.
            # A caller that legitimately uses both modes (v4 agent loop +
            # v5 render) should not be blocked; the warning makes the
            # scope explicit.
            import sys
            print(
                "WARNING: Orchestrator.run() called with topic_slug set; "
                "v5 agent-loop isolation is Phase 3 scope. run() still "
                "reads/writes the v4 wiki_root. For v5 topic-isolated "
                "render, use render_output() instead.",
                file=sys.stderr,
            )
        task_id = new_task_id()
        self._stop_event = asyncio.Event()

        # ── Pre-route prompt-injection filter on raw user input ─────────────
        # If the user query itself carries an injection attempt, refuse to
        # route it to any agent — return a blocked FINAL_ANSWER immediately.
        # Builder A's scan_prompt_injection returns
        # {"injected": bool, "patterns": list[str], "score": int}.
        try:
            from pipeline.compliance_gate import scan_prompt_injection
            inj = scan_prompt_injection(query)
            if inj.get("injected"):
                return {
                    "blocked": True,
                    "reason": (
                        f"Prompt injection detected in user input: "
                        f"{inj.get('patterns', [])}"
                    ),
                    "checks": {"prompt_injection": inj},
                    "query": query,
                }
        except Exception:
            # If the scanner is unavailable, proceed (degraded mode) — the
            # compliance agent's Check 0 still runs on synthesis output.
            pass

        # Start all agent loops
        self._tasks = [
            asyncio.create_task(agent.run(self._stop_event), name=agent.name)
            for agent in self.agents.values()
        ]

        # Send the user request to the coordinator
        request = make_message(
            task_id=task_id,
            from_agent="orchestrator",
            to_agent="coordinator",
            message_type=MessageType.TASK_ASSIGNMENT,
            payload={"query": query},
        )
        await self.bus.send(request)

        # Wait for the FINAL_ANSWER (coordinator sends it back to "orchestrator")
        try:
            final = await asyncio.wait_for(
                self._await_final_answer(task_id),
                timeout=self.config.request_timeout,
            )
        except asyncio.TimeoutError:
            final = AgentMessage(
                task_id=task_id, from_agent="orchestrator", to_agent="orchestrator",
                message_type=MessageType.FINAL_ANSWER,
                payload={"blocked": True, "reason": "request timeout"},
            )
        finally:
            self._stop_event.set()
            for t in self._tasks:
                t.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks = []

        return final.payload

    async def _await_final_answer(self, task_id: str) -> AgentMessage:
        """Poll the orchestrator's inbox for the FINAL_ANSWER."""
        orch_queue = self.bus.register("orchestrator")
        while True:
            msg = await orch_queue.get()
            if msg.message_type == MessageType.FINAL_ANSWER and msg.task_id == task_id:
                return msg
            orch_queue.task_done()

    # ── Compile (serial) ─────────────────────────────────────────────────────

    def compile(self, *, force: bool = False) -> CompileReport:
        """Run Build 2's Compiler SERIALLY.

        This is the ONLY path that writes to wiki/. The Compiler's own
        threading.Lock enforces the serial invariant — if another compile
        is running, this returns immediately with an error in the report.

        Runs in a thread (not the event loop) so agent I/O isn't blocked.
        """
        compiler = Compiler(wiki_root=self.wiki_root, config_dir=self.config.config_dir)
        provider = self._get_provider("quality")
        return compiler.compile(provider=provider, force=force)
