"""Phase 1 multi-asset + causal macro ingestion pipeline and data integrity audit."""

from __future__ import annotations

import fcntl
import io
import json
import os
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import yaml
import yfinance as yf

ROOT_DIR = Path(__file__).resolve().parents[2]
CONFIG_DIR = ROOT_DIR / "config"
CACHE_DIR = ROOT_DIR / "data" / "cache"


def _make_session() -> requests.Session:
    session = requests.Session()
    retries = Retry(
        total=3,
        connect=3,
        read=3,
        backoff_factor=1.5,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
    )
    adapter = HTTPAdapter(max_retries=retries)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({"User-Agent": "robo-advisor-phase1/1.0"})
    return session


def _atomic_to_csv(df: pd.DataFrame, path: Path, index_label: str = "date") -> None:
    """Write DataFrame to CSV atomically via a sibling temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    df.to_csv(tmp_path, index_label=index_label)
    os.replace(tmp_path, path)


def _atomic_write_json(payload: dict[str, Any], path: Path) -> None:
    """Write JSON atomically via a sibling temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    os.replace(tmp_path, path)


def _load_cached_csv(path: Path) -> pd.DataFrame | None:
    if not path.exists():
        return None
    try:
        df = pd.read_csv(path, parse_dates=["date"]).set_index("date")
        return _clean_index(df)
    except Exception:
        return None


_SESSION = _make_session()


def _clean_index(obj: pd.Series | pd.DataFrame) -> pd.Series | pd.DataFrame:
    """Normalize DatetimeIndex to tz-naive dates and deduplicate."""
    idx = pd.to_datetime(obj.index)
    if idx.tz is not None:
        idx = idx.tz_localize(None)
    obj = obj.copy()
    obj.index = idx.normalize()
    return obj[~obj.index.duplicated(keep="last")].sort_index()


def _fetch_yf_fx_backup(start: str = "2009-12-01") -> tuple[pd.DataFrame, dict[str, Any]]:
    """Backup daily FX via Yahoo Finance (IDR=X, SGDIDR=X) if Frankfurter ECB is unavailable."""
    usdidr, _ = fetch_yfinance_series("IDR=X", start=start)
    sgdidr, _ = fetch_yfinance_series("SGDIDR=X", start=start)
    fx = pd.DataFrame({"USDIDR": usdidr, "SGDIDR": sgdidr}).ffill().dropna()
    fx["USDSGD"] = fx["USDIDR"] / fx["SGDIDR"]
    audit = {
        "source": "yfinance_backup",
        "rows": int(len(fx)),
        "start": str(fx.index.min().date()),
        "end": str(fx.index.max().date()),
        "usdidr_jumps_gt_10pct": int((fx["USDIDR"].pct_change().abs() > 0.10).sum()),
        "sgdidr_jumps_gt_10pct": int((fx["SGDIDR"].pct_change().abs() > 0.10).sum()),
    }
    return fx, audit


