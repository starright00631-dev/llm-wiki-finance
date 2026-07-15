# hub.py — HubRegistry + TopicWiki (v5 §3.1, §3.3)
#
# Implements the AGENTS.md hub-and-topic structure:
#   - The hub is a registry, NOT a content store. It holds wikis.json +
#     _index.md + log.md + topics/ + .sessions/ only.
#   - Each topic is an isolated wiki at topics/<slug>/ with its own
#     raw/, wiki/, output/, inventory/, datasets/.
#   - Cross-topic synthesis uses hub.peek() — read sibling _index.md only.
#     NEVER write across topics (v5 §6.1 pollution prevention).
#
# peek() contract (v5 §3.3, resolved N-7):
#   - Returns the first 40 lines of each sibling topic's _index.md
#   - Optionally filtered by `query` substring (case-insensitive)
#   - Archived siblings excluded unless include_archived=True
#   - Writes NOTHING — excerpts live only in the caller's in-memory context
#
# Zero-dep stdlib only (json, os, pathlib, dataclasses).

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


# ── TopicWiki ──────────────────────────────────────────────────────────────

# The standard directory skeleton every topic wiki gets (per AGENTS.md).
_TOPIC_SUBDIRS: tuple[str, ...] = (
    "inbox",
    "raw/articles",
    "raw/papers",
    "raw/repos",
    "raw/notes",
    "raw/data",
    "wiki/concepts",
    "wiki/topics",
    "wiki/references",
    "wiki/theses",
    "output",
    "inventory/items",
    "inventory/candidates",
    "inventory/entities",
    "inventory/corpora",
    "inventory/views",
    "datasets",
)


@dataclass
class TopicWiki:
    """One isolated topic wiki at ``topics/<slug>/``.

    Owns its own raw/, wiki/, output/, inventory/, datasets/. Methods return
    absolute paths so callers never construct paths manually (pollution
    prevention: a writer given topic A's TopicWiki cannot reach topic B).
    """

    slug: str
    path: Path
    status: str = "active"          # "active" | "archived"
    config: dict[str, Any] = field(default_factory=dict)

    def raw_dir(self) -> Path:
        return self.path / "raw"

    def wiki_dir(self) -> Path:
        return self.path / "wiki"

    def output_dir(self) -> Path:
        return self.path / "output"

    def inventory_dir(self) -> Path:
        return self.path / "inventory"

    def datasets_dir(self) -> Path:
        return self.path / "datasets"

    def index_path(self) -> Path:
        return self.path / "_index.md"

    def read_index(self) -> str:
        """Return the full ``_index.md`` content (empty string if absent)."""
        p = self.index_path()
        if not p.exists():
            return ""
        return p.read_text(encoding="utf-8")

    def read_index_excerpt(self, max_lines: int = 40) -> str:
        """Return the first ``max_lines`` lines of ``_index.md``.

        This is the peek() excerpt contract (v5 §3.3). The excerpt covers the
        header + stats + recent-changes block but NOT body article links —
        keeping cross-topic context bounded.
        """
        text = self.read_index()
        if not text:
            return ""
        lines = text.splitlines()
        return "\n".join(lines[:max_lines])


# ── HubRegistry ───────────────────────────────────────────────────────────


