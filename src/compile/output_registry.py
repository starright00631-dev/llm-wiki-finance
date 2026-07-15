# output_registry.py — OutputTypeRegistry + OutputPayload protocol (v5 §3.4)
#
# Implements the v5.2 generalizable output-type abstraction. Each output type
# (minutes, research_report, thesis_verdict, audit_report, ...) declares its
# own typed payload; the registry dispatches on payload type without assuming
# a fixed tier count. This is what makes the registry genuinely pluggable —
# adding research_report (4 tiers) required no change to minutes' renderer
# (resolves v5.0 N-1).
#
# Dispatch contract (v5 §3.4, §5.4):
#   registry.render("minutes", MinutesPayload(...), topic_wiki)
# resolves topic_wiki.output_dir() / topic_wiki.path internally and calls the
# existing render_full(t1, t2, t3, *, output_dir, wiki_root) — preserving its
# public signature exactly (resolves v5.0 N-2: zero existing-test breakage).
#
# Pollution prevention (v5 §6.1):
#   Renderers receive a TopicWiki handle and write ONLY to its output_dir() +
#   wiki_dir(). They cannot reach another topic's directories — the TopicWiki
#   dataclass owns its path exclusively.
#
# Zero-dep stdlib only (dataclasses, pathlib, typing).

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Protocol, runtime_checkable, TYPE_CHECKING

from .hub import TopicWiki

# Concrete Tier1Minutes / Tier2Batch / Tier3ValuationFrame types all live in
# the existing minutes_output module (Tier3ValuationFrame wraps Tier3Claim
# from confidence_index but is defined in minutes_output). They are imported
# at runtime because MinutesPayload stores real instances of them.
from .minutes_output import Tier1Minutes, Tier2Batch, Tier3ValuationFrame

# ResearchAbstract / RiskFactorClaim are defined in research_report_output.py.
# To avoid a circular import (research_report_output.py imports
# ResearchReportPayload from this module for the renderer's isinstance check),
# we only import them under TYPE_CHECKING. Dataclass field type hints are
# not enforced at runtime — the payload_cls attribute on OutputType carries
# the runtime isinstance check in registry.render().
if TYPE_CHECKING:
    from .research_report_output import ResearchAbstract, RiskFactorClaim


# ── OutputPayload protocol ──────────────────────────────────────────────────


@runtime_checkable
class OutputPayload(Protocol):
    """Marker protocol — every renderer's payload implements this.

    Concrete payloads (MinutesPayload, ResearchReportPayload, ...) declare
    their own typed fields. The protocol guarantees two things:
      1. ``topic_slug`` — which topic this payload belongs to (the caller
         must pass a matching TopicWiki, but the payload carries the slug
         for audit logging / dispatch sanity checks).
      2. ``validate()`` — returns ``[]`` if the payload is structurally
         valid, else a list of human-readable defect messages. The registry
         does NOT call validate() automatically (the orchestrator does that
         before invoking render), but the contract requires it to exist.
    """

    topic_slug: str

    def validate(self) -> list[str]: ...


# ── MinutesPayload (the v4 three-tier shape) ───────────────────────────────


@dataclass
class MinutesPayload:
    """Payload for the ``minutes`` renderer — the v4 three-tier shape.

    Wraps Tier1Minutes (会议口径), Tier2Batch (公开数据核实), and
    Tier3ValuationFrame (估值参考框). The renderer resolves the TopicWiki's
    output_dir() and path and calls the existing render_full().
    """

    topic_slug: str
    t1: Tier1Minutes
    t2: Tier2Batch
    t3: Tier3ValuationFrame

    def validate(self) -> list[str]:
        """Return [] if structurally valid, else defect messages."""
        defects: list[str] = []
        if not self.topic_slug:
            defects.append("topic_slug must be non-empty")
        if not isinstance(self.t1, Tier1Minutes):
            defects.append(f"t1 must be Tier1Minutes, got {type(self.t1).__name__}")
        if not isinstance(self.t2, Tier2Batch):
            defects.append(f"t2 must be Tier2Batch, got {type(self.t2).__name__}")
        if not isinstance(self.t3, Tier3ValuationFrame):
            defects.append(
                f"t3 must be Tier3ValuationFrame, got {type(self.t3).__name__}"
            )
        return defects


