# tushare_adapter.py — Tushare A-share data adapter (fallback)
#
# Tushare is a **fallback** source per the project memory allowlist. It is
# closer to authoritative than akshare (closest to cninfo/csrc feeds) but
# still requires cross-check before being promoted past corroboration-only.
#
# v4 G8 (authoritative-source allowlist): tushare is NOT first-class.
# v4 N-12: previously "(verify before fetch)" — the user has now fetched
#   `deps/tushare-master/`. Adapter is wired behind a feature flag
#   (FINWIKI_USE_TUSHARE=1) and requires TUSHARE_TOKEN. Lazy-imported.
#
# Zero-dep-at-import (G3): tushare is lazy-imported inside `fetch()`.
#
# Dependency justification (Leader scrutiny):
#   tushare pulls a moderate chain (pandas, requests). Justified as a
#   fallback when cninfo/csrc are unavailable — the project memory lists
#   tushare as a fallback aggregator.

from __future__ import annotations

import logging
import os
from typing import Any

log = logging.getLogger("finwiki.adapter.tushare")


def _tushare():
    """Lazy import so the pipeline runs without tushare installed.

    Searches ``deps/tushare-master/`` on sys.path first.
    """
    import sys
    from pathlib import Path
    vendored = Path(__file__).resolve().parents[3] / "deps" / "tushare-master"
    if vendored.exists() and str(vendored) not in sys.path:
        sys.path.insert(0, str(vendored))
    try:
        import tushare as ts
        return ts
    except ImportError as e:
        raise RuntimeError(
            "tushare not importable (vendored at deps/tushare-master/). "
            f"Set FINWIKI_USE_TUSHARE=1 only after install. Original: {e}"
        )


class TushareAdapter:
    """Wraps tushare pro API for A-share historical + fundamentals data.

    Requires ``TUSHARE_TOKEN`` env var (free registration at tushare.pro).
    Returns a normalized dict — does NOT write to raw/.
    """

    def __init__(self, token: str | None = None) -> None:
        self.token = token or os.getenv("TUSHARE_TOKEN")
        if not self.token:
            raise RuntimeError(
                "TUSHARE_TOKEN not set — cannot use Tushare adapter. "
                "Register at https://tushare.pro and export TUSHARE_TOKEN."
            )

    def _pro(self):
        """Lazily instantiate tushare pro_api."""
        ts = _tushare()
        ts.set_token(self.token)
        return ts.pro_api()

    def fetch(self, ticker: str) -> dict[str, Any]:
        """Fetch A-share data for ``ticker`` (a 6-digit stock code like '000002').

        Returns a dict with keys: name, ticker, currency, daily_bars,
        fundamentals, source, source_tier.
        """
        pro = self._pro()
        name = ticker

        # Daily bars (pro_bar) — last 252 trading days
        daily_bars: list[dict[str, Any]] = []
        try:
            from datetime import datetime, timedelta
            end = datetime.now().strftime("%Y%m%d")
            start = (datetime.now() - timedelta(days=365)).strftime("%Y%m%d")
            df = ts.pro_bar(ts_code=self._to_ts_code(ticker), adj="qfq",
                            start_date=start, end_date=end)
            if df is not None:
                ts_lib = _tushare()
                for _, row in df.head(252).iterrows():
                    daily_bars.append({
                        "date": str(row.get("trade_date", "")),
                        "open": row.get("open"),
                        "close": row.get("close"),
                        "high": row.get("high"),
                        "low": row.get("low"),
                        "volume": row.get("vol"),
                        "amount": row.get("amount"),
                    })
        except Exception as e:  # noqa: BLE001
            log.warning("tushare pro_bar fetch failed for %s: %s", ticker, e)

        # Fundamentals (stock_basic + daily_basic for valuation)
        fundamentals: dict[str, Any] = {}
        try:
            basic = pro.stock_basic(ts_code=self._to_ts_code(ticker))
            if basic is not None and len(basic) > 0:
                row = basic.iloc[0]
                name = row.get("name", ticker)
                fundamentals["industry"] = row.get("industry")
                fundamentals["market"] = row.get("market")
                fundamentals["list_date"] = str(row.get("list_date") or "")
        except Exception as e:  # noqa: BLE001
            log.warning("tushare stock_basic fetch failed for %s: %s", ticker, e)

        # Daily basic (PE/PB/turnover — most recent)
        try:
            db = pro.daily_basic(ts_code=self._to_ts_code(ticker))
            if db is not None and len(db) > 0:
                row = db.iloc[0]
                fundamentals["pe"] = row.get("pe")
                fundamentals["pb"] = row.get("pb")
                fundamentals["turnover_rate"] = row.get("turnover_rate")
                fundamentals["total_mv"] = row.get("total_mv")  # in 万元
        except Exception as e:  # noqa: BLE001
            log.warning("tushare daily_basic fetch failed for %s: %s", ticker, e)

        return {
            "name": name,
            "ticker": ticker,
            "ts_code": self._to_ts_code(ticker),
            "currency": "CNY",
            "currency_symbol": "¥",
            "daily_bars": daily_bars,
            "fundamentals": fundamentals,
            "source": "tushare",
            # v4 G8: corroboration-only until cross-checked against cninfo/csrc
            "source_tier": "unverified",
        }

    @staticmethod
    def _to_ts_code(stock_code: str) -> str:
        """Convert a 6-digit stock code to tushare's ts_code format.

        tushare uses XXXXXX.SZA/SHA suffixes based on the leading digit:
        - 6xxxxx → SHA (Shanghai)
        - 0xxxxx → SZA (Shenzhen main)
        - 3xxxxx → SZA (ChiNext)
        """
        code = stock_code.strip().zfill(6)
        if not code.isdigit() or len(code) != 6:
            return stock_code
        first = code[0]
        if first == "6":
            return f"{code}.SH"
        return f"{code}.SZ"