def fetch_frankfurter_fx(
    start: str = "2010-01-01",
    end: str | None = None,
    base: str = "USD",
    symbols: tuple[str, ...] = ("IDR", "SGD"),
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Fetch daily ECB reference FX rates from Frankfurter (with Yahoo Finance daily backup)."""
    end_str = end or date.today().isoformat()
    url = f"https://api.frankfurter.dev/v1/{start}..{end_str}?base={base}&symbols={','.join(symbols)}"
    try:
        resp = _SESSION.get(url, timeout=30)
        resp.raise_for_status()
        rates = resp.json().get("rates", {})
        if not rates:
            raise ValueError(f"Empty FX data from Frankfurter: {url}")

        df = pd.DataFrame.from_dict(rates, orient="index")
        df = _clean_index(df)
        idr = pd.to_numeric(df["IDR"], errors="coerce")
        sgd = pd.to_numeric(df["SGD"], errors="coerce")
        fx = pd.DataFrame({"USDIDR": idr, "SGDIDR": idr / sgd, "USDSGD": sgd}).dropna()

        usdidr_jumps = int((fx["USDIDR"].pct_change().abs() > 0.10).sum())
        sgdidr_jumps = int((fx["SGDIDR"].pct_change().abs() > 0.10).sum())
        audit = {
            "source": "frankfurter.dev",
            "rows": int(len(fx)),
            "start": str(fx.index.min().date()),
            "end": str(fx.index.max().date()),
            "usdidr_jumps_gt_10pct": usdidr_jumps,
            "sgdidr_jumps_gt_10pct": sgdidr_jumps,
        }
        if usdidr_jumps > 0 or sgdidr_jumps > 0:
            raise ValueError(f"Corrupted FX jump detected in Frankfurter data: {audit}")
        return fx, audit
    except Exception as exc:
        if base == "USD" and set(symbols) == {"IDR", "SGD"}:
            print(f"Warning [frankfurter_fx]: falling back to Yahoo Finance daily FX ({exc})")
            return _fetch_yf_fx_backup(start=start)
        raise


def fetch_fred_series(series_id: str) -> pd.Series:
    """Fetch a public FRED time series via direct CSV (no API key required)."""
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    # Use a dedicated short-timeout request so a blackholed/slow FRED endpoint fails fast
    resp = requests.get(url, timeout=(8, 12), headers={"User-Agent": "robo-advisor-phase1/1.0"})
    resp.raise_for_status()
    df = pd.read_csv(io.StringIO(resp.text))
    date_col, val_col = df.columns[0], df.columns[1]
    df[date_col] = pd.to_datetime(df[date_col])
    df[val_col] = pd.to_numeric(df[val_col], errors="coerce")
    s = df.set_index(date_col)[val_col].dropna()
    s = _clean_index(s)
    s.name = series_id
    return s


def fetch_bareksa_catalog() -> pd.DataFrame:
    """Fetch Bareksa mutual fund directory from risan/reksadana-id."""
    url = "https://raw.githubusercontent.com/risan/reksadana-id/main/data/bareksa/funds.csv"
    resp = _SESSION.get(url, timeout=30)
    resp.raise_for_status()
    return pd.read_csv(io.StringIO(resp.text))


def _parse_nav_csv(text: str, symbol: str, source: str) -> tuple[pd.Series, dict[str, Any]]:
    df = pd.read_csv(io.StringIO(text))
    df["date"] = pd.to_datetime(df["date"])
    col = "nav"
    if "nav_adjusted" in df.columns and pd.to_numeric(df["nav_adjusted"], errors="coerce").notna().any():
        col = "nav_adjusted"
    raw_nulls = int(df[col].isna().sum())
    s = pd.to_numeric(df.set_index("date")[col], errors="coerce").dropna()
    if len(s) == 0:
        raise ValueError(f"Empty NAV series for {symbol} from {source}")
    s = _clean_index(s)
    s.name = symbol
    audit = {
        "symbol": symbol,
        "source": source,
        "rows": int(len(s)),
        "start": str(s.index.min().date()),
        "end": str(s.index.max().date()),
        "nulls_dropped": raw_nulls,
    }
    return s, audit


def fetch_bareksa_direct_nav(bareksa_id: str | int) -> tuple[pd.Series, dict[str, Any]]:
    """Fetch latest 1Y daily NAV directly from Bareksa's public AJAX endpoint (no login/GitHub needed)."""
    bid = str(bareksa_id).strip()
    url = (
        f"https://www.bareksa.com/ajax/mutualfund/nav/product1/"
        f"?id={bid}&cperiod=1y&startdate=&enddate=&requested_page=profile.graph"
    )
    resp = _SESSION.get(
        url,
        timeout=(10, 20),
        headers={
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": "https://www.bareksa.com/",
        },
    )
    resp.raise_for_status()
    payload = resp.json()
    data = payload.get("data") or {}
    datas = data.get("datas") or []
    if not payload.get("status") or not datas:
        raise ValueError(f"Bareksa direct AJAX returned no data for id={bid}")
    entry = datas[0]
    nav_rows = entry.get("nav") or []
    if not nav_rows:
        raise ValueError(f"Bareksa direct AJAX returned empty NAV list for id={bid}")
    df = pd.DataFrame(nav_rows)
    df["date"] = pd.to_datetime(df["date"])
    s = pd.to_numeric(df.set_index("date")["value"], errors="coerce").dropna()
    s = _clean_index(s)
    s.name = bid
    audit = {
        "symbol": bid,
        "source": "bareksa.com_direct",
        "pname": str(entry.get("pname") or "").strip() or None,
        "ptype": str(entry.get("ptype") or "").strip() or None,
        "rows": int(len(s)),
        "start": str(s.index.min().date()),
        "end": str(s.index.max().date()),
        "nulls_dropped": 0,
    }
    return s, audit


def _stitch_nav(base_hist: pd.Series | None, live_recent: pd.Series) -> pd.Series:
    """Overlay live recent NAVs on top of historical baseline without gaps or duplicates."""
    if base_hist is None or len(base_hist) == 0:
        return live_recent
    merged = pd.concat([base_hist, live_recent]).sort_index()
    merged = merged[~merged.index.duplicated(keep="last")]
    merged.name = live_recent.name
    return merged


def fetch_reksadana_nav(
    symbol: str,
    bareksa_id: str | int | None = None,
    cached_history: pd.Series | None = None,
) -> tuple[pd.Series, dict[str, Any]]:
    """Fetch daily NAV for an Indonesian mutual fund.

    Primary for live daily updates: direct Bareksa AJAX (cperiod=1y) stitched onto
    local cached history (or historical seed from risan/reksadana-id on first load).
    Backup: risan/reksadana-id GitHub (bareksa/nav/ and bibit/nav/).
    """
    sym = str(symbol).strip().upper()
    is_bareksa_id = sym.isdigit()
    resolved_bid = sym if is_bareksa_id else (str(bareksa_id).strip() if bareksa_id is not None else None)

    def _try_bareksa_gh(bid: str) -> tuple[pd.Series, dict[str, Any]]:
        url = f"https://raw.githubusercontent.com/risan/reksadana-id/main/data/bareksa/nav/{bid}.csv"
        resp = _SESSION.get(url, timeout=30)
        resp.raise_for_status()
        return _parse_nav_csv(resp.text, sym, f"github:bareksa/nav/{bid}.csv")

    def _try_bibit_gh(code: str) -> tuple[pd.Series, dict[str, Any]]:
        url = f"https://raw.githubusercontent.com/risan/reksadana-id/main/data/bibit/nav/{code}.csv"
        resp = _SESSION.get(url, timeout=30)
        resp.raise_for_status()
        return _parse_nav_csv(resp.text, sym, f"github:bibit/nav/{code}.csv")

    # 1. Try direct Bareksa AJAX first whenever we have a Bareksa ID
    direct_res: tuple[pd.Series, dict[str, Any]] | None = None
    if resolved_bid and resolved_bid.isdigit():
        try:
            direct_res = fetch_bareksa_direct_nav(resolved_bid)
        except Exception as exc:
            print(f"Warning [bareksa_direct:{resolved_bid}]: falling back to GitHub backup ({exc})")

    # If direct Bareksa succeeded AND we already have multi-year cached history, stitch directly (zero GitHub calls!)
    if direct_res is not None and cached_history is not None and len(cached_history) >= 260:
        stitched = _stitch_nav(cached_history, direct_res[0])
        aud = dict(direct_res[1])
        aud["symbol"] = sym
        aud["rows"] = int(len(stitched))
        aud["start"] = str(stitched.index.min().date())
        aud["end"] = str(stitched.index.max().date())
        return stitched, aud

    # 2. Otherwise (brand-new fund needing >1Y history seed, or direct Bareksa failed), try GitHub backup
    gh_res: tuple[pd.Series, dict[str, Any]] | None = None
    gh_exc: Exception | None = None
    if is_bareksa_id:
        try:
            gh_res = _try_bareksa_gh(sym)
        except Exception as exc:
            gh_exc = exc
            try:
                cat_df = fetch_bareksa_catalog()
                m = cat_df[cat_df["bareksa_id"].astype(str) == sym]
                if len(m) > 0:
                    bibit_sym = str(m.iloc[0].get("bibit_symbol") or "").strip().upper()
                    if bibit_sym and bibit_sym != "NAN":
                        gh_res = _try_bibit_gh(bibit_sym)
            except Exception:
                pass
    else:
        try:
            gh_res = _try_bibit_gh(sym)
        except Exception as exc:
            gh_exc = exc
        if gh_res is None or len(gh_res[0]) < 120:
            try:
                bid_lookup = resolved_bid
                if not bid_lookup:
                    cat_df = fetch_bareksa_catalog()
                    m = cat_df[cat_df["bibit_symbol"].astype(str).str.upper() == sym]
                    if len(m) > 0:
                        bid_lookup = str(int(m.iloc[0]["bareksa_id"]))
                if bid_lookup:
                    b_res = _try_bareksa_gh(bid_lookup)
                    if gh_res is None or len(b_res[0]) > len(gh_res[0]):
                        gh_res = b_res
            except Exception:
                pass

    # If direct Bareksa succeeded, overlay its live 1Y data on top of GitHub historical seed (or return direct 1Y alone if fund isn't on GitHub!)
    if direct_res is not None:
        base_hist = gh_res[0] if gh_res is not None else cached_history
        stitched = _stitch_nav(base_hist, direct_res[0])
        aud = dict(direct_res[1])
        aud["symbol"] = sym
        aud["source"] = "bareksa.com_direct+github_seed" if gh_res is not None else "bareksa.com_direct"
        aud["rows"] = int(len(stitched))
        aud["start"] = str(stitched.index.min().date())
        aud["end"] = str(stitched.index.max().date())
        return stitched, aud

    if gh_res is not None:
        return gh_res
    raise gh_exc or ValueError(f"Fund NAV not found for {sym}")


def fetch_id_macro() -> tuple[pd.Series, pd.Series]:
    """Fetch Bank Indonesia policy rate and Indonesian YoY CPI inflation."""
    base = "https://raw.githubusercontent.com/risan/reksadana-id/main/data/macro"

    bi_resp = _SESSION.get(f"{base}/bi-rate.csv", timeout=30)
    bi_resp.raise_for_status()
    bi_df = pd.read_csv(io.StringIO(bi_resp.text))
    bi_df["date"] = pd.to_datetime(bi_df["date"])
    bi_rate = pd.to_numeric(bi_df.set_index("date")["rate"], errors="coerce").dropna()
    bi_rate = _clean_index(bi_rate)
    bi_rate.name = "bi_rate"

    inf_resp = _SESSION.get(f"{base}/inflation.csv", timeout=30)
    inf_resp.raise_for_status()
    inf_df = pd.read_csv(io.StringIO(inf_resp.text))
    inf_df["date"] = pd.to_datetime(inf_df["month"] + "-01") + pd.offsets.MonthEnd(0)
    inf_yoy = pd.to_numeric(inf_df.set_index("date")["yoy_percent"], errors="coerce").dropna()
    inf_yoy = _clean_index(inf_yoy)
    inf_yoy.name = "id_inflation_yoy"
    return bi_rate, inf_yoy


def fetch_yfinance_series(
    ticker: str,
    start: str = "2009-12-01",
    end: str | None = None,
    spike_threshold: float = 0.25,
) -> tuple[pd.Series, dict[str, Any]]:
    """Fetch total-return Adj Close from yfinance with corporate-action audit."""
    tk = yf.Ticker(ticker)
    hist = tk.history(start=start, end=end, auto_adjust=False, actions=True)
    if hist.empty:
        raise ValueError(f"Empty yfinance history for {ticker}")

    hist = _clean_index(hist)
    col = "Adj Close" if "Adj Close" in hist.columns else "Close"
    adj = pd.to_numeric(hist[col], errors="coerce").dropna()
    close = pd.to_numeric(hist["Close"], errors="coerce").dropna()
    adj.name = ticker

    pct_ret = adj.pct_change().dropna()
    extreme = pct_ret[pct_ret.abs() > spike_threshold]
    div_count = int((hist["Dividends"] > 0).sum()) if "Dividends" in hist.columns else 0
    split_count = int((hist["Stock Splits"] > 0).sum()) if "Stock Splits" in hist.columns else 0

    audit = {
        "ticker": ticker,
        "rows": int(len(adj)),
        "start": str(adj.index.min().date()),
        "end": str(adj.index.max().date()),
        "dividends_count": div_count,
        "splits_count": split_count,
        "extreme_moves_gt_25pct": [
            {"date": str(d.date()), "ret_pct": round(float(v) * 100.0, 2)}
            for d, v in extreme.items()
        ],
        "last_close": round(float(close.iloc[-1]), 4),
        "last_adj_close": round(float(adj.iloc[-1]), 4),
    }
    return adj, audit


def fetch_antam_gold() -> pd.Series:
    """Load frozen local Antam historical baseline (2010–2026-08), seeding from HuggingFace only once."""
    local_baseline = CACHE_DIR / "antam_gold_baseline.csv"
    if local_baseline.exists():
        df = pd.read_csv(local_baseline, parse_dates=["date"]).set_index("date")
        s = pd.to_numeric(df["gold_antam_raw"], errors="coerce").dropna()
        s = _clean_index(s)
        s.name = "gold_antam_raw"
        return s

    url = (
        "https://huggingface.co/datasets/theonegareth/antam_historical_gold_prices/"
        "resolve/main/Antam_historical_gold_prices.csv"
    )
    resp = _SESSION.get(url, timeout=45)
    resp.raise_for_status()
    df = pd.read_csv(io.StringIO(resp.text))
    df["date"] = pd.to_datetime(df["Date"]).dt.normalize()
    df["price"] = pd.to_numeric(df["Gold Price"], errors="coerce")
    s = df.dropna(subset=["date", "price"]).groupby("date")["price"].last().sort_index()
    s.name = "gold_antam_raw"
    _atomic_to_csv(s.to_frame(), local_baseline)
    return s


def calibrate_gold_series(
    antam_raw: pd.Series,
    gc_usd: pd.Series,
    usdidr: pd.Series,
    troy_oz_grams: float = 31.1034768,
) -> tuple[pd.Series, pd.Series, pd.Series, dict[str, Any]]:
    """
    Calibrate global gold spot (GC=F * USDIDR / 31.1035) against historical Antam retail prices.
    Returns (antam_continuous_idr, spot_idr, antam_premium_pct, audit).
    """
    aligned = pd.concat(
        [gc_usd.rename("gc"), usdidr.rename("fx"), antam_raw.rename("antam")],
        axis=1,
        sort=False,
    ).sort_index()
    aligned["gc"] = aligned["gc"].ffill()
    aligned["fx"] = aligned["fx"].ffill()
    aligned = aligned.dropna(subset=["gc", "fx"])

    spot_idr = (aligned["gc"] * aligned["fx"]) / troy_oz_grams
    spot_idr.name = "gold_spot_idr"

    matched = pd.concat([aligned["antam"], spot_idr], axis=1, sort=False).dropna()
    prem_matched = (matched["antam"] / matched["gold_spot_idr"] - 1.0) * 100.0
    m_overlap = matched.resample("ME").last().pct_change().dropna()

    years_overlap = max((matched.index[-1] - matched.index[0]).days / 365.25, 1.0)
    antam_cagr = float((matched["antam"].iloc[-1] / matched["antam"].iloc[0]) ** (1.0 / years_overlap) - 1.0)
    spot_cagr = float((matched["gold_spot_idr"].iloc[-1] / matched["gold_spot_idr"].iloc[0]) ** (1.0 / years_overlap) - 1.0)

    ratio = matched["antam"] / matched["gold_spot_idr"]
    first_date = matched.index.min()
    last_date = matched.index.max()
    first_ratio = float(ratio.iloc[:20].median())
    trailing_ratio = float(ratio.iloc[-30:].median())

    antam_cont = aligned["antam"].ffill().copy()
    antam_cont.loc[antam_cont.index < first_date] = spot_idr.loc[antam_cont.index < first_date] * first_ratio
    antam_cont.loc[antam_cont.index > last_date] = spot_idr.loc[antam_cont.index > last_date] * trailing_ratio
    antam_cont.name = "gold_antam_idr"

    prem_pct = (antam_cont / spot_idr - 1.0) * 100.0
    prem_pct.name = "antam_premium_pct"

    audit = {
        "matched_days": int(len(matched)),
        "overlap_start": str(first_date.date()),
        "overlap_end": str(last_date.date()),
        "daily_level_corr": round(float(matched["antam"].corr(matched["gold_spot_idr"])), 4),
        "monthly_return_corr": round(float(m_overlap["antam"].corr(m_overlap["gold_spot_idr"])), 4),
        "premium_median_pct": round(float(prem_matched.median()), 2),
        "premium_p10_pct": round(float(prem_matched.quantile(0.10)), 2),
        "premium_p90_pct": round(float(prem_matched.quantile(0.90)), 2),
        "overlap_antam_cagr_pct": round(antam_cagr * 100.0, 2),
        "overlap_spot_cagr_pct": round(spot_cagr * 100.0, 2),
        "trailing_extension_ratio": round(trailing_ratio, 4),
    }
    return antam_cont, spot_idr, prem_pct, audit


def _equal_weight_index(price_df: pd.DataFrame, base: float = 1000.0) -> pd.Series:
    """Construct daily equal-weight rebalanced cumulative index from clean price columns."""
    rets = price_df.pct_change().fillna(0.0).mean(axis=1)
    idx = (1.0 + rets).cumprod() * base
    idx.iloc[0] = base
    return idx


VALID_WATCHLIST_CATEGORIES = ("forex", "gold", "idx_stocks", "rdpu", "corp_rdpt", "us_etfs")

_CATEGORY_COLORS = {
    "forex": "#0d9488",
    "gold": "#ca8a04",
    "idx_stocks": "#0f766e",
    "rdpu": "#3b82f6",
    "corp_rdpt": "#6366f1",
    "us_etfs": "#8b5cf6",
}


def load_watchlist() -> dict[str, Any]:
    """Load category-grouped Daily Prices watchlist from config/watchlist.yaml."""
    wl_path = CONFIG_DIR / "watchlist.yaml"
    if not wl_path.exists():
        return {"categories": {}}
    with open(wl_path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    cats = data.get("categories") or {}
    return {"categories": cats}


def save_watchlist(wl: dict[str, Any]) -> None:
    wl_path = CONFIG_DIR / "watchlist.yaml"
    with open(wl_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(wl, f, sort_keys=False, allow_unicode=True)


def fetch_frankfurter_pair_to_idr(currency_code: str, start: str = "2010-01-01") -> tuple[pd.Series, dict[str, Any]]:
    """Fetch daily <CUR>/IDR rate from free Frankfurter ECB endpoint (with Yahoo Finance backup)."""
    cur = currency_code.strip().upper().replace("/IDR", "").replace("IDR", "")
    if len(cur) != 3 or not cur.isalpha():
        raise ValueError(f"Invalid 3-letter ISO currency code: '{currency_code}' (e.g. EUR, AUD, JPY)")
    end_str = date.today().isoformat()
    url = f"https://api.frankfurter.dev/v1/{start}..{end_str}?base={cur}&symbols=IDR"
    try:
        resp = _SESSION.get(url, timeout=30)
        resp.raise_for_status()
        rates = resp.json().get("rates") or {}
        rows = [{"date": pd.Timestamp(dt), "rate": float(v["IDR"])} for dt, v in rates.items() if "IDR" in v]
        if not rows:
            raise ValueError(f"No ECB daily FX rates returned for {cur}/IDR")
        s = pd.DataFrame(rows).set_index("date")["rate"].sort_index()
        s = _clean_index(s)
        s.name = f"{cur.lower()}idr"
        aud = {"symbol": f"{cur}/IDR", "source": "frankfurter.dev", "rows": int(len(s)), "start": str(s.index.min().date()), "end": str(s.index.max().date())}
        return s, aud
    except Exception:
        yf_sym = "IDR=X" if cur == "USD" else f"{cur}IDR=X"
        s, _ = fetch_yfinance_series(yf_sym, start=start)
        s.name = f"{cur.lower()}idr"
        aud = {"symbol": f"{cur}/IDR", "source": f"yfinance:{yf_sym}", "rows": int(len(s)), "start": str(s.index.min().date()), "end": str(s.index.max().date())}
        return s, aud


def normalize_watchlist_symbol(symbol: str, category: str = "idx_stocks") -> str:
    sym = symbol.strip().upper()
    if not sym:
        raise ValueError("Symbol cannot be empty")
    cat = category.strip().lower()
    if cat in ("stock", "idx_stocks"):
        if not sym.startswith("^") and "." not in sym:
            sym = f"{sym}.JK"
    elif cat == "forex":
        sym = sym.replace("/IDR", "").replace("-IDR", "").replace("=X", "")
        if len(sym) > 3 and sym.endswith("IDR"):
            sym = sym[:-3]
    elif cat in ("fund", "rdpu", "corp_rdpt"):
        if sym.startswith("FUND_"):
            sym = sym[5:]
    return sym


def add_watchlist_symbol(symbol: str, category: str = "idx_stocks", name: str | None = None) -> dict[str, Any]:
    """Fetch daily history from free public endpoint and register under any category in watchlist.yaml."""
    cat = category.strip().lower()
    if cat == "stock":
        cat = "idx_stocks"
    elif cat == "fund":
        cat = "rdpu"
    if cat not in VALID_WATCHLIST_CATEGORIES:
        raise ValueError(f"Unsupported category '{category}'. Choose from {VALID_WATCHLIST_CATEGORIES}.")

    # Auto-route numeric Bareksa IDs (e.g. '2106') or 'RDxxx' fund codes if left on default 'idx_stocks'
    raw_u = symbol.strip().upper()
    if cat == "idx_stocks" and (raw_u.isdigit() or (raw_u.startswith("RD") and raw_u[2:].isdigit())):
        cat = "rdpu"
        try:
            cat_df = fetch_bareksa_catalog()
            m = cat_df[cat_df["bareksa_id"].astype(str) == raw_u] if raw_u.isdigit() else cat_df[cat_df["bibit_symbol"].astype(str).str.upper() == raw_u]
            if len(m) > 0 and "pasar uang" not in str(m.iloc[0].get("type", "")).lower():
                cat = "corp_rdpt"
        except Exception:
            pass

    norm = normalize_watchlist_symbol(symbol, category=cat)
    wl = load_watchlist()
    cats = wl.setdefault("categories", {})
    cat_obj = cats.setdefault(cat, {"label": cat, "icon": "📌", "source": "Free API", "items": []})
    items = cat_obj.setdefault("items", [])

    unit = "Rp"
    sub = cat_obj.get("source", "Free API")
    display_name = name.strip() if name and name.strip() else norm
    raw_usd_series: pd.Series | None = None

    if cat == "forex":
        s, aud = fetch_frankfurter_pair_to_idr(norm, start="2010-01-01")
        col_name = f"{norm.lower()}idr"
        display_name = name.strip() if name and name.strip() else f"{norm} / IDR"
        unit = f"Rp/{norm}"
        sub = "ECB Daily Forex"
        idr_series = s
    elif cat in ("rdpu", "corp_rdpt"):
        s, aud = fetch_reksadana_nav(norm)
        col_name = f"fund_{norm}"
        unit = "NAV"
        sub = "Bareksa RDPU (Money Market)" if cat == "rdpu" else "Bareksa RDPT (Fixed Income)"
        if not name:
            if aud.get("pname"):
                display_name = f"{aud['pname']} ({norm})"
            else:
                try:
                    cat_df = fetch_bareksa_catalog()
                    if norm.isdigit():
                        m = cat_df[cat_df["bareksa_id"].astype(str) == norm]
                    else:
                        m = cat_df[cat_df["bibit_symbol"].astype(str).str.upper() == norm]
                    if len(m) > 0:
                        display_name = f"{m.iloc[0]['name']} ({norm})"
                except Exception:
                    display_name = norm
        idr_series = s
    elif cat in ("gold", "us_etfs"):
        s, aud = fetch_yfinance_series(norm, start="2009-12-01")
        col_name = norm
        raw_usd_series = s
        idr_series = s
        unit = "Rp"
        sub = "Gold ETF / Spot (IDR equiv)" if cat == "gold" else "US / Global ETF (IDR equiv)"
    else:  # idx_stocks
        s, aud = fetch_yfinance_series(norm, start="2009-12-01")
        col_name = norm
        unit = "Rp"
        sub = "IDX Equity (Yahoo Finance)"
        idr_series = s

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = CACHE_DIR / ".pipeline.lock"
    with open(lock_path, "w", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            # Re-read latest CSVs/watchlist under lock to avoid clobbering concurrent pipeline writes
            daily_idr = pd.read_csv(CACHE_DIR / "daily_prices_idr.csv", index_col="date", parse_dates=True)
            daily_sgd = pd.read_csv(CACHE_DIR / "daily_prices_sgd.csv", index_col="date", parse_dates=True)
            if raw_usd_series is not None:
                union_u = raw_usd_series.reindex(daily_idr.index.union(raw_usd_series.index)).sort_index().ffill()
                aligned = union_u.reindex(daily_idr.index) * daily_idr["usdidr"]
            else:
                union_s = idr_series.reindex(daily_idr.index.union(idr_series.index)).sort_index().ffill()
                aligned = union_s.reindex(daily_idr.index)
            daily_idr[col_name] = aligned
            daily_sgd[col_name] = aligned / daily_idr["sgdidr"]

            _atomic_to_csv(daily_idr, CACHE_DIR / "daily_prices_idr.csv")
            _atomic_to_csv(daily_sgd, CACHE_DIR / "daily_prices_sgd.csv")

            wl = load_watchlist()
            cats = wl.setdefault("categories", {})
            cat_obj = cats.setdefault(cat, {"label": cat, "icon": "📌", "source": "Free API", "items": []})
            items = cat_obj.setdefault("items", [])
            if not any(it["key"].upper() == col_name.upper() for it in items):
                items.append(
                    {
                        "key": col_name,
                        "symbol": norm,
                        "name": display_name,
                        "sub": sub,
                        "color": _CATEGORY_COLORS.get(cat, "#2563eb"),
                        "unit": unit,
                        "locked": False,
                    }
                )
                save_watchlist(wl)

            audit_path = CACHE_DIR / "audit_summary.json"
            if audit_path.exists():
                audit = json.loads(audit_path.read_text(encoding="utf-8"))
                audit.setdefault("watchlist_custom_audits", {})[col_name] = aud
                _atomic_write_json(audit, audit_path)
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)

    return {"symbol": norm, "column": col_name, "category": cat, "name": display_name, "audit": aud}


def remove_watchlist_symbol(key_or_symbol: str) -> bool:
    """Remove any unlocked asset from config/watchlist.yaml (core locked assets cannot be removed)."""
    target_u = key_or_symbol.strip().upper()
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = CACHE_DIR / ".pipeline.lock"
    with open(lock_path, "w", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            wl = load_watchlist()
            removed = False
            for cat_obj in wl.get("categories", {}).values():
                items = cat_obj.get("items", [])
                for it in items:
                    if it["key"].upper() == target_u or str(it.get("symbol", "")).upper() == target_u:
                        if it.get("locked"):
                            raise ValueError(f"Core asset '{it['name']}' cannot be removed from watchlist.")
                new_items = [
                    it
                    for it in items
                    if it["key"].upper() != target_u and str(it.get("symbol", "")).upper() != target_u
                ]
                if len(new_items) != len(items):
                    cat_obj["items"] = new_items
                    removed = True
            if removed:
                save_watchlist(wl)
            return removed
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def build_crisis_1997_2009_cache(cache_dir: Path = CACHE_DIR, force: bool = False) -> Path:
    """Fetch & cache real 1997-2009 FRED + Yahoo monthly data for 1998 AFC & 2008 GFC stress tests."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    out_path = cache_dir / "crisis_1997_2009.csv"
    if out_path.exists() and not force:
        age_days = (pd.Timestamp.now().timestamp() - out_path.stat().st_mtime) / 86400.0
        if age_days < 30.0:
            return out_path

    def _fred_m(sid: str) -> pd.Series:
        s = fetch_fred_series(sid)
        return s.resample("ME").last()

    usdidr = _fred_m("CCUSMA02IDM618N")
    sgdusd = _fred_m("EXSIUS")
    sgdidr = usdidr / sgdusd
    id_rate = _fred_m("IRSTCI01IDM156N")
    us_3m = _fred_m("TB3MS")
    id_cpi = _fred_m("IDNCPIALLMINMEI")

    tickers = ["^JKSE", "^GSPC", "SPY", "BBCA.JK", "BMRI.JK", "BBRI.JK", "INDF.JK", "MYOR.JK", "GC=F"]
    raw = yf.download(tickers, start="1996-12-01", end="2010-03-01", auto_adjust=True, progress=False, threads=False)
    px = (raw["Close"] if isinstance(raw.columns, pd.MultiIndex) else raw).resample("ME").last()

    df = pd.DataFrame(
        {
            "usdidr": usdidr,
            "sgdusd": sgdusd,
            "sgdidr": sgdidr,
            "id_rate": id_rate,
            "us_3m": us_3m,
            "id_cpi": id_cpi,
        }
    )
    for t in tickers:
        if t in px.columns:
            df[t] = px[t]
    df = df.loc["1996-12-31":"2010-02-28"].sort_index()
    df.index.name = "date"
    df.to_csv(out_path)
    return out_path


def _cached_series(df: pd.DataFrame | None, col: str) -> pd.Series | None:
    if df is None or col not in df.columns:
        return None
    s = pd.to_numeric(df[col], errors="coerce").dropna()
    return s if len(s) > 0 else None


def run_pipeline() -> dict[str, Any]:
    """Run full Phase 1 ingestion, alignment, integrity audit, and CSV cache export (fail-proof)."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = CACHE_DIR / ".pipeline.lock"
    with open(lock_path, "w", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            return _run_pipeline_locked()
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _run_pipeline_locked() -> dict[str, Any]:
    with open(CONFIG_DIR / "universe.yaml", encoding="utf-8") as f:
        univ = yaml.safe_load(f)
    wl = load_watchlist()

    cached_daily = _load_cached_csv(CACHE_DIR / "daily_prices_idr.csv")
    cached_macro = _load_cached_csv(CACHE_DIR / "macro_monthly.csv")
    degraded_sources: list[dict[str, str]] = []

    def _note_degraded(source: str, exc: Exception) -> None:
        msg = f"{type(exc).__name__}: {exc}"
        degraded_sources.append({"source": source, "error": msg[:240]})
        print(f"Warning [{source}]: using cached fallback ({msg[:180]})")

    start_str = univ["date_range"]["start"]
    print("1/6 Fetching Frankfurter daily FX (USD/IDR, SGD/IDR)...")
    try:
        fx, fx_audit = fetch_frankfurter_fx(start="2009-12-01")
    except Exception as exc:
        usdidr_c = _cached_series(cached_daily, "usdidr")
        sgdidr_c = _cached_series(cached_daily, "sgdidr")
        if usdidr_c is None or sgdidr_c is None:
            raise
        _note_degraded("frankfurter_fx", exc)
        fx = pd.DataFrame({"USDIDR": usdidr_c, "SGDIDR": sgdidr_c, "USDSGD": usdidr_c / sgdidr_c}).dropna()
        fx_audit = {
            "source": "cache_fallback",
            "rows": int(len(fx)),
            "start": str(fx.index.min().date()),
            "end": str(fx.index.max().date()),
            "usdidr_jumps_gt_10pct": 0,
            "sgdidr_jumps_gt_10pct": 0,
        }

    print("2/6 Fetching Bareksa catalog & daily Reksadana NAVs...")
    try:
        bareksa_df = fetch_bareksa_catalog()
    except Exception as exc:
        _note_degraded("bareksa_catalog", exc)
        bareksa_df = pd.DataFrame(columns=["bibit_symbol", "bareksa_id", "name", "type", "min_purchase"])

    rd_audits: dict[str, Any] = {}
    rd_series: dict[str, pd.Series] = {}
    fund_specs = [
        ("rdpu_rd205", univ["reksadana"]["rdpu"]["primary"]["symbol"], univ["reksadana"]["rdpu"]["primary"]["bareksa_id"]),
        ("rdpu_rd1766", univ["reksadana"]["rdpu"]["secondary"]["symbol"], univ["reksadana"]["rdpu"]["secondary"]["bareksa_id"]),
        ("rdpt_corp_rd1763", univ["reksadana"]["corp_rdpt"]["market_priced"]["symbol"], univ["reksadana"]["corp_rdpt"]["market_priced"]["bareksa_id"]),
        ("rdpt_stabil_rd556", univ["reksadana"]["corp_rdpt"]["smooth_trap_demo"]["symbol"], univ["reksadana"]["corp_rdpt"]["smooth_trap_demo"]["bareksa_id"]),
        ("rdpt_sbn_rd13", univ["reksadana"]["govt_sbn_control"]["symbol"], None),
    ]
    bareksa_verified: dict[str, Any] = {}
    for col_name, sym, expected_bid in fund_specs:
        s_cached = _cached_series(cached_daily, col_name)
        try:
            s, aud = fetch_reksadana_nav(sym, bareksa_id=expected_bid, cached_history=s_cached)
        except Exception as exc:
            if s_cached is None:
                raise
            _note_degraded(f"reksadana:{sym}", exc)
            s = s_cached
            aud = {"symbol": sym, "source": "cache_fallback", "rows": int(len(s)), "end": str(s.index.max().date())}
        rd_series[col_name] = s
        rd_audits[col_name] = aud
        if expected_bid is not None and len(bareksa_df) > 0:
            match = bareksa_df[bareksa_df["bibit_symbol"] == sym]
            bareksa_verified[sym] = {
                "found_in_bareksa": bool(len(match) > 0),
                "bareksa_id": int(match.iloc[0]["bareksa_id"]) if len(match) > 0 else None,
                "name": str(match.iloc[0]["name"]) if len(match) > 0 else None,
                "type": str(match.iloc[0]["type"]) if len(match) > 0 else None,
                "min_purchase": float(match.iloc[0]["min_purchase"]) if len(match) > 0 and pd.notna(match.iloc[0]["min_purchase"]) else None,
            }

    custom_fund_series: dict[str, pd.Series] = {}
    custom_fx_series: dict[str, pd.Series] = {}
    custom_usd_yf_series: dict[str, pd.Series] = {}
    wl_cats = wl.get("categories") or {}
    for fcat in ("rdpu", "corp_rdpt"):
        for it in wl_cats.get(fcat, {}).get("items", []):
            key = it["key"]
            sym = str(it.get("symbol", "")).upper()
            if key in rd_series or not sym:
                continue
            s_cached = _cached_series(cached_daily, key)
            try:
                s, aud = fetch_reksadana_nav(sym, cached_history=s_cached)
                custom_fund_series[key] = s
                rd_audits[key] = aud
            except Exception as exc:
                if s_cached is not None:
                    _note_degraded(f"custom_fund:{sym}", exc)
                    custom_fund_series[key] = s_cached
                else:
                    print(f"Warning: skipping custom watchlist fund {sym}: {exc}")

    for it in wl_cats.get("forex", {}).get("items", []):
        key = it["key"]
        sym = str(it.get("symbol", "")).upper()
        if key in ("sgdidr", "usdidr") or not sym:
            continue
        try:
            s, _ = fetch_frankfurter_pair_to_idr(sym, start="2010-01-01")
            custom_fx_series[key] = s
        except Exception as exc:
            s_cached = _cached_series(cached_daily, key)
            if s_cached is not None:
                _note_degraded(f"custom_fx:{sym}", exc)
                custom_fx_series[key] = s_cached
            else:
                print(f"Warning: skipping custom forex {sym}: {exc}")

    print("3/6 Fetching yfinance assets (GC=F, SHV, A35.SI, ^JKSE & IDX equities)...")
    yf_audits: dict[str, Any] = {}
    yf_series: dict[str, pd.Series] = {}
    troy_oz_g = float(univ["gold"]["troy_ounce_to_grams"])
    core_yf = (
        [
            univ["gold"]["global_futures_ticker"],
            univ["yielding_fx"]["usd_tbill_etf"]["ticker"],
            univ["yielding_fx"]["sgd_bond_etf"]["ticker"],
            univ["idx_equities"]["broad_benchmark"],
        ]
        + univ["idx_equities"]["quality_non_hsc_basket"]
        + univ["idx_equities"]["hsc_rejection_examples"]
        + univ["idx_equities"]["watchlist_extra"]
    )
    for ticker in core_yf:
        try:
            s, aud = fetch_yfinance_series(ticker, start="2009-12-01")
        except Exception as exc:
            s_fallback: pd.Series | None = None
            if cached_daily is not None:
                if ticker == univ["gold"]["global_futures_ticker"] and "gold_spot_idr" in cached_daily.columns and "usdidr" in cached_daily.columns:
                    s_fallback = (cached_daily["gold_spot_idr"] * troy_oz_g / cached_daily["usdidr"]).dropna()
                elif ticker == "SHV" and "usd_yield_idr" in cached_daily.columns and "usdidr" in cached_daily.columns:
                    s_fallback = (cached_daily["usd_yield_idr"] / cached_daily["usdidr"]).dropna()
                elif ticker == "A35.SI" and "sgd_yield_idr" in cached_daily.columns and "sgdidr" in cached_daily.columns:
                    s_fallback = (cached_daily["sgd_yield_idr"] / cached_daily["sgdidr"]).dropna()
                elif ticker == "^JKSE":
                    s_fallback = _cached_series(cached_daily, "idx_jkse")
                else:
                    s_fallback = _cached_series(cached_daily, ticker)
            if s_fallback is None or len(s_fallback) == 0:
                raise
            _note_degraded(f"yfinance:{ticker}", exc)
            s = s_fallback
            aud = {"ticker": ticker, "source": "cache_fallback", "rows": int(len(s)), "end": str(s.index.max().date())}
        yf_series[ticker] = s
        yf_audits[ticker] = aud

    custom_stock_tickers: list[str] = []
    for it in wl_cats.get("idx_stocks", {}).get("items", []):
        norm_t = normalize_watchlist_symbol(str(it.get("symbol", it["key"])), "idx_stocks")
        if norm_t in yf_series or it["key"] == "idx_jkse":
            continue
        try:
            s, aud = fetch_yfinance_series(norm_t, start="2009-12-01")
            yf_series[norm_t] = s
            yf_audits[norm_t] = aud
            custom_stock_tickers.append(norm_t)
        except Exception as exc:
            s_cached = _cached_series(cached_daily, norm_t)
            if s_cached is not None:
                _note_degraded(f"custom_stock:{norm_t}", exc)
                yf_series[norm_t] = s_cached
                yf_audits[norm_t] = {"ticker": norm_t, "source": "cache_fallback", "rows": int(len(s_cached))}
                custom_stock_tickers.append(norm_t)
            else:
                print(f"Warning: skipping custom watchlist stock {norm_t}: {exc}")

    for ucat in ("gold", "us_etfs"):
        for it in wl_cats.get(ucat, {}).get("items", []):
            key = it["key"]
            sym = str(it.get("symbol", key)).upper()
            if key in ("gold_antam_idr", "gold_spot_idr") or not sym:
                continue
            try:
                s, aud = fetch_yfinance_series(sym, start="2009-12-01")
                custom_usd_yf_series[key] = s
                yf_audits[key] = aud
            except Exception as exc:
                s_cached = _cached_series(cached_daily, key)
                usdidr_c = _cached_series(cached_daily, "usdidr")
                if s_cached is not None and usdidr_c is not None:
                    _note_degraded(f"custom_{ucat}:{sym}", exc)
                    custom_usd_yf_series[key] = (s_cached / usdidr_c).dropna()
                else:
                    print(f"Warning: skipping custom {ucat} ticker {sym}: {exc}")

    print("4/6 Fetching & calibrating Antam physical gold prices...")
    try:
        antam_raw = fetch_antam_gold()
        antam_cont, spot_idr, prem_pct, gold_audit = calibrate_gold_series(
            antam_raw=antam_raw,
            gc_usd=yf_series[univ["gold"]["global_futures_ticker"]],
            usdidr=fx["USDIDR"],
            troy_oz_grams=troy_oz_g,
        )
    except Exception as exc:
        antam_c = _cached_series(cached_daily, "gold_antam_idr")
        spot_c = _cached_series(cached_daily, "gold_spot_idr")
        if antam_c is None or spot_c is None:
            raise
        _note_degraded("antam_gold", exc)
        # Keep Antam gold tracking live GC=F * USDIDR using last cached retail premium
        live_spot = (yf_series[univ["gold"]["global_futures_ticker"]] * fx["USDIDR"] / troy_oz_g).dropna()
        last_prem = float(((antam_c / spot_c) - 1.0).dropna().tail(20).median()) if len(antam_c) > 0 else 0.08
        spot_idr = live_spot if len(live_spot) > 0 else spot_c
        # Preserve historical cached Antam up to its end, extend forward with live spot * (1 + last_prem)
        ext = spot_idr[spot_idr.index > antam_c.index.max()] * (1.0 + last_prem)
        antam_cont = pd.concat([antam_c, ext]).sort_index()
        prem_pct = ((antam_cont / spot_idr.reindex(antam_cont.index).ffill()) - 1.0) * 100.0
        gold_audit = {"source": "cache_fallback_spot_extended", "fallback_premium_pct": round(last_prem * 100.0, 2)}

    print("5/6 Fetching FRED & Indonesian causal macro series...")
    fred_series: dict[str, pd.Series] = {}
    fred_yf_backup = {"DTB3": "^IRX", "DGS10": "^TNX"}
    fred_circuit_open = False

    def _fallback_fred(sid: str, reason: str) -> pd.Series:
        s_cached = _cached_series(cached_macro, sid)
        yf_bk = fred_yf_backup.get(sid)
        if yf_bk:
            try:
                live_s, _ = fetch_yfinance_series(yf_bk, start="2009-12-01")
                if s_cached is not None and len(s_cached) > 0:
                    ext = live_s[live_s.index > s_cached.index.max()]
                    merged = pd.concat([s_cached, ext]).sort_index()
                    merged.name = sid
                    degraded_sources.append({"source": f"fred:{sid}", "error": f"{reason} -> live Yahoo backup ({yf_bk})"})
                    return merged
                live_s.name = sid
                degraded_sources.append({"source": f"fred:{sid}", "error": f"{reason} -> live Yahoo backup ({yf_bk})"})
                return live_s
            except Exception:
                pass
        if s_cached is None:
            raise RuntimeError(f"FRED unreachable and no cached series for {sid}")
        degraded_sources.append({"source": f"fred:{sid}", "error": reason})
        return s_cached

    for sid in univ["macro_causal"]["fred"]:
        if fred_circuit_open:
            fred_series[sid] = _fallback_fred(sid, "FRED circuit breaker open")
            continue
        try:
            fred_series[sid] = fetch_fred_series(sid)
        except Exception as exc:
            _note_degraded(f"fred:{sid}", exc)
            fred_series[sid] = _fallback_fred(sid, f"{type(exc).__name__}")
            fred_circuit_open = True

    try:
        bi_rate, id_inf = fetch_id_macro()
    except Exception as exc:
        bi_c = _cached_series(cached_macro, "bi_rate")
        inf_c = _cached_series(cached_macro, "id_inflation_yoy")
        if bi_c is None or inf_c is None:
            raise
        _note_degraded("id_macro", exc)
        bi_rate, id_inf = bi_c, inf_c

    print("6/6 Aligning daily & monthly IDR/SGD total-return matrices...")
    # Ensure we don't exceed the freshest core price feed while still advancing when one feed lags by 1-2 days
    latest_core_dates = [fx.index.max(), rd_series["rdpu_rd205"].index.max(), yf_series["^JKSE"].index.max()]
    end_dt = max(latest_core_dates)
    start_dt = pd.Timestamp(start_str)
    b_idx = pd.date_range(start_dt, end_dt, freq="B")

    # Assemble all base series on union index, ffill across national holidays, then slice b_idx
    raw_map: dict[str, pd.Series] = {
        "usdidr": fx["USDIDR"],
        "sgdidr": fx["SGDIDR"],
        "shv_usd": yf_series["SHV"],
        "a35_sgd": yf_series["A35.SI"],
        "gold_antam_idr": antam_cont,
        "gold_spot_idr": spot_idr,
        "antam_premium_pct": prem_pct,
        "idx_jkse": yf_series["^JKSE"],
        **rd_series,
    }
    for t in (
        univ["idx_equities"]["quality_non_hsc_basket"]
        + univ["idx_equities"]["hsc_rejection_examples"]
        + univ["idx_equities"]["watchlist_extra"]
    ):
        raw_map[t] = yf_series[t]

    union_df = pd.concat(raw_map, axis=1, sort=False).sort_index()
    # Keep SIDO.JK strictly NaN prior to its IPO date (2013-12-18); ffill after
    sido_col = union_df.pop("SIDO.JK")
    union_df = union_df.ffill()
    union_df["SIDO.JK"] = sido_col.ffill()

    daily = union_df.reindex(b_idx).ffill()

    # Construct IDR price / total-return series
    daily_idr = pd.DataFrame(index=daily.index)
    daily_idr["usdidr"] = daily["usdidr"]
    daily_idr["sgdidr"] = daily["sgdidr"]
    daily_idr["usd_cash_idr"] = daily["usdidr"]
    daily_idr["sgd_cash_idr"] = daily["sgdidr"]
    daily_idr["fx_cash_blend_idr"] = _equal_weight_index(daily[["usdidr", "sgdidr"]])
    daily_idr["usd_yield_idr"] = daily["shv_usd"] * daily["usdidr"]
    daily_idr["sgd_yield_idr"] = daily["a35_sgd"] * daily["sgdidr"]
    daily_idr["fx_yield_blend_idr"] = _equal_weight_index(daily_idr[["usd_yield_idr", "sgd_yield_idr"]])
    daily_idr["gold_antam_idr"] = daily["gold_antam_idr"]
    daily_idr["gold_spot_idr"] = daily["gold_spot_idr"]
    for col in ["rdpu_rd205", "rdpu_rd1766", "rdpt_corp_rd1763", "rdpt_stabil_rd556", "rdpt_sbn_rd13", "idx_jkse"]:
        daily_idr[col] = daily[col]

    q_tickers = univ["idx_equities"]["quality_non_hsc_basket"]
    daily_idr["idx_quality_basket"] = _equal_weight_index(daily[q_tickers])
    for t in q_tickers + univ["idx_equities"]["hsc_rejection_examples"] + univ["idx_equities"]["watchlist_extra"]:
        daily_idr[t] = daily[t]

    # Core columns guaranteed non-null over 2010-01-04 -> end_dt (drop SIDO.JK from core check)
    core_cols = [c for c in daily_idr.columns if c != "SIDO.JK"]
    daily_idr = daily_idr.dropna(subset=core_cols)

    # Append custom watchlist tickers/funds WITHOUT truncating core 2010-2026 history
    for t in custom_stock_tickers:
        s = yf_series[t]
        daily_idr[t] = s.reindex(daily_idr.index.union(s.index)).sort_index().ffill().reindex(daily_idr.index)
    for fcol, s in custom_fund_series.items():
        daily_idr[fcol] = s.reindex(daily_idr.index.union(s.index)).sort_index().ffill().reindex(daily_idr.index)
    for fxcol, s in custom_fx_series.items():
        daily_idr[fxcol] = s.reindex(daily_idr.index.union(s.index)).sort_index().ffill().reindex(daily_idr.index)
    for ucol, s in custom_usd_yf_series.items():
        al = s.reindex(daily_idr.index.union(s.index)).sort_index().ffill().reindex(daily_idr.index)
        daily_idr[ucol] = al * daily_idr["usdidr"]

    # Convert every price column into SGD anchor currency (except FX ratios: keep USD/SGD as usdcash/sgdcash)
    daily_sgd = pd.DataFrame(index=daily_idr.index)
    for col in daily_idr.columns:
        if col in ("usdidr", "sgdidr"):
            continue
        daily_sgd[col] = daily_idr[col] / daily_idr["sgdidr"]

    # Month-end prices and returns (core columns only so custom young IPO stocks never shorten backtests)
    monthly_idr = daily_idr[core_cols + ["SIDO.JK"]].resample("ME").last()
    monthly_sgd = daily_sgd[[c for c in (core_cols + ["SIDO.JK"]) if c not in ("usdidr", "sgdidr")]].resample("ME").last()

    ret_cols = [c for c in core_cols if c not in ("usdidr", "sgdidr")]
    monthly_ret_idr = monthly_idr[ret_cols].pct_change().dropna()
    monthly_ret_sgd = monthly_sgd[ret_cols].pct_change().dropna()

    # Build aligned causal macro monthly DataFrame
    rd205_full_m = rd_series["rdpu_rd205"].resample("ME").last().ffill()
    rd205_12m_yield = (rd205_full_m / rd205_full_m.shift(12) - 1.0) * 100.0 + 1.25

    macro_raw = pd.concat(
        {
            **fred_series,
            "bi_rate": bi_rate,
            "id_inflation_yoy": id_inf,
            "antam_premium_pct": daily["antam_premium_pct"],
        },
        axis=1,
        sort=False,
    ).sort_index()
    # Forward-fill daily/monthly macro series carefully without creating future leaks
    macro_m = macro_raw.ffill().resample("ME").last().reindex(monthly_idr.index)
    # Restore exact NaNs on bi_rate before its launch (2016-04-21)
    first_bi_month = bi_rate.index.min()
    macro_m.loc[macro_m.index < first_bi_month, "bi_rate"] = np.nan
    macro_m["rd205_implied_rate"] = rd205_12m_yield.reindex(monthly_idr.index)
    macro_m["id_short_rate_proxy"] = macro_m["bi_rate"].fillna(macro_m["rd205_implied_rate"])
    macro_m["bi_minus_us3m"] = macro_m["id_short_rate_proxy"] - macro_m["DTB3"]
    macro_m["bi_real_rate"] = macro_m["id_short_rate_proxy"] - macro_m["id_inflation_yoy"]
    macro_m = macro_m.ffill()

    # Inflation-adjusted real IDR monthly returns
    monthly_inf = (macro_m["id_inflation_yoy"].reindex(monthly_ret_idr.index) / 100.0) / 12.0
    monthly_real_ret_idr = (1.0 + monthly_ret_idr).div(1.0 + monthly_inf, axis=0) - 1.0

    # Export clean CSVs atomically
    _atomic_to_csv(daily_idr, CACHE_DIR / "daily_prices_idr.csv")
    _atomic_to_csv(daily_sgd, CACHE_DIR / "daily_prices_sgd.csv")
    _atomic_to_csv(monthly_idr, CACHE_DIR / "monthly_prices_idr.csv")
    _atomic_to_csv(monthly_sgd, CACHE_DIR / "monthly_prices_sgd.csv")
    _atomic_to_csv(monthly_ret_idr, CACHE_DIR / "monthly_returns_idr.csv")
    _atomic_to_csv(monthly_ret_sgd, CACHE_DIR / "monthly_returns_sgd.csv")
    _atomic_to_csv(monthly_real_ret_idr, CACHE_DIR / "monthly_real_returns_idr.csv")
    _atomic_to_csv(macro_m, CACHE_DIR / "macro_monthly.csv")
    try:
        build_crisis_1997_2009_cache(CACHE_DIR, force=False)
    except Exception as exc:
        print(f"Warning: crisis_1997_2009 cache refresh skipped: {exc}")

    audit_summary = {
        "generated_at": date.today().isoformat(),
        "daily_range": {"start": str(daily_idr.index.min().date()), "end": str(daily_idr.index.max().date()), "rows": int(len(daily_idr))},
        "monthly_returns_range": {"start": str(monthly_ret_idr.index.min().date()), "end": str(monthly_ret_idr.index.max().date()), "months": int(len(monthly_ret_idr))},
        "core_nulls_daily": int(daily_idr[core_cols].isna().sum().sum()),
        "core_nulls_monthly_ret": int(monthly_ret_idr.isna().sum().sum()),
        "degraded_sources": degraded_sources,
        "fx_audit": fx_audit,
        "bareksa_verified": bareksa_verified,
        "reksadana_audits": rd_audits,
        "gold_calibration": gold_audit,
        "yfinance_audits": yf_audits,
        "macro_audit": {
            "bi_rate_start": str(bi_rate.index.min().date()),
            "bi_rate_end": str(bi_rate.index.max().date()),
            "inflation_end": str(id_inf.index.max().date()),
            "fred_latest": {k: str(v.index.max().date()) for k, v in fred_series.items()},
        },
    }
    _atomic_write_json(audit_summary, CACHE_DIR / "audit_summary.json")

    status_note = f" (degraded fallbacks: {len(degraded_sources)})" if degraded_sources else " (all feeds live)"
    print(f"Pipeline complete{status_note}! Daily: {len(daily_idr)} rows ({daily_idr.index.min().date()} -> {daily_idr.index.max().date()}) | Monthly returns: {len(monthly_ret_idr)} months")
    return audit_summary


if __name__ == "__main__":
    run_pipeline()
