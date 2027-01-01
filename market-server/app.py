"""Kuratha Market Data Server — Shared, Zero-User-DB Daily Price & Fundamentals API.

Runs the weekday 18:30 WIB ingestion cron and serves public market series, FX rates,
macro/crisis history, and Yahoo Finance stock fundamentals to local-first PWA/APK clients.
Stores ZERO personal portfolio, transaction, chat, or API key data.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import sys
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
import time

import pandas as pd
import yaml
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.ingestion.pipeline import (  # noqa: E402
    add_watchlist_symbol,
    load_watchlist,
    remove_watchlist_symbol,
    run_pipeline,
)
from src.quant.fundamentals import analyze_stock_fundamentals  # noqa: E402
from src.quant.risk import compute_series_risk_metrics  # noqa: E402

logger = logging.getLogger("kuratha_market_server")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

CONFIG_DIR = ROOT_DIR / "config"
CACHE_DIR = ROOT_DIR / "data" / "cache"
WIB_TZ = timezone(timedelta(hours=7))


def _clean_float(val: Any) -> float | None:
    try:
        v = float(val)
        return round(v, 6) if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _df_to_compact_cols(df: pd.DataFrame, decimals: int = 6) -> tuple[list[str], dict[str, list[float | None]]]:
    if df is None or df.empty:
        return [], {}
    dates = [str(d.date()) for d in df.index]
    cols: dict[str, list[float | None]] = {}
    for col in df.columns:
        ser = pd.to_numeric(df[col], errors="coerce")
        cols[str(col)] = [round(float(v), decimals) if (pd.notna(v) and math.isfinite(float(v))) else None for v in ser]
    return dates, cols


class MarketDataState:
    """Read-only in-memory market cache auto-reloading when CSVs/YAML update."""

    def __init__(self) -> None:
        self._mtimes: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self.reload()

    def _get_mtimes(self) -> tuple[float, float, float]:
        a = CACHE_DIR / "audit_summary.json"
        w = CONFIG_DIR / "watchlist.yaml"
        p = CONFIG_DIR / "policy.yaml"
        return (
            a.stat().st_mtime if a.exists() else 0.0,
            w.stat().st_mtime if w.exists() else 0.0,
            p.stat().st_mtime if p.exists() else 0.0,
        )

    def ensure_fresh(self) -> None:
        cur = self._get_mtimes()
        if cur != self._mtimes:
            self.reload()

    def reload(self) -> None:
        with open(CONFIG_DIR / "policy.yaml", encoding="utf-8") as f:
            self.policy = yaml.safe_load(f)
        self.watchlist = load_watchlist()
        self.daily_idr = pd.read_csv(CACHE_DIR / "daily_prices_idr.csv", index_col="date", parse_dates=True)
        self.daily_sgd = pd.read_csv(CACHE_DIR / "daily_prices_sgd.csv", index_col="date", parse_dates=True)
        self.ret_idr = pd.read_csv(CACHE_DIR / "monthly_returns_idr.csv", index_col="date", parse_dates=True)
        self.ret_sgd = pd.read_csv(CACHE_DIR / "monthly_returns_sgd.csv", index_col="date", parse_dates=True)
        self.macro_m = pd.read_csv(CACHE_DIR / "macro_monthly.csv", index_col="date", parse_dates=True)
        crisis_p = CACHE_DIR / "crisis_1997_2009.csv"
        self.crisis_df = pd.read_csv(crisis_p, index_col="date", parse_dates=True) if crisis_p.exists() else pd.DataFrame()
        audit_p = CACHE_DIR / "audit_summary.json"
        self.audit = json.loads(audit_p.read_text(encoding="utf-8")) if audit_p.exists() else {}
        self._mtimes = self._get_mtimes()

    def get_fx_rates(self) -> dict[str, float]:
        rates: dict[str, float] = {"IDR": 1.0}
        if self.daily_idr.empty:
            return rates
        for cat in (self.watchlist.get("categories") or {}).values():
            for it in cat.get("items") or []:
                key = str(it.get("key") or "")
                if key.lower().endswith("idr") and len(key) == 6 and key in self.daily_idr.columns:
                    s = pd.to_numeric(self.daily_idr[key], errors="coerce").dropna()
                    if not s.empty and float(s.iloc[-1]) > 0:
                        rates[key[:3].upper()] = round(float(s.iloc[-1]), 4)
        for col in self.daily_idr.columns:
            c = str(col)
            if c.lower().endswith("idr") and len(c) == 6 and c[:3].upper() not in rates:
                s = pd.to_numeric(self.daily_idr[c], errors="coerce").dropna()
                if not s.empty and float(s.iloc[-1]) > 0:
                    rates[c[:3].upper()] = round(float(s.iloc[-1]), 4)
        return rates


class WatchlistAddReq(BaseModel):
    symbol: str
    category: str
    name: str | None = None


def create_market_app(start_scheduler: bool = True) -> FastAPI:
    state = MarketDataState()
    refresh_lock = asyncio.Lock()
    rate_buckets: dict[str, deque[float]] = defaultdict(deque)

    def _check_rate_limit(request: Request, bucket: str, max_req: int, window_sec: float = 60.0) -> None:
        client_ip = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip() or (
            request.client.host if request.client else "unknown"
        )
        key = f"{bucket}:{client_ip}"
        now = time.monotonic()
        dq = rate_buckets[key]
        while dq and (now - dq[0]) > window_sec:
            dq.popleft()
        if len(dq) >= max_req:
            raise HTTPException(status_code=429, detail="Rate limit exceeded. Please try again shortly.")
        dq.append(now)

    def _require_admin(x_admin_key: str | None) -> None:
        expected = os.getenv("ADMIN_API_KEY", "").strip()
        if expected and (x_admin_key or "").strip() != expected:
            raise HTTPException(status_code=403, detail="Admin API key required for this endpoint.")

    async def _daily_cron_loop() -> None:
        while True:
            try:
                now_wib = datetime.now(WIB_TZ)
                target = now_wib.replace(hour=18, minute=30, second=0, microsecond=0)
                if target <= now_wib:
                    target += timedelta(days=1)
                while target.weekday() >= 5:
                    target += timedelta(days=1)
                await asyncio.sleep(max(60.0, (target - now_wib).total_seconds()))
                async with refresh_lock:
                    await asyncio.to_thread(run_pipeline)
                    state.reload()
                    logger.info("Scheduled daily market sync complete: %s", state.daily_idr.index[-1].date())
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Scheduled daily market refresh failed: %s", exc)
                await asyncio.sleep(3600)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        task = asyncio.create_task(_daily_cron_loop()) if start_scheduler else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="Kuratha Market Data Server", lifespan=lifespan)
    origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "*").split(",") if o.strip()]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=origins,
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_middleware(GZipMiddleware, minimum_size=1024)

    @app.get("/health")
    def health() -> dict[str, Any]:
        state.ensure_fresh()
        return {
            "status": "ok",
            "mode": "market-server",
            "data_as_of": str(state.daily_idr.index[-1].date()),
            "assets_count": int(len(state.daily_idr.columns)),
            "user_db": False,
        }

    @app.get("/api/v1/market/prices")
    def api_market_prices() -> dict[str, Any]:
        state.ensure_fresh()
        df = state.daily_idr
        as_of = str(df.index[-1].date())
        yr_start = df.loc[f"{df.index[-1].year}-01-01":]
        categories_out = []
        for cat_key, cat_obj in (state.watchlist.get("categories") or {}).items():
            items_out = []
            for it in cat_obj.get("items") or []:
                col = it.get("key")
                if not col or col not in df.columns:
                    continue
                s = pd.to_numeric(df[col], errors="coerce").dropna()
                if s.empty:
                    continue
                v_now = float(s.iloc[-1])
                v_prev = float(s.iloc[-2]) if len(s) >= 2 else v_now
                s_ytd = pd.to_numeric(yr_start[col], errors="coerce").dropna() if col in yr_start.columns else s
                v_ytd = float(s_ytd.iloc[0]) if not s_ytd.empty else v_now
                v_1y = float(s.iloc[max(0, len(s) - 252)])
                items_out.append({
                    "key": col,
                    "symbol": it.get("symbol", col),
                    "name": it.get("name", col),
                    "sub": it.get("sub", ""),
                    "unit": it.get("unit", "IDR"),
                    "color": it.get("color", "#2563eb"),
                    "core": bool(it.get("core", False)),
                    "latest_price": round(v_now, 2),
                    "chg_1d_pct": round((v_now / v_prev - 1.0) * 100.0, 2) if v_prev > 0 else 0.0,
                    "chg_ytd_pct": round((v_now / v_ytd - 1.0) * 100.0, 2) if v_ytd > 0 else 0.0,
                    "chg_1y_pct": round((v_now / v_1y - 1.0) * 100.0, 2) if v_1y > 0 else 0.0,
                    "as_of": str(s.index[-1].date()),
                })
            categories_out.append({
                "key": cat_key,
                "label": cat_obj.get("label", cat_key),
                "items": items_out,
            })
        return {"as_of_date": as_of, "fx_rates": state.get_fx_rates(), "categories": categories_out}

    @app.get("/api/v1/market/daily/{asset_key}")
    def api_market_daily(
        asset_key: str,
        range: str = Query(default="1Y"),
        currency: str = Query(default="IDR"),
    ) -> dict[str, Any]:
        state.ensure_fresh()
        if asset_key not in state.daily_idr.columns:
            raise HTTPException(status_code=404, detail=f"Asset '{asset_key}' not found.")
        req_curr = currency.strip().upper()
        fx_rates = state.get_fx_rates()
        is_fx = asset_key.lower().endswith("idr") and len(asset_key) == 6
        eff_curr = "IDR" if (is_fx or req_curr not in fx_rates) else req_curr

        ser = pd.to_numeric(state.daily_idr[asset_key], errors="coerce").dropna()
        if eff_curr != "IDR":
            fx_col = f"{eff_curr.lower()}idr"
            if fx_col in state.daily_idr.columns:
                fx_ser = pd.to_numeric(state.daily_idr[fx_col], errors="coerce").ffill().reindex(ser.index).bfill()
                ser = (ser / fx_ser.replace(0.0, float("nan"))).dropna()

        r_u = range.strip().upper()
        offsets = {
            "1M": pd.DateOffset(months=1),
            "3M": pd.DateOffset(months=3),
            "6M": pd.DateOffset(months=6),
            "1Y": pd.DateOffset(years=1),
            "3Y": pd.DateOffset(years=3),
            "5Y": pd.DateOffset(years=5),
        }
        if r_u in offsets and not ser.empty:
            ser = ser.loc[ser.index[-1] - offsets[r_u]:]

        vals = [round(float(v), 4) for v in ser]
        dates = [str(d.date()) for d in ser.index]
        spot_vals = None
        if asset_key == "gold_antam_idr" and "gold_spot_idr" in state.daily_idr.columns:
            sp = pd.to_numeric(state.daily_idr["gold_spot_idr"], errors="coerce").reindex(ser.index).ffill()
            if eff_curr != "IDR" and f"{eff_curr.lower()}idr" in state.daily_idr.columns:
                fx_s = pd.to_numeric(state.daily_idr[f"{eff_curr.lower()}idr"], errors="coerce").ffill().reindex(ser.index).bfill()
                sp = sp / fx_s.replace(0.0, float("nan"))
            spot_vals = [round(float(v), 4) if pd.notna(v) else None for v in sp]

        v_start = vals[0] if vals else 0.0
        v_end = vals[-1] if vals else 0.0
        period_ret = round(((v_end / v_start) - 1.0) * 100.0, 2) if v_start > 0 else 0.0
        return {
            "asset_key": asset_key,
            "currency": eff_curr,
            "range": r_u,
            "dates": dates,
            "values": vals,
            "spot_values": spot_vals,
            "stats": {
                "latest": v_end,
                "high": max(vals) if vals else 0.0,
                "low": min(vals) if vals else 0.0,
                "period_return_pct": period_ret,
            },
            "risk": compute_series_risk_metrics(ser),
        }

    @app.get("/api/v1/market/sync-bundle")
    def api_market_sync_bundle(daily_days: int = Query(default=1300, ge=250, le=5000)) -> dict[str, Any]:
        """Return compact market bundle for 100% offline/on-device portfolio, NAV, risk & quant engines."""
        state.ensure_fresh()
        daily_slice = state.daily_idr.tail(int(daily_days))
        d_dates, d_cols = _df_to_compact_cols(daily_slice, decimals=4)
        m_dates, ret_id_cols = _df_to_compact_cols(state.ret_idr, decimals=6)
        _, ret_sg_cols = _df_to_compact_cols(state.ret_sgd, decimals=6)
        c_dates, crisis_cols = _df_to_compact_cols(state.crisis_df, decimals=6)

        latest_prices: dict[str, float] = {}
        for col in state.daily_idr.columns:
            s = pd.to_numeric(state.daily_idr[col], errors="coerce").dropna()
            if not s.empty:
                latest_prices[str(col)] = round(float(s.iloc[-1]), 4)

        m_last = state.macro_m.iloc[-1] if not state.macro_m.empty else pd.Series(dtype=float)
        macro = {
            "as_of": str(state.macro_m.index[-1].date()) if not state.macro_m.empty else "",
            "bi_rate_pct": round(float(m_last.get("bi_rate", m_last.get("id_short_rate_proxy", 0.0))), 2),
            "id_inflation_yoy_pct": round(float(m_last.get("id_inflation_yoy", 0.0)), 2),
            "us_3m_tbill_pct": round(float(m_last.get("DTB3", 0.0)), 2),
            "us_10y_real_yield_pct": round(float(m_last.get("DFII10", 0.0)), 2),
            "antam_premium_over_spot_pct": round(float(m_last.get("antam_premium_pct", 0.0)), 2),
        }
        return {
            "as_of_date": str(state.daily_idr.index[-1].date()),
            "fx_rates": state.get_fx_rates(),
            "latest_prices": latest_prices,
            "watchlist": state.watchlist,
            "policy": state.policy,
            "macro": macro,
            "daily_dates": d_dates,
            "daily_idr": d_cols,
            "monthly_dates": m_dates,
            "ret_idr": ret_id_cols,
            "ret_sgd": ret_sg_cols,
            "crisis_dates": c_dates,
            "crisis": crisis_cols,
        }

    @app.get("/api/v1/market/fundamentals/{ticker}")
    def api_market_fundamentals(
        request: Request,
        ticker: str,
        market: str = Query(default="auto"),
    ) -> dict[str, Any]:
        _check_rate_limit(request, "fundamentals", max_req=30, window_sec=60.0)
        return analyze_stock_fundamentals(ticker, market=market)

    @app.get("/api/v1/market/brave-search")
    async def api_brave_search(
        request: Request,
        q: str = Query(..., min_length=1, max_length=400),
        count: int = Query(default=5, ge=1, le=10),
        x_brave_api_key: str | None = Header(default=None, alias="X-Brave-Api-Key"),
    ) -> dict[str, Any]:
        """Stateless CORS passthrough for client-side Brave Search (never stores or logs user key)."""
        _check_rate_limit(request, "brave", max_req=20, window_sec=60.0)
        key = (x_brave_api_key or "").strip()
        if not key:
            raise HTTPException(status_code=400, detail="Missing X-Brave-Api-Key header.")
        import requests

        def _do_search() -> dict[str, Any]:
            r = requests.get(
                "https://api.search.brave.com/res/v1/web/search",
                params={"q": q.strip(), "count": int(count)},
                headers={"Accept": "application/json", "X-Subscription-Token": key},
                timeout=15,
            )
            if r.status_code != 200:
                raise HTTPException(status_code=r.status_code, detail=f"Brave Search error ({r.status_code}).")
            data = r.json()
            web_results = (data.get("web") or {}).get("results") or []
            return {
                "query": q.strip(),
                "results": [
                    {
                        "title": item.get("title", ""),
                        "url": item.get("url", ""),
                        "description": item.get("description", ""),
                    }
                    for item in web_results[: int(count)]
                ],
            }

        return await asyncio.to_thread(_do_search)

    @app.post("/api/v1/market/watchlist")
    async def api_add_watchlist(
        req: WatchlistAddReq,
        x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
    ) -> dict[str, Any]:
        _require_admin(x_admin_key)
        async with refresh_lock:
            try:
                res = await asyncio.to_thread(add_watchlist_symbol, req.symbol, req.category, req.name)
                state.reload()
                return {"ok": True, "added": res}
            except Exception as exc:
                raise HTTPException(status_code=400, detail=str(exc))

    @app.delete("/api/v1/market/watchlist/{asset_key}")
    async def api_remove_watchlist(
        asset_key: str,
        x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
    ) -> dict[str, Any]:
        _require_admin(x_admin_key)
        async with refresh_lock:
            try:
                await asyncio.to_thread(remove_watchlist_symbol, asset_key)
                state.reload()
                return {"ok": True, "removed": asset_key}
            except Exception as exc:
                raise HTTPException(status_code=400, detail=str(exc))

    @app.post("/api/v1/market/refresh")
    async def api_refresh_market(
        x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
    ) -> dict[str, Any]:
        _require_admin(x_admin_key)
        async with refresh_lock:
            await asyncio.to_thread(run_pipeline)
            state.reload()
            return {"ok": True, "daily_end": str(state.daily_idr.index[-1].date())}

    @app.get("/privacy", response_class=HTMLResponse, include_in_schema=False)
    def privacy_policy() -> HTMLResponse:
        p = ROOT_DIR / "docs" / "privacy.html"
        if not p.exists():
            raise HTTPException(status_code=404, detail="Privacy policy not found.")
        return HTMLResponse(content=p.read_text(encoding="utf-8"))

    @app.get("/download/kuratha-debug.apk", include_in_schema=False)
    def download_apk() -> FileResponse:
        if os.getenv("ENABLE_APK_DOWNLOAD", "true").strip().lower() in ("0", "false", "no"):
            raise HTTPException(status_code=404, detail="Direct APK download disabled.")
        apk_path = ROOT_DIR / "dist" / "kuratha-debug.apk"
        if not apk_path.exists():
            raise HTTPException(status_code=404, detail="APK not built yet.")
        return FileResponse(
            apk_path,
            media_type="application/vnd.android.package-archive",
            filename="kuratha-debug.apk",
        )

    return app


app = create_market_app()
