"""Provider-agnostic async LLM tool-calling engine supporting OpenRouter and Google Gemini API."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from typing import Any

import httpx

from src.agent.prompts import build_system_prompt
from src.agent.tools import AgentToolExecutor, get_active_tool_schemas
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
    brave_key = str(db_cfg.get("brave_api_key") or "").strip()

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
    brave_preview = f"{brave_key[:7]}…{brave_key[-4:]}" if len(brave_key) >= 12 else ("••••" if brave_key else "")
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
        "brave_api_key": brave_key,
        "has_brave_key": bool(brave_key),
        "brave_key_preview": brave_preview,
    }


def _to_gemini_tools(tool_schemas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert OpenAI-style tool schemas to Gemini functionDeclarations."""
    decls = []
    for item in tool_schemas:
        fn = item["function"]
        params = json.loads(json.dumps(fn["parameters"]))
        decls.append({"name": fn["name"], "description": fn["description"], "parameters": params})
    return [{"functionDeclarations": decls}]


_THINK_TAG_RE = re.compile(r"<think>(.*?)</think>", flags=re.DOTALL | re.IGNORECASE)


def _extract_think_tags(content: str) -> tuple[str, str]:
    """Split embedded <think>...</think> blocks from final visible assistant content."""
    if not content or "<think>" not in content.lower():
        return content, ""
    thoughts = [m.strip() for m in _THINK_TAG_RE.findall(content) if m and m.strip()]
    cleaned = _THINK_TAG_RE.sub("", content).strip()
    return cleaned, "\n\n".join(thoughts)


def _extract_openai_reasoning(msg: dict[str, Any], usage: dict[str, Any] | None = None) -> tuple[str, int]:
    """Extract reasoning text & token count from OpenRouter / DeepSeek / OpenAI-compatible responses."""
    chunks: list[str] = []
    for k in ("reasoning", "reasoning_content"):
        val = msg.get(k)
        if isinstance(val, str) and val.strip():
            chunks.append(val.strip())
    details = msg.get("reasoning_details")
    if isinstance(details, list) and not chunks:
        for item in details:
            if not isinstance(item, dict):
                continue
            txt = item.get("text") or item.get("summary") or ""
            if isinstance(txt, str) and txt.strip():
                chunks.append(txt.strip())
    tokens = 0
    if isinstance(usage, dict):
        ctd = usage.get("completion_tokens_details") or {}
        if isinstance(ctd, dict):
            try:
                tokens = max(0, int(ctd.get("reasoning_tokens") or 0))
            except (TypeError, ValueError):
                tokens = 0
    return "\n\n".join(chunks).strip(), tokens


