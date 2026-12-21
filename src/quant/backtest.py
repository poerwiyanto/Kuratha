"""Unified historical backtest, severe crisis stress tests (1998 AFC & 2008 GFC), and correlation analysis."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from src.quant.wind_tunnel import simulate_dca_portfolio

HISTORICAL_REGIMES_2010_2026: list[tuple[str, str, str, str]] = [
    ("crisis", "2013 Taper Tantrum & IDR Selloff", "2013-05-01", "2013-12-31"),
    ("crisis", "2015 China Deval & Commodity Bust", "2015-04-01", "2015-09-30"),
    ("crisis", "2018 Fed Tightening & EM Rout", "2018-02-01", "2018-10-31"),
    ("crisis", "2020 COVID-19 Crash", "2020-01-01", "2020-03-31"),
    ("crisis", "2022 Global Rate-Hike Shock", "2022-01-01", "2022-12-31"),
    ("crisis", "2024-2025 IDR/IDX Pullback & Tariff Shock", "2024-09-01", "2025-04-30"),
    ("crisis", "2026 IDX Equity Crash & Rupiah Pressure", "2026-01-01", "2026-12-31"),
    ("bull", "2010-2013 Post-GFC Indonesia Boom", "2010-02-01", "2013-04-30"),
    ("bull", "2016-2018 Tax Amnesty & EM Rally", "2015-10-01", "2018-01-31"),
    ("bull", "2020-2022 Post-COVID Rebound", "2020-04-01", "2022-04-30"),
    ("bull", "2023-2025 Gold & IDX Bull", "2023-01-01", "2025-12-31"),
]


def _normalize_weights(cols: list[str], weights_map: dict[str, float]) -> np.ndarray:
    raw = np.array([max(0.0, float(weights_map.get(c, 0.0))) for c in cols], dtype=float)
    s = float(raw.sum())
    return (raw / s) if s > 1e-12 else np.full(len(cols), 1.0 / max(1, len(cols)), dtype=float)


def _compute_series_stats(
    pr: pd.Series,
    twr: pd.Series,
    start_amount: float,
    final_wealth: float,
    total_cash_in: float,
    currency: str,
) -> dict[str, Any]:
    round_dec = 0 if currency == "IDR" else 2
    yrs = len(pr) / 12.0
    peaks = twr.cummax().clip(lower=1.0)
    dd = (twr / peaks - 1.0) * 100.0
    trough_dt = dd.idxmin()
    peak_slice = twr.loc[:trough_dt]
    peak_dt = peak_slice.idxmax() if not peak_slice.empty else trough_dt
    cagr = float((twr.iloc[-1] ** (1.0 / max(yrs, 1e-6)) - 1.0) * 100.0)
    vol = float(pr.std(ddof=1) * np.sqrt(12.0) * 100.0) if len(pr) > 1 else 0.0
    worst_1m_dt = pr.idxmin()
    uw = dd[dd < -1e-9]

    intra_dds = []
    for _, grp in pr.groupby(pr.index.year):
        c = np.insert(np.cumprod(1.0 + grp.to_numpy()), 0, 1.0)
        intra_dds.append(float(np.min(c / np.maximum.accumulate(c) - 1.0) * 100.0))

    max_streak, cur_streak = 0, 0
    for v in dd:
        cur_streak = cur_streak + 1 if v < -1e-9 else 0
        max_streak = max(max_streak, cur_streak)

    yr_ret = ((1.0 + pr).groupby(pr.index.year).prod() - 1.0) * 100.0
    rolling: dict[str, dict[str, Any]] = {}
    for y in (1, 3, 5, 10):
        m = y * 12
        if len(twr) > m:
            r = (twr / twr.shift(m) - 1.0).dropna()
            c_yr = ((1.0 + r) ** (1.0 / y) - 1.0) * 100.0
            rolling[f"{y}Y"] = {
                "windows": int(len(r)),
                "pct_positive": round(float((r > 0).mean() * 100.0), 1),
                "worst_total_pct": round(float(r.min() * 100.0), 1),
                "median_total_pct": round(float(r.median() * 100.0), 1),
                "best_total_pct": round(float(r.max() * 100.0), 1),
                "worst_cagr_pct": round(float(c_yr.min()), 2),
                "median_cagr_pct": round(float(c_yr.median()), 2),
                "best_cagr_pct": round(float(c_yr.max()), 2),
            }

    return {
        "currency": currency,
        "start_date": str(pr.index[0].date()),
        "end_date": str(pr.index[-1].date()),
        "months": int(len(pr)),
        "years": round(yrs, 1),
        "total_cash_contributed": round(float(total_cash_in), round_dec),
        "final_wealth": round(float(final_wealth), round_dec),
        "multiple_on_lump_twr": round(float(twr.iloc[-1]), 2),
        "cagr_pct": round(cagr, 2),
        "ann_vol_pct": round(vol, 2),
        "max_monthly_dd_pct": round(float(dd.min()), 2),
        "max_dd_peak_date": peak_dt.strftime("%Y-%m"),
        "max_dd_trough_date": trough_dt.strftime("%Y-%m"),
        "worst_1m_pct": round(float(pr.min() * 100.0), 2),
        "worst_1m_date": worst_1m_dt.strftime("%Y-%m"),
        "avg_dd_all_months_pct": round(float(dd.mean()), 2),
        "avg_dd_underwater_pct": round(float(uw.mean()), 2) if len(uw) else 0.0,
        "pct_months_underwater": round(float(len(uw) / max(len(dd), 1) * 100.0), 1),
        "avg_intra_year_dd_pct": round(float(np.mean(intra_dds)), 2) if intra_dds else 0.0,
        "longest_underwater_months": int(max_streak),
        "red_years": int((yr_ret < 0).sum()),
        "total_years": int(len(yr_ret)),
        "yearly_returns_pct": {str(int(k)): round(float(v), 2) for k, v in yr_ret.items()},
        "rolling_windows": rolling,
    }


def run_historical_backtest(
    returns_idr: pd.DataFrame,
    returns_sgd: pd.DataFrame,
    weights_map: dict[str, float],
    start_amount_idr: float = 550_000_000.0,
    monthly_top_up_idr: float = 0.0,
    annual_rebal_band_pct: float | None = 5.0,
) -> dict[str, Any]:
    """Run full 2010-2026 historical backtest in both IDR and SGD with yearly, rolling & regime breakdowns."""
    cols = [c for c in weights_map.keys() if c in returns_idr.columns and weights_map.get(c, 0.0) > 0]
    if not cols:
        cols = list(returns_idr.columns)
    df_id = returns_idr[cols].dropna().copy()
    df_sg = returns_sgd[cols].reindex(df_id.index).dropna().copy()
    common_idx = df_id.index.intersection(df_sg.index)
    df_id = df_id.loc[common_idx]
    df_sg = df_sg.loc[common_idx]

    w_vec = _normalize_weights(cols, weights_map)
    band = (float(annual_rebal_band_pct) / 100.0) if annual_rebal_band_pct is not None else None

    out_id = simulate_dca_portfolio(
        df_id.to_numpy()[None, :, :],
        w_vec,
        initial_lump_sum=start_amount_idr,
        monthly_top_up=monthly_top_up_idr,
        annual_rebal_band=band,
    )
    out_sg = simulate_dca_portfolio(
        df_sg.to_numpy()[None, :, :],
        w_vec,
        initial_lump_sum=100.0,
        monthly_top_up=0.0,
        annual_rebal_band=band,
    )

    pr_id = pd.Series(out_id["port_ret_paths"][0], index=common_idx)
    twr_id = pd.Series(out_id["twr_paths"][0][1:], index=common_idx)
    pr_sg = pd.Series(out_sg["port_ret_paths"][0], index=common_idx)
    twr_sg = pd.Series(out_sg["twr_paths"][0][1:], index=common_idx)

    total_cash_id = start_amount_idr + monthly_top_up_idr * len(common_idx)
    stats_id = _compute_series_stats(pr_id, twr_id, start_amount_idr, float(out_id["wealth_paths"][0, -1]), total_cash_id, "IDR")
    stats_sg = _compute_series_stats(pr_sg, twr_sg, 100.0, float(out_sg["wealth_paths"][0, -1]), 100.0, "SGD")

    # Regime breakdown (crises + bull markets)
    regimes_out = []
    for kind, title, s_dt, e_dt in HISTORICAL_REGIMES_2010_2026:
        sub_id = pr_id.loc[s_dt:e_dt]
        sub_sg = pr_sg.loc[s_dt:e_dt]
        if sub_id.empty:
            continue
        c_id = np.insert(np.cumprod(1.0 + sub_id.to_numpy()), 0, 1.0)
        c_sg = np.insert(np.cumprod(1.0 + sub_sg.to_numpy()), 0, 1.0)
        regimes_out.append(
            {
                "type": kind,
                "name": title,
                "start": sub_id.index[0].strftime("%Y-%m"),
                "end": sub_id.index[-1].strftime("%Y-%m"),
                "months": int(len(sub_id)),
                "idr_return_pct": round(float((c_id[-1] - 1.0) * 100.0), 2),
                "idr_max_dd_pct": round(float(np.min(c_id / np.maximum.accumulate(c_id) - 1.0) * 100.0), 2),
                "sgd_return_pct": round(float((c_sg[-1] - 1.0) * 100.0), 2),
                "sgd_max_dd_pct": round(float(np.min(c_sg / np.maximum.accumulate(c_sg) - 1.0) * 100.0), 2),
            }
        )

    dd_id = (twr_id / twr_id.cummax().clip(lower=1.0) - 1.0) * 100.0
    dd_sg = (twr_sg / twr_sg.cummax().clip(lower=1.0) - 1.0) * 100.0
    wealth_series_id = [round(float(x), 0) for x in out_id["wealth_paths"][0][1:]]
    wealth_series_sg = [round(float(x), 2) for x in out_sg["wealth_paths"][0][1:]]

    return {
        "weights_used": {c: round(float(w_vec[i] * 100.0), 1) for i, c in enumerate(cols)},
        "idr": stats_id,
        "sgd": stats_sg,
        "regimes": regimes_out,
        "chart": {
            "dates": [d.strftime("%Y-%m") for d in common_idx],
            "wealth_idr": wealth_series_id,
            "drawdown_idr_pct": [round(float(x), 2) for x in dd_id],
            "wealth_sgd": wealth_series_sg,
            "drawdown_sgd_pct": [round(float(x), 2) for x in dd_sg],
        },
    }


def run_severe_crisis_stress(
    crisis_df: pd.DataFrame,
    weights_map: dict[str, float],
    fx_sgd_weight: float = 0.50,
    rdpt_shock_2008: float = -0.12,
    rdpt_shock_1998: float = -0.50,
) -> dict[str, Any]:
    """Run real-data 1998 Asian Financial Crisis & 2008 Global Financial Crisis stress tests."""
    df = crisis_df.sort_index()
    usdidr = df["usdidr"]
    sgdidr = df["sgdidr"]
    id_rate = df["id_rate"]
    us_3m = df["us_3m"]
    id_cpi = df["id_cpi"]

    keys = ["cash_idr", "fx_reserve", "gold_bars", "rdpu", "corp_rdpt", "gov_bonds", "idx_equity", "us_equity"]
    w_vec = _normalize_weights(keys, weights_map)
    s_w = min(1.0, max(0.0, float(fx_sgd_weight)))
    u_w = 1.0 - s_w

    def _eval_window(ret_df: pd.DataFrame, rebal: bool) -> dict[str, Any]:
        sg_r = sgdidr.pct_change().reindex(ret_df.index).fillna(0.0)
        cpi_r = id_cpi.pct_change().reindex(ret_df.index).fillna(0.0)
        val = w_vec.copy()
        ic, rc, sc = [1.0], [1.0], [1.0]
        for i in range(len(ret_df)):
            val = val * (1.0 + ret_df.iloc[i].to_numpy())
            tot = float(val.sum())
            pr = tot / max(ic[-1], 1e-12) - 1.0
            ic.append(tot)
            rc.append(rc[-1] * (1.0 + pr) / (1.0 + float(cpi_r.iloc[i])))
            sc.append(sc[-1] * (1.0 + pr) / (1.0 + float(sg_r.iloc[i])))
            if rebal and (i + 1) % 12 == 0 and np.max(np.abs(val / max(tot, 1e-12) - w_vec)) > 0.05:
                val = tot * w_vec

        def _st(c_list: list[float]) -> tuple[float, float]:
            arr = np.array(c_list)
            return round(float((arr[-1] - 1.0) * 100.0), 1), round(float(np.min(arr / np.maximum.accumulate(arr) - 1.0) * 100.0), 1)

        it, idd = _st(ic)
        rt, rdd = _st(rc)
        st, sdd = _st(sc)
        return {
            "idr_return_pct": it,
            "idr_max_dd_pct": idd,
            "real_cpi_idr_return_pct": rt,
            "real_cpi_idr_max_dd_pct": rdd,
            "sgd_return_pct": st,
            "sgd_max_dd_pct": sdd,
        }

    # --- 2008 GFC (Jan 2008 - Dec 2009) ---
    idx08 = pd.date_range("2008-01-31", "2009-12-31", freq="ME")
    usd_r08 = usdidr.pct_change().reindex(idx08).fillna(0.0)
    sgd_r08 = sgdidr.pct_change().reindex(idx08).fillna(0.0)
    us_y08 = (1.0 + us_3m.reindex(idx08).ffill().fillna(1.5) / 100.0) ** (1.0 / 12.0) - 1.0
    sg_y08 = (1.0 + us_3m.reindex(idx08).ffill().fillna(1.5) * 0.6 / 100.0) ** (1.0 / 12.0) - 1.0
    fx08 = s_w * ((1.0 + sgd_r08) * (1.0 + sg_y08) - 1.0) + u_w * ((1.0 + usd_r08) * (1.0 + us_y08) - 1.0)
    gold08 = (1.0 + df["GC=F"].pct_change().reindex(idx08).fillna(0.0)) * (1.0 + usd_r08) - 1.0
    rdpu08 = (1.0 + (id_rate.reindex(idx08).ffill().fillna(8.0) - 1.0) / 100.0) ** (1.0 / 12.0) - 1.0
    dr08 = id_rate.diff().reindex(idx08).fillna(0.0) / 100.0
    sh08 = pd.Series(0.0, index=idx08)
    scale08 = float(rdpt_shock_2008) / -0.12 if abs(rdpt_shock_2008) > 0 else 0.0
    sh08.loc["2008-09-30"] = -0.03 * scale08
    sh08.loc["2008-10-31"] = -0.06 * scale08
    sh08.loc["2008-11-30"] = -0.03 * scale08
    sh08.loc["2009-04-30":"2009-09-30"] = 0.015 * scale08
    rdpt08 = ((1.0 + (id_rate.reindex(idx08).ffill().fillna(8.0) + 1.0) / 100.0) ** (1.0 / 12.0) - 1.0 - 2.5 * dr08 + sh08).clip(lower=-0.99)
    banks08 = df[["BBCA.JK", "BMRI.JK", "BBRI.JK"]].pct_change().reindex(idx08).mean(axis=1).fillna(0.0)
    cons08 = df[["INDF.JK", "MYOR.JK"]].pct_change().reindex(idx08).mean(axis=1).fillna(0.0)
    idx_bc08 = 0.50 * banks08 + 0.50 * cons08
    us08 = (1.0 + df["SPY"].pct_change().reindex(idx08).fillna(0.0)) * (1.0 + usd_r08) - 1.0
    df08 = pd.DataFrame(
        {"cash_idr": rdpu08, "fx_reserve": fx08, "gold_bars": gold08, "rdpu": rdpu08, "corp_rdpt": rdpt08, "gov_bonds": rdpu08, "idx_equity": idx_bc08, "us_equity": us08}
    )

    # --- 1998 Asian Financial Crisis (Jul 1997 - Jun 1999) ---
    idx98 = pd.date_range("1997-07-31", "1999-06-30", freq="ME")
    usd_r98 = usdidr.pct_change().reindex(idx98).fillna(0.0)
    sgd_r98 = sgdidr.pct_change().reindex(idx98).fillna(0.0)
    us_y98 = (1.0 + us_3m.reindex(idx98).ffill().fillna(5.0) / 100.0) ** (1.0 / 12.0) - 1.0
    sg_y98 = (1.0 + 0.04) ** (1.0 / 12.0) - 1.0
    fx98 = s_w * ((1.0 + sgd_r98) * (1.0 + sg_y98) - 1.0) + u_w * ((1.0 + usd_r98) * (1.0 + us_y98) - 1.0)
    gold98 = (1.0 - 0.011) * (1.0 + usd_r98) - 1.0  # LBMA USD gold slipped ~$340 -> ~$261 while USD/IDR surged
    rdpu98 = (1.0 + (id_rate.reindex(idx98).ffill().fillna(30.0) * 0.75) / 100.0) ** (1.0 / 12.0) - 1.0
    rdpt98 = rdpu98.copy()
    per_m_hit = float(rdpt_shock_1998) / 6.0
    for cm in ("1997-10-31", "1997-12-31", "1998-01-31", "1998-05-31", "1998-06-30", "1998-07-31"):
        if cm in rdpt98.index:
            rdpt98.loc[cm] = max(-0.99, rdpt98.loc[cm] + per_m_hit)
    eq98 = df["^JKSE"].pct_change().reindex(idx98).fillna(0.0)
    us98 = (1.0 + df["^GSPC"].pct_change().reindex(idx98).fillna(0.0)) * (1.0 + usd_r98) - 1.0
    df98 = pd.DataFrame(
        {"cash_idr": rdpu98, "fx_reserve": fx98, "gold_bars": gold98, "rdpu": rdpu98, "corp_rdpt": rdpt98, "gov_bonds": rdpu98, "idx_equity": eq98, "us_equity": us98}
    )

    cpi98 = float(((1.0 + id_cpi.pct_change().reindex(idx98).fillna(0.0)).prod() - 1.0) * 100.0)
    cpi08 = float(((1.0 + id_cpi.pct_change().reindex(idx08).fillna(0.0)).prod() - 1.0) * 100.0)

    return {
        "weights_used": {keys[i]: round(float(w_vec[i] * 100.0), 1) for i in range(len(keys))},
        "assumptions": {
            "fx_sgd_weight": round(s_w, 2),
            "rdpt_shock_2008_pct": round(float(rdpt_shock_2008 * 100.0), 1),
            "rdpt_shock_1998_pct": round(float(rdpt_shock_1998 * 100.0), 1),
            "cpi_inflation_1997_1999_pct": round(cpi98, 1),
            "cpi_inflation_2008_2009_pct": round(cpi08, 1),
        },
        "gfc_2008_crash_only": _eval_window(df08.loc[:"2009-02-28"], rebal=True),
        "gfc_2008_full_2y": _eval_window(df08, rebal=True),
        "afc_1998_buy_and_hold": _eval_window(df98, rebal=False),
        "afc_1998_annual_rebal": _eval_window(df98, rebal=True),
    }


def analyze_correlations_and_crash_behavior(
    returns_idr: pd.DataFrame,
    returns_sgd: pd.DataFrame,
    labels_map: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compute N×N monthly correlation matrices (IDR & SGD) + crash-month conditional returns."""
    df_id = returns_idr.dropna().copy()
    df_sg = returns_sgd[df_id.columns].reindex(df_id.index).dropna().copy()
    cols = list(df_id.columns)
    labels = {c: (labels_map or {}).get(c, c) for c in cols}

    corr_id = df_id.corr().fillna(0.0).round(2)
    corr_sg = df_sg.corr().fillna(0.0).round(2)

    crash_behavior: dict[str, Any] = {}
    for eq_col in ("idx_equity", "us_equity"):
        if eq_col in df_id.columns:
            q20 = float(df_id[eq_col].quantile(0.20))
            sub = df_id[df_id[eq_col] <= q20]
            crash_behavior[f"during_{eq_col}_worst_20pct"] = {
                "threshold_monthly_pct": round(q20 * 100.0, 2),
                "months": int(len(sub)),
                "avg_monthly_returns_pct": {c: round(float(sub[c].mean() * 100.0), 2) for c in cols},
            }

    return {
        "assets": cols,
        "labels": labels,
        "months": int(len(df_id)),
        "corr_idr": {r: {c: float(corr_id.loc[r, c]) for c in cols} for r in cols},
        "corr_sgd": {r: {c: float(corr_sg.loc[r, c]) for c in cols} for r in cols},
        "crash_month_behavior_idr": crash_behavior,
    }
