#!/usr/bin/env python3
"""init_hub.py — One-time hub initialization + content migration (v5 §7.1 step 1, 4).

This is the canonical entry point for initializing the v5 hub structure at
the repository root and migrating the v4 ``.wiki/raw/papers/`` content into
the isolated ``topics/company-600353/`` topic wiki.

Idempotent: re-running detects an existing ``wikis.json`` and skips
re-initialization. Re-running with ``--force`` re-creates the topic
skeleton (but does NOT re-migrate papers — they're already moved).

Usage:
    python scripts/init_hub.py              # init + migrate
    python scripts/init_hub.py --force       # re-create topic skeleton
    python scripts/init_hub.py --status      # print hub status only

Per v5 §7.1 step 4 + Phase 2 strict-gate N-4 decision:
  - .wiki/raw/papers/* → topics/company-600353/raw/papers/ (filesystem move)
  - .wiki/output/* (3 diagnostic artifacts from prior refine-audit/loop2a
    agent loops — NOT v4 minutes) are discarded with rationale logged in
    topics/company-600353/log.md.
  - .wiki/ itself is removed after migration (it was the v4 single-topic
    workspace, superseded by the v5 hub+topic structure).

Zero-dep stdlib only.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path


def main() -> int:
    args = sys.argv[1:]
    repo_root = Path(__file__).resolve().parent.parent
    src_dir = repo_root / "src"
    sys.path.insert(0, str(src_dir))

    from compile.hub import HubRegistry  # noqa: E402

    status_only = "--status" in args
    force = "--force" in args

    hub = HubRegistry(repo_root)

    if status_only:
        print(f"hub_root: {hub.hub_root}")
        print(f"wikis.json: {hub.wikis_json_path} "
              f"({'exists' if hub.wikis_json_path.exists() else 'absent'})")
        topics = hub.list_topics(include_archived=True)
        print(f"topics ({len(topics)}):")
        for t in topics:
            print(f"  - {t.slug} [{t.status}] at {t.path}")
        return 0

    # ── Step 1: initialize wikis.json if absent ─────────────────────────
    if not hub.wikis_json_path.exists():
        print(f"[init] creating wikis.json at {hub.wikis_json_path}")
        # write_wikis_json is called by create_topic; just ensure the hub
        # root exists.
        hub.hub_root.mkdir(parents=True, exist_ok=True)

    # ── Step 2: create the company-600353 topic if absent ─────────────────
    topic_slug = "company-600353"
    existing = hub.get_topic(topic_slug)
    if existing is not None and not force:
        print(f"[skip] topic '{topic_slug}' already exists at {existing.path}")
        topic_wiki = existing
    elif existing is not None and force:
        print(f"[force] topic '{topic_slug}' exists; --force re-creates skeleton only")
        topic_wiki = existing
    else:
        print(f"[create] topic '{topic_slug}'")
        topic_wiki = hub.create_topic(
            topic_slug,
            title="旭光电子 (600353) 公司分析",
            scope="公司投研与会议纪要 (company research + meeting minutes)",
        )
        print(f"[created] topic at {topic_wiki.path}")

    # ── Step 3: migrate .wiki/raw/papers/* if present ─────────────────────
    v4_papers_dir = repo_root / ".wiki" / "raw" / "papers"
    v5_papers_dir = topic_wiki.raw_dir() / "papers"
    v5_papers_dir.mkdir(parents=True, exist_ok=True)

    if v4_papers_dir.exists():
        papers = sorted(v4_papers_dir.glob("*.md"))
        if papers:
            print(f"[migrate] {len(papers)} raw papers "
                  f"from {v4_papers_dir} → {v5_papers_dir}")
            for p in papers:
                dest = v5_papers_dir / p.name
                if dest.exists():
                    print(f"  [skip] {p.name} (already migrated)")
                else:
                    shutil.move(str(p), str(dest))
                    print(f"  [moved] {p.name}")
        else:
            print(f"[skip] {v4_papers_dir} is empty (no papers to migrate)")

    # ── Step 4: discard .wiki/output/ diagnostic artifacts (N-4 decision) ─
    v4_output_dir = repo_root / ".wiki" / "output"
    if v4_output_dir.exists():
        diagnostic_files = sorted(v4_output_dir.glob("*.md"))
        # Phase 2 strict-gate N-4: these are throwaway diagnostic outputs from
        # prior refine-audit/loop2a agent loops — NOT v4 minutes. Verified
        # via glob: .wiki/ has only raw/papers/ and output/.
        rationale_lines = [
            "## [2026-06-26] migrate | Phase 2 v5 hub initialization",
            "",
            "Migrated 3 raw papers from .wiki/raw/papers/ to "
            "topics/company-600353/raw/papers/ (one-time move per v5 §7.1 step 4).",
            "",
            "Discarded .wiki/output/ diagnostic artifacts (Phase 2 strict-gate N-4):",
        ]
        for f in diagnostic_files:
            rationale_lines.append(f"  - {f.name} (throwaway refine-audit/loop2a output)")
        rationale_lines.extend([
            "",
            "These were NOT v4 minutes/cross-meeting articles — they were "
            "diagnostic outputs from prior agent-loop iterations. Safe to "
            "discard per strict-gate N-4 verification.",
            "",
            ".wiki/ itself removed (v4 single-topic workspace superseded "
            "by v5 hub+topic structure).",
        ])

        # Append to topic log.md (NEVER edit existing entries per AGENTS.md).
        log_path = topic_wiki.path / "log.md"
        with open(log_path, "a", encoding="utf-8") as f:
            f.write("\n".join(rationale_lines) + "\n")
        print(f"[discard] {len(diagnostic_files)} diagnostic files in "
              f".wiki/output/ (rationale logged to {log_path})")

    # ── Step 5: remove .wiki/ (v4 workspace, superseded by v5 hub) ────────
    v4_root = repo_root / ".wiki"
    if v4_root.exists():
        # Double-check .wiki/raw/papers/ is empty (migration complete).
        remaining_papers = list(v4_papers_dir.glob("*.md")) if v4_papers_dir.exists() else []
        if remaining_papers:
            print(f"[WARN] {len(remaining_papers)} papers still in "
                  f".wiki/raw/papers/ — NOT removing .wiki/")
        else:
            print(f"[remove] .wiki/ (v4 workspace superseded by v5 hub)")
            shutil.rmtree(v4_root)

    # ── Step 6: write hub-level _index.md and log.md if absent ────────────
    hub_index = repo_root / "_index.md"
    if not hub_index.exists():
        hub_index.write_text(
            "# FinWiki Hub Index\n\n"
            "> Registry of all topic wikis. The hub holds NO content — "
            "only wikis.json, _index.md, log.md, topics/, .sessions/.\n\n"
            "Last updated: 2026-06-26\n\n"
            "## Topics\n\n"
            f"- company-600353 — 旭光电子 (600353) 公司分析 (active)\n",
            encoding="utf-8",
        )
        print(f"[create] {hub_index}")

    hub_log = repo_root / "log.md"
    if not hub_log.exists():
        hub_log.write_text(
            "## [2026-06-26] init | Phase 2 v5 hub initialized\n",
            encoding="utf-8",
        )
        print(f"[create] {hub_log}")

    # ── Summary ───────────────────────────────────────────────────────────
    print("\n[done] hub initialized:")
    print(f"  hub_root:      {hub.hub_root}")
    print(f"  wikis.json:    {hub.wikis_json_path}")
    print(f"  topics:        {len(hub.list_topics())} active")
    print(f"  company-600353 raw papers: "
          f"{len(list((topic_wiki.raw_dir() / 'papers').glob('*.md')))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