async def _call_openai_compat(
    client: httpx.AsyncClient,
    url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tool_schemas: list[dict[str, Any]],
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
        "tools": tool_schemas,
        "tool_choice": "auto",
        "temperature": 0.2,
    }
    resp = await client.post(url, headers=headers, json=payload)
    if resp.status_code >= 400:
        raise RuntimeError(f"{provider_label} HTTP {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    msg = data["choices"][0]["message"]
    raw_content = msg.get("content") or ""
    reasoning_txt, reasoning_tokens = _extract_openai_reasoning(msg, data.get("usage"))
    cleaned_content, tag_thought = _extract_think_tags(raw_content)
    if tag_thought:
        reasoning_txt = f"{reasoning_txt}\n\n{tag_thought}".strip() if reasoning_txt else tag_thought
    return {
        "content": cleaned_content,
        "reasoning": reasoning_txt,
        "reasoning_tokens": reasoning_tokens,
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
    tool_schemas: list[dict[str, Any]],
) -> dict[str, Any]:
    url = f"{GEMINI_BASE_URL}/{model}:generateContent"
    headers = {"x-goog-api-key": api_key, "Content-Type": "application/json"}
    payload = {
        "systemInstruction": {"parts": [{"text": system_prompt}]},
        "contents": contents,
        "tools": _to_gemini_tools(tool_schemas),
        "generationConfig": {"temperature": 0.2, "thinkingConfig": {"includeThoughts": True}},
    }
    resp = await client.post(url, headers=headers, json=payload)
    if resp.status_code == 400 and "thinking" in (resp.text or "").lower():
        # Retry gracefully for Gemini models that do not support thinkingConfig
        payload["generationConfig"] = {"temperature": 0.2}
        resp = await client.post(url, headers=headers, json=payload)
    if resp.status_code >= 400:
        raise RuntimeError(f"Gemini HTTP {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    cand = (data.get("candidates") or [{}])[0]
    parts = (cand.get("content") or {}).get("parts") or []
    text_parts = []
    thought_parts = []
    tool_calls = []
    for idx, p in enumerate(parts):
        if "text" in p and p["text"]:
            if p.get("thought") is True:
                thought_parts.append(p["text"])
            else:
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
    usage_meta = data.get("usageMetadata") or {}
    try:
        thoughts_tok = max(0, int(usage_meta.get("thoughtsTokenCount") or 0))
    except (TypeError, ValueError):
        thoughts_tok = 0
    return {
        "content": "\n".join(text_parts).strip(),
        "reasoning": "\n\n".join(t.strip() for t in thought_parts if t and t.strip()).strip(),
        "reasoning_tokens": thoughts_tok,
        "tool_calls": tool_calls,
        "raw_parts": parts,
    }


async def _await_cancellable(coro: Any, cancel_event: asyncio.Event | None) -> Any:
    """Await a coroutine while aborting immediately if cancel_event is triggered."""
    if cancel_event is None:
        return await coro
    if cancel_event.is_set():
        coro.close()
        raise asyncio.CancelledError("Stopped by user")
    task = asyncio.create_task(coro)
    waiter = asyncio.create_task(cancel_event.wait())
    try:
        done, _ = await asyncio.wait({task, waiter}, return_when=asyncio.FIRST_COMPLETED)
        if waiter in done:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            raise asyncio.CancelledError("Stopped by user")
        return task.result()
    finally:
        waiter.cancel()


async def run_agent_turn(
    session_id: int,
    user_message: str,
    db: PortfolioDB,
    executor: AgentToolExecutor,
    max_rounds: int = 6,
    http_client: httpx.AsyncClient | None = None,
    cancel_event: asyncio.Event | None = None,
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

    snap = compute_portfolio_snapshot(db, executor.state.policy, executor.state.daily_idr, watchlist=executor.state.watchlist)
    prof = db.get_investor_profile()
    active_tools = get_active_tool_schemas(cfg["has_brave_key"])
    sys_prompt = build_system_prompt(prof, snap, snap["as_of_date"], web_search_enabled=cfg["has_brave_key"])

    all_tool_logs: list[dict[str, Any]] = []
    all_charts: list[dict[str, Any]] = []
    all_reasoning: list[str] = []
    total_reasoning_tokens = 0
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
                if cancel_event and cancel_event.is_set():
                    raise asyncio.CancelledError("Stopped by user")
                yield {"type": "status", "message": f"Thinking ({cfg['model']})..."}
                out = await _await_cancellable(
                    _call_gemini(client, cfg["api_key"], cfg["model"], sys_prompt, gem_contents, active_tools),
                    cancel_event,
                )
                if out.get("reasoning"):
                    all_reasoning.append(out["reasoning"])
                    total_reasoning_tokens += int(out.get("reasoning_tokens") or 0)
                    yield {
                        "type": "thinking",
                        "text": out["reasoning"],
                        "tokens": int(out.get("reasoning_tokens") or 0),
                        "total_tokens": total_reasoning_tokens,
                    }
                tcalls = out["tool_calls"]
                if not tcalls:
                    final_text = out["content"]
                    break
                gem_contents.append({"role": "model", "parts": out.get("raw_parts") or []})
                resp_parts = []
                for tc in tcalls:
                    if cancel_event and cancel_event.is_set():
                        raise asyncio.CancelledError("Stopped by user")
                    fn_name = tc["function"]["name"]
                    fn_args = _safe_parse_args(tc["function"].get("arguments"))
                    yield {"type": "tool_start", "name": fn_name, "args": fn_args}
                    try:
                        res, charts, updated = await _await_cancellable(
                            asyncio.to_thread(executor.execute, fn_name, fn_args),
                            cancel_event,
                        )
                    except asyncio.CancelledError:
                        raise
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
                {"HTTP-Referer": "https://github.com/poerwiyanto/Kuratha", "X-Title": "Kuratha"}
                if cfg["provider"] == "openrouter"
                else None
            )
            prov_lbl = "OpenRouter" if cfg["provider"] == "openrouter" else "OpenAI"

            for _ in range(max_rounds):
                if cancel_event and cancel_event.is_set():
                    raise asyncio.CancelledError("Stopped by user")
                yield {"type": "status", "message": f"Thinking ({cfg['model']})..."}
                out = await _await_cancellable(
                    _call_openai_compat(client, chat_url, cfg["api_key"], cfg["model"], or_msgs, active_tools, provider_label=prov_lbl, extra_headers=extra_hdrs),
                    cancel_event,
                )
                if out.get("reasoning"):
                    all_reasoning.append(out["reasoning"])
                    total_reasoning_tokens += int(out.get("reasoning_tokens") or 0)
                    yield {
                        "type": "thinking",
                        "text": out["reasoning"],
                        "tokens": int(out.get("reasoning_tokens") or 0),
                        "total_tokens": total_reasoning_tokens,
                    }
                tcalls = out["tool_calls"]
                if not tcalls:
                    final_text = out["content"]
                    break
                or_msgs.append({"role": "assistant", "content": out["content"] or None, "tool_calls": tcalls})
                for tc in tcalls:
                    if cancel_event and cancel_event.is_set():
                        raise asyncio.CancelledError("Stopped by user")
                    fn_name = tc["function"]["name"]
                    fn_args = _safe_parse_args(tc["function"].get("arguments"))
                    yield {"type": "tool_start", "name": fn_name, "args": fn_args}
                    try:
                        res, charts, updated = await _await_cancellable(
                            asyncio.to_thread(executor.execute, fn_name, fn_args),
                            cancel_event,
                        )
                    except asyncio.CancelledError:
                        raise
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

        combined_reasoning = "\n\n---\n\n".join(all_reasoning).strip()
        saved = db.append_chat_message(
            session_id,
            "assistant",
            final_text,
            tool_calls=all_tool_logs,
            charts=all_charts,
            reasoning=combined_reasoning,
            reasoning_tokens=total_reasoning_tokens,
        )
        yield {"type": "message", "message": saved, "portfolio_updated": any_portfolio_updated}
        yield {"type": "done"}
    except asyncio.CancelledError:
        combined_reasoning = "\n\n---\n\n".join(all_reasoning).strip()
        db.append_chat_message(
            session_id,
            "assistant",
            "*Stopped by user.*",
            tool_calls=all_tool_logs,
            charts=all_charts,
            reasoning=combined_reasoning,
            reasoning_tokens=total_reasoning_tokens,
        )
        return
    except Exception as exc:
        yield {"type": "error", "message": str(exc)}
    finally:
        if own_client:
            await client.aclose()
