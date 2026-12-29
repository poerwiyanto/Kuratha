"""Deterministic Stock Fundamentals, Earnings Quality & Valuation Analyzer (IDX & US).

Computes multi-year earnings & cash-flow trends, Warren Buffett quality/moat metrics
(ROE, ROIC, margins, owner-earnings cash conversion, balance-sheet safety, share count),
and Howard Marks valuation/cycle/margin-of-safety metrics (multiples, earnings/FCF yield,
52-week cycle position, risk-reward flags) from Yahoo Finance via yfinance.
"""

from __future__ import annotations

import math
import time
from typing import Any

import pandas as pd
import yfinance as yf

# Lightweight 15-minute in-memory TTL cache to avoid redundant Yahoo Finance calls
_FUND_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_SEC = 900.0


def _f(val: Any) -> float | None:
    try:
        if val is None or (isinstance(val, float) and math.isnan(val)):
            return None
        v = float(val)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _r(val: float | None, dec: int = 2) -> float | None:
    return round(val, dec) if val is not None and math.isfinite(val) else None


def _pct(val: float | None, dec: int = 2) -> float | None:
    return round(val * 100.0, dec) if val is not None and math.isfinite(val) else None


def _pick_row(df: pd.DataFrame | None, candidates: tuple[str, ...]) -> pd.Series | None:
    if df is None or df.empty:
        return None
    idx_map = {str(i).strip().lower(): i for i in df.index}
    for name in candidates:
        key = name.strip().lower()
        if key in idx_map:
            return df.loc[idx_map[key]]
    return None


def _cagr(oldest: float | None, newest: float | None, years: int) -> float | None:
    if oldest is None or newest is None or years <= 0 or oldest <= 0 or newest <= 0:
        return None
    return (newest / oldest) ** (1.0 / years) - 1.0


def _resolve_ticker_candidates(raw_ticker: str, market: str = "auto") -> list[str]:
    clean = str(raw_ticker or "").strip().upper()
    if not clean:
        return []
    m = str(market or "auto").strip().upper()
    if "." in clean or clean.startswith("^"):
        return [clean]
    if m == "IDX":
        return [f"{clean}.JK"]
    if m == "US":
        return [clean]
    # Auto: try raw ticker first (US), then IDX .JK fallback (or if 4 uppercase letters, try both)
    return [clean, f"{clean}.JK"]


