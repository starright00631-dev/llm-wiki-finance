# rss_adapter.py — Announcement feeds (exchange disclosures, press wires)
#
# Pure stdlib (urllib, xml.etree). No extra deps — RSS/Atom feeds are XML and
# Python's stdlib parser is sufficient for the bounded set of financial
# announcement feeds we poll. This keeps the adapter layer 零依赖 where possible.
#
# Used for: exchange disclosures, company press releases, regulatory
# announcements. These are typically short, structured, and low-PII — but they
# still pass through the compliance gate before reaching raw/.

from __future__ import annotations

import re
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

# Namespaces commonly seen in RSS/Atom feeds.
_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "dc": "http://purl.org/dc/elements/1.1/",
    "content": "http://purl.org/rss/1.0/modules/content/",
}

# Conservative User-Agent — some feeds 403 the default Python UA.
_UA = "FinWiki-Pipeline/1.0 (+https://example.invalid/finwiki)"


def _fetch(url: str, timeout: float = 15.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _strip_html(s: str) -> str:
    return re.sub(r"<[^>]+>", "", s).strip()


class RSSAdapter:
    """Poll a list of RSS/Atom feed URLs and return normalized announcements."""

    def __init__(self, feed_urls: list[str] | None = None) -> None:
        self.feed_urls = feed_urls or []

    def fetch_all(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for url in self.feed_urls:
            try:
                out.extend(self.fetch_one(url))
            except Exception as e:  # noqa: BLE001 — one bad feed must not kill the batch
                out.append({"source": "rss", "feed": url, "error": str(e), "kind": "announcement"})
        return out

    def fetch_one(self, feed_url: str) -> list[dict[str, Any]]:
        xml = _fetch(feed_url)
        root = ET.fromstring(xml)
        items: list[dict[str, Any]] = []

        # RSS 2.0
        for item in root.iter("item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            desc = _strip_html(item.findtext("description") or "")
            date = (item.findtext("pubDate") or "").strip()
            items.append({
                "title": title, "url": link, "text": desc, "date": date,
                "feed": feed_url, "source": "rss", "kind": "announcement",
            })

        # Atom
        if not items:
            for entry in root.iter("{http://www.w3.org/2005/Atom}entry"):
                title = (entry.findtext("{http://www.w3.org/2005/Atom}title") or "").strip()
                link_el = entry.find("{http://www.w3.org/2005/Atom}link")
                link = link_el.get("href", "") if link_el is not None else ""
                summary = entry.findtext("{http://www.w3.org/2005/Atom}summary") or ""
                content = entry.findtext("{http://www.w3.org/2005/Atom}content") or ""
                date = (entry.findtext("{http://www.w3.org/2005/Atom}updated") or "").strip()
                items.append({
                    "title": title, "url": link,
                    "text": _strip_html(summary or content),
                    "date": date, "feed": feed_url,
                    "source": "rss", "kind": "announcement",
                })
        return items


def fetch_announcements(feed_urls: list[str]) -> list[dict[str, Any]]:
    """Convenience function: poll ``feed_urls`` and return announcements."""
    return RSSAdapter(feed_urls).fetch_all()
