#!/usr/bin/env python3
"""get_wiki.py — Wiki browser data endpoint for the Node.js server.

Called by the Koa server via subprocess:
    python web/get_wiki.py <topic_slug>

Outputs JSON to stdout:
    {
        "topic_slug": "<slug>",
        "articles": [{ "path": ..., "title": ..., "confidence": ..., ... }],
        "activity_log": [{ "timestamp": ..., "operation": ..., ... }]
    }

Uses Builder 3's wiki_registry.list_compiled_articles() and
log_chain.read_entries() to return compiled article metadata and the
hash-chained activity log for the wiki browser UI.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

# Add src/ to sys.path so compile/audit_mechanical are importable
src_dir = Path(__file__).resolve().parent.parent / "src"
if str(src_dir) not in sys.path:
    sys.path.insert(0, str(src_dir))

from compile.wiki_registry import list_compiled_articles
from audit_mechanical.log_chain import read_entries


def main() -> int:
    if len(sys.argv) < 2:
        json.dump(
            {"error": "Usage: python web/get_wiki.py <topic_slug>"},
            sys.stdout,
            ensure_ascii=False,
        )
        return 1

    topic_slug = sys.argv[1]
    topic_wiki = Path(__file__).resolve().parent.parent / "topics" / topic_slug

    if not topic_wiki.exists():
        json.dump(
            {"error": f"Topic not found: {topic_slug}", "topic_slug": topic_slug,
             "articles": [], "activity_log": []},
            sys.stdout,
            ensure_ascii=False,
        )
        return 1

    articles = list_compiled_articles(topic_wiki)
    log_path = topic_wiki / "log.md"
    activity = read_entries(log_path) if log_path.exists() else []

    json.dump(
        {
            "topic_slug": topic_slug,
            "articles": articles,
            "activity_log": activity,
        },
        sys.stdout,
        ensure_ascii=False,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
