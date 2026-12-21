"""Provider-agnostic async LLM tool-calling engine supporting OpenRouter and Google Gemini API."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from src.agent.prompts import build_system_prompt
from src.agent.tools import TOOL_SCHEMAS, AgentToolExecutor
from src.portfolio.core import PortfolioDB, compute_portfolio_snapshot

OPENAI_DEFAULT_BASE_URL = "https://api.openai.com/v1"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"


def get_llm_config(db_config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Resolve LLM provider, model, base_url, and API key strictly from SQLite UI settings."""
    db_cfg = db_config or {}
    db_prov = str(db_cfg.get("provider") or "").strip().lower()
    db_model = str(db_cfg.get("model") or "").strip()
    db_base = str(db_cfg.get("base_url") or "").strip().rstrip("/")
    db_key = str(db_cfg.get("api_key") or "").strip()

    provider = db_prov if db_prov in ("openrouter", "openai", "gemini") else "openrouter"
    if provider == "openrouter":
        model = db_model or "google/gemini-2.5-flash"
        effective_base = "https://openrouter.ai/api/v1"
    elif provider == "openai":
        model = db_model or "gpt-4o-mini"
        effective_base = db_base or OPENAI_DEFAULT_BASE_URL
    else:
        model = db_model or "gemini-2.5-flash"
        effective_base = GEMINI_BASE_URL

    preview = f"{db_key[:7]}…{db_key[-4:]}" if len(db_key) >= 12 else ("••••" if db_key else "")
    return {
        "provider": provider,
        "provider_setting": provider,
        "model": model,
        "base_url": effective_base,
        "base_url_setting": db_base if provider == "openai" else "",
        "configured": bool(db_key),
        "api_key": db_key,
        "key_source": "ui" if db_key else "none",
        "has_saved_key": bool(db_key),
        "key_preview": preview,
    }


def _to_gemini_tools() -> list[dict[str, Any]]:
    """Convert OpenAI-style TOOL_SCHEMAS to Gemini functionDeclarations."""
    decls = []
    for item in TOOL_SCHEMAS:
        fn = item["function"]
        params = json.loads(json.dumps(fn["parameters"]))
        decls.append({"name": fn["name"], "description": fn["description"], "parameters": params})
    return [{"functionDeclarations": decls}]


