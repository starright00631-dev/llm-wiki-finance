# exa_adapter.py — Semantic web search for transcripts / news
#
# Extends the prototype's ``search_earnings_transcript`` (deps/llm-wiki-finance-
# prototype/fetch_live.py). Exa is used for qualitative inputs (transcripts,
# news) that the LLM will later analyze. Hard numbers still come from yfinance.
#
# Dependency justification (Leader scrutiny):
#   exa-py pulls httpx, requests, and openai. The openai dep is heavier than
#   ideal, but exa-py bundles it for its answer/summary endpoints. We only use
#   the search_and_contents path (no OpenAI calls from this adapter), but the
#   transitive dep is unavoidable if we reuse the prototype's Exa integration.
#   Justified because transcripts are the core qualitative input and Exa is the
#   prototype's chosen source.

from __future__ import annotations

import os
from datetime import datetime
from typing import Any


def _exa():
    """Lazy import so the pipeline runs without exa-py installed."""
    from exa_py import Exa
    api_key = os.getenv("EXA_API_KEY")
    if not api_key:
        raise RuntimeError("EXA_API_KEY not set — cannot use Exa adapter")
    return Exa(api_key)


class ExaAdapter:
    """Wraps Exa search_and_contents for earnings transcripts and news.

    The adapter returns normalized candidates; it does NOT write to raw/.
    """

    def __init__(self) -> None:
        self._client = None

    @property
    def client(self):
        if self._client is None:
            self._client = _exa()
        return self._client

    def search_transcript(self, company: str, quarter: str = "latest") -> dict[str, Any]:
        return search_transcript(company, quarter)

    def search_news(self, company: str, num_results: int = 5) -> list[dict[str, Any]]:
        """Search for recent news about ``company``."""
        query = f"{company} latest news financial"
        try:
            results = self.client.search_and_contents(
                query, text=True, num_results=num_results, type="neural"
            )
        except Exception as e:  # noqa: BLE001
            return [{"error": str(e)}]
        out = []
        for r in results.results:
            out.append({
                "title": getattr(r, "title", ""),
                "url": getattr(r, "url", ""),
                "text": getattr(r, "text", "") or "",
                "source": "exa",
                "kind": "news",
            })
        return out


def search_transcript(company: str, quarter: str = "latest") -> dict[str, Any]:
    """Search for an earnings call transcript via Exa.

    Mirrors the prototype's ``search_earnings_transcript`` but returns a dict
    (normalized candidate) instead of a bare (text, title) tuple.
    """
    exa = _exa()
    if quarter == "latest":
        q = datetime.now().month // 3 or 1
        query = f"{company} earnings call transcript Q{q} {datetime.now().year} full text"
    else:
        query = f"{company} {quarter} earnings call transcript full text"

    try:
        results = exa.search_and_contents(query, text=True, num_results=3, type="neural")
    except Exception as e:  # noqa: BLE001
        return {"text": "", "title": "", "query": query, "error": str(e),
                "source": "exa", "kind": "transcript"}

    if not results.results:
        return {"text": "", "title": "", "query": query, "source": "exa", "kind": "transcript"}

    best = max(results.results, key=lambda r: len(getattr(r, "text", "") or ""))
    return {
        "text": getattr(best, "text", "") or "",
        "title": getattr(best, "title", ""),
        "url": getattr(best, "url", ""),
        "query": query,
        "source": "exa",
        "kind": "transcript",
    }
