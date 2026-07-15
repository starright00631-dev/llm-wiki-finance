# watchdog_monitor.py — Filesystem monitoring of inbox/
#
# Uses Watchdog (deps/watchdog/) to observe the ``inbox/`` directory in realtime.
# When a file is dropped into inbox/, the handler:
#   1. Reads the file
#   2. Hands it to the ingest callback (which runs compliance gate + dedup)
#   3. Moves the original to inbox/.processed/ (per AGENTS.md ingest semantics)
#
# Dependency justification (Leader scrutiny):
#   Watchdog is the standard Python filesystem-event library. Its only hard
#   runtime dep is the OS-native observer (inotify on Linux, ReadDirectory on
#   Windows, FSEvents on macOS) plus a small pure-Python fallback. Rolling our
#   own polling loop would burn CPU and miss atomic-move edge cases. The
#   proposal explicitly names Watchdog for inbox/ monitoring.

from __future__ import annotations

import logging
import os
import shutil
from typing import Any, Callable

log = logging.getLogger("finwiki.watchdog")


def _watchdog():
    """Lazy import so the module loads without watchdog installed."""
    from watchdog.observers import Observer
    from watchdog.events import FileSystemEventHandler
    return Observer, FileSystemEventHandler


def start_inbox_watcher(
    inbox_dir: str,
    on_file: Callable[[str, bytes], Any],
) -> Any:
    """Start a Watchdog observer on ``inbox_dir``.

    ``on_file`` is called with ``(path, raw_bytes)`` for each new/closed file.
    After a successful handoff the file is moved to ``inbox_dir/.processed/``.
    Returns the Observer instance (caller owns .stop()/.join()).
    """
    Observer, FileSystemEventHandler = _watchdog()
    os.makedirs(inbox_dir, exist_ok=True)
    processed_dir = os.path.join(inbox_dir, ".processed")
    os.makedirs(processed_dir, exist_ok=True)

    class _Handler(FileSystemEventHandler):
        def on_closed(self, event):  # noqa: N802 — watchdog API naming
            if event.is_directory:
                return
            self._handle(event.src_path)

        def on_moved(self, event):  # noqa: N802 — atomic moves from editors
            if event.is_directory:
                return
            self._handle(event.dest_path)

        def _handle(self, path: str) -> None:
            try:
                with open(path, "rb") as f:
                    raw = f.read()
            except OSError as e:
                log.warning("Could not read inbox file %s: %s", path, e)
                return
            try:
                on_file(path, raw)
            except Exception as e:  # noqa: BLE001 — ingest errors must not crash the observer
                log.exception("Ingest callback failed for %s: %s", path, e)
                return
            # Move to .processed/ (AGENTS.md inbox semantics).
            try:
                dest = os.path.join(processed_dir, os.path.basename(path))
                shutil.move(path, dest)
                log.info("Processed inbox file %s -> %s", path, dest)
            except OSError as e:
                log.warning("Could not move %s to .processed/: %s", path, e)

    observer = Observer()
    observer.schedule(_Handler(), inbox_dir, recursive=False)
    observer.start()
    log.info("Watchdog observer watching %s", inbox_dir)
    return observer
