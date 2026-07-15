"""Data source adapters for the FinWiki pipeline.

Each adapter wraps one upstream source and returns a normalized ``RawCandidate``
dict. The adapters do NOT write to ``raw/`` themselves — that is the job of
``pipeline.ingest`` after the compliance gate and dedup have run.

Adapters:
    yfinance_adapter — hard financial numbers (revenue, EPS, margins). Zero
                       hallucination: numbers come straight from SEC filings.
    exa_adapter      — semantic web search for earnings transcripts / news.
    rss_adapter      — announcement feeds (exchange disclosures, press wires).
"""

from .yfinance_adapter import YFinanceAdapter, fetch_hard_numbers
from .exa_adapter import ExaAdapter, search_transcript
from .rss_adapter import RSSAdapter, fetch_announcements

__all__ = [
    "YFinanceAdapter",
    "fetch_hard_numbers",
    "ExaAdapter",
    "search_transcript",
    "RSSAdapter",
    "fetch_announcements",
]
