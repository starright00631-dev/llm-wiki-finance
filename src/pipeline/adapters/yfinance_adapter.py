# yfinance_adapter.py — Hard financial numbers (zero hallucination)
#
# Extends the prototype's ``fetch_yfinance_data`` (deps/llm-wiki-finance-prototype/
# ingest.py). Revenue, EPS, margins, balance sheet, cash flow, ratios all come
# straight from SEC filings via yfinance — the LLM never touches these numbers.
#
# Dependency justification (Leader scrutiny):
#   yfinance is "Development Status :: 4 - Beta" and pulls a heavy chain
#   (pandas, numpy, requests, beautifulsoup4, curl_cffi, protobuf, websockets).
#   This is justified because financial hard numbers MUST be exact — the
#   alternative (LLM extraction of revenue/EPS) violates the proposal's core
#   "hard numbers, zero hallucination" principle. The prototype already depends
#   on yfinance; we extend rather than reinvent.

from __future__ import annotations

from typing import Any

# yfinance is imported lazily so the rest of the pipeline (compliance_gate,
# dedup, scheduler) can run without the heavy pandas/numpy chain installed.
def _yf():
    import yfinance as yf
    return yf


# Reuse the prototype's ticker map so behavior matches ingest.py.
TICKER_MAP = {
    "nike": "NKE", "adidas": "ADS.DE", "infosys": "INFY",
    "tata motors": "TATAMOTORS.NS", "tata": "TATAMOTORS.NS",
    "adani ports": "ADANIPORTS.NS", "adani": "ADANIPORTS.NS",
    "apple": "AAPL", "microsoft": "MSFT", "google": "GOOGL",
    "alphabet": "GOOGL", "amazon": "AMZN", "meta": "META",
    "tesla": "TSLA", "nvidia": "NVDA", "reliance": "RELIANCE.NS",
    "tcs": "TCS.NS", "wipro": "WIPRO.NS", "hcl tech": "HCLTECH.NS",
    "hdfc bank": "HDFCBANK.NS", "icici bank": "ICICIBANK.NS",
    "sbi": "SBIN.NS", "bajaj finance": "BAJFINANCE.NS",
    "maruti": "MARUTI.NS", "asian paints": "ASIANPAINT.NS",
    "puma": "PUM.DE", "under armour": "UAA", "lululemon": "LULU",
}


def resolve_ticker(company_name: str) -> str:
    key = company_name.lower().strip()
    if key in TICKER_MAP:
        return TICKER_MAP[key]
    for name, ticker in TICKER_MAP.items():
        if name in key or key in name:
            return ticker
    return company_name.upper()


def fmt_large(value, currency: str = "$") -> str:
    if value is None:
        return "N/A"
    try:
        v = float(value)
    except (ValueError, TypeError):
        return str(value)
    sign = "-" if v < 0 else ""
    v = abs(v)
    if v >= 1e12:
        return f"{sign}{currency}{v/1e12:.2f}T"
    if v >= 1e9:
        return f"{sign}{currency}{v/1e9:.2f}B"
    if v >= 1e6:
        return f"{sign}{currency}{v/1e6:.1f}M"
    if v >= 1e3:
        return f"{sign}{currency}{v/1e3:.0f}K"
    return f"{sign}{currency}{v:.2f}"


def pct(value) -> str:
    if value is None:
        return "N/A"
    try:
        return f"{float(value)*100:.1f}%"
    except (ValueError, TypeError):
        return str(value)


class YFinanceAdapter:
    """Wraps yfinance.Ticker to return a normalized hard-numbers payload.

    The returned dict mirrors the prototype's ``fetch_yfinance_data`` shape so
    Builder B's compilation can reuse the prototype's article builder.
    """

    def __init__(self) -> None:
        # No client state — yfinance.Ticker is created per-call.
        pass

    def fetch(self, ticker_symbol: str) -> dict[str, Any]:
        return fetch_hard_numbers(ticker_symbol)


