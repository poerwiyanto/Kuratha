"""Portfolio Copilot Agent chat sessions & SSE streaming routes."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.deps import AppContext, get_ctx, require_auth
from src.agent.llm import get_llm_config
from src.agent.tools import get_active_tool_schemas

router = APIRouter(dependencies=[Depends(require_auth)])


class SessionCreateReq(BaseModel):
    title: str = "New Portfolio Chat"


class ChatReq(BaseModel):
    session_id: int | None = None
    message: str


class LlmSettingsReq(BaseModel):
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    clear_api_key: bool = False
    brave_api_key: str | None = None
    clear_brave_api_key: bool = False


def _public_cfg(ctx: AppContext) -> dict[str, Any]:
    cfg = get_llm_config(ctx.db.get_llm_settings())
    return {
        "provider": cfg["provider"],
        "provider_setting": cfg["provider_setting"],
        "model": cfg["model"],
        "base_url": cfg["base_url"],
        "base_url_setting": cfg["base_url_setting"],
        "configured": cfg["configured"],
        "key_source": cfg["key_source"],
        "has_saved_key": cfg["has_saved_key"],
        "key_preview": cfg["key_preview"],
        "has_brave_key": cfg["has_brave_key"],
        "brave_key_preview": cfg["brave_key_preview"],
    }


@router.get("/api/v1/agent/status")
def api_agent_status(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ctx.state.ensure_fresh()
    pub = _public_cfg(ctx)
    return {
        **pub,
        "tools_count": len(get_active_tool_schemas(pub["has_brave_key"])),
        "data_as_of": str(ctx.state.daily_idr.index[-1].date()),
        "crisis_cache_ready": not ctx.state.crisis_df.empty,
    }


@router.get("/api/v1/agent/settings")
def api_get_agent_settings(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return _public_cfg(ctx)


@router.put("/api/v1/agent/settings")
def api_update_agent_settings(req: LlmSettingsReq, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    try:
        ctx.db.update_llm_settings(req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return _public_cfg(ctx)


@router.get("/api/v1/agent/sessions")
def api_list_sessions(ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return {"sessions": ctx.db.list_chat_sessions()}


@router.post("/api/v1/agent/sessions")
def api_create_session(req: SessionCreateReq, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    return ctx.db.create_chat_session(req.title)


@router.get("/api/v1/agent/sessions/{session_id}")
def api_get_session(session_id: int, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    if not ctx.db.get_chat_session(session_id):
        raise HTTPException(status_code=404, detail="Chat session not found.")
    active = ctx.jobs.get_active_job(session_id)
    return {
        "session_id": session_id,
        "messages": ctx.db.get_chat_messages(session_id),
        "active_job": (
            {"job_id": active.job_id, "status": active.status, "events_count": len(active.events)}
            if active is not None
            else None
        ),
    }


@router.delete("/api/v1/agent/sessions/{session_id}")
def api_delete_session(session_id: int, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    ctx.jobs.stop_job(session_id)
    if not ctx.db.delete_chat_session(session_id):
        raise HTTPException(status_code=404, detail="Chat session not found.")
    return {"deleted": True, "id": session_id}


def _sse_headers() -> dict[str, str]:
    return {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@router.post("/api/v1/agent/chat")
async def api_agent_chat(req: ChatReq, request: Request, ctx: AppContext = Depends(get_ctx)) -> StreamingResponse:
    msg = req.message.strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")
    sid = req.session_id
    if sid is None or not ctx.db.get_chat_session(sid):
        sess = ctx.db.create_chat_session(msg[:56])
        sid = sess["id"]

    # Detached background job — survives phone screen-off / SSE disconnects!
    job = ctx.jobs.start_job(sid, msg, ctx.db, ctx.executor)

    async def event_stream():
        try:
            async for idx, ev in job.subscribe(after=0):
                if await request.is_disconnected():
                    break
                yield f"id: {idx}\ndata: {json.dumps(ev, default=str)}\n\n"
        except asyncio.CancelledError:
            # Client disconnected; background job intentionally keeps running!
            return

    return StreamingResponse(event_stream(), media_type="text/event-stream", headers=_sse_headers())


@router.get("/api/v1/agent/sessions/{session_id}/stream")
async def api_stream_session_job(
    session_id: int,
    request: Request,
    after: int = 0,
    ctx: AppContext = Depends(get_ctx),
) -> StreamingResponse:
    if not ctx.db.get_chat_session(session_id):
        raise HTTPException(status_code=404, detail="Chat session not found.")
    job = ctx.jobs.get_latest_job(session_id)
    if job is None:
        async def _empty():
            yield f"data: {json.dumps({'type': 'done'})}\n\n"
        return StreamingResponse(_empty(), media_type="text/event-stream", headers=_sse_headers())

    async def event_stream():
        try:
            async for idx, ev in job.subscribe(after=after):
                if await request.is_disconnected():
                    break
                yield f"id: {idx}\ndata: {json.dumps(ev, default=str)}\n\n"
        except asyncio.CancelledError:
            return

    return StreamingResponse(event_stream(), media_type="text/event-stream", headers=_sse_headers())


@router.post("/api/v1/agent/sessions/{session_id}/stop")
def api_stop_session_job(session_id: int, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    stopped = ctx.jobs.stop_job(session_id)
    return {"ok": True, "stopped": stopped}