async def _call_openai_compat(
    client: httpx.AsyncClient,
    url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    provider_label: str = "OpenAI",
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        **(extra_headers or {}),
    }
    payload = {
        "model": model,
        "messages": messages,
        "tools": TOOL_SCHEMAS,
        "tool_choice": "auto",
        "temperature": 0.2,
    }
    resp = await client.post(url, headers=headers, json=payload)
    if resp.status_code >= 400:
        raise RuntimeError(f"{provider_label} HTTP {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    msg = data["choices"][0]["message"]
    return {
        "content": msg.get("content") or "",
        "tool_calls": msg.get("tool_calls") or [],
    }


def _safe_parse_args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


async def _call_gemini(
    client: httpx.AsyncClient,
    api_key: str,
    model: str,
    system_prompt: str,
    contents: list[dict[str, Any]],
) -> dict[str, Any]:
    url = f"{GEMINI_BASE_URL}/{model}:generateContent"
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "tools": _to_gemini_tools(),
        "generationConfig": {"temperature": 0.2},
    }
    resp = await client.post(url, headers=headers, json=payload)
    if resp.status_code >= 400:
        raise RuntimeError(f"Gemini HTTP {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    cand = (data.get("candidates") or [{}])[0]
    parts = (cand.get("content") or {}).get("parts") or []
    text_parts = []
    tool_calls = []
    for idx, p in enumerate(parts):
        if "text" in p and p["text"]:
            text_parts.append(p["text"])
        if "functionCall" in p:
            fc = p["functionCall"]
            tool_calls.append(
                {
                    "id": f"gem_call_{idx}_{fc['name']}",
                    "type": "function",
                    "function": {"name": fc["name"], "arguments": json.dumps(fc.get("args") or {})},
                }
            )
    return {
        "content": "\n".join(text_parts).strip(),
        "tool_calls": tool_calls,
        "raw_parts": parts,
    }


async def run_agent_turn(
    session_id: int,
    user_message: str,
    db: PortfolioDB,
    executor: AgentToolExecutor,
    max_rounds: int = 6,
    http_client: httpx.AsyncClient | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Run one complete user -> tool-calling -> assistant turn, yielding SSE events."""
    cfg = get_llm_config(db.get_llm_settings())
    if not cfg["configured"]:
        yield {
            "type": "error",
            "message": "LLM API key not configured. Open Copilot Settings (gear icon) to set your provider, model, and API key.",
        }
        return

    # Persist user message and auto-title fresh sessions
    history = db.get_chat_messages(session_id, limit=24, from_latest=True)
    if not history:
        db.rename_chat_session(session_id, user_message.strip()[:56] or "Portfolio Chat")
    db.append_chat_message(session_id, "user", user_message)

    snap = compute_portfolio_snapshot(db, executor.state.policy, executor.state.daily_idr)
    prof = db.get_investor_profile()
    sys_prompt = build_system_prompt(prof, snap, snap["as_of_date"])

    all_tool_logs: list[dict[str, Any]] = []
    all_charts: list[dict[str, Any]] = []
    any_portfolio_updated = False
    final_text = ""

    own_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=90.0)
    try:
        if cfg["provider"] == "gemini":
            gem_contents: list[dict[str, Any]] = []
            for h in history:
                role = "user" if h["role"] == "user" else "model"
                gem_contents.append({"role": role, "parts": [{"text": h["content"]}]})
            gem_contents.append({"role": "user", "parts": [{"text": user_message}]})

            for _ in range(max_rounds):
                yield {"type": "status", "message": f"Thinking ({cfg['model']})..."}
                out = await _call_gemini(client, cfg["api_key"], cfg["model"], sys_prompt, gem_contents)
                tcalls = out["tool_calls"]
                if not tcalls:
                    final_text = out["content"]
                    break
                gem_contents.append({"role": "model", "parts": out.get("raw_parts") or []})
                resp_parts = []
                for tc in tcalls:
                    fn_name = tc["function"]["name"]
                    fn_args = _safe_parse_args(tc["function"].get("arguments"))
                    yield {"type": "tool_start", "name": fn_name, "args": fn_args}
                    try:
                        res, charts, updated = await asyncio.to_thread(executor.execute, fn_name, fn_args)
                    except Exception as tool_exc:
                        res, charts, updated = {"error": str(tool_exc)}, [], False
                    all_tool_logs.append({"name": fn_name, "args": fn_args})
                    for ch in charts:
                        all_charts.append(ch)
                        yield {"type": "chart", "chart": ch}
                    if updated:
                        any_portfolio_updated = True
                        yield {"type": "portfolio_updated"}
                    yield {"type": "tool_done", "name": fn_name}
                    resp_parts.append({"functionResponse": {"name": fn_name, "response": {"result": res}}})
                gem_contents.append({"role": "user", "parts": resp_parts})
        else:
            or_msgs: list[dict[str, Any]] = [{"role": "system", "content": sys_prompt}]
            for h in history:
                or_msgs.append({"role": h["role"], "content": h["content"]})
            or_msgs.append({"role": "user", "content": user_message})

            base = (cfg.get("base_url") or (OPENAI_DEFAULT_BASE_URL if cfg["provider"] == "openai" else "https://openrouter.ai/api/v1")).rstrip("/")
            chat_url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
            extra_hdrs = (
                {"HTTP-Referer": "https://robo.srv888177.hstgr.cloud", "X-Title": "Kuratha"}
                if cfg["provider"] == "openrouter"
                else None
            )
            prov_lbl = "OpenRouter" if cfg["provider"] == "openrouter" else "OpenAI"

            for _ in range(max_rounds):
                yield {"type": "status", "message": f"Thinking ({cfg['model']})..."}
                out = await _call_openai_compat(client, chat_url, cfg["api_key"], cfg["model"], or_msgs, provider_label=prov_lbl, extra_headers=extra_hdrs)
                tcalls = out["tool_calls"]
                if not tcalls:
                    final_text = out["content"]
                    break
                or_msgs.append({"role": "assistant", "content": out["content"] or None, "tool_calls": tcalls})
                for tc in tcalls:
                    fn_name = tc["function"]["name"]
                    fn_args = _safe_parse_args(tc["function"].get("arguments"))
                    yield {"type": "tool_start", "name": fn_name, "args": fn_args}
                    try:
                        res, charts, updated = await asyncio.to_thread(executor.execute, fn_name, fn_args)
                    except Exception as tool_exc:
                        res, charts, updated = {"error": str(tool_exc)}, [], False
                    all_tool_logs.append({"name": fn_name, "args": fn_args})
                    for ch in charts:
                        all_charts.append(ch)
                        yield {"type": "chart", "chart": ch}
                    if updated:
                        any_portfolio_updated = True
                        yield {"type": "portfolio_updated"}
                    yield {"type": "tool_done", "name": fn_name}
                    or_msgs.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": json.dumps(res, default=str),
                        }
                    )

        if not final_text:
            final_text = "I completed the tool calculations above — let me know if you want me to dig deeper into any specific metric."

        saved = db.append_chat_message(
            session_id,
            "assistant",
            final_text,
            tool_calls=all_tool_logs,
            charts=all_charts,
        )
        yield {"type": "message", "message": saved, "portfolio_updated": any_portfolio_updated}
        yield {"type": "done"}
    except Exception as exc:
        yield {"type": "error", "message": str(exc)}
    finally:
        if own_client:
            await client.aclose()