def fetch_hard_numbers(ticker_symbol: str) -> dict[str, Any]:
    """Fetch structured financial data from yfinance — NO LLM involved.

    Returns a dict with keys: company_name, ticker, currency, currency_symbol,
    earnings, financials, balance_sheet, cashflow, ratios, source.
    All numeric values are raw (floats/None) — formatting is the caller's job.
    """
    yf = _yf()
    try:
        ticker = yf.Ticker(ticker_symbol)
        info = ticker.info or {}
    except Exception as e:  # noqa: BLE001 — yfinance raises varied errors
        info = {}
        info["_error"] = str(e)

    company_name = info.get("longName") or info.get("shortName") or ticker_symbol
    currency = info.get("currency", "USD")
    currency_symbol = {"USD": "$", "EUR": "€", "INR": "₹", "GBP": "£"}.get(currency, "$")

    # ── Earnings (EPS from quarterly income statement) ──
    earnings: dict[str, Any] = {}
    try:
        qis = ticker.quarterly_income_stmt
        if qis is not None and len(qis.columns) > 0:
            latest = qis.iloc[:, 0]
            diluted = latest.get("Diluted EPS")
            basic = latest.get("Basic EPS")
            earnings = {
                "eps_actual": diluted if diluted is not None else basic,
                "eps_estimate": info.get("forwardEps"),
                "revenue": latest.get("Total Revenue"),
                "eps_surprise": None,
            }
    except Exception:
        pass

    # ── Financials (revenue, margins, growth) ──
    financials: dict[str, Any] = {}
    try:
        qf = ticker.quarterly_financials
        if qf is not None and len(qf.columns) > 0:
            latest = qf.iloc[:, 0]
            prev_rev = qf.iloc[:, 4].get("Total Revenue") if len(qf.columns) >= 5 else None
            revenue = latest.get("Total Revenue")
            gross = latest.get("Gross Profit")
            op_income = latest.get("Operating Income") or latest.get("EBIT")
            net_income = latest.get("Net Income")
            rev_growth = None
            if revenue and prev_rev:
                try:
                    rev_growth = (float(revenue) - float(prev_rev)) / abs(float(prev_rev))
                except (ValueError, TypeError, ZeroDivisionError):
                    pass
            financials = {
                "revenue": revenue,
                "gross_profit": gross,
                "operating_income": op_income,
                "net_income": net_income,
                "revenue_growth": rev_growth,
                "gross_margin": float(gross) / float(revenue) if gross and revenue and float(revenue) != 0 else None,
                "operating_margin": float(op_income) / float(revenue) if op_income and revenue and float(revenue) != 0 else None,
                "net_margin": float(net_income) / float(revenue) if net_income and revenue and float(revenue) != 0 else None,
            }
    except Exception:
        pass

    # ── Balance sheet ──
    balance: dict[str, Any] = {}
    try:
        bs = ticker.quarterly_balance_sheet
        if bs is not None and len(bs.columns) > 0:
            latest = bs.iloc[:, 0]
            balance = {
                "total_assets": latest.get("Total Assets"),
                "total_debt": latest.get("Total Debt") or latest.get("Long Term Debt"),
                "cash": latest.get("Cash And Cash Equivalents") or latest.get("Cash Cash Equivalents And Short Term Investments"),
                "shareholders_equity": latest.get("Stockholders Equity") or latest.get("Total Equity Gross Minority Interest"),
            }
    except Exception:
        pass

    # ── Cash flow ──
    cashflow: dict[str, Any] = {}
    try:
        cf = ticker.quarterly_cashflow
        if cf is not None and len(cf.columns) > 0:
            latest = cf.iloc[:, 0]
            op_cf = latest.get("Operating Cash Flow") or latest.get("Cash Flow From Continuing Operating Activities")
            capex = latest.get("Capital Expenditure")
            fcf = (float(op_cf) + float(capex)) if op_cf is not None and capex is not None else None
            cashflow = {"operating_cashflow": op_cf, "capex": capex, "free_cashflow": fcf}
    except Exception:
        pass

    ratios = {
        "pe_ratio": info.get("trailingPE"),
        "forward_pe": info.get("forwardPE"),
        "pb_ratio": info.get("priceToBook"),
        "dividend_yield": info.get("dividendYield"),
        "market_cap": info.get("marketCap"),
        "beta": info.get("beta"),
        "sector": info.get("sector"),
        "industry": info.get("industry"),
        "52w_high": info.get("fiftyTwoWeekHigh"),
        "52w_low": info.get("fiftyTwoWeekLow"),
        "current_price": info.get("currentPrice") or info.get("regularMarketPrice"),
    }

    return {
        "company_name": company_name,
        "ticker": ticker_symbol,
        "currency": currency,
        "currency_symbol": currency_symbol,
        "earnings": earnings,
        "financials": financials,
        "balance_sheet": balance,
        "cashflow": cashflow,
        "ratios": ratios,
        "source": "yfinance",
    }
