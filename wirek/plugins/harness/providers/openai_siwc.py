# -*- coding: utf-8 -*-
"""OpenAI Sign in with ChatGPT (SIWC) Responses API 流式 Provider。

遵循 OpenAI SIWC 推理规范：
- 端点: POST https://api.openai.com/v1/responses
- 鉴权: Authorization: Bearer <SIWC_ACCESS_TOKEN>（自动刷新过期 Token）
- 必需参数: store=false, stream=true
"""
from __future__ import annotations

import json
import os
from typing import Any, Callable, Iterable

from ..state import get_system_texts
from .base import ModelTurnResult, ProviderTransientError, StreamChunk, iter_sse_events
from .siwc_auth import SiwcTokenStore, get_valid_access_token

SIWC_DEFAULT_BASE_URL = "https://api.openai.com/v1"
SIWC_DEFAULT_MODEL = "gpt-5.4"


def build_responses_payload(
    hctx: dict[str, Any],
    *,
    model: str,
    tools: list[dict[str, Any]] | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    stream: bool = True,
) -> dict[str, Any]:
    """将 Wirek harness context 翻译为 OpenAI Responses API 请求体。"""
    input_items: list[dict[str, Any]] = []
    for m in hctx.get("messages") or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user")
        if role == "assistant":
            text = str(m.get("content") or "")
            if text:
                input_items.append({"role": "assistant", "content": text})
            for idx, tc in enumerate(m.get("tool_calls") or []):
                if not isinstance(tc, dict):
                    continue
                args = tc.get("arguments")
                arg_str = args if isinstance(args, str) else json.dumps(args or {}, ensure_ascii=False)
                input_items.append({
                    "type": "function_call",
                    "call_id": str(tc.get("id") or f"call_{idx}"),
                    "name": str(tc.get("name") or ""),
                    "arguments": arg_str,
                })
        elif role == "tool":
            input_items.append({
                "type": "function_call_output",
                "call_id": str(m.get("tool_call_id") or ""),
                "output": str(m.get("content") or ""),
            })
        else:
            imgs = m.get("images") or []
            if imgs:
                parts: list[dict[str, Any]] = []
                if m.get("content"):
                    parts.append({"type": "input_text", "text": str(m["content"])})
                for img in imgs:
                    if isinstance(img, str) and img:
                        parts.append({"type": "input_image", "image_url": img})
                input_items.append({"role": role, "content": parts})
            else:
                input_items.append({"role": role, "content": str(m.get("content") or "")})

    payload: dict[str, Any] = {
        "model": model or SIWC_DEFAULT_MODEL,
        "input": input_items,
        "store": False,
        "stream": bool(stream),
    }

    sys_texts = get_system_texts(hctx)
    if sys_texts:
        payload["instructions"] = "\n\n---\n\n".join(sys_texts)
    if temperature is not None:
        payload["temperature"] = float(temperature)
    if max_tokens is not None and int(max_tokens) > 0:
        payload["max_output_tokens"] = int(max_tokens)

    eff_tools = tools if tools is not None else (hctx.get("capabilities", {}).get("active_tools") or [])
    if eff_tools:
        payload["tools"] = [
            {
                "type": "function",
                "name": str(t.get("name") or ""),
                "description": str(t.get("description") or ""),
                "parameters": t.get("parameters") or {"type": "object", "properties": {}},
            }
            for t in eff_tools
            if isinstance(t, dict) and t.get("name")
        ]
    return payload


def _normalize_responses_usage(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict) or not raw:
        return {}
    inp = int(raw.get("input_tokens") or 0)
    out = int(raw.get("output_tokens") or 0)
    tot = int(raw.get("total_tokens") or (inp + out))
    details = raw.get("input_tokens_details") if isinstance(raw.get("input_tokens_details"), dict) else {}
    cached = int(details.get("cached_tokens") or 0)
    return {
        "input_tokens": inp,
        "output_tokens": out,
        "total_tokens": tot,
        "cached_tokens": cached,
    }


