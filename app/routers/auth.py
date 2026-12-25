"""Authentication (2-layer Password + optional PIN) and health check routes."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import BaseModel

from app.deps import AppContext, LOGIN_TEMPLATE_PATH, get_ctx, hash_secret_scrypt, require_auth

router = APIRouter()


class LoginReq(BaseModel):
    username: str
    password: str


class PinVerifyReq(BaseModel):
    pin: str


class PinUpdateReq(BaseModel):
    current_password: str
    new_pin: str | None = None
    clear_pin: bool = False


@router.get("/health")
def health(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ctx.state.ensure_fresh()
    return {
        "status": "ok",
        "data_as_of": str(ctx.state.daily_idr.index[-1].date()),
        "auth_enabled": ctx.auth.enabled,
        "pin_enabled": ctx.auth.has_pin(ctx.db),
    }


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request, ctx: AppContext = Depends(get_ctx)) -> Response:
    if ctx.auth.is_authenticated(request):
        return RedirectResponse("/", status_code=302)
    return HTMLResponse(LOGIN_TEMPLATE_PATH.read_text(encoding="utf-8"))


@router.post("/api/v1/auth/login")
def api_login(req: LoginReq, request: Request, response: Response, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    if not ctx.auth.enabled:
        return {"ok": True, "auth_enabled": False, "pin_required": False}
    ctx.auth.check_rate_limit(request)
    if not ctx.auth.authenticate(req.username, req.password):
        ctx.auth.record_failure(request)
        raise HTTPException(status_code=401, detail="Invalid username or password.")
    clean_user = req.username.strip()
    is_https = request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https"

    if ctx.auth.has_pin(ctx.db):
        challenge = ctx.auth.create_pin_challenge(clean_user, ttl_seconds=300)
        response.delete_cookie(ctx.auth.COOKIE_NAME, httponly=True, secure=is_https, samesite="lax")
        response.set_cookie(
            key=ctx.auth.PIN_CHALLENGE_COOKIE,
            value=challenge,
            httponly=True,
            secure=is_https,
            samesite="lax",
            max_age=300,
        )
        return {"ok": True, "pin_required": True, "username": clean_user}

    tok = ctx.auth.create_token(clean_user)
    response.set_cookie(
        key=ctx.auth.COOKIE_NAME,
        value=tok,
        httponly=True,
        secure=is_https,
        samesite="lax",
        max_age=86400 * 14,
    )
    return {"ok": True, "pin_required": False, "username": clean_user}


@router.post("/api/v1/auth/verify-pin")
def api_verify_pin(req: PinVerifyReq, request: Request, response: Response, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    if not ctx.auth.enabled:
        return {"ok": True, "auth_enabled": False}
    ctx.auth.check_rate_limit(request)
    user = ctx.auth.verify_pin_challenge(request.cookies.get(ctx.auth.PIN_CHALLENGE_COOKIE))
    if not user:
        raise HTTPException(status_code=401, detail="Password verification expired. Please sign in again.")
    if not ctx.auth.verify_pin(req.pin, ctx.db):
        ctx.auth.record_failure(request)
        raise HTTPException(status_code=401, detail="Invalid security PIN.")

    tok = ctx.auth.create_token(user)
    pin_tok = ctx.auth.create_pin_token(user)
    fresh_tok = ctx.auth.create_pin_token(user, ttl_seconds=15)
    is_https = request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https"
    response.delete_cookie(ctx.auth.PIN_CHALLENGE_COOKIE, httponly=True, secure=is_https, samesite="lax")
    response.set_cookie(
        key=ctx.auth.COOKIE_NAME,
        value=tok,
        httponly=True,
        secure=is_https,
        samesite="lax",
        max_age=86400 * 14,
    )
    # One-time 15s handoff cookie consumed on immediate /login -> / redirect so user isn't prompted twice
    response.set_cookie(
        key=ctx.auth.PIN_FRESH_COOKIE,
        value=fresh_tok,
        httponly=True,
        secure=is_https,
        samesite="lax",
        max_age=15,
    )
    return {"ok": True, "username": user, "pin_token": pin_tok}


@router.get("/api/v1/auth/session")
def api_auth_session(request: Request, response: Response, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    if not ctx.auth.is_authenticated(request):
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not ctx.auth.enabled or not ctx.auth.has_pin(ctx.db):
        return {"authenticated": True, "pin_enabled": False, "pin_unlocked": True, "pin_token": ""}

    # Consume one-time fresh handoff cookie right after /login Step 2
    fresh = request.cookies.get(ctx.auth.PIN_FRESH_COOKIE)
    user = ctx.auth.verify_pin_token(fresh)
    if user:
        is_https = request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https"
        response.delete_cookie(ctx.auth.PIN_FRESH_COOKIE, httponly=True, secure=is_https, samesite="lax")
        return {
            "authenticated": True,
            "pin_enabled": True,
            "pin_unlocked": True,
            "pin_token": ctx.auth.create_pin_token(user),
        }

    # Every fresh page/PWA open requires PIN unlock in memory
    return {"authenticated": True, "pin_enabled": True, "pin_unlocked": False, "pin_token": ""}


@router.post("/api/v1/auth/unlock-pin")
def api_unlock_pin(req: PinVerifyReq, request: Request, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    if not ctx.auth.is_authenticated(request):
        raise HTTPException(status_code=401, detail="Authentication required.")
    if not ctx.auth.enabled or not ctx.auth.has_pin(ctx.db):
        return {"ok": True, "pin_token": ""}
    ctx.auth.check_rate_limit(request)
    if not ctx.auth.verify_pin(req.pin, ctx.db):
        ctx.auth.record_failure(request)
        raise HTTPException(status_code=401, detail="Invalid security PIN.")
    user = ctx.auth.verify_token(request.cookies.get(ctx.auth.COOKIE_NAME)) or ctx.auth.username
    return {"ok": True, "username": user, "pin_token": ctx.auth.create_pin_token(user)}


@router.post("/api/v1/auth/logout")
def api_logout(request: Request, response: Response, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    is_https = request.headers.get("x-forwarded-proto") == "https" or request.url.scheme == "https"
    response.delete_cookie(ctx.auth.COOKIE_NAME, httponly=True, secure=is_https, samesite="lax")
    response.delete_cookie(ctx.auth.PIN_CHALLENGE_COOKIE, httponly=True, secure=is_https, samesite="lax")
    response.delete_cookie(ctx.auth.PIN_FRESH_COOKIE, httponly=True, secure=is_https, samesite="lax")
    return {"ok": True}


@router.get("/api/v1/auth/pin/status", dependencies=[Depends(require_auth)])
def api_pin_status(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    cfg = ctx.db.get_security_config()
    return {
        "enabled": ctx.auth.has_pin(ctx.db),
        "source": ctx.auth.pin_source(ctx.db),
        "updated_at": cfg.get("pin_updated_at"),
    }


@router.put("/api/v1/auth/pin", dependencies=[Depends(require_auth)])
def api_update_pin(req: PinUpdateReq, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    if ctx.auth.enabled and not ctx.auth.authenticate(ctx.auth.username, req.current_password):
        raise HTTPException(status_code=401, detail="Current password is incorrect.")
    if req.clear_pin:
        ctx.db.set_pin_hash("")
        return {
            "ok": True,
            "enabled": ctx.auth.has_pin(ctx.db),
            "source": ctx.auth.pin_source(ctx.db),
        }
    clean_pin = str(req.new_pin or "").strip()
    if not re.fullmatch(r"\d{4,8}", clean_pin):
        raise HTTPException(status_code=400, detail="PIN must be 4 to 8 numeric digits.")
    ctx.db.set_pin_hash(hash_secret_scrypt(clean_pin))
    return {
        "ok": True,
        "enabled": True,
        "source": "app_settings",
        "pin_token": ctx.auth.create_pin_token(ctx.auth.username),
    }
