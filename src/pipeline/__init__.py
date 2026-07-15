"""FinWiki data collection pipeline (Build Module 1).

Layers:
    compliance_gate  — PII interception, masking, audit logging (zero leakage tolerance)
    dedup            — SHA256 incremental dedup against cache/hashes.json
    adapters         — yfinance (hard numbers), exa (transcripts), rss (announcements)
    scheduler        — APScheduler cron jobs for the 4 source types
    watchdog_monitor — realtime filesystem monitoring of inbox/
    ingest           — orchestrator that ties the above together and writes raw/

Contract boundary with Builder B (Build Module 2): this package only WRITES to
``raw/`` (after compliance gate + dedup). Builder B READs from ``raw/`` for
compilation. See src/INTEGRATION_CONTRACT.md.
"""

__all__ = [
    "compliance_gate",
    "dedup",
    "ingest",
    "scheduler",
    "watchdog_monitor",
]