def parse_responses_sse_events(
    events: Iterable[tuple[str, str]],
    *,
    on_chunk: Callable[[StreamChunk], None] | None = None,
) -> ModelTurnResult:
    """解析 OpenAI Responses API SSE 事件流并组装 ModelTurnResult。"""
    text_parts: list[str] = []
    thinking_parts: list[str] = []
    fn_calls_by_item: dict[str, dict[str, Any]] = {}
    fn_order: list[str] = []
    final_tool_calls: list[dict[str, Any]] = []
    emitted_call_ids: set[str] = set()
    usage: dict[str, Any] = {}
    stop_reason = ""
    raw_completed: dict[str, Any] = {}

    def _emit(chunk: StreamChunk) -> None:
        if on_chunk is not None:
            on_chunk(chunk)

    for ev_name, data_str in events:
        s = (data_str or "").strip()
        if not s or s == "[DONE]":
            continue
        try:
            obj = json.loads(s)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue

        ev_type = str(obj.get("type") or ev_name or "")

        if ev_type == "response.output_text.delta":
            delta = str(obj.get("delta") or "")
            if delta:
                text_parts.append(delta)
                _emit(StreamChunk(kind="text", text=delta))

        elif ev_type in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
            delta = str(obj.get("delta") or "")
            if delta:
                thinking_parts.append(delta)
                _emit(StreamChunk(kind="thinking", text=delta))

        elif ev_type == "response.output_item.added":
            item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
            if item.get("type") == "function_call":
                item_id = str(item.get("id") or item.get("call_id") or f"fc_{len(fn_order)}")
                if item_id not in fn_calls_by_item:
                    fn_order.append(item_id)
                fn_calls_by_item[item_id] = {
                    "id": str(item.get("call_id") or item_id),
                    "name": str(item.get("name") or ""),
                    "arg_buf": str(item.get("arguments") or ""),
                }

        elif ev_type == "response.function_call_arguments.delta":
            item_id = str(obj.get("item_id") or "")
            delta = str(obj.get("delta") or "")
            if item_id:
                slot = fn_calls_by_item.setdefault(item_id, {"id": item_id, "name": "", "arg_buf": ""})
                if item_id not in fn_order:
                    fn_order.append(item_id)
                slot["arg_buf"] += delta

        elif ev_type == "response.output_item.done":
            item = obj.get("item") if isinstance(obj.get("item"), dict) else {}
            if item.get("type") == "function_call":
                item_id = str(item.get("id") or item.get("call_id") or "")
                slot = fn_calls_by_item.get(item_id) or {}
                call_id = str(item.get("call_id") or slot.get("id") or item_id or f"call_{len(final_tool_calls)}")
                name = str(item.get("name") or slot.get("name") or "")
                raw_args = item.get("arguments") if item.get("arguments") not in (None, "") else slot.get("arg_buf", "")
                if isinstance(raw_args, str):
                    try:
                        parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                    except Exception:
                        parsed_args = {"_raw": raw_args}
                elif isinstance(raw_args, dict):
                    parsed_args = raw_args
                else:
                    parsed_args = {}
                tc = {"id": call_id, "name": name, "arguments": parsed_args}
                if call_id not in emitted_call_ids:
                    emitted_call_ids.add(call_id)
                    final_tool_calls.append(tc)
                    _emit(StreamChunk(kind="tool_call", tool_call=tc))

        elif ev_type == "response.completed":
            resp_obj = obj.get("response") if isinstance(obj.get("response"), dict) else {}
            raw_completed = resp_obj
            usage = _normalize_responses_usage(resp_obj.get("usage") or {})
            if usage:
                _emit(StreamChunk(kind="usage", usage=usage))
            status = str(resp_obj.get("status") or "completed")
            stop_reason = "tool_calls" if final_tool_calls else ("stop" if status == "completed" else status)

        elif ev_type in ("response.failed", "error"):
            err_obj = obj.get("error") or (obj.get("response") or {}).get("error") or {}
            msg = str(err_obj.get("message") if isinstance(err_obj, dict) else err_obj or "Responses API 执行失败")
            code = str(err_obj.get("code") if isinstance(err_obj, dict) else "")
            if code in ("rate_limit_exceeded", "server_error"):
                raise ProviderTransientError(f"SIWC Responses API 瞬时错误 ({code}): {msg}")
            raise RuntimeError(f"SIWC Responses API 失败: {msg}")

    # 兜底收集未触发 output_item.done 的函数调用
    for item_id in fn_order:
        slot = fn_calls_by_item[item_id]
        cid = str(slot.get("id") or item_id)
        if cid in emitted_call_ids:
            continue
        raw_args = str(slot.get("arg_buf") or "")
        try:
            parsed_args = json.loads(raw_args) if raw_args.strip() else {}
        except Exception:
            parsed_args = {"_raw": raw_args}
        tc = {"id": cid, "name": str(slot.get("name") or ""), "arguments": parsed_args}
        emitted_call_ids.add(cid)
        final_tool_calls.append(tc)
        _emit(StreamChunk(kind="tool_call", tool_call=tc))

    if not stop_reason:
        stop_reason = "tool_calls" if final_tool_calls else "stop"
    _emit(StreamChunk(kind="done", stop_reason=stop_reason))

    return ModelTurnResult(
        text="".join(text_parts),
        thinking="".join(thinking_parts),
        tool_calls=final_tool_calls,
        usage=usage,
        stop_reason=stop_reason,
        raw=raw_completed,
    )


