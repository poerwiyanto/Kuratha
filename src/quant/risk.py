"""Daily quantitative risk analytics: GARCH(1,1) Student-t volatility regime, Sortino, Drawdown, CVaR & Euler sleeve attribution."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd
from arch import arch_model

# Map portfolio sleeves to neutral broad daily fallback columns in daily_prices_{idr,sgd}.csv
SLEEVE_DAILY_PROXIES: dict[str, str] = {
    "fx_reserve": "fx_cash_blend_idr",
    "gold_bars": "gold_antam_idr",
    "rdpu": "rdpu_rd205",
    "corp_rdpt": "rdpt_corp_rd1763",
    "gov_bonds": "rdpt_sbn_rd13",
    "idx_equity": "idx_jkse",
    "us_equity": "SPY",
}

REGIME_LABELS: dict[str, str] = {
    "calm": "Calm",
    "normal": "Normal",
    "elevated": "Elevated",
    "storm": "Storm",
}


def _clean_float(val: float | None, decimals: int = 2) -> float | None:
    if val is None:
        return None
    f = float(val)
    if not math.isfinite(f):
        return None
    return round(f, decimals)


def _classify_regime(ratio: float) -> str:
    if ratio < 0.85:
        return "calm"
    if ratio < 1.20:
        return "normal"
    if ratio < 1.50:
        return "elevated"
    return "storm"


def _ewma_vol_now(r: np.ndarray, lam: float = 0.94) -> float:
    var_t = float(np.var(r, ddof=1)) if len(r) > 1 else 0.0
    for x in r:
        var_t = lam * var_t + (1.0 - lam) * (float(x) ** 2)
    return float(np.sqrt(max(var_t, 1e-12) * 252.0) * 100.0)


def fit_garch_regime(daily_returns: np.ndarray) -> dict[str, Any]:
    """Fit daily GARCH(1,1) with Student-t innovations and classify current volatility regime.

    Falls back gracefully to `"low_vol_cash"` for flat money-market funds and `"ewma"` if MLE fails.
    """
    arr = np.asarray(daily_returns, dtype=float)
    r = arr[np.isfinite(arr)]
    n = len(r)
    if n < 20:
        return {
            "model": "insufficient_data",
            "regime": "calm",
            "regime_label": "Short window",
            "vol_now_ann_pct": None,
            "vol_lr_ann_pct": None,
            "vol_ratio": None,
            "persistence": None,
            "nu": None,
            "alpha": None,
            "beta": None,
        }

    var_uncond = float(max(np.var(r, ddof=1), 1e-12))
    vol_lr_pct = float(np.sqrt(var_uncond * 252.0) * 100.0)

    # Smooth money-market / RDPU funds have negligible daily variance; GARCH is uninformative
    if vol_lr_pct < 1.5:
        return {
            "model": "low_vol_cash",
            "regime": "calm",
            "regime_label": "Low-vol cash",
            "vol_now_ann_pct": _clean_float(vol_lr_pct),
            "vol_lr_ann_pct": _clean_float(vol_lr_pct),
            "vol_ratio": 1.0,
            "persistence": None,
            "nu": None,
            "alpha": None,
            "beta": None,
        }

    if n < 60:
        vol_now_pct = _ewma_vol_now(r)
        ratio = vol_now_pct / max(vol_lr_pct, 1e-6)
        reg = _classify_regime(ratio)
        return {
            "model": "ewma",
            "regime": reg,
            "regime_label": REGIME_LABELS[reg],
            "vol_now_ann_pct": _clean_float(vol_now_pct),
            "vol_lr_ann_pct": _clean_float(vol_lr_pct),
            "vol_ratio": _clean_float(ratio),
            "persistence": None,
            "nu": None,
            "alpha": None,
            "beta": None,
        }

    try:
        # Cap fitting sample to latest 1,500 trading days (~6Y) for speed and regime relevance
        fit_r = r[-1500:] if len(r) > 1500 else r
        am = arch_model(fit_r * 100.0, mean="Constant", vol="GARCH", p=1, q=1, dist="t", rescale=True)
        res = am.fit(disp="off", show_warning=False)
        p = res.params
        alpha = float(p.get("alpha[1]", 0.06))
        beta = float(p.get("beta[1]", 0.88))
        nu = float(p.get("nu", 8.0))
        scale_fac = 100.0 * float(getattr(res, "scale", 1.0) or 1.0)
        cv_arr = np.asarray(res.conditional_volatility, dtype=float) / scale_fac
        last_cv = float(cv_arr[-1])
        last_e = float(fit_r[-1] - np.mean(fit_r))

        if not np.all(np.isfinite([alpha, beta, nu, last_cv])) or alpha < 0.0 or beta < 0.0:
            raise ValueError("Invalid GARCH parameters")

        pers = alpha + beta
        if pers >= 0.99:
            shrink = 0.98 / max(pers, 1e-6)
            alpha *= shrink
            beta *= shrink
            pers = alpha + beta

        lr_var_fit = float(max(np.var(fit_r, ddof=1), 1e-12))
        omega = max(1e-12, (1.0 - pers) * lr_var_fit)
        h_next = min(25.0 * lr_var_fit, max(1e-12, omega + alpha * (last_e ** 2) + beta * (last_cv ** 2)))
        vol_now_pct = float(np.sqrt(h_next * 252.0) * 100.0)
        vol_lr_fit_pct = float(np.sqrt(lr_var_fit * 252.0) * 100.0)
        ratio = vol_now_pct / max(vol_lr_fit_pct, 1e-6)
        reg = _classify_regime(ratio)
        return {
            "model": "garch_1_1_t",
            "regime": reg,
            "regime_label": REGIME_LABELS[reg],
            "vol_now_ann_pct": _clean_float(vol_now_pct),
            "vol_lr_ann_pct": _clean_float(vol_lr_fit_pct),
            "vol_ratio": _clean_float(ratio),
            "persistence": _clean_float(pers, 3),
            "nu": _clean_float(float(np.clip(nu, 2.5, 40.0)), 1),
            "alpha": _clean_float(alpha, 3),
            "beta": _clean_float(beta, 3),
        }
    except Exception:
        vol_now_pct = _ewma_vol_now(r)
        ratio = vol_now_pct / max(vol_lr_pct, 1e-6)
        reg = _classify_regime(ratio)
        return {
            "model": "ewma",
            "regime": reg,
            "regime_label": REGIME_LABELS[reg],
            "vol_now_ann_pct": _clean_float(vol_now_pct),
            "vol_lr_ann_pct": _clean_float(vol_lr_pct),
            "vol_ratio": _clean_float(ratio),
            "persistence": None,
            "nu": None,
            "alpha": None,
            "beta": None,
        }


def compute_series_risk_metrics(prices: pd.Series, ann_factor: int = 252) -> dict[str, Any]:
    """Compute Sortino, Volatility, Max/Current Drawdown, Worst 1D, 95% CVaR & GARCH regime for a price series."""
    clean = pd.to_numeric(prices, errors="coerce").dropna()
    clean = clean[clean > 0]
    if len(clean) < 2:
        return {
            "obs_days": int(len(clean)),
            "cagr_pct": None,
            "ann_vol_pct": 0.0,
            "sortino_ratio": None,
            "max_drawdown_pct": 0.0,
            "current_drawdown_pct": 0.0,
            "worst_1d_pct": 0.0,
            "cvar_95_daily_pct": 0.0,
            "garch": fit_garch_regime(np.array([], dtype=float)),
        }

    vals = clean.to_numpy(dtype=float)
    rets = clean.pct_change().dropna().to_numpy(dtype=float)
    n_ret = len(rets)

    peaks = np.maximum.accumulate(vals)
    dd = (vals / np.maximum(peaks, 1e-12) - 1.0) * 100.0
    max_dd = float(np.min(dd))
    cur_dd = float(dd[-1])

    ann_vol = float(np.std(rets, ddof=1) * np.sqrt(ann_factor)) if n_ret > 1 else 0.0
    mean_ann = float(np.mean(rets) * ann_factor)
    neg = np.minimum(rets, 0.0)
    down_dev = float(np.sqrt(np.mean(neg ** 2) * ann_factor))

    # Avoid absurdly extrapolated CAGR on tiny windows (< 60 trading days ~ 3M)
    cagr_pct: float | None = None
    if n_ret >= 60:
        cagr_pct = float((vals[-1] / vals[0]) ** (ann_factor / n_ret) - 1.0) * 100.0

    # Sortino requires meaningful downside deviation and at least ~20 trading days
    sortino: float | None = None
    if n_ret >= 20 and down_dev > 1e-5:
        sortino_base = (cagr_pct / 100.0) if cagr_pct is not None else mean_ann
        sortino = float(np.clip(sortino_base / down_dev, -10.0, 25.0))

    worst_1d = float(np.min(rets) * 100.0)
    k5 = max(1, int(np.ceil(0.05 * n_ret)))
    cvar_95 = float(np.sort(rets)[:k5].mean() * 100.0)

    return {
        "obs_days": int(n_ret),
        "cagr_pct": _clean_float(cagr_pct),
        "ann_vol_pct": _clean_float(ann_vol * 100.0),
        "sortino_ratio": _clean_float(sortino),
        "max_drawdown_pct": _clean_float(max_dd),
        "current_drawdown_pct": _clean_float(cur_dd),
        "worst_1d_pct": _clean_float(worst_1d),
        "cvar_95_daily_pct": _clean_float(cvar_95),
        "garch": fit_garch_regime(rets),
    }


def _build_sleeve_returns(
    daily_df: pd.DataFrame,
    sleeve_weights: dict[str, float],
    *,
    is_sgd: bool = False,
    sgdidr_series: pd.Series | None = None,
    idr_cash_rate_pct: float = 3.0,
    deposit_tax_pct: float = 20.0,
    fx_breakdown: dict[str, float] | None = None,
    sleeve_breakdown: dict[str, dict[str, float]] | None = None,
) -> tuple[pd.DataFrame, list[str], np.ndarray, float, list[str], dict[str, float], dict[str, dict[str, float]]]:
    available: dict[str, str] = {}
    synthetic: dict[str, pd.Series] = {}
    excluded: list[str] = []
    fx_used: dict[str, float] = {}
    proxies_used: dict[str, dict[str, float]] = {}
    for sleeve, raw_w in sleeve_weights.items():
        w = max(0.0, float(raw_w))
        if w <= 1e-6:
            continue
        if sleeve == "cash_idr":
            net_ann = max(0.0, float(idr_cash_rate_pct)) * max(0.0, 1.0 - float(deposit_tax_pct) / 100.0) / 100.0
            daily_r = (1.0 + net_ann) ** (1.0 / 252.0) - 1.0
            idx = daily_df.index
            if is_sgd and sgdidr_series is not None:
                sg = sgdidr_series.reindex(idx).ffill()
                idr_idx = pd.Series((1.0 + daily_r) ** np.arange(len(idx)), index=idx)
                synthetic[sleeve] = (idr_idx / sg).pct_change().fillna(0.0)
            else:
                synthetic[sleeve] = pd.Series(daily_r, index=idx)
            continue
        if sleeve == "fx_reserve" and fx_breakdown:
            idx = daily_df.index
            fx_parts: dict[str, pd.Series] = {}
            fx_weights_valid: dict[str, float] = {}
            for cur, cw in fx_breakdown.items():
                if cw <= 0:
                    continue
                col_cand = f"{cur.lower()}idr"
                cash_cand = f"{cur.lower()}_cash_idr"
                if col_cand in daily_df.columns:
                    fx_parts[cur] = daily_df[col_cand].pct_change().fillna(0.0)
                    fx_weights_valid[cur] = float(cw)
                elif cash_cand in daily_df.columns:
                    fx_parts[cur] = daily_df[cash_cand].pct_change().fillna(0.0)
                    fx_weights_valid[cur] = float(cw)
            if fx_weights_valid:
                tot_fw = sum(fx_weights_valid.values())
                blend = pd.Series(0.0, index=idx)
                for cur, cw in fx_weights_valid.items():
                    wn = cw / tot_fw
                    blend = blend + wn * fx_parts[cur].reindex(idx).fillna(0.0)
                    fx_used[cur] = round(wn, 4)
                synthetic[sleeve] = blend
                proxies_used[sleeve] = dict(fx_used)
                continue
        # Prefer actual held assets inside this sleeve (any RDPU, RDPT, SBN, IDX stock, US ETF, etc.)
        sb = (sleeve_breakdown or {}).get(sleeve) or {}
        if sb:
            valid_sb = {c: float(cw) for c, cw in sb.items() if float(cw) > 0 and c in daily_df.columns}
            if valid_sb:
                idx = daily_df.index
                tot_sb = sum(valid_sb.values())
                blend = pd.Series(0.0, index=idx)
                used_map: dict[str, float] = {}
                for c, cw in valid_sb.items():
                    wn = cw / tot_sb
                    blend = blend + wn * daily_df[c].pct_change().fillna(0.0).reindex(idx).fillna(0.0)
                    used_map[c] = round(wn, 4)
                synthetic[sleeve] = blend
                proxies_used[sleeve] = used_map
                continue
        col = SLEEVE_DAILY_PROXIES.get(sleeve)
        if col and col in daily_df.columns:
            available[sleeve] = col
            proxies_used[sleeve] = {col: 1.0}
        elif sleeve == "idx_equity" and "idx_jkse" in daily_df.columns:
            available[sleeve] = "idx_jkse"
            proxies_used[sleeve] = {"idx_jkse": 1.0}
        else:
            excluded.append(sleeve)

    if not available and not synthetic:
        return pd.DataFrame(), [], np.array([], dtype=float), 0.0, excluded, fx_used, proxies_used

    cols = list(available.values())
    if cols:
        px = daily_df[cols].dropna(how="any")
        rets = px.pct_change().dropna(how="any")
        rets.columns = list(available.keys())
    else:
        rets = pd.DataFrame(index=daily_df.index[1:])

    for sl, ser in synthetic.items():
        rets[sl] = ser.reindex(rets.index).fillna(0.0)

    sleeves = [s for s in sleeve_weights.keys() if s in rets.columns]
    rets = rets[sleeves]

    raw_w = np.array([max(0.0, float(sleeve_weights.get(s, 0.0))) for s in sleeves], dtype=float)
    cov_sum = float(raw_w.sum())
    w_norm = raw_w / max(cov_sum, 1e-12)
    return rets, sleeves, w_norm, round(cov_sum * 100.0, 1), excluded, fx_used, proxies_used


def compute_portfolio_risk_metrics(
    daily_idr: pd.DataFrame,
    daily_sgd: pd.DataFrame,
    sleeve_weights: dict[str, float],
    labels_map: dict[str, str] | None = None,
    basis: str = "target",
    idr_cash_rate_pct: float = 3.0,
    deposit_tax_pct: float = 20.0,
    fx_breakdown: dict[str, float] | None = None,
    alt_fx_series: pd.Series | None = None,
    sleeve_breakdown: dict[str, dict[str, float]] | None = None,
) -> dict[str, Any]:
    """Compute portfolio daily risk metrics (IDR & SGD/selected FX), GARCH regime & Euler 95% CVaR risk share by sleeve."""
    fx_ref_ser = alt_fx_series if alt_fx_series is not None else (daily_idr["sgdidr"] if "sgdidr" in daily_idr.columns else None)
    rets_id, sleeves, w_vec, covered_pct, excluded, fx_used, proxies_used = _build_sleeve_returns(
        daily_idr, sleeve_weights, is_sgd=False,
        idr_cash_rate_pct=idr_cash_rate_pct, deposit_tax_pct=deposit_tax_pct,
        fx_breakdown=fx_breakdown, sleeve_breakdown=sleeve_breakdown,
    )
    rets_sg, sg_sleeves, sg_w, _, _, _, _ = _build_sleeve_returns(
        daily_sgd, sleeve_weights, is_sgd=True, sgdidr_series=fx_ref_ser,
        idr_cash_rate_pct=idr_cash_rate_pct, deposit_tax_pct=deposit_tax_pct,
        fx_breakdown=fx_breakdown, sleeve_breakdown=sleeve_breakdown,
    )

    if rets_id.empty or not len(sleeves):
        return {
            "basis": basis,
            "covered_weight_pct": 0.0,
            "excluded_sleeves": excluded,
            "fx_breakdown_used": fx_used,
            "sleeve_proxies_used": proxies_used,
            "start_date": None,
            "end_date": None,
            "idr": None,
            "sgd": None,
            "risk_attribution": [],
        }

    # Reconstruct daily synthetic wealth index from constant-mix returns
    p_ret_id = rets_id.to_numpy(dtype=float) @ w_vec
    p_idx_id = pd.Series(np.insert(np.cumprod(1.0 + p_ret_id), 0, 1.0))
    idr_metrics = compute_series_risk_metrics(p_idx_id)

    sgd_metrics: dict[str, Any] | None = None
    if not rets_sg.empty and sg_sleeves == sleeves:
        p_ret_sg = rets_sg.to_numpy(dtype=float) @ sg_w
        p_idx_sg = pd.Series(np.insert(np.cumprod(1.0 + p_ret_sg), 0, 1.0))
        sgd_metrics = compute_series_risk_metrics(p_idx_sg)

    # Euler Component Risk Attribution across worst 5% daily portfolio returns (IDR)
    R_mat = rets_id.to_numpy(dtype=float)
    q5 = float(np.percentile(p_ret_id, 5.0))
    tail_mask = p_ret_id <= q5
    if not np.any(tail_mask):
        tail_mask = p_ret_id <= float(np.min(p_ret_id))
    tail_port_mean = float(p_ret_id[tail_mask].mean())
    comp = w_vec * R_mat[tail_mask].mean(axis=0)

    if tail_port_mean < -1e-7:
        shares = (comp / tail_port_mean) * 100.0
    else:
        shares = w_vec * 100.0

    attribution = []
    for i, sl in enumerate(sleeves):
        w_pct = round(float(w_vec[i] * 100.0), 1)
        sh_pct = round(float(shares[i]), 1)
        vol_ann = round(float(np.std(R_mat[:, i], ddof=1) * np.sqrt(252.0) * 100.0), 2)
        if sh_pct < 0.0:
            role = "Tail Hedge"
        elif sh_pct > w_pct * 1.25:
            role = "Main Risk Driver"
        elif sh_pct < 5.0:
            role = "Low Impact"
        else:
            role = "Balanced"
        attribution.append(
            {
                "sleeve": sl,
                "label": (labels_map or {}).get(sl, sl),
                "weight_pct": w_pct,
                "risk_share_pct": sh_pct,
                "ann_vol_pct": vol_ann,
                "role": role,
            }
        )
    attribution.sort(key=lambda x: x["risk_share_pct"], reverse=True)

    return {
        "basis": basis,
        "covered_weight_pct": covered_pct,
        "excluded_sleeves": excluded,
        "fx_breakdown_used": fx_used,
        "sleeve_proxies_used": proxies_used,
        "start_date": str(rets_id.index[0].date()),
        "end_date": str(rets_id.index[-1].date()),
        "idr": idr_metrics,
        "sgd": sgd_metrics,
        "risk_attribution": attribution,
    }
