# -*- coding: utf-8 -*-
"""Anthropic Messages API Provider（原生支持 Prompt Caching、Thinking 与 SSE 流式）。"""

from __future__ import annotations

import json
import os
from typing import Any, Callable

from .base import ModelTurnResult, StreamChunk, iter_sse_events, post_json


def build_anthropic_payload(
    hctx: dict[str, Any],
    *,
    model: str,
    tools: list[dict[str, Any]] | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    stream: bool = False,
) -> dict[str, Any]:
    system_entries: list[dict[str, Any]] = []
    for blk in hctx.get("system") or []:
        if isinstance(blk, dict):
            txt = str(blk.get("text") or "").strip()
            if not txt:
                continue
            item: dict[str, Any] = {"type": "text", "text": txt}
            if blk.get("cache", True):
                item["cache_control"] = {"type": "ephemeral"}
            system_entries.append(item)
        elif isinstance(blk, str) and blk.strip():
            system_entries.append({"type": "text", "text": blk.strip()})

    messages: list[dict[str, Any]] = []
    for m in hctx.get("messages") or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user")
        if role == "assistant":
            blocks: list[dict[str, Any]] = []
            if m.get("content"):
                blocks.append({"type": "text", "text": str(m["content"])})
            for idx, tc in enumerate(m.get("tool_calls") or []):
                blocks.append({
                    "type": "tool_use",
                    "id": str(tc.get("id") or f"toolu_{idx}"),
                    "name": str(tc.get("name") or ""),
                    "input": tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {},
                })
            messages.append({"role": "assistant", "content": blocks or [{"type": "text", "text": ""}]})
        elif role == "tool":
            block: dict[str, Any] = {
                "type": "tool_result",
                "tool_use_id": str(m.get("tool_call_id") or ""),
                "content": str(m.get("content") or ""),
            }
            if m.get("is_error"):
                block["is_error"] = True
            if messages and messages[-1]["role"] == "user" and isinstance(messages[-1]["content"], list):
                messages[-1]["content"].append(block)
            else:
                messages.append({"role": "user", "content": [block]})
        else:
            messages.append({"role": "user", "content": str(m.get("content") or "")})

    payload: dict[str, Any] = {
        "model": model,
        "max_tokens": int(max_tokens) if max_tokens and int(max_tokens) > 0 else 4096,
        "messages": messages,
    }
    if system_entries:
        # Anthropic 允许最多 4 个 cache_control 断点，仅在最后一个可缓存 system block 上标记即可
        for item in system_entries[:-1]:
            item.pop("cache_control", None)
        payload["system"] = system_entries
    if temperature is not None:
        payload["temperature"] = float(temperature)
    if stream:
        payload["stream"] = True

    eff_tools = tools if tools is not None else (hctx.get("capabilities", {}).get("active_tools") or [])
    if eff_tools:
        tool_defs = [
            {
                "name": t["name"],
                "description": t.get("description") or "",
                "input_schema": t.get("parameters") or {"type": "object", "properties": {}},
            }
            for t in eff_tools
            if isinstance(t, dict) and t.get("name")
        ]
        if tool_defs:
            tool_defs[-1]["cache_control"] = {"type": "ephemeral"}
            payload["tools"] = tool_defs
    return payload


def _normalize_usage(raw: dict[str, Any]) -> dict[str, Any]:
    if not raw:
        return {}
    inp = int(raw.get("input_tokens") or 0)
    out = int(raw.get("output_tokens") or 0)
    cached = int(raw.get("cache_read_input_tokens") or 0)
    return {
        "input_tokens": inp,
        "output_tokens": out,
        "total_tokens": inp + out,
        "cached_tokens": cached,
    }


def parse_anthropic_response(data: dict[str, Any]) -> ModelTurnResult:
    texts: list[str] = []
    thinkings: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for idx, blk in enumerate(data.get("content") or []):
        if not isinstance(blk, dict):
            continue
        btype = blk.get("type")
        if btype == "text":
            texts.append(str(blk.get("text") or ""))
        elif btype == "thinking":
            thinkings.append(str(blk.get("thinking") or blk.get("text") or ""))
        elif btype == "tool_use":
            tool_calls.append({
                "id": str(blk.get("id") or f"toolu_{idx}"),
                "name": str(blk.get("name") or ""),
                "arguments": blk.get("input") if isinstance(blk.get("input"), dict) else {},
            })
    return ModelTurnResult(
        text="\n".join(t for t in texts if t),
        thinking="\n".join(t for t in thinkings if t),
        tool_calls=tool_calls,
        usage=_normalize_usage(data.get("usage") if isinstance(data.get("usage"), dict) else {}),
        stop_reason=str(data.get("stop_reason") or ""),
        raw=data,
    )


