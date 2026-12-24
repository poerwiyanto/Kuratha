"""Modular All-Weather Portfolio Wind Tunnel: Dual Monte Carlo Engines (Block Bootstrap vs. GARCH Student-t + t-Copula)."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import yfinance as yf
from arch import arch_model

_CASH_LIKE_KEYS = {"cash_idr", "rdpu", "fx_reserve", "shy", "bil", "sgov", "usfr", "mint"}


def _is_risky_ticker(ticker: str) -> bool:
    t_low = ticker.strip().lower()
    base = t_low.split(".")[0]
    return t_low not in _CASH_LIKE_KEYS and base not in _CASH_LIKE_KEYS


def fetch_yfinance_monthly_returns(
    tickers: list[str],
    start_date: str = "2007-01-01",
    cache_dir: Path | None = None,
    cache_ttl_sec: int = 86400,
) -> pd.DataFrame:
    """Download daily Yahoo Finance prices, resample to month-end returns, and cache locally."""
    clean_tickers: list[str] = []
    seen: set[str] = set()
    for raw in tickers:
        sym = str(raw).strip().upper()
        if sym and sym not in seen:
            clean_tickers.append(sym)
            seen.add(sym)

    if not clean_tickers:
        raise ValueError("Provide at least one valid Yahoo Finance ticker.")

    cache_path: Path | None = None
    if cache_dir is not None:
        cdir = Path(cache_dir)
        cdir.mkdir(parents=True, exist_ok=True)
        sig = hashlib.sha256(f"{','.join(sorted(clean_tickers))}|{start_date}".encode("utf-8")).hexdigest()[:12]
        cache_path = cdir / f"yf_monthly_{sig}.csv"
        if cache_path.exists() and (time.time() - cache_path.stat().st_mtime) < cache_ttl_sec:
            cached = pd.read_csv(cache_path, index_col="date", parse_dates=True)
            if all(t in cached.columns for t in clean_tickers) and len(cached) >= 36:
                return cached[clean_tickers].dropna()

    raw_dl = yf.download(
        clean_tickers if len(clean_tickers) > 1 else clean_tickers[0],
        start=start_date,
        auto_adjust=True,
        progress=False,
        threads=False,
    )
    if raw_dl is None or raw_dl.empty:
        raise ValueError(f"Yahoo Finance returned no data for tickers: {clean_tickers}")

    if isinstance(raw_dl.columns, pd.MultiIndex):
        lvl0 = raw_dl.columns.get_level_values(0)
        px_field = "Close" if "Close" in lvl0 else ("Adj Close" if "Adj Close" in lvl0 else lvl0[0])
        px = raw_dl[px_field].copy()
    else:
        col_name = "Close" if "Close" in raw_dl.columns else raw_dl.columns[0]
        px = raw_dl[[col_name]].copy()
        px.columns = [clean_tickers[0]]

    missing = [t for t in clean_tickers if t not in px.columns or px[t].dropna().empty]
    if missing:
        raise ValueError(f"No price history returned for ticker(s): {missing}")

    px = px[clean_tickers].dropna(how="all")
    # Resample to end-of-month prices and convert to monthly simple returns
    monthly_px = px.resample("ME").last().dropna(how="any")
    monthly_ret = monthly_px.pct_change().dropna(how="any")

    if len(monthly_ret) < 36:
        raise ValueError(
            f"Only {len(monthly_ret)} overlapping months found across {clean_tickers} (need at least 36 months)."
        )

    monthly_ret.index.name = "date"
    if cache_path is not None:
        monthly_ret.to_csv(cache_path)
    return monthly_ret


def engine_block_bootstrap(
    returns_df: pd.DataFrame,
    n_months: int = 120,
    n_paths: int = 5000,
    block_size: int = 6,
    seed: int = 42,
) -> np.ndarray:
    """
    Engine A: Moving Block Bootstrap.
    Samples contiguous real historical blocks of length `block_size` months so
    cross-asset crisis correlations and multi-month crash streaks stay intact.
    """
    X = returns_df.to_numpy(dtype=float)
    t_len, n_assets = X.shape
    eff_blk = max(1, min(int(block_size), t_len))
    n_blocks = int(np.ceil(n_months / eff_blk))

    rng = np.random.default_rng(seed)
    max_start = max(1, t_len - eff_blk + 1)
    starts = rng.integers(0, max_start, size=(n_paths, n_blocks))  # shape: (n_paths, n_blocks)
    offsets = np.arange(eff_blk)
    idx_mat = (starts[:, :, None] + offsets[None, None, :]).reshape(n_paths, n_blocks * eff_blk)[:, :n_months]
    return X[idx_mat]  # shape: (n_paths, n_months, n_assets)


def engine_garch_student_t(
    returns_df: pd.DataFrame,
    n_months: int = 120,
    n_paths: int = 5000,
    seed: int = 42,
) -> tuple[np.ndarray, dict[str, Any]]:
    """
    Engine B: Per-asset monthly GARCH(1,1) with Student-t innovations + t-Copula correlation.
    Generates synthetic volatility clustering (calm periods vs. crash storms) and heavier-than-normal
    joint tail events driven by the empirical residual correlation matrix.
    """
    cols = list(returns_df.columns)
    X = returns_df.to_numpy(dtype=float)
    t_len, n_assets = X.shape

    mu_vec = np.zeros(n_assets, dtype=float)
    omega_vec = np.zeros(n_assets, dtype=float)
    alpha_vec = np.zeros(n_assets, dtype=float)
    beta_vec = np.zeros(n_assets, dtype=float)
    h_next_vec = np.zeros(n_assets, dtype=float)
    var_vec = np.zeros(n_assets, dtype=float)
    nu_list: list[float] = []
    Z_hist = np.zeros((t_len, n_assets), dtype=float)
    fit_details: dict[str, Any] = {}

    for i, col in enumerate(cols):
        r = X[:, i]
        mu = float(np.mean(r))
        e = r - mu
        var_i = float(max(np.var(e, ddof=1), 1e-10))
        std_i = float(np.sqrt(var_i))

        alpha, beta, nu = 0.05, 0.85, 8.0
        cond_vol = np.full(t_len, std_i, dtype=float)

        # Ultra-low-volatility cash funds (e.g. RDPU / SHY) use bounded stationary defaults directly
        if std_i >= 1e-4 and t_len >= 36:
            try:
                am = arch_model(r * 100.0, mean="Constant", vol="GARCH", p=1, q=1, dist="t", rescale=True)
                res = am.fit(disp="off", show_warning=False)
                p = res.params
                a_raw = float(p.get("alpha[1]", 0.06))
                b_raw = float(p.get("beta[1]", 0.86))
                nu_raw = float(p.get("nu", 8.0))
                scale_fac = 100.0 * float(getattr(res, "scale", 1.0) or 1.0)
                cv_raw = np.asarray(res.conditional_volatility, dtype=float) / scale_fac
                if np.all(np.isfinite([a_raw, b_raw, nu_raw])) and a_raw >= 0.0 and b_raw >= 0.0:
                    if (a_raw + b_raw) >= 0.96:
                        shrink = 0.94 / max(a_raw + b_raw, 1e-6)
                        a_raw *= shrink
                        b_raw *= shrink
                    alpha, beta = max(0.01, a_raw), max(0.05, b_raw)
                    nu = float(np.clip(nu_raw, 4.5, 30.0))
                    cond_vol = np.where(np.isfinite(cv_raw) & (cv_raw > 1e-8), cv_raw, std_i)
            except Exception:
                pass

        pers = min(0.95, alpha + beta)
        omega = max(1e-10, (1.0 - pers) * var_i)
        z_col = np.clip(e / np.maximum(cond_vol, 1e-8), -8.0, 8.0)
        h_next = max(1e-10, omega + alpha * (e[-1] ** 2) + beta * (cond_vol[-1] ** 2))

        mu_vec[i] = mu
        omega_vec[i] = omega
        alpha_vec[i] = alpha
        beta_vec[i] = beta
        var_vec[i] = var_i
        h_next_vec[i] = min(h_next, 25.0 * var_i)
        nu_list.append(nu)
        Z_hist[:, i] = z_col

        fit_details[col] = {
            "alpha": round(alpha, 3),
            "beta": round(beta, 3),
            "persistence": round(pers, 3),
            "nu": round(nu, 1),
            "vol_now_ann_pct": round(float(np.sqrt(h_next_vec[i] * 12.0) * 100.0), 2),
            "vol_lr_ann_pct": round(float(np.sqrt(var_i * 12.0) * 100.0), 2),
        }

    # Build nearest positive-definite correlation matrix across asset residuals
    if n_assets == 1:
        L = np.ones((1, 1), dtype=float)
    else:
        with np.errstate(divide="ignore", invalid="ignore"):
            corr = np.corrcoef(Z_hist, rowvar=False)
        corr = np.nan_to_num(corr, nan=0.0, posinf=0.0, neginf=0.0)
        corr = 0.5 * (corr + corr.T)
        np.fill_diagonal(corr, 1.0)
        eig_vals, eig_vecs = np.linalg.eigh(corr)
        eig_vals = np.maximum(eig_vals, 1e-5)
        corr_pd = (eig_vecs * eig_vals) @ eig_vecs.T
        d_inv = 1.0 / np.sqrt(np.maximum(np.diag(corr_pd), 1e-9))
        corr_pd = corr_pd * np.outer(d_inv, d_inv)
        np.fill_diagonal(corr_pd, 1.0)
        L = np.linalg.cholesky(corr_pd)

    # Multivariate Student-t (t-Copula) shocks: exact Cholesky correlation + common chi-square tail shock
    rng = np.random.default_rng(seed)
    nu_cop = float(np.clip(np.median(nu_list), 5.0, 20.0))
    G = rng.standard_normal(size=(n_paths, n_months, n_assets))
    Y = G @ L.T
    S = rng.chisquare(df=nu_cop, size=(n_paths, n_months, 1))
    Z_sim = Y * np.sqrt((nu_cop - 2.0) / np.maximum(S, 1e-6))

    sim_rets = np.empty((n_paths, n_months, n_assets), dtype=float)
    h_cur = np.broadcast_to(h_next_vec, (n_paths, n_assets)).copy()
    max_var_vec = 25.0 * var_vec

    for m in range(n_months):
        eps = np.sqrt(h_cur) * Z_sim[:, m, :]
        sim_rets[:, m, :] = np.clip(mu_vec + eps, -0.55, 0.80)
        h_cur = np.clip(omega_vec + alpha_vec * (eps * eps) + beta_vec * h_cur, 1e-10, max_var_vec)

    summary = {
        "nu_copula": round(nu_cop, 1),
        "per_asset": fit_details,
    }
    return sim_rets, summary


def simulate_dca_portfolio(
    sim_returns: np.ndarray,
    weights: np.ndarray,
    initial_lump_sum: float,
    monthly_top_up: float,
    annual_rebal_band: float | None = 0.05,
    shock_year: int | None = None,
    shock_drop_pct: float = -20.0,
    risky_mask: np.ndarray | None = None,
) -> dict[str, np.ndarray]:
    """
    Simulate monthly DCA wealth paths across all Monte Carlo futures simultaneously:
    1. Applies simulated asset returns.
    2. Directs monthly top-ups into whichever asset(s) sit furthest below target weight (cash-flow rebalancing).
    3. Optionally triggers annual rebalance every 12 months if any asset drifts > `annual_rebal_band`.
    4. Optionally injects a simultaneous correlation-breakdown drop on risky assets in `shock_year`.
    """
    rets = sim_returns.copy()
    n_paths, n_months, n_assets = rets.shape

    if shock_year is not None and 1 <= int(shock_year) <= max(1, n_months // 12):
        m_shock = min(n_months - 1, int(shock_year) * 12 - 1)
        mask = np.ones(n_assets, dtype=bool) if risky_mask is None else np.asarray(risky_mask, dtype=bool)
        if not np.any(mask):
            mask = np.ones(n_assets, dtype=bool)
        rets[:, m_shock, mask] = float(shock_drop_pct) / 100.0

    w = np.asarray(weights, dtype=float)
    w = w / np.maximum(w.sum(), 1e-12)

    holdings = np.outer(np.full(n_paths, float(initial_lump_sum), dtype=float), w)
    wealth_paths = np.empty((n_paths, n_months + 1), dtype=float)
    wealth_paths[:, 0] = float(initial_lump_sum)

    # Track pure time-weighted return (excluding top-ups) so drawdowns aren't disguised by new deposits
    twr_paths = np.ones((n_paths, n_months + 1), dtype=float)
    port_ret_paths = np.empty((n_paths, n_months), dtype=float)

    for m in range(n_months):
        tot_before = holdings.sum(axis=1)
        holdings = holdings * (1.0 + rets[:, m, :])
        tot_after_ret = holdings.sum(axis=1)

        with np.errstate(divide="ignore", invalid="ignore"):
            r_p = np.where(tot_before > 1e-9, tot_after_ret / np.maximum(tot_before, 1e-9) - 1.0, rets[:, m, :] @ w)
        port_ret_paths[:, m] = r_p
        twr_paths[:, m + 1] = twr_paths[:, m] * (1.0 + r_p)

        if monthly_top_up > 0.0:
            target_vals = (tot_after_ret[:, None] + monthly_top_up) * w[None, :]
            deficits = np.maximum(0.0, target_vals - holdings)
            def_sum = deficits.sum(axis=1, keepdims=True)
            alloc = np.where(def_sum > 1e-9, deficits / np.maximum(def_sum, 1e-9), w[None, :])
            holdings = holdings + alloc * monthly_top_up

        if annual_rebal_band is not None and (m + 1) % 12 == 0:
            tot_now = holdings.sum(axis=1, keepdims=True)
            cur_w = holdings / np.maximum(tot_now, 1e-9)
            breach = np.any(np.abs(cur_w - w[None, :]) > float(annual_rebal_band), axis=1)
            if np.any(breach):
                holdings[breach] = tot_now[breach] * w[None, :]

        wealth_paths[:, m + 1] = holdings.sum(axis=1)

    return {
        "wealth_paths": wealth_paths,
        "twr_paths": twr_paths,
        "port_ret_paths": port_ret_paths,
        "sim_returns_used": rets,
    }


def _compute_engine_metrics(
    sim_out: dict[str, np.ndarray],
    weights: np.ndarray,
    asset_keys: list[str],
    asset_labels: list[str],
    total_cash_contributed: float,
    currency: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    round_dec = 0 if currency == "IDR" else 2
    wealth_paths = sim_out["wealth_paths"]
    twr_paths = sim_out["twr_paths"]
    port_rets = sim_out["port_ret_paths"]
    asset_rets = sim_out["sim_returns_used"]

    final_w = wealth_paths[:, -1]
    p10_w, p50_w, p90_w = np.percentile(final_w, [10.0, 50.0, 90.0])
    var95_w = float(np.percentile(final_w, 5.0))
    tail_w = final_w[final_w <= var95_w]
    cvar95_w = float(tail_w.mean()) if len(tail_w) > 0 else var95_w
    mean_w = float(np.mean(final_w))
    prob_below = float((final_w < total_cash_contributed).mean() * 100.0)

    peaks = np.maximum.accumulate(twr_paths, axis=1)
    mdds = np.min(twr_paths / np.maximum(peaks, 1e-9) - 1.0, axis=1) * 100.0
    med_mdd = float(np.median(mdds))
    q5_dd = float(np.percentile(mdds, 5.0))
    tail_dd = mdds[mdds <= q5_dd]
    cvar95_mdd = min(med_mdd, float(tail_dd.mean()) if len(tail_dd) > 0 else q5_dd)

    # Asset-level Tail Risk Contribution across worst 5% simulated months (Euler CVaR)
    flat_port = port_rets.ravel()
    flat_assets = asset_rets.reshape(-1, len(weights))
    q5_m = float(np.percentile(flat_port, 5.0))
    tail_mask = flat_port <= q5_m
    if not np.any(tail_mask):
        tail_mask = flat_port <= float(flat_port.min())

    tail_port_mean = float(flat_port[tail_mask].mean())
    comp = weights * flat_assets[tail_mask].mean(axis=0)
    comp_sum = float(comp.sum())
    if comp_sum < -1e-7:
        tail_shares = (comp / comp_sum) * 100.0
    else:
        tail_shares = weights * 100.0

    metrics = {
        "total_cash_contributed": round(float(total_cash_contributed), round_dec),
        "median_final_wealth": round(float(p50_w), round_dec),
        "expected_final_wealth": round(mean_w, round_dec),
        "p10_final_wealth": round(float(p10_w), round_dec),
        "p90_final_wealth": round(float(p90_w), round_dec),
        "var_95_terminal_wealth": round(var95_w, round_dec),
        "cvar_95_terminal_wealth": round(cvar95_w, round_dec),
        "prob_below_cash_pct": round(prob_below, 1),
        "median_max_drawdown_pct": round(med_mdd, 2),
        "cvar_95_max_drawdown_pct": round(cvar95_mdd, 2),
        "worst_5pct_month_avg_pct": round(tail_port_mean * 100.0, 2),
    }

    tail_rows = [
        {
            "key": asset_keys[i],
            "label": asset_labels[i],
            "weight_pct": round(float(weights[i] * 100.0), 1),
            "tail_risk_share_pct": round(float(tail_shares[i]), 1),
        }
        for i in range(len(asset_keys))
    ]
    return metrics, tail_rows


def run_wind_tunnel(
    returns_df: pd.DataFrame,
    weights_map: dict[str, float],
    labels_map: dict[str, str] | None = None,
    currency: str = "IDR",
    initial_lump_sum: float = 380_000_000.0,
    monthly_top_up: float = 15_000_000.0,
    horizon_years: int = 10,
    n_paths: int = 5000,
    block_size_months: int = 6,
    annual_rebalance: bool = True,
    rebalance_band_pct: float = 5.0,
    inject_shock: bool = False,
    shock_year: int = 8,
    shock_drop_pct: float = -20.0,
    seed: int = 42,
    return_haircuts_annual_pct: dict[str, float] | None = None,
    antam_exit_spread_pct: float = 0.0,
) -> dict[str, Any]:
    """Run Moving Block Bootstrap vs. GARCH Student-t Wind Tunnel side-by-side."""
    df_clean = returns_df.dropna().copy()
    if return_haircuts_annual_pct:
        for col_k, hc_pct in return_haircuts_annual_pct.items():
            if col_k in df_clean.columns and hc_pct:
                df_clean[col_k] = df_clean[col_k] + (float(hc_pct) / 100.0) / 12.0
    cols = list(df_clean.columns)
    labels = [(labels_map or {}).get(c, c) for c in cols]

    raw_w = np.array([max(0.0, float(weights_map.get(c, 0.0))) for c in cols], dtype=float)
    w_sum = float(raw_w.sum())
    w_vec = (raw_w / w_sum) if w_sum > 1e-12 else np.full(len(cols), 1.0 / max(1, len(cols)), dtype=float)

    n_months = int(horizon_years) * 12
    total_cash_in = float(initial_lump_sum) + float(monthly_top_up) * n_months
    band = (float(rebalance_band_pct) / 100.0) if annual_rebalance else None
    eff_shock_yr = int(shock_year) if inject_shock else None
    risky_mask = np.array([_is_risky_ticker(c) for c in cols], dtype=bool)

    sim_bb = engine_block_bootstrap(df_clean, n_months=n_months, n_paths=n_paths, block_size=block_size_months, seed=seed)
    sim_ga, garch_fit = engine_garch_student_t(df_clean, n_months=n_months, n_paths=n_paths, seed=seed + 1)

    dca_bb = simulate_dca_portfolio(
        sim_bb,
        w_vec,
        initial_lump_sum=initial_lump_sum,
        monthly_top_up=monthly_top_up,
        annual_rebal_band=band,
        shock_year=eff_shock_yr,
        shock_drop_pct=shock_drop_pct,
        risky_mask=risky_mask,
    )
    dca_ga = simulate_dca_portfolio(
        sim_ga,
        w_vec,
        initial_lump_sum=initial_lump_sum,
        monthly_top_up=monthly_top_up,
        annual_rebal_band=band,
        shock_year=eff_shock_yr,
        shock_drop_pct=shock_drop_pct,
        risky_mask=risky_mask,
    )

    bb_metrics, bb_tail = _compute_engine_metrics(dca_bb, w_vec, cols, labels, total_cash_in, currency)
    ga_metrics, ga_tail = _compute_engine_metrics(dca_ga, w_vec, cols, labels, total_cash_in, currency)

    # Shared Histogram Bins across both engines (trimmed softly to [P0.5, P99.5] for crisp visuals)
    round_dec = 0 if currency == "IDR" else 2
    fw_bb = dca_bb["wealth_paths"][:, -1]
    fw_ga = dca_ga["wealth_paths"][:, -1]
    combined = np.concatenate([fw_bb, fw_ga])
    lo_edge = float(min(total_cash_in * 0.9, np.percentile(combined, 0.5)))
    hi_edge = float(max(total_cash_in * 1.1, np.percentile(combined, 99.5)))
    if hi_edge <= lo_edge:
        hi_edge = lo_edge + 1.0
    n_bins = 28
    bin_edges = np.linspace(lo_edge, hi_edge, n_bins + 1)
    # Put outliers cleanly inside outer edge bins so counts always sum strictly to n_paths
    cnt_bb, _ = np.histogram(np.clip(fw_bb, lo_edge, hi_edge), bins=bin_edges)
    cnt_ga, _ = np.histogram(np.clip(fw_ga, lo_edge, hi_edge), bins=bin_edges)
    bin_centers = 0.5 * (bin_edges[:-1] + bin_edges[1:])

    # Yearly Fan Chart Series (Year 0 .. Year N) for BOTH engines
    yr_indices = [y * 12 for y in range(int(horizon_years) + 1)]
    years_lbl = ["Start" if y == 0 else f"Yr {y}" for y in range(int(horizon_years) + 1)]
    cash_line = [round(float(initial_lump_sum + monthly_top_up * (y * 12)), round_dec) for y in range(int(horizon_years) + 1)]

    def _extract_fan(paths: np.ndarray) -> dict[str, list[float]]:
        sub = paths[:, yr_indices]
        q10 = np.percentile(sub, 10.0, axis=0)
        q50 = np.percentile(sub, 50.0, axis=0)
        q90 = np.percentile(sub, 90.0, axis=0)
        return {
            "p10": [round(float(x), round_dec) for x in q10],
            "p50": [round(float(x), round_dec) for x in q50],
            "p90": [round(float(x), round_dec) for x in q90],
        }

    # Combine Asset Tail Risk Attribution side-by-side
    ga_by_k = {item["key"]: item for item in ga_tail}
    tail_rows = []
    for i, item in enumerate(bb_tail):
        k = item["key"]
        tail_rows.append(
            {
                "key": k,
                "label": item["label"],
                "weight_pct": item["weight_pct"],
                "bb_tail_share_pct": item["tail_risk_share_pct"],
                "garch_tail_share_pct": ga_by_k[k]["tail_risk_share_pct"],
                "shocked_in_stress": bool(risky_mask[i]),
            }
        )

    # Concise Historical Baseline of actual input monthly returns
    r_hist = df_clean[cols].to_numpy(dtype=float) @ w_vec
    yrs_hist = len(r_hist) / 12.0
    twr_h = np.cumprod(1.0 + r_hist)
    hist_cagr = float((twr_h[-1] ** (1.0 / yrs_hist) - 1.0) * 100.0)
    hist_vol = float(np.std(r_hist, ddof=1) * np.sqrt(12.0) * 100.0)
    twr_one = np.insert(twr_h, 0, 1.0)
    hist_mdd = float((twr_one / np.maximum.accumulate(twr_one) - 1.0).min() * 100.0)
    k5_h = max(1, int(np.ceil(0.05 * len(r_hist))))
    hist_cvar = float(np.sort(r_hist)[:k5_h].mean() * 100.0)

    cvar_diff_mdd = abs(ga_metrics["cvar_95_max_drawdown_pct"]) - abs(bb_metrics["cvar_95_max_drawdown_pct"])
    if cvar_diff_mdd > 0.5:
        div_note = (
            f"GARCH Student-t projects {cvar_diff_mdd:.1f}% deeper worst-5% drawdowns than Block Bootstrap "
            f"({ga_metrics['cvar_95_max_drawdown_pct']}% vs. {bb_metrics['cvar_95_max_drawdown_pct']}%) "
            "because Student-t tail innovations (t-Copula) allow clustered volatility waves worse than the 2010–2026 sample."
        )
    else:
        div_note = (
            "Both engines largely agree on tail severity: real multi-month crash blocks in Block Bootstrap match "
            "the volatility clustering & Student-t fat tails simulated by GARCH(1,1) + t-Copula."
        )

    # Optional net walk-away exit calculation (e.g., Antam 9.5% buyback gap on gold slice)
    gold_w = float(w_vec[cols.index("gold_bars")]) if "gold_bars" in cols else 0.0
    net_exit_factor = max(0.5, 1.0 - gold_w * (max(0.0, float(antam_exit_spread_pct)) / 100.0))
    for eng_m in (bb_metrics, ga_metrics):
        if initial_lump_sum > 0 and monthly_top_up == 0 and horizon_years > 0:
            eng_m["implied_lump_cagr_pct"] = round(
                float(((eng_m["median_final_wealth"] / initial_lump_sum) ** (1.0 / horizon_years) - 1.0) * 100.0), 2
            )
        if antam_exit_spread_pct > 0:
            eng_m["net_walk_away_median"] = round(float(eng_m["median_final_wealth"] * net_exit_factor), round_dec)
            eng_m["net_walk_away_cvar_95"] = round(float(eng_m["cvar_95_terminal_wealth"] * net_exit_factor), round_dec)

    return {
        "currency": currency,
        "horizon_years": int(horizon_years),
        "n_months": n_months,
        "n_paths": int(n_paths),
        "block_size_months": int(block_size_months),
        "annual_rebalance": bool(annual_rebalance),
        "rebalance_band_pct": float(rebalance_band_pct),
        "inject_shock": bool(inject_shock),
        "shock_year": int(shock_year) if inject_shock else None,
        "shock_drop_pct": float(shock_drop_pct) if inject_shock else None,
        "return_haircuts_annual_pct": return_haircuts_annual_pct or {},
        "antam_exit_spread_pct": float(antam_exit_spread_pct),
        "total_cash_contributed": round(total_cash_in, round_dec),
        "block_bootstrap": bb_metrics,
        "garch_student_t": ga_metrics,
        "garch_fit": garch_fit,
        "histogram": {
            "bin_centers": [round(float(x), round_dec) for x in bin_centers],
            "bin_edges": [round(float(x), round_dec) for x in bin_edges],
            "bb_counts": [int(x) for x in cnt_bb],
            "garch_counts": [int(x) for x in cnt_ga],
        },
        "fan_chart": {
            "years": years_lbl,
            "cash_in": cash_line,
            "block_bootstrap": _extract_fan(dca_bb["wealth_paths"]),
            "garch_student_t": _extract_fan(dca_ga["wealth_paths"]),
        },
        "tail_risk_attribution": tail_rows,
        "historical_baseline": {
            "start_date": str(df_clean.index[0].date()),
            "end_date": str(df_clean.index[-1].date()),
            "months": int(len(r_hist)),
            "years": round(yrs_hist, 1),
            "cagr_pct": round(hist_cagr, 2),
            "ann_vol_pct": round(hist_vol, 2),
            "max_drawdown_pct": round(hist_mdd, 2),
            "cvar_95_monthly_pct": round(hist_cvar, 2),
        },
        "divergence_note": div_note,
    }


def build_custom_returns_frame(
    ret_idr: pd.DataFrame,
    ret_sgd: pd.DataFrame,
    currency: str = "IDR",
    fx_sgd_weight: float = 0.50,
    fx_sgd_rate_pct: float = 0.25,
    fx_usd_rate_pct: float = 2.50,
    idr_cash_rate_pct: float = 3.00,
    deposit_tax_pct: float = 20.0,
    use_market_fx_yield: bool = False,
    idx_mode: str = "jkse",
    idx_tickers: list[str] | None = None,
    us_ticker: str | None = "SPY",
    cache_dir: Path | None = None,
    fx_weights: dict[str, float] | None = None,
    daily_idr: pd.DataFrame | None = None,
    sleeve_asset_weights: dict[str, dict[str, float]] | None = None,
) -> pd.DataFrame:
    """Build sleeve monthly returns DataFrame with exact bank FX/IDR TD rates, live multi-FX weights & optional US ETF."""
    src = ret_sgd if currency.upper() == "SGD" else ret_idr
    is_sgd_anchor = currency.upper() == "SGD"
    tax_mult = max(0.0, 1.0 - float(deposit_tax_pct) / 100.0)

    # Resolve multi-currency FX weights (defaulting to SGD/USD split when fx_weights is empty)
    if fx_weights:
        raw_fx = {str(k).strip().lower(): max(0.0, float(v)) for k, v in fx_weights.items() if float(v) > 0}
    else:
        raw_fx = {}
    if not raw_fx:
        s_w = min(1.0, max(0.0, float(fx_sgd_weight)))
        raw_fx = {k: v for k, v in (("sgd", s_w), ("usd", 1.0 - s_w)) if v > 0}

    sgd_m = (1.0 + max(0.0, float(fx_sgd_rate_pct)) * tax_mult / 100.0) ** (1.0 / 12.0) - 1.0
    usd_m = (1.0 + max(0.0, float(fx_usd_rate_pct)) * tax_mult / 100.0) ** (1.0 / 12.0) - 1.0

    fx_parts: list[tuple[float, pd.Series]] = []
    for cur, w_val in raw_fx.items():
        if cur == "sgd":
            if use_market_fx_yield and "sgd_yield_idr" in src.columns:
                fx_parts.append((w_val, src["sgd_yield_idr"].reindex(src.index).fillna(0.0)))
            else:
                sgd_cash = src["sgd_cash_idr"].reindex(src.index).fillna(0.0) if "sgd_cash_idr" in src.columns else pd.Series(0.0, index=src.index)
                fx_parts.append((w_val, (1.0 + sgd_cash) * (1.0 + sgd_m) - 1.0))
        elif cur == "usd":
            if use_market_fx_yield and "usd_yield_idr" in src.columns:
                fx_parts.append((w_val, src["usd_yield_idr"].reindex(src.index).fillna(0.0)))
            else:
                usd_cash = src["usd_cash_idr"].reindex(src.index).fillna(0.0) if "usd_cash_idr" in src.columns else pd.Series(0.0, index=src.index)
                fx_parts.append((w_val, (1.0 + usd_cash) * (1.0 + usd_m) - 1.0))
        elif daily_idr is not None and f"{cur}idr" in daily_idr.columns:
            ser_d = pd.to_numeric(daily_idr[f"{cur}idr"], errors="coerce").ffill()
            if is_sgd_anchor and "sgdidr" in daily_idr.columns:
                sgd_d = pd.to_numeric(daily_idr["sgdidr"], errors="coerce").ffill().replace(0.0, float("nan"))
                ser_d = ser_d / sgd_d
            ser_m = ser_d.resample("ME").last().pct_change().reindex(src.index).fillna(0.0)
            fx_parts.append((w_val, ser_m))

    if fx_parts:
        w_tot = sum(w for w, _ in fx_parts) or 1.0
        fx_ser = pd.Series(0.0, index=src.index)
        for w_val, ser in fx_parts:
            fx_ser = fx_ser + (w_val / w_tot) * ser
    else:
        fx_ser = pd.Series(0.0, index=src.index)

    # IDR bank cash / time deposit (taxed at deposit_tax_pct); converted to SGD when anchored in SGD
    idr_m = (1.0 + max(0.0, float(idr_cash_rate_pct)) * tax_mult / 100.0) ** (1.0 / 12.0) - 1.0
    if currency.upper() == "SGD" and "sgd_cash_idr" in ret_idr.columns:
        sgdidr_ret = ret_idr["sgd_cash_idr"].reindex(src.index).fillna(0.0)
        cash_idr_ser = (1.0 + idr_m) / (1.0 + sgdidr_ret).clip(lower=1e-6) - 1.0
    else:
        cash_idr_ser = pd.Series(idr_m, index=src.index)

    if idx_tickers:
        norm_t = [t.strip().upper() if "." in t or t.startswith("^") else f"{t.strip().upper()}.JK" for t in idx_tickers if str(t).strip()]
        eq_parts: list[pd.Series] = []
        for t in norm_t:
            if t in src.columns and src[t].dropna().shape[0] >= 12:
                eq_parts.append(src[t].reindex(src.index))
            elif daily_idr is not None and t in daily_idr.columns:
                sd = pd.to_numeric(daily_idr[t], errors="coerce").ffill()
                if is_sgd_anchor and "sgdidr" in daily_idr.columns:
                    sg_d = pd.to_numeric(daily_idr["sgdidr"], errors="coerce").ffill().replace(0.0, float("nan"))
                    sd = sd / sg_d
                sm = sd.resample("ME").last().pct_change().dropna()
                if len(sm) >= 12:
                    eq_parts.append(sm.reindex(src.index))
        if eq_parts:
            eq_ser = pd.concat(eq_parts, axis=1).mean(axis=1).combine_first(src["idx_jkse"])
        else:
            eq_ser = src["idx_jkse"]
    elif idx_mode == "jkse_div":
        eq_ser = src["idx_jkse"] + (0.03 / 12.0)
    elif idx_mode == "bank_consumer":
        banks = [c for c in ("BBCA.JK", "BMRI.JK", "BBRI.JK") if c in src.columns]
        cons = [c for c in ("ICBP.JK", "MYOR.JK", "AMRT.JK") if c in src.columns]
        if banks and cons:
            eq_ser = 0.50 * src[banks].mean(axis=1) + 0.50 * src[cons].mean(axis=1)
        else:
            eq_ser = src.get("idx_quality_basket", src["idx_jkse"])
    else:
        # Broad market index default — never restrict IDX stocks to specific sectors
        eq_ser = src["idx_jkse"]

    def _blend_sleeve_monthly(sl_key: str, fallback: pd.Series, min_months: int = 24) -> pd.Series:
        amap = (sleeve_asset_weights or {}).get(sl_key) or {}
        if not amap:
            return fallback
        parts: list[tuple[float, pd.Series]] = []
        for col, cw in amap.items():
            if float(cw) <= 0:
                continue
            ser: pd.Series | None = None
            if col in src.columns and src[col].dropna().shape[0] >= min_months:
                ser = src[col]
            elif daily_idr is not None and col in daily_idr.columns:
                sd = pd.to_numeric(daily_idr[col], errors="coerce").ffill()
                if is_sgd_anchor and "sgdidr" in daily_idr.columns:
                    sg_d = pd.to_numeric(daily_idr["sgdidr"], errors="coerce").ffill().replace(0.0, float("nan"))
                    sd = sd / sg_d
                sm = sd.resample("ME").last().pct_change().dropna()
                if len(sm) >= min_months:
                    ser = sm
            if ser is not None:
                parts.append((float(cw), ser.reindex(src.index).fillna(0.0)))
        if not parts:
            return fallback
        wt = sum(w for w, _ in parts) or 1.0
        bl = pd.Series(0.0, index=src.index)
        for w, ser in parts:
            bl = bl + (w / wt) * ser
        return bl

    rdpu_ser = _blend_sleeve_monthly("rdpu", src["rdpu_rd205"])
    rdpt_ser = _blend_sleeve_monthly("corp_rdpt", src["rdpt_corp_rd1763"])
    gov_fallback = src["rdpt_sbn_rd13"] if "rdpt_sbn_rd13" in src.columns else src["rdpt_corp_rd1763"]
    gov_ser = _blend_sleeve_monthly("gov_bonds", gov_fallback)
    gold_ser = _blend_sleeve_monthly("gold_bars", src["gold_antam_idr"])

    out = pd.DataFrame(
        {
            "cash_idr": cash_idr_ser,
            "fx_reserve": fx_ser,
            "gold_bars": gold_ser,
            "rdpu": rdpu_ser,
            "corp_rdpt": rdpt_ser,
            "gov_bonds": gov_ser,
            "idx_equity": eq_ser,
        },
        index=src.index,
    )

    if us_ticker:
        sym = us_ticker.strip().upper()
        us_usd_ser: pd.Series | None = None
        if cache_dir is not None:
            wt_dir = Path(cache_dir) / "wind_tunnel"
            if wt_dir.exists():
                for fp in sorted(wt_dir.glob("yf_monthly_*.csv")):
                    try:
                        tmp = pd.read_csv(fp, index_col="date", parse_dates=True)
                        if sym in tmp.columns and len(tmp[sym].dropna()) >= 60:
                            us_usd_ser = tmp[sym]
                            break
                    except Exception:
                        continue
        if us_usd_ser is None:
            try:
                us_df = fetch_yfinance_monthly_returns([sym], start_date="2009-12-01", cache_dir=(Path(cache_dir) / "wind_tunnel") if cache_dir else None)
                us_usd_ser = us_df[sym]
            except Exception:
                us_usd_ser = None
        if us_usd_ser is not None and "usd_cash_idr" in src.columns:
            aligned_us = us_usd_ser.reindex(src.index)
            out["us_equity"] = (1.0 + aligned_us) * (1.0 + src["usd_cash_idr"]) - 1.0

    return out.dropna()


def run_multi_horizon_forecast(
    returns_df: pd.DataFrame,
    weights_map: dict[str, float],
    labels_map: dict[str, str] | None = None,
    currency: str = "IDR",
    initial_lump_sum: float = 550_000_000.0,
    monthly_top_up: float = 0.0,
    horizons: tuple[int, ...] = (1, 3, 5, 10),
    n_paths: int = 3000,
    return_haircuts_annual_pct: dict[str, float] | None = None,
    antam_exit_spread_pct: float = 0.0,
    seed: int = 42,
) -> dict[str, Any]:
    """Run Wind Tunnel across multiple horizons (e.g. 1Y, 3Y, 5Y, 10Y) cleanly in one call."""
    results: dict[str, Any] = {}
    full_longest: dict[str, Any] | None = None
    max_h = max(horizons)
    for h in horizons:
        res = run_wind_tunnel(
            returns_df=returns_df,
            weights_map=weights_map,
            labels_map=labels_map,
            currency=currency,
            initial_lump_sum=initial_lump_sum,
            monthly_top_up=monthly_top_up,
            horizon_years=int(h),
            n_paths=n_paths,
            return_haircuts_annual_pct=return_haircuts_annual_pct,
            antam_exit_spread_pct=antam_exit_spread_pct,
            seed=seed,
        )
        results[f"{h}Y"] = {
            "total_cash_contributed": res["total_cash_contributed"],
            "block_bootstrap": res["block_bootstrap"],
            "garch_student_t": res["garch_student_t"],
        }
        if h == max_h:
            full_longest = res
    return {
        "currency": currency,
        "horizons": results,
        "longest_horizon": f"{max_h}Y",
        "fan_chart": full_longest["fan_chart"] if full_longest else None,
        "histogram": full_longest["histogram"] if full_longest else None,
        "tail_risk_attribution": full_longest["tail_risk_attribution"] if full_longest else [],
        "historical_baseline": full_longest["historical_baseline"] if full_longest else {},
    }
