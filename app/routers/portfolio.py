"""Portfolio ledger, holdings CRUD, target weights, and Investor Profile routes."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.deps import AppContext, get_ctx, require_auth
from src.ingestion.pipeline import add_watchlist_symbol
from src.portfolio.core import (
    EXTRA_FX_UNITS,
    SLEEVE_LABELS,
    SLEEVE_NAMES,
    compute_nav_stats,
    compute_portfolio_snapshot,
    compute_rebalance_plan,
    convert_daily_frame_to_currency,
    extract_sleeve_asset_breakdown,
)
from src.quant.risk import compute_portfolio_risk_metrics

logger = logging.getLogger("robo_advisor")

router = APIRouter(dependencies=[Depends(require_auth)])


class HoldingReq(BaseModel):
    id: int | None = None
    sleeve: str
    symbol: str
    name: str
    platform: str = "Manual"
    custody_type: str | None = None
    quantity: float = Field(ge=0.0)
    unit_type: str = "idr"
    avg_cost_idr: float = 0.0
    manual_price_idr: float | None = None
    notes: str = ""


class SettingsReq(BaseModel):
    strategy: str | None = None
    target_weights: dict[str, float] | None = None
    monthly_budget_idr: float | None = None
    display_currency: str | None = None


class ProfileReq(BaseModel):
    fx_sgd_rate_pct: float | None = Field(default=None, ge=0.0, le=20.0)
    fx_usd_rate_pct: float | None = Field(default=None, ge=0.0, le=20.0)
    idr_cash_rate_pct: float | None = Field(default=None, ge=0.0, le=20.0)
    deposit_tax_pct: float | None = Field(default=None, ge=0.0, le=50.0)
    physical_gold_only: bool | None = None
    banks_rule: str | None = None
    monthly_top_up_idr: float | None = Field(default=None, ge=0.0)
    horizon_years: int | None = Field(default=None, ge=1, le=30)
    notes: str | None = None


class TransactionReq(BaseModel):
    tx_date: str | None = None
    tx_type: str
    sleeve: str = "cash_idr"
    symbol: str = ""
    quantity: float = 0.0
    amount_idr: float = Field(ge=0.0)
    fee_idr: float = Field(default=0.0, ge=0.0)
    notes: str = ""


class NavLockReq(BaseModel):
    base_date: str | None = None
    base_nav: float = Field(default=100.0, gt=0.0)


@router.get("/api/v1/portfolio")
def api_portfolio(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ctx.state.ensure_fresh()
    snap = compute_portfolio_snapshot(ctx.db, ctx.state.policy, ctx.state.daily_idr, watchlist=ctx.state.watchlist)
    settings = ctx.db.get_settings()
    prof = settings["investor_profile"]
    rebal = compute_rebalance_plan(
        snap,
        monthly_top_up_idr=float(prof.get("monthly_top_up_idr", 0.0)),
        drift_band_pct=5.0,
    )
    return {"snapshot": snap, "settings": settings, "profile": prof, "rebalance_preview": rebal}


@router.post("/api/v1/holdings")
async def api_upsert_holding(req: HoldingReq, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    unit = req.unit_type.strip().lower()
    if unit in EXTRA_FX_UNITS:
        fx_col = f"{unit}idr"
        ctx.state.ensure_fresh()
        if fx_col not in ctx.state.daily_idr.columns:
            async with ctx.refresh_lock:
                try:
                    await asyncio.to_thread(add_watchlist_symbol, unit.upper(), "forex", f"{unit.upper()} / IDR")
                    ctx.state.reload()
                except Exception as exc:
                    logger.warning("Auto-fetch for FX pair %s/IDR failed: %s", unit.upper(), exc)
    try:
        return ctx.db.upsert_holding(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/api/v1/holdings/{holding_id}")
def api_delete_holding(holding_id: int, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    if not ctx.db.delete_holding(holding_id):
        raise HTTPException(status_code=404, detail="Holding not found.")
    return {"deleted": True, "id": holding_id}


@router.post("/api/v1/holdings/load-sample")
def api_load_sample(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ctx.state.ensure_fresh()
    latest = ctx.state.daily_idr.iloc[-1].to_dict()
    rows = ctx.db.load_sample_portfolio(latest)
    return {"loaded": len(rows), "holdings": rows}


@router.put("/api/v1/settings")
def api_update_settings(req: SettingsReq, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    patch = req.model_dump(exclude_none=True)
    if "target_weights" in patch:
        tw = patch["target_weights"]
        clean = {s: max(0.0, float(tw.get(s, 0.0))) for s in SLEEVE_NAMES}
        tot = sum(clean.values())
        if tot <= 0:
            raise HTTPException(status_code=400, detail="Target weights must sum to a positive number.")
        patch["target_weights"] = {s: round(v / tot, 4) for s, v in clean.items()}
    return ctx.db.update_settings(patch)


@router.get("/api/v1/profile")
def api_get_profile(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return ctx.db.get_investor_profile()


@router.put("/api/v1/profile")
def api_update_profile(req: ProfileReq, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return ctx.db.update_investor_profile(req.model_dump(exclude_none=True))


@router.get("/api/v1/portfolio/risk")
def api_portfolio_risk(currency: str = "IDR", ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ctx.state.ensure_fresh()
    snap = compute_portfolio_snapshot(ctx.db, ctx.state.policy, ctx.state.daily_idr, watchlist=ctx.state.watchlist)
    fx_rates = snap.get("fx_rates") or {"IDR": 1.0}
    req_curr = (currency or "IDR").strip().upper()
    eff_curr = req_curr if req_curr in fx_rates else "IDR"
    if float(snap["total_market_idr"]) > 0:
        weights = {s["sleeve"]: float(s["current_pct"]) / 100.0 for s in snap["sleeves"]}
        basis = "holdings"
    else:
        raw_tw = ctx.db.get_settings()["target_weights"]
        weights = {k: float(raw_tw.get(k, 0.0)) for k in SLEEVE_NAMES}
        basis = "target"

    prof = ctx.db.get_investor_profile()
    fx_bk = snap.get("fx_breakdown") or {}
    sl_bk = extract_sleeve_asset_breakdown(snap["holdings"], set(ctx.state.daily_idr.columns))
    last_dt = str(ctx.state.daily_idr.index[-1].date())
    idr_rate = float(prof.get("idr_cash_rate_pct", 3.0))
    dep_tax = float(prof.get("deposit_tax_pct", 20.0))
    w_sig = tuple((s, round(weights.get(s, 0.0), 4)) for s in SLEEVE_NAMES)
    fx_sig = tuple(sorted((k, round(v, 4)) for k, v in fx_bk.items()))
    sl_sig = tuple(sorted((sl, tuple(sorted((c, round(v, 4)) for c, v in m.items()))) for sl, m in sl_bk.items()))
    cache_key = ("port", basis, eff_curr, w_sig, fx_sig, sl_sig, round(idr_rate, 3), round(dep_tax, 2), last_dt)
    cached = ctx.state._risk_cache.get(cache_key)
    if cached is not None:
        return cached

    alt_df = ctx.state.daily_sgd
    alt_fx_ser = None
    if eff_curr not in ("IDR", "SGD"):
        alt_df, _, alt_fx_ser = convert_daily_frame_to_currency(ctx.state.daily_idr, eff_curr, fx_rates)

    res = compute_portfolio_risk_metrics(
        ctx.state.daily_idr,
        alt_df,
        weights,
        labels_map=SLEEVE_LABELS,
        basis=basis,
        idr_cash_rate_pct=idr_rate,
        deposit_tax_pct=dep_tax,
        fx_breakdown=fx_bk or None,
        alt_fx_series=alt_fx_ser,
        sleeve_breakdown=sl_bk or None,
    )
    res["currency"] = eff_curr
    res["active"] = res["idr"] if eff_curr == "IDR" else (res["sgd"] or res["idr"])
    ctx.state._risk_cache[cache_key] = res
    return res


@router.get("/api/v1/portfolio/nav")
def api_portfolio_nav(currency: str = "IDR", ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ctx.state.ensure_fresh()
    snap = compute_portfolio_snapshot(ctx.db, ctx.state.policy, ctx.state.daily_idr, watchlist=ctx.state.watchlist)
    fx_rates = snap.get("fx_rates") or {"IDR": 1.0}
    req_curr = (currency or "IDR").strip().upper()
    eff_curr = req_curr if req_curr in fx_rates else "IDR"
    nav_state = ctx.db.get_nav_state()
    if nav_state.get("locked"):
        ctx.db.record_nav_snapshot(
            snap["as_of_date"],
            float(snap["total_market_idr"]),
            float(snap["sgdidr_rate"]),
        )
    snaps = ctx.db.list_nav_snapshots()
    stats = compute_nav_stats(nav_state, snaps)
    base_nav = float(nav_state.get("base_nav") or 100.0)
    base_date = str(nav_state.get("base_date") or "")

    # Convert daily NAV snapshots into any listed FX currency using historical daily_prices_idr rates
    def _lookup_fx(ser: Any, dt_str: str, fallback: float) -> float:
        sub = ser.loc[:dt_str].dropna()
        if not sub.empty and float(sub.iloc[-1]) > 0:
            return float(sub.iloc[-1])
        return fallback

    def _mdd(vals: list[float]) -> float:
        peak = 0.0
        mdd = 0.0
        for v in vals:
            peak = max(peak, v)
            if peak > 0:
                mdd = min(mdd, (v / peak - 1.0) * 100.0)
        return round(mdd, 2)

    if eff_curr == "IDR":
        for x in snaps:
            x["nav_selected"] = x["nav_idr"]
        stats["latest_nav_selected"] = stats["latest_nav_idr"]
        stats["total_return_selected_pct"] = 0.0 if not stats["total_return_idr_pct"] else stats["total_return_idr_pct"]
        stats["max_dd_selected_pct"] = 0.0 if not stats["max_dd_idr_pct"] else stats["max_dd_idr_pct"]
    else:
        fx_col = f"{eff_curr.lower()}idr"
        fb_rate = float(fx_rates.get(eff_curr, 1.0))
        if fx_col in ctx.state.daily_idr.columns and snaps:
            fx_ser = ctx.state.daily_idr[fx_col].ffill()
            base_fx = _lookup_fx(fx_ser, base_date or str(snaps[0]["date"]), fb_rate)
            sel_vals = []
            for x in snaps:
                cur_fx = _lookup_fx(fx_ser, str(x["date"]), fb_rate)
                nv = round(float(x["nav_idr"]) * (base_fx / cur_fx), 4)
                x["nav_selected"] = nv
                sel_vals.append(nv)
            tot_ret = round((sel_vals[-1] / base_nav - 1.0) * 100.0, 2)
            mdd_sel = _mdd(sel_vals)
            stats["latest_nav_selected"] = round(sel_vals[-1], 2)
            stats["total_return_selected_pct"] = 0.0 if tot_ret == 0 else tot_ret
            stats["max_dd_selected_pct"] = 0.0 if mdd_sel == 0 else mdd_sel
            if eff_curr == "SGD":
                stats["latest_nav_sgd"] = stats["latest_nav_selected"]
                stats["total_return_sgd_pct"] = stats["total_return_selected_pct"]
                stats["max_dd_sgd_pct"] = stats["max_dd_selected_pct"]
        else:
            for x in snaps:
                x["nav_selected"] = x["nav_idr"]
            stats["latest_nav_selected"] = stats["latest_nav_idr"]
            stats["total_return_selected_pct"] = 0.0 if not stats["total_return_idr_pct"] else stats["total_return_idr_pct"]
            stats["max_dd_selected_pct"] = 0.0 if not stats["max_dd_idr_pct"] else stats["max_dd_idr_pct"]

    return {"currency": eff_curr, "fx_rates": fx_rates, "nav_state": nav_state, "snapshots": snaps, "stats": stats}


@router.post("/api/v1/portfolio/nav/lock")
def api_lock_portfolio_nav(req: NavLockReq, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ctx.state.ensure_fresh()
    snap = compute_portfolio_snapshot(ctx.db, ctx.state.policy, ctx.state.daily_idr, watchlist=ctx.state.watchlist)
    dt = (req.base_date or snap["as_of_date"]).strip()
    base_sgd = float(snap["sgdidr_rate"])
    if "sgdidr" in ctx.state.daily_idr.columns:
        sub = ctx.state.daily_idr["sgdidr"].ffill().loc[:dt].dropna()
        if not sub.empty and float(sub.iloc[-1]) > 0:
            base_sgd = float(sub.iloc[-1])
    try:
        st = ctx.db.lock_initial_nav(dt, float(snap["total_market_idr"]), base_sgd, base_nav=req.base_nav)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "nav_state": st, "snapshots": ctx.db.list_nav_snapshots()}


@router.get("/api/v1/transactions")
def api_list_transactions(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return {
        "transactions": ctx.db.list_transactions(),
        "summary": ctx.db.get_transaction_summary(),
    }


@router.post("/api/v1/transactions")
def api_add_transaction(req: TransactionReq, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ctx.state.ensure_fresh()
    try:
        tx = ctx.db.add_transaction(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    # External cash flows adjust unit count at prevailing NAV so deposits/withdrawals never distort NAV
    if ctx.db.get_nav_state().get("locked"):
        delta = 0.0
        if tx["tx_type"] == "DEPOSIT":
            delta = float(tx["amount_idr"])
        elif tx["tx_type"] == "WITHDRAW":
            delta = -float(tx["amount_idr"])
        if delta != 0.0:
            snap = compute_portfolio_snapshot(ctx.db, ctx.state.policy, ctx.state.daily_idr, watchlist=ctx.state.watchlist)
            row = ctx.db.record_nav_snapshot(tx["tx_date"], float(snap["total_market_idr"]), float(snap["sgdidr_rate"]), cash_flow_delta_idr=delta)
            if row:
                ud = float(row.get("unit_delta_applied") or 0.0)
                ctx.db.set_transaction_unit_delta(int(tx["id"]), ud)
                tx["unit_delta"] = ud
    return {"transaction": tx, "summary": ctx.db.get_transaction_summary()}


@router.delete("/api/v1/transactions/{tx_id}")
def api_delete_transaction(tx_id: int, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    tx = ctx.db.get_transaction(tx_id)
    if not tx:
        raise HTTPException(status_code=404, detail="Transaction not found.")
    ctx.db.delete_transaction(tx_id)
    if ctx.db.get_nav_state().get("locked"):
        delta = 0.0
        if tx["tx_type"] == "DEPOSIT":
            delta = -float(tx["amount_idr"])
        elif tx["tx_type"] == "WITHDRAW":
            delta = float(tx["amount_idr"])
        stored_ud = float(tx.get("unit_delta") or 0.0)
        if delta != 0.0 or abs(stored_ud) > 0:
            ctx.state.ensure_fresh()
            snap = compute_portfolio_snapshot(ctx.db, ctx.state.policy, ctx.state.daily_idr, watchlist=ctx.state.watchlist)
            ctx.db.record_nav_snapshot(
                tx["tx_date"],
                float(snap["total_market_idr"]),
                float(snap["sgdidr_rate"]),
                cash_flow_delta_idr=delta,
                explicit_unit_delta=(-stored_ud if abs(stored_ud) > 0 else None),
            )
    return {"deleted": True, "id": tx_id}


@router.get("/api/v1/export")
def api_export(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return ctx.db.export_all_json()
