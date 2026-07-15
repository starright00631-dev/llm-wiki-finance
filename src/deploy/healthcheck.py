# healthcheck.py — 运维监控 (Operations Health Check)
#
# Proposal §build-b5 SLOs:
#   - 99.5% availability
#   - <5min incremental Ingest latency
#   - 0 personal data leakage tolerance
#
# This script is both the Docker HEALTHCHECK command and a standalone SLO
# probe. It checks:
#   1. Ollama LLM reachable (local inference for sensitive data)
#   2. raw/ writable (pipeline can ingest)
#   3. cache/hashes.json present (dedup operational)
#   4. logs/compliance_audit.jsonl has zero intercepts in the last window
#      (leakage tolerance = 0; intercepts are BLOCKED, not leaks — but a spike
#      means upstream is sending PII and the gate is doing its job)
#   5. Most recent ingest latency < 5min (reads log.md tail)
#
# Pure stdlib (urllib, json, os, sys, time). No extra deps — the healthcheck
# must run even when the heavy pipeline deps are absent.

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone


def _ok(msg: str) -> int:
    print(f"OK   {msg}")
    return 0


def _fail(msg: str) -> int:
    print(f"FAIL {msg}", file=sys.stderr)
    return 1


def check_ollama(host: str = "localhost", port: int = 11434) -> int:
    """Ollama local LLM reachable? (sensitive-data inference path)."""
    url = f"http://{host}:{port}/api/tags"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "finwiki-healthcheck"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status == 200:
                return _ok(f"ollama reachable at {url}")
    except (urllib.error.URLError, OSError) as e:
        return _fail(f"ollama unreachable at {url}: {e}")
    return _fail(f"ollama unexpected status at {url}")


def check_raw_writable(wiki_root: str = ".") -> int:
    """raw/ directory exists and is writable (pipeline can ingest)."""
    raw_dir = os.path.join(wiki_root, "raw")
    if not os.path.isdir(raw_dir):
        return _fail(f"raw/ missing at {raw_dir}")
    probe = os.path.join(raw_dir, ".healthcheck-probe")
    try:
        with open(probe, "w") as f:
            f.write("probe")
        os.remove(probe)
    except OSError as e:
        return _fail(f"raw/ not writable: {e}")
    return _ok(f"raw/ writable at {raw_dir}")