def invoke_anthropic(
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
) -> ModelTurnResult:
    key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
    if not key:
        raise RuntimeError("缺少 Anthropic API Key：请配置参数或设置环境变量 ANTHROPIC_API_KEY")
    url_base = (base_url or os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com/v1").rstrip("/")
    url = url_base if url_base.endswith("/messages") else f"{url_base}/messages"
    headers = {
        "Content-Type": "application/json",
        "x-api-key": key,
        "anthropic-version": "2023-06-01",
    }
    eff_model = model or "claude-3-5-sonnet-latest"
    if not stream or on_chunk is None:
        payload = build_anthropic_payload(
            hctx, model=eff_model, tools=tools, temperature=temperature, max_tokens=max_tokens, stream=False
        )
        return parse_anthropic_response(post_json(url, headers, payload, timeout_s))

    payload = build_anthropic_payload(
        hctx, model=eff_model, tools=tools, temperature=temperature, max_tokens=max_tokens, stream=True
    )
    texts: list[str] = []
    thinkings: list[str] = []
    blocks: dict[int, dict[str, Any]] = {}
    usage: dict[str, Any] = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cached_tokens": 0}
    stop_reason = ""

    for ev_name, raw_data in iter_sse_events(url, headers, payload, timeout_s, cancel_token=cancel_token):
        try:
            ev = json.loads(raw_data)
        except Exception:
            continue
        etype = ev_name or str(ev.get("type") or "")
        if etype == "message_start":
            msg = ev.get("message") if isinstance(ev.get("message"), dict) else {}
            u = _normalize_usage(msg.get("usage") if isinstance(msg.get("usage"), dict) else {})
            for k, v in u.items():
                usage[k] = v
        elif etype == "content_block_start":
            idx = int(ev.get("index", 0))
            cb = ev.get("content_block") if isinstance(ev.get("content_block"), dict) else {}
            blocks[idx] = {
                "type": cb.get("type"),
                "id": str(cb.get("id") or f"toolu_{idx}"),
                "name": str(cb.get("name") or ""),
                "input_parts": [],
            }
        elif etype == "content_block_delta":
            idx = int(ev.get("index", 0))
            delta = ev.get("delta") if isinstance(ev.get("delta"), dict) else {}
            dtype = delta.get("type")
            if dtype == "thinking_delta" and delta.get("thinking"):
                t = str(delta["thinking"])
                thinkings.append(t)
                on_chunk(StreamChunk(kind="thinking", text=t))
            elif dtype == "text_delta" and delta.get("text"):
                t = str(delta["text"])
                texts.append(t)
                on_chunk(StreamChunk(kind="text", text=t))
            elif dtype == "input_json_delta" and delta.get("partial_json"):
                if idx in blocks:
                    blocks[idx]["input_parts"].append(str(delta["partial_json"]))
        elif etype == "message_delta":
            delta = ev.get("delta") if isinstance(ev.get("delta"), dict) else {}
            if delta.get("stop_reason"):
                stop_reason = str(delta["stop_reason"])
            u = ev.get("usage") if isinstance(ev.get("usage"), dict) else {}
            if u.get("output_tokens"):
                usage["output_tokens"] = int(u["output_tokens"])
                usage["total_tokens"] = usage["input_tokens"] + usage["output_tokens"]

    tool_calls: list[dict[str, Any]] = []
    for idx in sorted(blocks.keys()):
        b = blocks[idx]
        if b.get("type") != "tool_use":
            continue
        raw_in = "".join(b["input_parts"]).strip()
        try:
            args = json.loads(raw_in) if raw_in else {}
        except Exception:
            args = {"_raw": raw_in}
        tool_calls.append({
            "id": b["id"],
            "name": b["name"],
            "arguments": args if isinstance(args, dict) else {"value": args},
        })

    return ModelTurnResult(
        text="".join(texts),
        thinking="".join(thinkings),
        tool_calls=tool_calls,
        usage=usage,
        stop_reason=stop_reason,
    )
