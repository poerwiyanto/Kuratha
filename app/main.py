"""Thin FastAPI application factory for Kuratha (Daily Prices + AI Portfolio Copilot)."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.deps import (
    CACHE_DIR,
    STATIC_DIR,
    TEMPLATE_PATH,
    AppContext,
    AuthManager,
    MarketState,
)
from app.routers import agent as agent_router
from app.routers import auth as auth_router
from app.routers import portfolio as portfolio_router
from app.routers import prices as prices_router
from src.agent.jobs import AgentJobManager
from src.agent.tools import AgentToolExecutor
from src.ingestion.pipeline import run_pipeline
from src.portfolio.core import DEFAULT_DB_PATH, PortfolioDB, compute_portfolio_snapshot

logger = logging.getLogger("robo_advisor")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
WIB_TZ = timezone(timedelta(hours=7))


def create_app(
    db_path: Path | str | None = None,
    auth_enabled: bool | None = None,
    start_scheduler: bool = True,
) -> FastAPI:
    db = PortfolioDB(db_path or DEFAULT_DB_PATH)
    auth = AuthManager(auth_enabled=auth_enabled)
    state = MarketState()
    refresh_lock = asyncio.Lock()
    executor = AgentToolExecutor(db=db, state=state, cache_dir=CACHE_DIR)
    jobs = AgentJobManager()
    ctx = AppContext(db=db, auth=auth, state=state, refresh_lock=refresh_lock, executor=executor, jobs=jobs)

    async def _daily_refresh_loop() -> None:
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
                    if db.get_nav_state().get("locked"):
                        snap = compute_portfolio_snapshot(
                            db, state.policy, state.daily_idr, watchlist=state.watchlist
                        )
                        db.record_nav_snapshot(snap["as_of_date"], float(snap["total_market_idr"]), float(snap["sgdidr_rate"]))
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Scheduled daily refresh failed: %s", exc)
                await asyncio.sleep(3600)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        task = asyncio.create_task(_daily_refresh_loop()) if start_scheduler else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="Kuratha", lifespan=lifespan)
    app.state.ctx = ctx

    STATIC_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    app.include_router(auth_router.router)
    app.include_router(prices_router.router)
    app.include_router(portfolio_router.router)
    app.include_router(agent_router.router)

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest() -> Response:
        return FileResponse(
            STATIC_DIR / "manifest.webmanifest",
            media_type="application/manifest+json",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/sw.js", include_in_schema=False)
    def service_worker() -> Response:
        return FileResponse(
            STATIC_DIR / "sw.js",
            media_type="application/javascript",
            headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
        )

    @app.get("/offline.html", include_in_schema=False)
    def offline_page() -> Response:
        return FileResponse(
            STATIC_DIR / "offline.html",
            media_type="text/html",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/", response_class=HTMLResponse)
    def root_page(request: Request) -> Response:
        if not auth.is_authenticated(request):
            return RedirectResponse("/login", status_code=302)
        return HTMLResponse(TEMPLATE_PATH.read_text(encoding="utf-8"))

    return app


app = create_app()