def analyze_stock_fundamentals(
    ticker: str,
    market: str = "auto",
    use_cache: bool = True,
) -> dict[str, Any]:
    """Fetch & compute deterministic Buffett + Marks fundamental analysis for an IDX or US stock."""
    candidates = _resolve_ticker_candidates(ticker, market)
    if not candidates:
        return {"error": "Ticker is required (e.g. BBCA.JK, ULTJ.JK, AAPL, MSFT)."}

    cache_key = f"{candidates[0]}|{market.upper()}"
    now = time.time()
    if use_cache and cache_key in _FUND_CACHE:
        ts, cached = _FUND_CACHE[cache_key]
        if now - ts < _CACHE_TTL_SEC:
            return cached

    chosen_sym = None
    tk_obj = None
    info: dict[str, Any] = {}
    fallback_match: tuple[str, Any, dict[str, Any]] | None = None
    for cand in candidates:
        try:
            obj = yf.Ticker(cand)
            inf = obj.info or {}
            px = _f(inf.get("currentPrice")) or _f(inf.get("regularMarketPrice")) or _f(inf.get("previousClose"))
            mcap = _f(inf.get("marketCap"))
            if px is not None and (mcap is not None or inf.get("shortName") or inf.get("longName")):
                qtype = str(inf.get("quoteType") or "").upper()
                # If raw US ticker is an ETF (e.g. 'BBCA' = JPMorgan Canada ETF) and another candidate exists (e.g. 'BBCA.JK' equity), keep checking for a real EQUITY
                if qtype != "EQUITY" and len(candidates) > 1 and cand != candidates[-1]:
                    if fallback_match is None:
                        fallback_match = (cand, obj, inf)
                    continue
                chosen_sym = cand
                tk_obj = obj
                info = inf
                break
        except Exception:
            continue

    if tk_obj is None and fallback_match is not None:
        chosen_sym, tk_obj, info = fallback_match

    if tk_obj is None or chosen_sym is None:
        return {"error": f"Could not fetch Yahoo Finance fundamentals for '{ticker}' (tried: {', '.join(candidates)})."}

    is_idx = chosen_sym.endswith(".JK") or str(info.get("currency") or "").upper() == "IDR"
    curr = str(info.get("currency") or ("IDR" if is_idx else "USD")).upper()

    # Fetch annual financial statements safely
    try:
        inc = tk_obj.income_stmt
    except Exception:
        inc = pd.DataFrame()
    try:
        bs = tk_obj.balance_sheet
    except Exception:
        bs = pd.DataFrame()
    try:
        cf = tk_obj.cashflow
    except Exception:
        cf = pd.DataFrame()

    # Extract chronological annual trend (oldest -> newest, up to 4 fiscal years)
    rev_row = _pick_row(inc, ("Total Revenue", "Operating Revenue", "Revenue"))
    gp_row = _pick_row(inc, ("Gross Profit",))
    ebit_row = _pick_row(inc, ("Operating Income", "EBIT", "Total Operating Income As Reported"))
    ni_row = _pick_row(inc, ("Net Income", "Net Income Common Stockholders", "Net Income Including Noncontrolling Interests"))
    eps_row = _pick_row(inc, ("Diluted EPS", "Basic EPS"))
    int_row = _pick_row(inc, ("Interest Expense", "Interest Expense Non Operating"))
    tax_row = _pick_row(inc, ("Tax Provision",))
    pretax_row = _pick_row(inc, ("Pretax Income",))
    shares_row = _pick_row(inc, ("Diluted Average Shares", "Basic Average Shares"))

    eq_row = _pick_row(bs, ("Stockholders Equity", "Total Equity Gross Minority Interest", "Common Stock Equity"))
    debt_row = _pick_row(bs, ("Total Debt", "Long Term Debt And Capital Lease Obligation"))
    cash_row = _pick_row(bs, ("Cash And Cash Equivalents", "Cash Cash Equivalents And Short Term Investments"))

    ocf_row = _pick_row(cf, ("Operating Cash Flow", "Cash Flow From Continuing Operating Activities"))
    capex_row = _pick_row(cf, ("Capital Expenditure", "Purchase Of PPE"))
    fcf_row = _pick_row(cf, ("Free Cash Flow",))

    # Collect available fiscal dates sorted oldest -> newest
    all_cols: list[Any] = []
    for df in (inc, bs, cf):
        if df is not None and not df.empty:
            for c in df.columns:
                if c not in all_cols:
                    all_cols.append(c)
    try:
        all_cols = sorted(all_cols)[-4:]
    except Exception:
        all_cols = list(reversed(all_cols))[-4:]

    def _val_at(row: pd.Series | None, col: Any) -> float | None:
        if row is None or col not in row.index:
            return None
        return _f(row[col])

    annual_trend: list[dict[str, Any]] = []
    for col in all_cols:
        yr_lbl = str(col.date())[:4] if hasattr(col, "date") else str(col)[:4]
        rev = _val_at(rev_row, col)
        gp = _val_at(gp_row, col)
        ebit = _val_at(ebit_row, col)
        ni = _val_at(ni_row, col)
        eps = _val_at(eps_row, col)
        ocf = _val_at(ocf_row, col)
        capex = _val_at(capex_row, col)
        fcf = _val_at(fcf_row, col)
        if fcf is None and ocf is not None and capex is not None:
            fcf = ocf + capex if capex < 0 else ocf - capex
        eq = _val_at(eq_row, col)
        debt = _val_at(debt_row, col)
        cash = _val_at(cash_row, col)
        shares = _val_at(shares_row, col)
        if rev is None and ni is None and ocf is None:
            continue
        op_m = (ebit / rev) if (ebit is not None and rev and rev > 0) else None
        net_m = (ni / rev) if (ni is not None and rev and rev > 0) else None
        gr_m = (gp / rev) if (gp is not None and rev and rev > 0) else None
        roe_y = (ni / eq) if (ni is not None and eq and eq > 0) else None
        fcf_conv = (fcf / ni) if (fcf is not None and ni and ni > 0) else None
        annual_trend.append({
            "year": yr_lbl,
            "revenue": _r(rev, 0),
            "operating_income": _r(ebit, 0),
            "net_income": _r(ni, 0),
            "eps": _r(eps, 2),
            "operating_cash_flow": _r(ocf, 0),
            "free_cash_flow": _r(fcf, 0),
            "gross_margin_pct": _pct(gr_m),
            "operating_margin_pct": _pct(op_m),
            "net_margin_pct": _pct(net_m),
            "roe_pct": _pct(roe_y),
            "fcf_to_net_income_pct": _pct(fcf_conv),
            "total_debt": _r(debt, 0),
            "cash": _r(cash, 0),
            "equity": _r(eq, 0),
            "shares": _r(shares, 0),
        })

    # Multi-year growth & consistency stats
    n_yrs = len(annual_trend)
    rev_cagr = None
    ni_cagr = None
    fcf_cagr = None
    share_change_pct = None
    if n_yrs >= 2:
        span = n_yrs - 1
        rev_cagr = _cagr(annual_trend[0]["revenue"], annual_trend[-1]["revenue"], span)
        ni_cagr = _cagr(annual_trend[0]["net_income"], annual_trend[-1]["net_income"], span)
        fcf_cagr = _cagr(annual_trend[0]["free_cash_flow"], annual_trend[-1]["free_cash_flow"], span)
        sh0, sh1 = annual_trend[0]["shares"], annual_trend[-1]["shares"]
        if sh0 and sh1 and sh0 > 0:
            share_change_pct = ((sh1 / sh0) - 1.0) * 100.0

    profitable_years = sum(1 for x in annual_trend if (x["net_income"] or 0) > 0)
    pos_fcf_years = sum(1 for x in annual_trend if (x["free_cash_flow"] or 0) > 0)

    # Latest ROIC & Interest Coverage from statements
    roic_pct = None
    interest_cov = None
    if all_cols:
        lc = all_cols[-1]
        ebit_l = _val_at(ebit_row, lc)
        tax_l = _val_at(tax_row, lc)
        pretax_l = _val_at(pretax_row, lc)
        eq_l = _val_at(eq_row, lc)
        debt_l = _val_at(debt_row, lc) or 0.0
        cash_l = _val_at(cash_row, lc) or 0.0
        int_l = _val_at(int_row, lc)
        if ebit_l is not None and eq_l is not None:
            eff_tax = 0.22
            if tax_l is not None and pretax_l and pretax_l > 0:
                eff_tax = min(0.40, max(0.0, tax_l / pretax_l))
            inv_cap = eq_l + debt_l - cash_l
            if inv_cap > 0:
                roic_pct = round((ebit_l * (1.0 - eff_tax) / inv_cap) * 100.0, 2)
        if ebit_l is not None and int_l is not None and abs(int_l) > 0:
            interest_cov = round(ebit_l / abs(int_l), 2)

    # Price, Cycle & Valuation multiples from info
    price = _f(info.get("currentPrice")) or _f(info.get("regularMarketPrice")) or _f(info.get("previousClose"))
    mcap = _f(info.get("marketCap"))
    ev = _f(info.get("enterpriseValue"))
    pe_ttm = _f(info.get("trailingPE"))
    pe_fwd = _f(info.get("forwardPE"))
    pb = _f(info.get("priceToBook"))
    ps = _f(info.get("priceToSalesTrailing12Months"))
    ev_ebitda = _f(info.get("enterpriseToEbitda"))
    div_yield_raw = _f(info.get("dividendYield"))
    # yfinance sometimes returns dividendYield as percentage (e.g. 3.5) or decimal (0.035)
    div_yield_pct = None
    if div_yield_raw is not None:
        div_yield_pct = round(div_yield_raw if div_yield_raw > 0.5 else div_yield_raw * 100.0, 2)
    payout_pct = _pct(_f(info.get("payoutRatio")))

    hi52 = _f(info.get("fiftyTwoWeekHigh"))
    lo52 = _f(info.get("fiftyTwoWeekLow"))
    dd_from_52w_hi = ((price / hi52 - 1.0) * 100.0) if (price and hi52 and hi52 > 0) else None
    pos_in_52w_pct = (((price - lo52) / (hi52 - lo52)) * 100.0) if (price and hi52 and lo52 and hi52 > lo52) else None

    roe_ttm_pct = _pct(_f(info.get("returnOnEquity")))
    roa_ttm_pct = _pct(_f(info.get("returnOnAssets")))
    gross_m_pct = _pct(_f(info.get("grossMargins")))
    op_m_pct = _pct(_f(info.get("operatingMargins")))
    net_m_pct = _pct(_f(info.get("profitMargins")))
    rev_growth_yoy_pct = _pct(_f(info.get("revenueGrowth")))
    earn_growth_yoy_pct = _pct(_f(info.get("earningsGrowth")))
    dte_raw = _f(info.get("debtToEquity"))
    # yfinance reports debtToEquity as percentage (e.g. 45.2 = 0.45x)
    debt_to_equity_x = round(dte_raw / 100.0, 2) if dte_raw is not None else None
    curr_ratio = _r(_f(info.get("currentRatio")), 2)

    fcf_ttm = _f(info.get("freeCashflow"))
    if fcf_ttm is None and annual_trend:
        fcf_ttm = annual_trend[-1]["free_cash_flow"]
    fcf_yield_pct = round((fcf_ttm / mcap) * 100.0, 2) if (fcf_ttm is not None and mcap and mcap > 0) else None
    earnings_yield_pct = round((1.0 / pe_ttm) * 100.0, 2) if (pe_ttm and pe_ttm > 0) else None
    graham_pe_x_pb = round(pe_ttm * pb, 2) if (pe_ttm and pb and pe_ttm > 0 and pb > 0) else None

    avg_fcf_conv_vals = [x["fcf_to_net_income_pct"] for x in annual_trend if x["fcf_to_net_income_pct"] is not None]
    avg_fcf_conv_pct = round(sum(avg_fcf_conv_vals) / len(avg_fcf_conv_vals), 1) if avg_fcf_conv_vals else None

    # Objective Buffett & Marks quantitative scorecard signals
    eff_roe = roe_ttm_pct if roe_ttm_pct is not None else (annual_trend[-1]["roe_pct"] if annual_trend else None)
    buffett_signals = {
        "moat_profitability": (
            "Strong (ROE >= 15%)" if (eff_roe is not None and eff_roe >= 15.0)
            else "Moderate (ROE 10–15%)" if (eff_roe is not None and eff_roe >= 10.0)
            else "Weak / Cyclical (ROE < 10%)" if eff_roe is not None else "Unavailable"
        ),
        "earnings_cash_quality": (
            "High (FCF/NI >= 80%)" if (avg_fcf_conv_pct is not None and avg_fcf_conv_pct >= 80.0)
            else "Acceptable (FCF/NI 50–80%)" if (avg_fcf_conv_pct is not None and avg_fcf_conv_pct >= 50.0)
            else "Low / CapEx-heavy (FCF/NI < 50%)" if avg_fcf_conv_pct is not None else "Financial/Bank or Unavailable"
        ),
        "balance_sheet_safety": (
            "Conservative (D/E <= 0.5x)" if (debt_to_equity_x is not None and debt_to_equity_x <= 0.5)
            else "Moderate (D/E 0.5–1.2x)" if (debt_to_equity_x is not None and debt_to_equity_x <= 1.2)
            else "Leveraged (D/E > 1.2x — check bank/utility context)" if debt_to_equity_x is not None else "Unavailable"
        ),
        "shareholder_alignment": (
            "Net Buybacks (share count shrinking)" if (share_change_pct is not None and share_change_pct < -1.0)
            else "Stable Share Count" if (share_change_pct is not None and abs(share_change_pct) <= 2.0)
            else "Dilutive (share count rising)" if share_change_pct is not None else "Unavailable"
        ),
    }

    marks_signals = {
        "valuation_margin_of_safety": (
            "Deep Value / High Margin of Safety (PE <= 12 & FCF/EY attractive)" if (pe_ttm is not None and pe_ttm <= 12.0)
            else "Reasonable / Fairly Priced (PE 12–22)" if (pe_ttm is not None and pe_ttm <= 22.0)
            else "Priced for Perfection / Low Margin of Safety (PE > 22)" if pe_ttm is not None else "Negative/Unavailable PE"
        ),
        "cycle_positioning": (
            "Near 52W Lows / Contrarian Zone (bottom 30% of 52W range)" if (pos_in_52w_pct is not None and pos_in_52w_pct <= 30.0)
            else "Mid-Cycle (30–75% of 52W range)" if (pos_in_52w_pct is not None and pos_in_52w_pct <= 75.0)
            else "Near 52W Highs / Optimism Zone (top 25% of 52W range)" if pos_in_52w_pct is not None else "Unavailable"
        ),
        "graham_pe_x_pb_check": (
            f"{graham_pe_x_pb} (<= 22.5 classic value threshold)" if (graham_pe_x_pb is not None and graham_pe_x_pb <= 22.5)
            else f"{graham_pe_x_pb} (> 22.5 growth/quality premium)" if graham_pe_x_pb is not None else "Unavailable"
        ),
    }

    result: dict[str, Any] = {
        "ticker": chosen_sym,
        "market": "IDX" if is_idx else "US/Global",
        "currency": curr,
        "profile": {
            "name": info.get("longName") or info.get("shortName") or chosen_sym,
            "sector": info.get("sector") or "Unknown",
            "industry": info.get("industry") or "Unknown",
            "current_price": _r(price, 2),
            "market_cap": _r(mcap, 0),
            "enterprise_value": _r(ev, 0),
            "high_52w": _r(hi52, 2),
            "low_52w": _r(lo52, 2),
            "drawdown_from_52w_high_pct": _r(dd_from_52w_hi, 2),
            "position_in_52w_range_pct": _r(pos_in_52w_pct, 1),
        },
        "earnings_trend": {
            "years_analyzed": n_yrs,
            "profitable_years": f"{profitable_years}/{n_yrs}",
            "positive_fcf_years": f"{pos_fcf_years}/{n_yrs}",
            "revenue_cagr_pct": _pct(rev_cagr),
            "net_income_cagr_pct": _pct(ni_cagr),
            "fcf_cagr_pct": _pct(fcf_cagr),
            "latest_yoy_revenue_growth_pct": rev_growth_yoy_pct,
            "latest_yoy_earnings_growth_pct": earn_growth_yoy_pct,
            "share_count_change_pct": _r(share_change_pct, 2),
            "annual_history": annual_trend,
        },
        "buffett_quality_metrics": {
            "roe_ttm_pct": roe_ttm_pct,
            "roa_ttm_pct": roa_ttm_pct,
            "roic_latest_pct": roic_pct,
            "gross_margin_pct": gross_m_pct,
            "operating_margin_pct": op_m_pct,
            "net_margin_pct": net_m_pct,
            "avg_fcf_to_net_income_pct": avg_fcf_conv_pct,
            "debt_to_equity_x": debt_to_equity_x,
            "current_ratio": curr_ratio,
            "interest_coverage_x": interest_cov,
            "signals": buffett_signals,
        },
        "marks_valuation_and_cycle": {
            "trailing_pe": _r(pe_ttm, 2),
            "forward_pe": _r(pe_fwd, 2),
            "price_to_book": _r(pb, 2),
            "ev_to_ebitda": _r(ev_ebitda, 2),
            "price_to_sales": _r(ps, 2),
            "earnings_yield_pct": earnings_yield_pct,
            "fcf_yield_pct": fcf_yield_pct,
            "dividend_yield_pct": div_yield_pct,
            "payout_ratio_pct": payout_pct,
            "graham_pe_x_pb": graham_pe_x_pb,
            "signals": marks_signals,
        },
        "analysis_framework_note": (
            "Synthesize in two clear lenses using these exact figures: "
            "(1) Warren Buffett lens: durable moat, ROE/ROIC, margin stability, owner-earnings cash conversion (FCF vs Net Income), balance sheet strength, and management capital allocation; "
            "(2) Howard Marks lens: second-level thinking, where price sits in the cycle, valuation margin of safety vs earnings/FCF yield, downside risk asymmetry, and what expectations are priced in. "
            "Note: for banks/financials, focus on ROE, P/B, net margin, and dividend sustainability rather than FCF or D/E."
        ),
    }

    if use_cache:
        if len(_FUND_CACHE) >= 64:
            _FUND_CACHE.clear()
        _FUND_CACHE[cache_key] = (now, result)
    return result
