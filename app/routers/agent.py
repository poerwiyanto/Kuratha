"""Portfolio Copilot Agent chat sessions & SSE streaming routes."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.deps import AppContext, get_ctx, require_auth
from src.agent.llm import get_llm_config, run_agent_turn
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
    return {"session_id": session_id, "messages": ctx.db.get_chat_messages(session_id)}


@router.delete("/api/v1/agent/sessions/{session_id}")
def api_delete_session(session_id: int, ctx: AppContext = Depends(get_ctx)) -> dict[str, Any]:
    if not ctx.db.delete_chat_session(session_id):
        raise HTTPException(status_code=404, detail="Chat session not found.")
    return {"deleted": True, "id": session_id}


@router.post("/api/v1/agent/chat")
async def api_agent_chat(req: ChatReq, ctx: AppContext = Depends(get_ctx)) -> StreamingResponse:
    msg = req.message.strip()
    if not msg:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")
    sid = req.session_id
    if sid is None or not ctx.db.get_chat_session(sid):
        sess = ctx.db.create_chat_session(msg[:56])
        sid = sess["id"]

    async def event_stream():
        yield f"data: {json.dumps({'type': 'session', 'session_id': sid})}\n\n"
        async for ev in run_agent_turn(sid, msg, ctx.db, ctx.executor):
            yield f"data: {json.dumps(ev, default=str)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")