def invoke_openai_siwc(
    *,
    model: str,
    hctx: dict[str, Any],
    tools: list[dict[str, Any]] | None = None,
    api_key: str = "",
    base_url: str = "",
    temperature: float | None = None,
    max_tokens: int | None = None,
    timeout_s: float = 120.0,
    stream: bool = True,
    on_chunk: Callable[[StreamChunk], None] | None = None,
    cancel_token: Any = None,
    store: SiwcTokenStore | None = None,
) -> ModelTurnResult:
    """调用 OpenAI Responses API（使用 SIWC OAuth Access Token，401 自动续期重试一次）。"""
    st = store or SiwcTokenStore()
    explicit_token = (api_key or os.environ.get("OPENAI_SIWC_ACCESS_TOKEN", "")).strip()

    url_base = (base_url or os.environ.get("OPENAI_SIWC_BASE_URL") or SIWC_DEFAULT_BASE_URL).rstrip("/")
    url = url_base if url_base.endswith("/responses") else f"{url_base}/responses"

    # SIWC 协议要求推理始终携带 store=False, stream=True
    payload = build_responses_payload(
        hctx,
        model=model or SIWC_DEFAULT_MODEL,
        tools=tools,
        temperature=temperature,
        max_tokens=max_tokens,
        stream=True,
    )

    def _call_with_token(tok: str) -> ModelTurnResult:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {tok}",
        }
        events = iter_sse_events(url, headers, payload, timeout_s=timeout_s, cancel_token=cancel_token)
        return parse_responses_sse_events(events, on_chunk=on_chunk)

    token = explicit_token or get_valid_access_token(st)
    try:
        return _call_with_token(token)
    except RuntimeError as exc:
        # 若令牌在服务端提前失效（HTTP 401）且本地存在 refresh_token，自动强制刷新并重试一次
        if not explicit_token and "HTTP 401" in str(exc) and st.load().get("refresh_token"):
            fresh = get_valid_access_token(st, force_refresh=True)
            return _call_with_token(fresh)
        raise


__all__ = [
    "SIWC_DEFAULT_BASE_URL",
    "SIWC_DEFAULT_MODEL",
    "build_responses_payload",
    "invoke_openai_siwc",
    "parse_responses_sse_events",
]
