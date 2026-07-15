# scheduler.py — 采集调度器 (Collection Scheduler)
#
# APScheduler integration (deps/apscheduler/). Schedules cron jobs for the 4
# source types defined in proposal §build-b1:
#   1. yfinance  — daily hard-numbers refresh (after US market close)
#   2. exa       — weekly transcript harvest (earnings season cadence)
#   3. rss       — hourly announcement polling
#   4. watchdog  — realtime inbox/ monitoring (separate observer, started here)
#
# Dependency justification (Leader scrutiny):
#   APScheduler is "Development Status :: 5 - Production/Stable" (verified in
#   deps/apscheduler/pyproject.toml). Its transitive deps are lightweight and
#   well-maintained: anyio ~= 4.0, attrs >= 22.1, tenacity >= 8.0, tzlocal.
#   This is the right tool for cron-style scheduling in an in-process Python
#   service — rolling our own would re-implement cron parsing + timezone
#   handling + missed-fire recovery, all of which APScheduler already does
#   correctly. Python 3.10+ required (matches our base).
#
# Design: we use BackgroundScheduler so the pipeline runs in-process alongside
# the wiki tooling. Jobs call into ``ingest.run_scheduled_*`` which are thin
# wrappers over the orchestrator. All jobs are idempotent (dedup guarantees).

from __future__ import annotations

import logging
import os
from typing import Any, Callable

log = logging.getLogger("finwiki.scheduler")


def _scheduler():
    """Lazy import so the module loads without apscheduler installed."""
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger
    return BackgroundScheduler, CronTrigger


# Default cron schedules. Tunable via sources.yaml at runtime.
DEFAULT_SCHEDULES = {
    # yfinance: weekdays after US market close (16:30 ET ≈ 04:30 UTC next day,
    # but we keep 22:00 UTC as a conservative single daily pull).
    "yfinance": {"hour": 22, "minute": 0},
    # exa transcripts: weekly, Monday morning (catch weekend earnings calls).
    "exa": {"day_of_week": "mon", "hour": 6, "minute": 0},
    # rss announcements: hourly.
    "rss": {"minute": 0},
    # watchdog is event-driven, not cron — started as a long-running observer.
}


class PipelineScheduler:
    """Owns the APScheduler BackgroundScheduler and the watchdog observer.

    The scheduler is the top-level entry point for Build 1's autonomous
    collection. It wires cron jobs to ``ingest`` callbacks and starts the
    watchdog monitor for the inbox/ directory.
    """

    def __init__(
        self,
        ingest_callbacks: dict[str, Callable[..., Any]] | None = None,
        schedules: dict[str, dict[str, Any]] | None = None,
        watchdog_inbox: str = "inbox",
        start_watchdog: bool = True,
    ) -> None:
        self.schedules = schedules or DEFAULT_SCHEDULES
        self.ingest_callbacks = ingest_callbacks or {}
        self.watchdog_inbox = watchdog_inbox
        self.start_watchdog = start_watchdog
        self._scheduler = None
        self._watchdog_observer = None

    # ── public API ──────────────────────────────────────────────────────

    def start(self) -> None:
        BackgroundScheduler, CronTrigger = _scheduler()
        self._scheduler = BackgroundScheduler(timezone="UTC", daemon=True)

        # Cron jobs for the 3 polled sources.
        for name, cron in self.schedules.items():
            cb = self.ingest_callbacks.get(name)
            if cb is None:
                log.warning("No callback registered for source %r — skipping", name)
                continue
            trigger = CronTrigger(**cron)
            self._scheduler.add_job(
                cb, trigger=trigger, id=f"finwiki.{name}",
                max_instances=1, coalesce=True,
                misfire_grace_time=3600,
            )
            log.info("Scheduled %s job: %s", name, cron)

        # Watchdog observer for realtime inbox/ monitoring.
        if self.start_watchdog:
            self._start_watchdog()

        self._scheduler.start()
        log.info("Pipeline scheduler started")

    def shutdown(self, wait: bool = False) -> None:
        if self._watchdog_observer is not None:
            try:
                self._watchdog_observer.stop()
                self._watchdog_observer.join(timeout=5)
            except Exception:  # noqa: BLE001
                pass
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=wait)
            log.info("Pipeline scheduler stopped")

    # ── internals ───────────────────────────────────────────────────────

    def _start_watchdog(self) -> None:
        try:
            from .watchdog_monitor import start_inbox_watcher
        except Exception as e:  # noqa: BLE001
            log.warning("watchdog unavailable (%s) — inbox/ monitoring disabled", e)
            return
        cb = self.ingest_callbacks.get("watchdog")
        if cb is None:
            log.warning("No 'watchdog' callback — inbox/ monitoring disabled")
            return
        self._watchdog_observer = start_inbox_watcher(self.watchdog_inbox, cb)
        log.info("Watchdog observer started on %s", self.watchdog_inbox)


def build_default_scheduler(
    wiki_root: str = ".",
    sources_config: str = "src/config/sources.yaml",
) -> PipelineScheduler:
    """Construct a scheduler wired to the default ingest callbacks.

    This is the convenience entry point used by the deployment entrypoint
    (``deploy/healthcheck.py`` / the container CMD). It imports ``ingest``
    lazily to avoid a hard dependency cycle.
    """
    from .ingest import IngestOrchestrator

    orch = IngestOrchestrator(wiki_root=wiki_root, sources_config=sources_config)
    callbacks = {
        "yfinance": orch.run_yfinance_job,
        "exa": orch.run_exa_job,
        "rss": orch.run_rss_job,
        "watchdog": orch.run_inbox_file,
    }
    return PipelineScheduler(
        ingest_callbacks=callbacks,
        watchdog_inbox=os.path.join(wiki_root, "inbox"),
    )
