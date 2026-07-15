#!/usr/bin/env python3
"""render_research_report.py — CLI demo for v5 topic-isolated render (Phase 2 §7.1 step 5).

This is the end-to-end CLI entry point proving the v5 dispatch path works
outside of tests. It wires together the three Phase 2 pieces:

  1. HubRegistry — resolves the topic wiki by slug (topics/<slug>/).
  2. OutputTypeRegistry — dispatches the typed payload to the 4-tier
     research_report renderer (build_default_registry()).
  3. Orchestrator.render_output() — validates payload integrity + topic-slug
     match, then calls registry.render("research_report", payload, topic_wiki).

Usage:
    python scripts/render_research_report.py <topic_slug> <payload_py_path>
    python scripts/render_research_report.py company-600353 \
        scripts/sample_research_payload.py

Payload module contract:
    The payload Python file must expose EITHER:
      - a module-level ``payload`` attribute (a ResearchReportPayload), OR
      - a ``build_payload() -> ResearchReportPayload`` callable.
    The CLI resolves the payload via importlib.util (not JSON deserialization
    — that loses the typed dataclass instances like ResearchAbstract and
    RiskFactorClaim which carry CI breakdowns). This resolves strict-gate N-2.

Hub root resolution (strict-gate N-11):
    1. --hub-root <path>  flag (explicit)
    2. FINWIKI_ROOT        env var
    3. walk-up from cwd    (find the nearest ancestor containing wikis.json)
    4. Path.cwd()           (fallback — will create a new hub here)

The walk-up fallback (step 3) handles the case where the user invokes the
CLI from a subdirectory of the repo (e.g. from src/) — it walks up looking
for wikis.json so the user doesn't have to pass --hub-root explicitly.

Exit codes:
    0 — success; prints the rendered output path.
    1 — payload validation failed (defects reported).
    2 — topic not found in the hub registry.
    3 — payload module load error (missing ``payload`` or ``build_payload``).
    4 — CLI usage error (wrong number of args).

Zero-dep stdlib only.
"""
from __future__ import annotations

import argparse
import importlib.util
import os
import sys
from pathlib import Path


