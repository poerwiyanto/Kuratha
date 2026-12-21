"""Authentication and health check routes."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel

from app.deps import AppContext, LOGIN_TEMPLATE_PATH, get_ctx

router = APIRouter()


class LoginReq(BaseModel):
    username: str
    password: str


@router.get("/health")
def health(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ctx.state.ensure_fresh()
    return {
        "status": "ok",
        "data_as_of": str(ctx.state.daily_idr.index[-1].date()),
        "auth_enabled": ctx.auth.enabled,
    }


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, ctx: AppContext = Depends(get_ctx)) -> Response:
    if ctx.auth.is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    return HTMLResponse(LOGIN_TEMPLATE_PATH.read_text(encoding="utf-8"))


@router.post("/api/v1/auth/login")
def api_login(req: LoginReq, request: Request, response: Response, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    if not ctx.auth.enabled:
        return {"ok": True, "auth_enabled": False}
    ctx.auth.check_rate_limit(request)
    if not ctx.auth.authenticate(req.username, req.password):
        ctx.auth.record_failure(request)
        raise HTTPException(status_code=401, detail="Invalid username or password.")
    clean_user = req.username.strip()
    tok = ctx.auth.create_token(clean_user)
    is_https = request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https"
    response.set_cookie(
        key=ctx.auth.COOKIE_NAME,
        value=tok,
        httponly=True,
        secure=is_https,
        samesite="lax",
        max_age=86400 * 14,
    )
    return {"ok": True, "username": clean_user}


@router.post("/api/v1/auth/logout")
def api_logout(request: Request, response: Response, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    is_https = request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https"
    response.delete_cookie(ctx.auth.COOKIE_NAME, httponly=True, secure=is_https, samesite="lax")
    return {"ok": True}