class HubRegistry:
    """The hub is a registry, not a content store. Holds ``wikis.json``.

    Per AGENTS.md "Hub Path": the hub holds NO content — only wikis.json,
    _index.md, log.md, topics/, .sessions/. This class enforces that
    invariant: every method that writes touches only the registry files or
    the topics/ directory skeleton, never a topic's content.
    """

    def __init__(self, hub_root: Path | str) -> None:
        self.hub_root = Path(hub_root)
        self._wikis: dict[str, dict[str, Any]] = {}
        # N-5 fix: preserve unknown top-level keys (e.g. "local_wikis") through
        # the load/write cycle. Without this, create_topic() would silently
        # clobber any local_wikis entry a user added between calls.
        self._extra_top_level: dict[str, Any] = {}
        self._load_wikis_json()

    # ── registry persistence ────────────────────────────────────────────

    @property
    def wikis_json_path(self) -> Path:
        return self.hub_root / "wikis.json"

    def _load_wikis_json(self) -> None:
        """Load wikis.json (create empty if absent)."""
        p = self.wikis_json_path
        if not p.exists():
            self._wikis = {}
            self._extra_top_level = {}
            return
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            self._wikis = {}
            self._extra_top_level = {}
            return
        # Support both {"wikis": {...}} and flat {slug: {...}} shapes.
        if isinstance(data, dict) and "wikis" in data and isinstance(data["wikis"], dict):
            wikis = data["wikis"]
            # N-5 fix: preserve any other top-level keys (e.g. "local_wikis").
            self._extra_top_level = {
                k: v for k, v in data.items() if k not in ("default", "wikis")
            }
        elif isinstance(data, dict):
            # Flat shape {slug: {...}} — no wrapper, no extra top-level keys.
            wikis = data
            self._extra_top_level = {}
        else:
            wikis = {}
            self._extra_top_level = {}
        self._wikis = {
            slug: entry for slug, entry in wikis.items()
            if isinstance(entry, dict)
        }

    def write_wikis_json(self) -> None:
        """Persist the registry to ``wikis.json`` (portable relative paths)."""
        self.hub_root.mkdir(parents=True, exist_ok=True)
        # Portable relative paths per AGENTS.md: "topics/<slug>" not absolute.
        registry: dict[str, Any] = {"default": str(self.hub_root), "wikis": {}}
        for slug, entry in self._wikis.items():
            # Normalize to portable relative path.
            path_val = entry.get("path", f"topics/{slug}")
            if Path(path_val).is_absolute():
                # Best-effort relativize against hub_root.
                try:
                    path_val = str(Path(path_val).relative_to(self.hub_root))
                except ValueError:
                    path_val = path_val  # keep absolute if outside hub
            normalized = dict(entry)
            normalized["path"] = path_val
            registry["wikis"][slug] = normalized
        # N-5 fix: merge preserved top-level keys (e.g. "local_wikis") back
        # in before writing — create_topic() must not silently drop them.
        registry.update(self._extra_top_level)
        self.wikis_json_path.write_text(
            json.dumps(registry, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    # ── topic lifecycle ─────────────────────────────────────────────────

    def _topic_path(self, slug: str) -> Path:
        return self.hub_root / "topics" / slug

    def _archived_path(self, slug: str) -> Path:
        return self.hub_root / "topics" / ".archive" / slug

    def list_topics(
        self, include_archived: bool = False
    ) -> list[TopicWiki]:
        """List all topic wikis. Archived excluded unless ``include_archived``."""
        out: list[TopicWiki] = []
        for slug, entry in self._wikis.items():
            status = entry.get("status", "active")
            if status == "archived" and not include_archived:
                continue
            path = self._resolve_topic_path(slug, entry)
            if path is None:
                continue  # stale registry entry; skip
            out.append(TopicWiki(
                slug=slug,
                path=path,
                status=status,
                config=entry.get("config", {}),
            ))
        return out

    def get_topic(self, slug: str) -> TopicWiki | None:
        """Return the TopicWiki for ``slug`` or None if absent."""
        entry = self._wikis.get(slug)
        if entry is None:
            return None
        path = self._resolve_topic_path(slug, entry)
        if path is None:
            return None
        return TopicWiki(
            slug=slug,
            path=path,
            status=entry.get("status", "active"),
            config=entry.get("config", {}),
        )

    def create_topic(
        self, slug: str, title: str, scope: str
    ) -> TopicWiki:
        """Create a new isolated topic wiki at ``topics/<slug>/``.

        Refuses to create over an existing active or archived topic — caller
        must restore or pick a different slug (per AGENTS.md §Init).
        """
        if slug in self._wikis:
            existing = self._wikis[slug]
            status = existing.get("status", "active")
            raise ValueError(
                f"topic '{slug}' already exists (status={status}). "
                f"Restore it or pick a different slug."
            )
        topic_path = self._topic_path(slug)
        if topic_path.exists():
            raise ValueError(
                f"directory {topic_path} already exists but slug is not in "
                f"wikis.json. Refusing to create over an unmanaged directory."
            )
        # Create the full skeleton.
        topic_path.mkdir(parents=True, exist_ok=False)
        for sub in _TOPIC_SUBDIRS:
            (topic_path / sub).mkdir(parents=True, exist_ok=True)
        # _index.md (master index — empty contents table)
        self._write_topic_index(topic_path, slug, title, scope)
        # config.md (title, scope, conventions)
        self._write_topic_config(topic_path, slug, title, scope)
        # log.md (empty activity log)
        (topic_path / "log.md").write_text(
            f"# Activity Log — {title}\n\n",
            encoding="utf-8",
        )
        # Register in wikis.json (portable relative path).
        self._wikis[slug] = {
            "path": f"topics/{slug}",
            "description": title,
            "status": "active",
        }
        self.write_wikis_json()
        # Log at hub level.
        self._append_hub_log(f"init | created topic '{slug}' ({title})")
        return TopicWiki(
            slug=slug,
            path=topic_path,
            status="active",
            config={"title": title, "scope": scope},
        )

    def archive_topic(self, slug: str) -> None:
        """Move ``topics/<slug>/`` to ``topics/.archive/<slug>/`` + set status.

        Quiet preservation per AGENTS.md §Archive. The topic stays
        structurally maintainable but is excluded from normal queries.
        """
        tw = self.get_topic(slug)
        if tw is None:
            raise KeyError(f"topic '{slug}' not found in registry")
        if tw.status == "archived":
            return  # idempotent
        archive_dir = self._archived_path(slug)
        archive_dir.parent.mkdir(parents=True, exist_ok=True)
        tw.path.rename(archive_dir)
        entry = self._wikis[slug]
        entry["status"] = "archived"
        entry["archived"] = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        entry["path"] = f"topics/.archive/{slug}"
        self.write_wikis_json()
        self._append_hub_log(f"archive | archived topic '{slug}'")

    def restore_topic(self, slug: str) -> None:
        """Move ``topics/.archive/<slug>/`` back to ``topics/<slug>/``."""
        entry = self._wikis.get(slug)
        if entry is None or entry.get("status") != "archived":
            raise KeyError(f"archived topic '{slug}' not found")
        archived_path = self._archived_path(slug)
        if not archived_path.exists():
            raise FileNotFoundError(
                f"archived directory {archived_path} is missing"
            )
        active_path = self._topic_path(slug)
        archived_path.rename(active_path)
        entry["status"] = "active"
        entry.pop("archived", None)
        entry.pop("archive_reason", None)
        entry["path"] = f"topics/{slug}"
        self.write_wikis_json()
        self._append_hub_log(f"restore | restored topic '{slug}'")

    # ── peek (cross-topic context, READ-ONLY) ───────────────────────────

    def peek(
        self,
        query: str | None = None,
        include_archived: bool = False,
    ) -> list[tuple[str, str]]:
        """Read sibling topic ``_index.md`` files for cross-topic context.

        Returns ``[(slug, index_excerpt), ...]`` where each excerpt is the
        first 40 lines of the sibling topic's ``_index.md`` (matching
        ``coordinator.py:367``'s ``_read_wiki_index_summary`` pattern),
        optionally filtered by ``query`` substring (case-insensitive match
        on the excerpt text).

        Archived siblings are excluded unless ``include_archived=True``.

        Contract (v5 §3.3, resolved N-7):
          - Returns at most the first 40 lines per sibling (header + stats +
            recent-changes block). Body article links are NOT included.
          - NEVER writes across topics. The returned excerpts live only in
            the calling agent's in-memory context; the active topic's wiki/
            must not store them.
          - A topic that needs to cite a sibling fact must ingest the source
            into its own raw/ with provenance (per v5 §6.2).
        """
        out: list[tuple[str, str]] = []
        for tw in self.list_topics(include_archived=include_archived):
            excerpt = tw.read_index_excerpt(max_lines=40)
            if not excerpt:
                continue
            if query is not None and query.lower() not in excerpt.lower():
                continue
            out.append((tw.slug, excerpt))
        return out

    # ── helpers ──────────────────────────────────────────────────────────

    def _resolve_topic_path(
        self, slug: str, entry: dict[str, Any]
    ) -> Path | None:
        """Resolve a topic's path from the registry entry.

        Per AGENTS.md: registry paths may be ``<HUB>``, leading ``~``,
        absolute, or relative to HUB. Stored as portable relative paths
        like ``topics/<slug>`` or ``topics/.archive/<slug>``.
        """
        path_val = entry.get("path", f"topics/{slug}")
        p = Path(path_val)
        if not p.is_absolute():
            p = self.hub_root / p
        if not p.exists():
            return None
        return p

    def _write_topic_index(
        self, topic_path: Path, slug: str, title: str, scope: str
    ) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        md = (
            f"# {title} Index\n\n"
            f"> {scope}\n\n"
            f"Last updated: {today}\n\n"
            f"## Contents\n\n"
            f"| File | Summary | Tags | Updated |\n"
            f"|------|---------|------|---------|\n"
            f"\n## Categories\n\n"
            f"- **concepts**: \n"
            f"- **topics**: \n"
            f"- **references**: \n"
            f"- **theses**: \n"
            f"\n## Recent Changes\n\n"
            f"- {today}: topic created\n"
        )
        (topic_path / "_index.md").write_text(md, encoding="utf-8")

    def _write_topic_config(
        self, topic_path: Path, slug: str, title: str, scope: str
    ) -> None:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        md = (
            f"# {title}\n\n"
            f"- **slug**: {slug}\n"
            f"- **scope**: {scope}\n"
            f"- **created**: {today}\n"
            f"- **conventions**: cninfo/csrc/stats.gov.cn/sse/szse first-class; "
            f"akshare/tushare corroboration only; rss/exa unverified.\n"
        )
        (topic_path / "config.md").write_text(md, encoding="utf-8")

    def _append_hub_log(self, message: str) -> None:
        """Append an operation to the hub's ``log.md``."""
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        log_path = self.hub_root / "log.md"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        entry = f"## [{today}] {message}\n"
        if log_path.exists():
            existing = log_path.read_text(encoding="utf-8")
            log_path.write_text(existing + entry, encoding="utf-8")
        else:
            log_path.write_text("# Hub Activity Log\n\n" + entry, encoding="utf-8")