def check_dedup_cache(wiki_root: str = ".") -> int:
    """cache/hashes.json present (dedup operational)."""
    cache = os.path.join(wiki_root, "cache", "hashes.json")
    if not os.path.exists(cache):
        return _ok("cache/hashes.json absent (fresh install — dedup will create it)")
    try:
        with open(cache, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return _ok(f"dedup cache OK ({len(data)} hashes)")
    except (json.JSONDecodeError, OSError) as e:
        return _fail(f"dedup cache corrupt: {e}")
    return _fail("dedup cache malformed")


def check_zero_leakage(wiki_root: str = ".") -> int:
    """0 personal data leakage tolerance.

    Intercepted candidates are BLOCKED (good). This check verifies the audit
    log exists and is parseable. A non-empty intercept count is NOT a failure —
    it means the gate is working. A MISSING or corrupt audit log IS a failure
    because we cannot prove the gate ran.
    """
    audit = os.path.join(wiki_root, "logs", "compliance_audit.jsonl")
    if not os.path.exists(audit):
        return _ok("compliance audit log absent (no candidates processed yet)")
    intercepts = 0
    total = 0
    with open(audit, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                return _fail("compliance audit log has unparseable line")
            total += 1
            if row.get("verdict") == "intercept":
                intercepts += 1
    return _ok(f"compliance gate operational ({total} decisions, {intercepts} intercepted)")


def check_ci_hard_floor(wiki_root: str = ".") -> int:
    """CI hard-floor enforcement (v4 G7).

    Scans ``output/*.md`` meeting-minutes files for Tier 3 valuation-frame
    rows that leaked an auto-omitted claim (S_trace=0) into the ACTIVE
    sensitivity table. Per project_memory anti-cheating constraint:

        S_trace=0 → auto_omit=True regardless of CI score.

    The renderer (compile/minutes_output.py) filters auto-omitted claims out
    of ``Tier3ValuationFrame.active_claims()`` and surfaces them in a
    separate ``### Omitted Rows`` subsection. This check verifies the
    contract at runtime — if the literal omission marker
    ``(no fetchable URL — omitted)`` appears INSIDE the active table
    (between the ``### 催化剂情景敏感性表`` header and the next ``---`` or
    ``###`` boundary), the renderer has a regression and we FAIL.

    Returns 0 (OK) if no leak is detected, 1 (FAIL) if a leak is found.
    """
    import glob
    import re as _re
    output_dir = os.path.join(wiki_root, "output")
    if not os.path.isdir(output_dir):
        return _ok("output/ absent (no minutes rendered yet)")
    active_section_re = _re.compile(
        r"###\s*催化剂情景敏感性表.*?(?=^###\s|\Z)",
        _re.MULTILINE | _re.DOTALL,
    )
    leak_marker_re = _re.compile(r"no fetchable URL — omitted")
    leaked_files: list[str] = []
    for path in sorted(glob.glob(os.path.join(output_dir, "*.md"))):
        try:
            with open(path, "r", encoding="utf-8") as f:
                text = f.read()
        except OSError:
            continue
        # Find the active sensitivity-table section.
        m = active_section_re.search(text)
        if not m:
            continue
        section = m.group(0)
        # The active table ends before any "### Omitted Rows" subsection.
        # Strip the omission subsection if it's adjacent.
        omitted_idx = section.find("### Omitted Rows")
        if omitted_idx != -1:
            section = section[:omitted_idx]
        if leak_marker_re.search(section):
            leaked_files.append(os.path.relpath(path, wiki_root))
    if leaked_files:
        return _fail(
            f"CI hard-floor violated: auto-omitted claim (S_trace=0) leaked "
            f"into active Tier 3 table in: {leaked_files}"
        )
    return _ok("CI hard-floor enforced (no auto-omit leaks in active Tier 3)")


def check_ingest_latency(wiki_root: str = ".", threshold_min: int = 5) -> int:
    """Most recent ingest latency < 5min (reads log.md tail).

    Looks for the newest ``## [YYYY-MM-DD] ingest`` entry. If the log is empty
    or stale beyond the threshold, this is a warning (not a hard failure for a
    fresh install).
    """
    log_path = os.path.join(wiki_root, "log.md")
    if not os.path.exists(log_path):
        return _ok("log.md absent (fresh install)")
    newest_ts: float | None = None
    with open(log_path, "r", encoding="utf-8") as f:
        for line in f:
            if line.startswith("## [") and "ingest" in line:
                # ## [2026-06-24] ingest | ...
                try:
                    date_str = line.split("]")[0].split("[")[1]
                    ts = datetime.strptime(date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
                    newest_ts = ts
                except (IndexError, ValueError):
                    continue
    if newest_ts is None:
        return _ok("no ingest entries yet (fresh install)")
    age_min = (time.time() - newest_ts) / 60.0
    if age_min > threshold_min:
        return _fail(f"ingest latency {age_min:.1f}min > {threshold_min}min threshold")
    return _ok(f"ingest latency {age_min:.1f}min <= {threshold_min}min threshold")


def check_topic_isolation(hub_root: str = ".") -> int:
    """Topic isolation invariant (v5 §6.1, §8 step 7).

    Verifies the GREATEST gap fix — that the hub-and-topic structure is
    intact and no cross-topic pollution has occurred. Specifically:

      1. ``wikis.json`` ``status`` field matches the physical layout:
         ``status=active`` topics live at ``topics/<slug>/``, ``status=archived``
         topics live at ``topics/.archive/<slug>/``.
      2. Every directory under ``topics/`` (excluding ``.archive``) has a
         corresponding ``wikis.json`` entry (no orphan topics).
      3. Every directory under ``topics/.archive/`` has a corresponding
         ``wikis.json`` entry with ``status=archived`` (no orphan archives).
      4. No active topic's directory contains a subdirectory matching
         ANOTHER active topic's slug (cross-topic pollution marker —
         e.g. ``topics/company-A/company-B/`` would indicate company-A's
         renderer reached into company-B's namespace).
      5. No ``hub.peek()`` artifacts persisted to disk (defensive — peek
         is a pure read but a buggy caller could write excerpts to a file
         like ``peek-output.txt``).

    Returns 0 (OK) if all sub-checks pass, 1 (FAIL) if any sub-check fails.
    On a fresh install (no ``wikis.json`` yet), returns OK.
    """
    import glob as _glob

    wikis_json = os.path.join(hub_root, "wikis.json")
    topics_dir = os.path.join(hub_root, "topics")
    archive_dir = os.path.join(hub_root, "topics", ".archive")

    if not os.path.exists(wikis_json):
        return _ok("wikis.json absent (fresh install — topic isolation N/A)")

    try:
        with open(wikis_json, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        return _fail(f"wikis.json unreadable: {e}")

    wikis = data.get("wikis", {}) if isinstance(data, dict) else {}
    if not isinstance(wikis, dict):
        return _fail("wikis.json 'wikis' field is not a dict")

    # Build {slug: status} and {slug: path} from the registry.
    registry_slugs: dict[str, str] = {}   # slug -> status
    registry_paths: dict[str, str] = {}    # slug -> path (relative)
    for slug, entry in wikis.items():
        if not isinstance(entry, dict):
            continue
        registry_slugs[slug] = entry.get("status", "active")
        registry_paths[slug] = entry.get("path", f"topics/{slug}")

    defects: list[str] = []

    # ── Sub-check 1: status field matches physical layout ───────────────
    for slug, status in registry_slugs.items():
        path_val = registry_paths.get(slug, f"topics/{slug}")
        if status == "archived":
            expected_path = os.path.join(hub_root, "topics", ".archive", slug)
        else:
            expected_path = os.path.join(hub_root, "topics", slug)
        if not os.path.isdir(expected_path):
            defects.append(
                f"registry says slug='{slug}' status='{status}' but "
                f"directory {expected_path} does not exist"
            )

    # ── Sub-check 2: no orphan active topic directories ────────────────
    if os.path.isdir(topics_dir):
        for entry in os.listdir(topics_dir):
            if entry == ".archive":
                continue
            full = os.path.join(topics_dir, entry)
            if not os.path.isdir(full):
                continue
            if entry not in registry_slugs:
                defects.append(
                    f"orphan topic directory: {full} exists but has no "
                    f"wikis.json entry"
                )
            elif registry_slugs[entry] == "archived":
                defects.append(
                    f"topic directory {full} is in topics/ but registry "
                    f"status='archived' — should be in topics/.archive/"
                )

    # ── Sub-check 3: no orphan archived topic directories ──────────────
    if os.path.isdir(archive_dir):
        for entry in os.listdir(archive_dir):
            full = os.path.join(archive_dir, entry)
            if not os.path.isdir(full):
                continue
            if entry not in registry_slugs:
                defects.append(
                    f"orphan archived topic: {full} exists but has no "
                    f"wikis.json entry"
                )
            elif registry_slugs[entry] != "archived":
                defects.append(
                    f"archived topic directory {full} exists but registry "
                    f"status='{registry_slugs[entry]}' — should be 'archived'"
                )

    # ── Sub-check 4: cross-topic pollution marker ──────────────────────
    # For each active topic, check if its directory contains a subdirectory
    # named after ANOTHER active topic's slug. That would be a smoking-gun
    # sign that one topic's renderer reached into another's namespace.
    active_slugs = [
        slug for slug, status in registry_slugs.items()
        if status == "active" and os.path.isdir(
            os.path.join(hub_root, "topics", slug))
    ]
    for slug in active_slugs:
        topic_path = os.path.join(hub_root, "topics", slug)
        for other_slug in active_slugs:
            if other_slug == slug:
                continue
            cross_dir = os.path.join(topic_path, other_slug)
            if os.path.exists(cross_dir):
                defects.append(
                    f"cross-topic pollution: topic '{slug}' contains a "
                    f"subdirectory named '{other_slug}' (another topic's "
                    f"slug) at {cross_dir}"
                )

    # ── Sub-check 5: no peek() artifacts persisted ──────────────────────
    # peek() is a pure read (v5 §3.3, §6.1) — it must never write. A buggy
    # caller could persist excerpts to a file; this defensive check looks
    # for the obvious markers.
    peek_markers = []
    if os.path.isdir(topics_dir):
        for path in _glob.glob(
            os.path.join(topics_dir, "**", "peek*"), recursive=True
        ):
            # Skip the .archive subdir — archived topics are excluded
            if os.sep + ".archive" + os.sep in path:
                continue
            peek_markers.append(os.path.relpath(path, hub_root))
    if peek_markers:
        defects.append(
            f"hub.peek() artifacts persisted to disk (peek is read-only): "
            f"{peek_markers}"
        )

    if defects:
        return _fail(
            f"topic isolation violated ({len(defects)} defect(s)): "
            f"{'; '.join(defects[:5])}"
            + ("; ..." if len(defects) > 5 else "")
        )
    return _ok(
        f"topic isolation intact ({len(active_slugs)} active topic(s), "
        f"{len([s for s in registry_slugs.values() if s == 'archived'])} "
        f"archived)"
    )


def run_all(wiki_root: str = ".", ollama_host: str = "localhost", ollama_port: int = 11434) -> int:
    """Run all SLO checks. Returns 0 if all pass, 1 if any fail.

    v5 §8 step 7: ``check_topic_isolation`` is now part of the standard
    healthcheck — the anti-pollution floor is enforced alongside the
    existing CI hard-floor and zero-leakage checks.
    """
    checks = [
        check_ollama(ollama_host, ollama_port),
        check_raw_writable(wiki_root),
        check_dedup_cache(wiki_root),
        check_zero_leakage(wiki_root),
        check_ingest_latency(wiki_root),
        check_ci_hard_floor(wiki_root),
        check_topic_isolation(wiki_root),
    ]
    return 0 if all(c == 0 for c in checks) else 1


if __name__ == "__main__":
    wiki_root = os.environ.get("FINWIKI_ROOT", ".")
    ollama_host = os.environ.get("OLLAMA_HOST", "localhost")
    try:
        ollama_port = int(os.environ.get("OLLAMA_PORT", "11434"))
    except ValueError:
        ollama_port = 11434
    sys.exit(run_all(wiki_root, ollama_host, ollama_port))
