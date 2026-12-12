"""Coverage list registry — tracks which companies the analyst covers."""
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional

from .fields import FIELD_VALUES, FIELD_LABELS


class CoverageRegistry:
    def __init__(self, project_root):
        self.project_root = Path(project_root)
        self.coverage_file = self.project_root / "topics" / "_coverage.json"

    def list_coverage(self):
        """Return list of covered names."""
        if not self.coverage_file.exists():
            return []
        try:
            data = json.loads(self.coverage_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return []
        return data.get("covered_names", [])

    def add(self, ticker, name, field, priority="tier2", exchange="SSE"):
        """Add a name to coverage."""
        if field not in FIELD_VALUES:
            return {"ok": False, "error": "invalid_field", "valid_fields": sorted(FIELD_VALUES)}
        names = self.list_coverage()
        # Check if already exists
        for n in names:
            if n.get("ticker") == ticker:
                return {"ok": False, "error": "already_exists"}
        entry = {
            "ticker": ticker,
            "name": name,
            "exchange": exchange,
            "field": field,
            "priority": priority,
            "added_date": datetime.now().isoformat()[:10],
            "topic_slug": f"company-{ticker}",
            "alert_count": 0,
        }
        names.append(entry)
        self._save(names)
        return {"ok": True, "ticker": ticker}

    def remove(self, ticker):
        """Remove a name from coverage by ticker."""
        names = self.list_coverage()
        before = len(names)
        names = [n for n in names if n.get("ticker") != ticker]
        self._save(names)
        removed = before - len(names)
        return {"ok": True, "removed": removed}

    def _save(self, names):
        self.coverage_file.parent.mkdir(parents=True, exist_ok=True)
        data = {"version": 2, "covered_names": names}
        self.coverage_file.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    # ------------------------------------------------------------------
    # Dynamic enrichment — broker / staleness / wiki status / health
    # ------------------------------------------------------------------

    def enrich_coverage(self):
        """Return coverage list with dynamic broker/wiki/staleness data.

        Reads the static ``_coverage.json`` registry, then for each entry
        scans the filesystem (``topics/company-<ticker>/``) to attach real
        broker names, report dates, ratings, target prices, staleness
        status, wiki compilation status, and a coverage health score.
        """
        names = self.list_coverage()
        enriched = []
        for entry in names:
            enriched_entry = dict(entry)  # shallow copy; preserve originals
            slug = entry.get("topic_slug") or f"company-{entry.get('ticker')}"
            papers = self.project_root / "topics" / slug / "raw" / "papers"
            enriched_entry["has_research"] = any(papers.glob("*.md"))
            if enriched_entry["has_research"]:
                self._enrich_with_research(enriched_entry)
            else:
                self._enrich_without_research(enriched_entry)
            self._compute_health(enriched_entry)
            enriched.append(enriched_entry)
        return enriched

    def _enrich_with_research(self, entry):
        """Attach broker list, dates, ratings, staleness, and wiki status."""
        ticker = entry.get("ticker")
        topic_slug = entry.get("topic_slug") or f"company-{ticker}"
        topic_dir = self.project_root / "topics" / topic_slug

        # Defaults so callers always see the keys
        brokers = []
        broker_reports = []
        last_report_date = None
        oldest_report_date = None
        last_rating = None
        last_target_price = None

        if topic_dir.exists():
            consensus = None
            try:
                # Lazy import avoids a hard dependency from coverage → consensus
                # at module load time, and keeps the registry importable on
                # minimal installs that do not ship the consensus engine.
                # Try the namespace-package path first (``src.consensus.engine``
                # when this module is imported as ``src.coverage.registry``),
                # then the bare ``consensus.engine`` path used when ``src/``
                # itself is on sys.path.
                try:
                    from ..consensus.engine import compute_consensus
                except ImportError:
                    from consensus.engine import compute_consensus

                consensus = compute_consensus(self.project_root, ticker)
                broker_reports = (
                    consensus.get("target_price", {}).get("by_broker", []) or []
                )
            except Exception:
                broker_reports = []

            # Always also count wiki articles / compiled state from disk
            # even if consensus engine failed.
            if not broker_reports:
                broker_reports = self._scan_papers_fallback(topic_dir)

        # Build the broker list (preserve first-seen order, dedupe identical names)
        seen = set()
        for rep in broker_reports:
            name = rep.get("broker") or "未知"
            if name not in seen:
                seen.add(name)
                brokers.append(name)

        # Date bookkeeping — only valid YYYY-MM-DD strings count
        date_re = re.compile(r"^\d{4}-\d{2}-\d{2}$")
        report_dates = [
            rep.get("date") for rep in broker_reports
            if rep.get("date") and date_re.match(str(rep.get("date")))
        ]
        if report_dates:
            report_dates.sort()
            oldest_report_date = report_dates[0]
            last_report_date = report_dates[-1]

        # Rating + target price come from the most-recent report (by date).
        # If dates are missing, fall back to the last report in list order.
        latest_rep = None
        if broker_reports:
            if last_report_date:
                for rep in broker_reports:
                    if rep.get("date") == last_report_date:
                        latest_rep = rep
                        break
            if latest_rep is None:
                latest_rep = broker_reports[-1]
            last_rating = latest_rep.get("rating")
            last_target_price = latest_rep.get("target_price")

        entry["brokers"] = brokers
        entry["broker_count"] = len(brokers)
        entry["last_report_date"] = last_report_date
        entry["oldest_report_date"] = oldest_report_date
        entry["last_rating"] = last_rating
        entry["last_target_price"] = last_target_price

        # Staleness
        staleness_days = None
        staleness_status = "unknown"
        if last_report_date:
            try:
                last_dt = datetime.strptime(last_report_date, "%Y-%m-%d").date()
                today = datetime.now().date()
                staleness_days = (today - last_dt).days
                if staleness_days < 90:
                    staleness_status = "fresh"
                elif staleness_days <= 180:
                    staleness_status = "stale"
                else:
                    staleness_status = "very_stale"
            except ValueError:
                staleness_days = None
                staleness_status = "unknown"
        entry["staleness_days"] = staleness_days
        entry["staleness_status"] = staleness_status

        # Coverage span
        coverage_span_days = None
        if oldest_report_date and last_report_date:
            try:
                old_dt = datetime.strptime(oldest_report_date, "%Y-%m-%d").date()
                new_dt = datetime.strptime(last_report_date, "%Y-%m-%d").date()
                coverage_span_days = (new_dt - old_dt).days
            except ValueError:
                coverage_span_days = None
        entry["coverage_span_days"] = coverage_span_days

        # Wiki article status — count wiki/concepts/*.md excluding _index.md
        article_count = 0
        has_compiled_wiki = False
        last_compiled_date = None
        concepts_dir = topic_dir / "wiki" / "concepts"
        if concepts_dir.exists():
            for md_file in concepts_dir.glob("*.md"):
                if md_file.name == "_index.md":
                    continue
                article_count += 1
                has_compiled_wiki = True

        compiled_json = topic_dir / ".compiled.json"
        if compiled_json.exists():
            try:
                cj = json.loads(compiled_json.read_text(encoding="utf-8"))
                last_compiled_date = cj.get("last_updated")
            except (json.JSONDecodeError, OSError):
                last_compiled_date = None

        entry["article_count"] = article_count
        entry["has_compiled_wiki"] = has_compiled_wiki
        entry["last_compiled_date"] = last_compiled_date

    def _enrich_without_research(self, entry):
        """Attach suggested_action + missing_since for un-researched tickers."""
        entry["brokers"] = []
        entry["broker_count"] = 0
        entry["last_report_date"] = None
        entry["oldest_report_date"] = None
        entry["last_rating"] = None
        entry["last_target_price"] = None
        entry["staleness_days"] = None
        entry["staleness_status"] = "unknown"
        entry["coverage_span_days"] = None
        entry["article_count"] = 0
        entry["has_compiled_wiki"] = False
        entry["last_compiled_date"] = None
        entry["suggested_action"] = "上传券商研报以建立覆盖"
        # _coverage.json uses "added"; legacy add() wrote "added_date".
        entry["missing_since"] = entry.get("added") or entry.get("added_date")

    def _compute_health(self, entry):
        """Compute a coverage health score: green/yellow/red/unknown."""
        has_research = bool(entry.get("has_research"))
        staleness = entry.get("staleness_status")
        has_wiki = entry.get("has_compiled_wiki")

        if not has_research:
            entry["health"] = "red"
            return
        if staleness == "very_stale":
            entry["health"] = "red"
            return
        if staleness == "unknown":
            entry["health"] = "unknown"
            return
        # has_research=True from here
        if staleness == "fresh" and has_wiki:
            entry["health"] = "green"
            return
        if staleness == "stale" or not has_wiki:
            entry["health"] = "yellow"
            return
        entry["health"] = "unknown"

    def _scan_papers_fallback(self, topic_dir):
        """Minimal paper scan used if the consensus engine import fails.

        Extracts broker from frontmatter (or filename) and date from the
        filename ``YYYY-MM-DD`` prefix. Does NOT compute ratings or target
        prices — those require the consensus engine's regexes.
        """
        papers_dir = topic_dir / "raw" / "papers"
        if not papers_dir.exists():
            return []

        frontmatter_broker_re = re.compile(
            r'^broker:\s*"?([^"\n]+?)"?\s*$', re.MULTILINE
        )
        date_re = re.compile(r"(\d{4}-\d{2}-\d{2})")
        # Filename convention: YYYY-MM-DD_<broker>_*.md
        filename_broker_re = re.compile(r"^\d{4}-\d{2}-\d{2}_(.+?)_")

        reports = []
        for paper in papers_dir.glob("*.md"):
            date_match = date_re.search(paper.name)
            broker = None
            try:
                text = paper.read_text(encoding="utf-8")
                fm_match = frontmatter_broker_re.search(text[:2000])
                if fm_match:
                    broker = fm_match.group(1).strip()
            except OSError:
                text = ""
            if broker is None:
                fn_match = filename_broker_re.match(paper.name)
                if fn_match:
                    broker = fn_match.group(1).strip()
            if broker is None:
                broker = "未知"
            reports.append({
                "broker": broker,
                "date": date_match.group(1) if date_match else "unknown",
                "target_price": None,
                "rating": None,
                "raw_path": str(paper.relative_to(topic_dir)).replace("\\", "/"),
            })
        return reports


def enrich_coverage(project_root) -> list:
    """Return coverage list with dynamic broker/wiki/staleness data.

    Module-level convenience wrapper around ``CoverageRegistry.enrich_coverage``.
    Called by the ``/api/coverage`` HTTP endpoint so the watchlist UI can
    show real broker names, last report dates, staleness, and health.
    """
    reg = CoverageRegistry(project_root)
    return reg.enrich_coverage()


if __name__ == "__main__":
    reg = CoverageRegistry(Path(__file__).parent.parent.parent)
    if len(sys.argv) > 1 and sys.argv[1] == "list":
        print(json.dumps(reg.list_coverage(), ensure_ascii=False, indent=2))
    elif len(sys.argv) > 1 and sys.argv[1] == "enrich":
        print(json.dumps(reg.enrich_coverage(), ensure_ascii=False, indent=2))
    else:
        print(json.dumps(reg.list_coverage(), ensure_ascii=False, indent=2))