# ── ResearchReportPayload (4-tier shape per §5.2) ───────────────────────────


@dataclass
class ResearchReportPayload:
    """Payload for the ``research_report`` renderer — 4 tiers (§5.2).

    Tier 1 摘要 (Abstract) — ResearchAbstract
    Tier 2 财务核实 (Financial Verification) — Tier2Batch (reuses v4 claim batch)
    Tier 3 风险因子 (Risk Factors) — list[RiskFactorClaim]
    Tier 4 估值参考框 (Valuation Frame) — Tier3ValuationFrame (reuses v4 type)

    The renderer writes output/research-report-<date>.md + a synthesized
    cross-meeting wiki article under wiki/topics/.
    """

    topic_slug: str
    abstract: Any   # ResearchAbstract — typed under TYPE_CHECKING (no cycle)
    financial_verification: Tier2Batch
    risk_factors: list[Any]   # list[RiskFactorClaim] — typed under TYPE_CHECKING
    valuation_frame: Tier3ValuationFrame

    def validate(self) -> list[str]:
        """Return [] if structurally valid, else defect messages.

        N-3 fix (Phase 2 iteration 2 strict-gate N-3): validate() now checks
        every field's type, including ``abstract`` (ResearchAbstract) and
        every element of ``risk_factors`` (RiskFactorClaim). The circular-
        import excuse (ResearchAbstract / RiskFactorClaim live in
        research_report_output.py which imports back from this module) is
        solved by the SAME lazy-import pattern already used in
        ``_render_minutes_adapter`` (see minutes_output.py:485) — import
        inside the function body, not at module top.
        """
        defects: list[str] = []
        if not self.topic_slug:
            defects.append("topic_slug must be non-empty")
        # N-3 fix (b): validate abstract type via lazy import.
        # The circular import is broken at runtime by importing inside the
        # function body — by the time validate() is called, both modules
        # are fully loaded.
        from .research_report_output import ResearchAbstract, RiskFactorClaim
        if not isinstance(self.abstract, ResearchAbstract):
            defects.append(
                f"abstract must be ResearchAbstract, got "
                f"{type(self.abstract).__name__}"
            )
        if not isinstance(self.financial_verification, Tier2Batch):
            defects.append(
                f"financial_verification must be Tier2Batch, got "
                f"{type(self.financial_verification).__name__}"
            )
        if not isinstance(self.valuation_frame, Tier3ValuationFrame):
            defects.append(
                f"valuation_frame must be Tier3ValuationFrame, got "
                f"{type(self.valuation_frame).__name__}"
            )
        if not isinstance(self.risk_factors, list):
            defects.append(
                f"risk_factors must be a list, got "
                f"{type(self.risk_factors).__name__}"
            )
        else:
            # N-3 fix (c): every element must be a RiskFactorClaim.
            bad_idx = [
                i for i, r in enumerate(self.risk_factors)
                if not isinstance(r, RiskFactorClaim)
            ]
            if bad_idx:
                bad_types = {
                    str(i): type(self.risk_factors[i]).__name__
                    for i in bad_idx[:3]
                }
                defects.append(
                    f"every risk_factors element must be RiskFactorClaim; "
                    f"bad indices+types (showing first 3): {bad_types}"
                )
        return defects


# ── OutputType + OutputTypeRegistry ────────────────────────────────────────