def _resolve_hub_root(explicit: str | None) -> Path:
    """Resolve the hub root per the N-11 priority: --hub-root > FINWIKI_ROOT
    > walk-up from cwd > cwd fallback.

    The walk-up searches for an ancestor directory containing wikis.json.
    """
    if explicit:
        return Path(explicit).resolve()
    env = os.environ.get("FINWIKI_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    # Walk-up: find nearest ancestor containing wikis.json.
    cwd = Path.cwd()
    for candidate in [cwd, *cwd.parents]:
        if (candidate / "wikis.json").exists():
            return candidate.resolve()
    # Fallback: cwd (will likely create a new hub here).
    return cwd.resolve()


def _load_payload_module(payload_py_path: str):
    """Load the payload Python file as a module via importlib.util.

    The module must expose ``payload`` (a ResearchReportPayload) or
    ``build_payload()`` (a callable returning one).
    """
    p = Path(payload_py_path).resolve()
    if not p.exists():
        raise FileNotFoundError(f"payload file not found: {p}")
    # Make src/ importable so the payload module can `from compile... import`.
    repo_root = _find_repo_root(p)
    src_dir = repo_root / "src"
    if src_dir.exists():
        sys.path.insert(0, str(src_dir))
    spec = importlib.util.spec_from_file_location("_payload_module", p)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load module from {p}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _find_repo_root(start: Path) -> Path:
    """Walk up from ``start`` to find the repo root (the directory
    containing ``src/``). Falls back to ``start``'s parent if not found."""
    for candidate in [start.parent, *start.parent.parents]:
        if (candidate / "src").is_dir():
            return candidate
    return start.parent


def _extract_payload(mod):
    """Pull the ResearchReportPayload out of the loaded module.

    Accepts either a ``payload`` attribute or a ``build_payload()`` callable.
    """
    if hasattr(mod, "payload"):
        return mod.payload
    if hasattr(mod, "build_payload"):
        return mod.build_payload()
    raise AttributeError(
        f"payload module {mod.__file__} must expose either a module-level "
        f"``payload`` attribute (a ResearchReportPayload) or a "
        f"``build_payload()`` callable. Neither was found."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Render a ResearchReportPayload into a topic-isolated output "
            "file via the v5 OutputTypeRegistry dispatch path."
        ),
    )
    parser.add_argument(
        "topic_slug",
        help="The topic slug (e.g. company-600353). Must exist in wikis.json.",
    )
    parser.add_argument(
        "payload_py_path",
        help=(
            "Path to a Python file exposing ``payload`` or "
            "``build_payload()`` returning a ResearchReportPayload."
        ),
    )
    parser.add_argument(
        "--hub-root",
        default=None,
        help=(
            "Hub root path (where wikis.json lives). Defaults to "
            "FINWIKI_ROOT env var, then walk-up from cwd."
        ),
    )
    parser.add_argument(
        "--wiki-root",
        default=None,
        help=(
            "v4 wiki_root (required by Orchestrator __init__ for legacy "
            "load_config). Defaults to a temp dir — v5 path doesn't use it."
        ),
    )
    parser.add_argument(
        "--output-type",
        default="research_report",
        help="Output type name (default: research_report).",
    )
    args = parser.parse_args(argv)

    # ── 1. Resolve hub root ──────────────────────────────────────────────
    hub_root = _resolve_hub_root(args.hub_root)
    if not (hub_root / "wikis.json").exists():
        print(
            f"[WARN] no wikis.json at hub_root={hub_root}. Run "
            f"scripts/init_hub.py first, or pass --hub-root <path>.",
            file=sys.stderr,
        )

    # ── 2. Load the payload module (BEFORE orchestrator, so a bad payload
    #       exits with code 3 before we touch the hub). ────────────────────
    try:
        mod = _load_payload_module(args.payload_py_path)
    except FileNotFoundError as e:
        print(f"[error] {e}", file=sys.stderr)
        return 3
    except Exception as e:
        print(f"[error] failed to load payload module: {e}", file=sys.stderr)
        return 3

    try:
        payload = _extract_payload(mod)
    except AttributeError as e:
        print(f"[error] {e}", file=sys.stderr)
        return 3

    # ── 3. Construct the orchestrator (v5 mode: topic_slug set) ───────────
    # The wiki_root is required by Orchestrator.__init__ for the v4
    # load_config path; v5 doesn't use it. A temp dir is fine.
    import tempfile
    wiki_root = args.wiki_root or tempfile.mkdtemp(prefix="v4-wiki-root-")

    # Insert src/ on sys.path so `from compile...` imports work in the
    # orchestrator's lazy imports (HubRegistry, build_default_registry).
    src_dir = hub_root / "src"
    if src_dir.is_dir():
        sys.path.insert(0, str(src_dir))

    from agents.orchestrator import Orchestrator  # noqa: E402

    try:
        orch = Orchestrator(
            wiki_root=wiki_root,
            hub_root=hub_root,
            topic_slug=args.topic_slug,
            output_type=args.output_type,
        )
    except Exception as e:
        print(
            f"[error] orchestrator init failed (topic_slug="
            f"{args.topic_slug!r}): {e}", file=sys.stderr,
        )
        return 2

    # ── 4. Verify the topic exists (better error than the RuntimeError
    #       that render_output() would raise) ─────────────────────────────
    if orch.topic_wiki is None:
        print(
            f"[error] topic '{args.topic_slug}' not found in hub registry "
            f"at {hub_root}. Known topics: "
            f"{[t.slug for t in orch.hub.list_topics()] if orch.hub else []}",
            file=sys.stderr,
        )
        return 2

    # ── 5. Render via render_output() (validates payload + dispatches) ───
    try:
        result_path = orch.render_output(payload)
    except ValueError as e:
        # N-3 fix: payload.validate() returned defects, OR topic-slug
        # mismatch (payload.topic_slug != orchestrator.topic_wiki.slug).
        print(f"[error] payload validation failed: {e}", file=sys.stderr)
        return 1
    except TypeError as e:
        # OutputTypeRegistry.render(): payload type doesn't match the
        # OutputType's payload_cls.
        print(f"[error] payload type mismatch: {e}", file=sys.stderr)
        return 1
    except KeyError as e:
        # OutputTypeRegistry.render(): unknown output_type name.
        print(f"[error] unknown output type: {e}", file=sys.stderr)
        return 1

    # ── 6. Success — print the rendered output path ──────────────────────
    print(f"[ok] rendered {args.output_type} → {result_path}")
    print(f"     topic:  {orch.topic_wiki.slug}")
    print(f"     hub:    {hub_root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
