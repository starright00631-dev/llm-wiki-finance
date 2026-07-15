# akshare_adapter.py — Akshare A-share data adapter (fallback / corroboration)
#
# Akshare is a **fallback** source per the project memory allowlist (cninfo/
# csrc/sse/szse are first-class; akshare is corroboration-only and tagged
# 未核实 / unverified until cross-checked).
#
# v4 G8 (authoritative-source allowlist): akshare is NOT first-class.
#   Sources from this adapter are tagged `unverified` in raw/ tags and the
#   compliance_agent's authoritative-source allowlist check downgrades them
#   to corroboration-only.
# v4 N-12: this adapter was previously "recommend but DO NOT fetch". The user
#   has now fetched `deps/akshare-main/` so the adapter is wired behind a
#   feature flag (FINWIKI_USE_AKSHARE=1). It lazy-imports akshare so the rest
#   of the pipeline runs without it installed.
#
# Zero-dep-at-import (G3): akshare is lazy-imported inside `fetch()`. The
# module imports without akshare installed.
#
# Dependency justification (Leader scrutiny):
#   akshare pulls a heavy chain (pandas, requests, beautifulsoup4, lxml,
#   tqdm, openpyxl). This is justified ONLY as a fallback when cninfo/csrc
#   are unavailable — the project memory explicitly lists akshare as a
#   fallback aggregator (corroboration only).

from __future__ import annotations

import logging
import os
from typing import Any

log = logging.getLogger("finwiki.adapter.akshare")


def _akshare():
    """Lazy import so the pipeline runs without akshare installed.

    Searches ``deps/akshare-main/`` on sys.path first so the vendored copy
    is preferred over any system install.
    """
    import sys
    from pathlib import Path
    vendored = Path(__file__).resolve().parents[3] / "deps" / "akshare-main"
    if vendored.exists() and str(vendored) not in sys.path:
        sys.path.insert(0, str(vendored))
    try:
        import akshare as ak
        return ak
    except ImportError as e:
        raise RuntimeError(
            "akshare not importable (vendored at deps/akshare-main/). "
            f"Set FINWIKI_USE_AKSHARE=1 only after install. Original: {e}"
        )


class AkshareAdapter:
    """Wraps akshare for A-share historical + fundamentals data.

    Returns a normalized dict — does NOT write to raw/.
    """

    def __init__(self) -> None:
        pass

    def fetch(self, ticker: str) -> dict[str, Any]:
        """Fetch A-share data for ``ticker`` (a 6-digit stock code like '000002').

        Returns a dict with keys: name, ticker, currency, price_history,
        fundamentals, source. All numeric values are raw (floats/None).
        """
        ak = _akshare()
        name = ticker
        # Real-time quote (akshare.stock_zh_a_spot_em)
        try:
            spot_df = ak.stock_zh_a_spot_em(symbol=ticker)
            if spot_df is not None and len(spot_df) > 0:
                row = spot_df.iloc[0]
                name = row.get("名称", ticker)
                price = row.get("最新价")
                prev_close = row.get("昨收")
                change_pct = row.get("涨跌幅")
        except Exception as e:  # noqa: BLE001
            log.warning("akshare spot fetch failed for %s: %s", ticker, e)
            price = prev_close = change_pct = None

        # Historical daily bars (akshare.stock_zh_a_hist)
        price_history: list[dict[str, Any]] = []
        try:
            from datetime import datetime, timedelta
            end = datetime.now().strftime("%Y%m%d")
            start = (datetime.now() - timedelta(days=365)).strftime("%Y%m%d")
            hist_df = ak.stock_zh_a_hist(
                symbol=ticker, period="daily",
                start_date=start, end_date=end, adjust="qfq",
            )
            if hist_df is not None:
                for _, row in hist_df.tail(60).iterrows():
                    price_history.append({
                        "date": str(row.get("日期", "")),
                        "open": row.get("开盘"),
                        "close": row.get("收盘"),
                        "high": row.get("最高"),
                        "low": row.get("最低"),
                        "volume": row.get("成交量"),
                        "amount": row.get("成交额"),
                    })
        except Exception as e:  # noqa: BLE001
            log.warning("akshare history fetch failed for %s: %s", ticker, e)

        # Fundamentals (akshare.stock_individual_info_em)
        fundamentals: dict[str, Any] = {}
        try:
            info_df = ak.stock_individual_info_em(symbol=ticker)
            if info_df is not None:
                # info_df is a 2-col dataframe: item, value
                for _, row in info_df.iterrows():
                    fundamentals[str(row.iloc[0])] = row.iloc[1]
        except Exception as e:  # noqa: BLE001
            log.warning("akshare fundamentals fetch failed for %s: %s", ticker, e)

        return {
            "name": name,
            "ticker": ticker,
            "currency": "CNY",
            "currency_symbol": "¥",
            "price": price,
            "prev_close": prev_close,
            "change_pct": change_pct,
            "price_history": price_history,
            "fundamentals": fundamentals,
            "source": "akshare",
            # v4 G8: explicitly mark as corroboration-only
            "source_tier": "unverified",
        }