@dataclass
class OutputType:
    """A registered output type — name, payload class, renderer, metadata.

    Attributes
    ----------
    name : str
        Canonical output-type name (e.g. "minutes", "research_report").
    payload_cls : type
        The concrete payload class this renderer accepts. Used by
        OutputTypeRegistry.render() for isinstance dispatch.
    renderer : callable
        ``(payload: OutputPayload, topic_wiki: TopicWiki) -> Path``. The
        renderer writes ONLY to topic_wiki.output_dir() and (if applicable)
        topic_wiki.wiki_dir() — pollution prevention per §6.1.
    description : str
        Human-readable description for listings / help text.
    requires_tier3 : bool
        Whether this output type includes a Tier 3 valuation frame. Some
        output types (e.g. audit_report) may not need one.
    """

    name: str
    payload_cls: type
    renderer: Callable[[OutputPayload, TopicWiki], Path]
    description: str = ""
    requires_tier3: bool = True


class OutputTypeRegistry:
    """Maps output_type name -> OutputType. Pluggable — adding a new output
    type does not require touching the orchestrator (v5 §3.4).

    Dispatch contract: ``registry.render("minutes", payload, topic_wiki)``
    looks up the OutputType by name, asserts ``isinstance(payload,
    ot.payload_cls)``, and calls ``ot.renderer(payload, topic_wiki)``.
    """

    def __init__(self) -> None:
        self._types: dict[str, OutputType] = {}

    def register(self, output_type: OutputType) -> None:
        """Register an OutputType. Re-registration overwrites silently —
        callers should typically check list_types() first if they want to
        avoid clobbering an existing entry."""
        if not output_type.name:
            raise ValueError("OutputType.name must be non-empty")
        self._types[output_type.name] = output_type

    def get(self, name: str) -> OutputType | None:
        """Return the OutputType for ``name`` or None if not registered."""
        return self._types.get(name)

    def list_types(self) -> list[str]:
        """Return registered output-type names (insertion order preserved)."""
        return list(self._types.keys())

    def render(
        self,
        name: str,
        payload: OutputPayload,
        topic_wiki: TopicWiki,
    ) -> Path:
        """Render ``payload`` via the registered renderer for ``name``.

        Raises
        ------
        KeyError
            If ``name`` is not a registered output type.
        TypeError
            If ``payload`` is not an instance of the OutputType's
            ``payload_cls`` (type-safe dispatch — prevents passing a
            MinutesPayload to the research_report renderer, etc.).
        """
        ot = self._types.get(name)
        if ot is None:
            raise KeyError(
                f"output type '{name}' is not registered. "
                f"Known: {self.list_types()}"
            )
        if not isinstance(payload, ot.payload_cls):
            raise TypeError(
                f"output type '{name}' expects payload of type "
                f"{ot.payload_cls.__name__}, got "
                f"{type(payload).__name__}"
            )
        return ot.renderer(payload, topic_wiki)


# ── Default registry factory (registers built-in output types) ─────────────


def build_default_registry() -> OutputTypeRegistry:
    """Construct an OutputTypeRegistry with the built-in output types
    registered.

    This is the canonical entry point for the orchestrator. It performs
    lazy imports of the renderer adapters (which import their payload
    classes from this module) to avoid a circular import at module load.

    Registered types:
      - ``minutes`` — three-tier meeting minutes (v4 shape, existing tests).
      - ``research_report`` — 4-tier research report (NEW, §5.2).
    """
    registry = OutputTypeRegistry()

    # Lazy import: minutes_output._render_minutes_adapter imports
    # MinutesPayload from this module, so we import it inside the factory
    # to break the cycle at module-load time.
    from .minutes_output import _render_minutes_adapter
    from .research_report_output import _render_research_report_adapter

    registry.register(OutputType(
        name="minutes",
        payload_cls=MinutesPayload,
        renderer=_render_minutes_adapter,
        description=(
            "Three-tier meeting minutes "
            "(会议口径/公开数据核实/估值参考框) — v4 G6 shape"
        ),
        requires_tier3=True,
    ))
    registry.register(OutputType(
        name="research_report",
        payload_cls=ResearchReportPayload,
        renderer=_render_research_report_adapter,
        description=(
            "Four-tier research report "
            "(摘要/财务核实/风险因子/估值参考框) — proposal §finance"
        ),
        requires_tier3=True,
    ))
    return registry
