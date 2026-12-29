"""Daily Asset Prices & Category Watchlist routes (Forex, Gold, IDX Stocks, RDPU, RDPT Fixed Income & SBN, US ETFs)."""

from __future__ import annotations

import asyncio
from typing import Any

import numpy as np
import pandas as pd
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.deps import AppContext, get_ctx, require_auth
from src.ingestion.pipeline import (
    VALID_WATCHLIST_CATEGORIES,
    add_watchlist_symbol,
    remove_watchlist_symbol,
    run_pipeline,
)
from src.portfolio.core import (
    compute_portfolio_snapshot,
    convert_daily_frame_to_currency,
    get_fx_rates_map,
)
from src.quant.risk import compute_series_risk_metrics

router = APIRouter(dependencies=[Depends(require_auth)])


class WatchlistAddReq(BaseModel):
    category: str = "idx_stocks"
    symbol: str
    name: str | None = None


@router.get("/api/v1/prices")
def api_prices(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ctx.state.ensure_fresh()
    daily = ctx.state.daily_idr
    latest = daily.iloc[-1]
    prev1 = daily.iloc[-2] if len(daily) > 1 else latest
    yr_df = daily.loc[f"{daily.index[-1].year}-01-01":]
    p_ytd = yr_df.iloc[0] if len(yr_df) else daily.iloc[0]

    cats_out: list[dict[str, Any]] = []
    flat_watchlist: list[dict[str, Any]] = []
    wl_cats = ctx.state.watchlist.get("categories") or {}

    for cat_key in VALID_WATCHLIST_CATEGORIES:
        cobj = wl_cats.get(cat_key)
        if not cobj:
            continue
        enriched_items = []
        for it in cobj.get("items", []):
            k = it["key"]
            if k not in daily.columns or pd.isna(latest[k]):
                continue
            v_now = float(latest[k])
            v_prev = float(prev1[k]) if pd.notna(prev1[k]) and float(prev1[k]) > 0 else v_now
            v_ytd = float(p_ytd[k]) if pd.notna(p_ytd[k]) and float(p_ytd[k]) > 0 else v_now
            entry = {
                "key": k,
                "category": cat_key,
                "symbol": it.get("symbol", k),
                "name": it.get("name", k),
                "sub": it.get("sub", ""),
                "color": it.get("color", "#2563eb"),
                "unit": it.get("unit", "Rp"),
                "removable": not bool(it.get("locked", False)),
                "latest_price": round(v_now, 4),
                "change_1d_pct": round((v_now / v_prev - 1.0) * 100.0, 2),
                "change_ytd_pct": round((v_now / v_ytd - 1.0) * 100.0, 2),
            }
            enriched_items.append(entry)
            flat_watchlist.append(entry)
        cats_out.append(
            {
                "key": cat_key,
                "label": cobj.get("label", cat_key),
                "icon": cobj.get("icon", "📌"),
                "source": cobj.get("source", "Free Public API"),
                "items": enriched_items,
            }
        )

    return {
        "latest_daily_date": str(daily.index[-1].date()),
        "cron_schedule": "Weekdays 18:30 WIB (Frankfurter ECB, Yahoo Finance, Antam Calibrated, Bareksa NAV, FRED)",
        "categories": cats_out,
        "watchlist": flat_watchlist,
    }


@router.get("/api/v1/prices/daily/{asset_key}")
def api_daily_chart(asset_key: str, range: str = "1Y", currency: str = "IDR", ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ctx.state.ensure_fresh()
    fx_rates = get_fx_rates_map(ctx.state.daily_idr, ctx.state.watchlist)
    req_curr = currency.strip().upper()
    fx_item_keys = {
        str(it.get("key") or "")
        for it in (ctx.state.watchlist.get("categories") or {}).get("forex", {}).get("items", [])
    }
    is_fx_pair = asset_key in fx_item_keys or asset_key not in ctx.state.daily_sgd.columns
    if is_fx_pair or req_curr == "IDR" or req_curr not in fx_rates:
        df = ctx.state.daily_idr
        eff_curr = "IDR"
    elif req_curr == "SGD":
        df = ctx.state.daily_sgd
        eff_curr = "SGD"
    else:
        df, eff_curr, _ = convert_daily_frame_to_currency(ctx.state.daily_idr, req_curr, fx_rates)
    if asset_key not in df.columns:
        raise HTTPException(status_code=404, detail=f"Asset '{asset_key}' not found in daily price cache.")

    s = df[asset_key].dropna()
    if s.empty:
        raise HTTPException(status_code=404, detail=f"No price data available for '{asset_key}'.")
    end_dt = s.index[-1]
    range_u = range.upper()
    offsets = {
        "1M": pd.DateOffset(months=1),
        "3M": pd.DateOffset(months=3),
        "6M": pd.DateOffset(months=6),
        "1Y": pd.DateOffset(years=1),
        "3Y": pd.DateOffset(years=3),
        "5Y": pd.DateOffset(years=5),
    }
    if range_u in offsets:
        s = s.loc[end_dt - offsets[range_u] :]

    vals = s.to_numpy(dtype=float)
    peaks = np.maximum.accumulate(vals)
    max_drop = float(np.min(vals / np.maximum(peaks, 1e-9) - 1.0) * 100.0) if len(vals) else 0.0
    period_ret = float((vals[-1] / vals[0] - 1.0) * 100.0) if len(vals) >= 2 and vals[0] > 0 else 0.0

    spot_values = None
    if asset_key == "gold_antam_idr" and "gold_spot_idr" in df.columns:
        spot_s = df["gold_spot_idr"].reindex(s.index).ffill()
        spot_values = [round(float(x), 2) for x in spot_s.to_numpy(dtype=float)]

    cache_key = ("asset", asset_key, eff_curr, range_u, str(end_dt.date()))
    risk = ctx.state._risk_cache.get(cache_key)
    if risk is None:
        risk = compute_series_risk_metrics(s)
        ctx.state._risk_cache[cache_key] = risk

    return {
        "asset_key": asset_key,
        "range": range_u,
        "currency": eff_curr,
        "unit_label": eff_curr,
        "points": int(len(s)),
        "dates": [str(d.date()) for d in s.index],
        "values": [round(float(x), 4) for x in vals],
        "spot_values": spot_values,
        "stats": {
            "latest": round(float(vals[-1]), 4),
            "period_return_pct": round(period_ret, 2),
            "period_high": round(float(np.max(vals)), 4),
            "period_low": round(float(np.min(vals)), 4),
            "max_drop_pct": round(max_drop, 2),
        },
        "risk": risk,
    }


@router.get("/api/v1/watchlist")
def api_get_watchlist(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ctx.state.ensure_fresh()
    return ctx.state.watchlist


@router.post("/api/v1/watchlist")
async def api_add_watchlist(req: WatchlistAddReq, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    async with ctx.refresh_lock:
        try:
            res = await asyncio.to_thread(add_watchlist_symbol, req.symbol, req.category, req.name)
            ctx.state.reload()
            return res
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to fetch '{req.symbol}' under {req.category}: {exc}")


@router.delete("/api/v1/watchlist/{key}")
async def api_delete_watchlist(key: str, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    async with ctx.refresh_lock:
        try:
            removed = await asyncio.to_thread(remove_watchlist_symbol, key)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if not removed:
            raise HTTPException(status_code=404, detail=f"Asset '{key}' not found in watchlist.")
        ctx.state.reload()
        return {"removed": True, "key": key}


@router.post("/api/v1/data/refresh")
async def api_refresh_data(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    async with ctx.refresh_lock:
        aud = await asyncio.to_thread(run_pipeline)
        ctx.state.reload()
        nav_updated = False
        if ctx.db.get_nav_state().get("locked"):
            snap = compute_portfolio_snapshot(
                ctx.db, ctx.state.policy, ctx.state.daily_idr, watchlist=ctx.state.watchlist
            )
            ctx.db.record_nav_snapshot(
                snap["as_of_date"],
                float(snap["total_market_idr"]),
                float(snap["sgdidr_rate"]),
            )
            nav_updated = True
        return {"ok": True, "daily_end": aud["daily_range"]["end"], "nav_updated": nav_updated}
