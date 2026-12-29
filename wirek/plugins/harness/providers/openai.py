# -*- coding: utf-8 -*-
"""OpenAI / OpenAI-Compatible Provider（支持真 SSE 流式与非流式回退）。"""

from __future__ import annotations

import json
import os
from typing import Any, Callable

from ..state import get_system_texts
from .base import ModelTurnResult, StreamChunk, iter_sse_events, post_json


def build_openai_payload(
    hctx: dict[str, Any],
    *,
    model: str,
    tools: list[dict[str, Any]] | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
    stream: bool = False,
) -> dict[str, Any]:
    messages: list[dict[str, Any]] = []
    sys_texts = get_system_texts(hctx)
    if sys_texts:
        messages.append({"role": "system", "content": "\n\n---\n\n".join(sys_texts)})

    for m in hctx.get("messages") or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user")
        if role == "assistant":
            msg: dict[str, Any] = {"role": "assistant", "content": m.get("content") or ""}
            tcs = m.get("tool_calls") or []
            if tcs:
                msg["tool_calls"] = [
                    {
                        "id": str(tc.get("id") or f"call_{idx}"),
                        "type": "function",
                        "function": {
                            "name": str(tc.get("name") or ""),
                            "arguments": json.dumps(tc.get("arguments") or {}, ensure_ascii=False)
                            if not isinstance(tc.get("arguments"), str)
                            else tc.get("arguments"),
                        },
                    }
                    for idx, tc in enumerate(tcs)
                ]
            messages.append(msg)
        elif role == "tool":
            messages.append({
                "role": "tool",
                "tool_call_id": str(m.get("tool_call_id") or ""),
                "content": str(m.get("content") or ""),
            })
        else:
            imgs = m.get("images") or []
            if imgs:
                parts: list[dict[str, Any]] = []
                if m.get("content"):
                    parts.append({"type": "text", "text": str(m["content"])})
                for img in imgs:
                    if isinstance(img, str) and img:
                        parts.append({"type": "image_url", "image_url": {"url": img}})
                messages.append({"role": role, "content": parts})
            else:
                messages.append({"role": role, "content": str(m.get("content") or "")})

    payload: dict[str, Any] = {"model": model, "messages": messages}
    if temperature is not None:
        payload["temperature"] = float(temperature)
    if max_tokens is not None and int(max_tokens) > 0:
        payload["max_tokens"] = int(max_tokens)
    if stream:
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}

    eff_tools = tools if tools is not None else (hctx.get("capabilities", {}).get("active_tools") or [])
    if eff_tools:
        payload["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description") or "",
                    "parameters": t.get("parameters") or {"type": "object", "properties": {}},
                },
            }
            for t in eff_tools
            if isinstance(t, dict) and t.get("name")
        ]
    return payload


def parse_openai_response(data: dict[str, Any]) -> ModelTurnResult:
    choices = data.get("choices") or []
    choice = choices[0] if choices and isinstance(choices[0], dict) else {}
    msg = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    text = str(msg.get("content") or "")
    thinking = str(msg.get("reasoning_content") or msg.get("reasoning") or "")
    tool_calls: list[dict[str, Any]] = []
    for idx, tc in enumerate(msg.get("tool_calls") or []):
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
        raw_args = fn.get("arguments")
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args) if raw_args.strip() else {}
            except Exception:
                args = {"_raw": raw_args}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            args = {}
        tool_calls.append({
            "id": str(tc.get("id") or f"call_{idx}"),
            "name": str(fn.get("name") or ""),
            "arguments": args,
        })
    raw_usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    usage = _normalize_usage(raw_usage)
    return ModelTurnResult(
        text=text,
        thinking=thinking,
        tool_calls=tool_calls,
        usage=usage,
        stop_reason=str(choice.get("finish_reason") or ""),
        raw=data,
    )


def _normalize_usage(raw: dict[str, Any]) -> dict[str, Any]:
    if not raw:
        return {}
    inp = int(raw.get("prompt_tokens") or raw.get("input_tokens") or 0)
    out = int(raw.get("completion_tokens") or raw.get("output_tokens") or 0)
    tot = int(raw.get("total_tokens") or (inp + out))
    details = raw.get("prompt_tokens_details") if isinstance(raw.get("prompt_tokens_details"), dict) else {}
    cached = int(details.get("cached_tokens") or raw.get("cached_tokens") or 0)
    return {
        "input_tokens": inp,
        "output_tokens": out,
        "total_tokens": tot,
        "cached_tokens": cached,
    }


def invoke_openai(
    *,
    provider: str,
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
    key = api_key or os.environ.get("OPENAI_API_KEY", "")
    if not key and provider == "openai":
        raise RuntimeError("缺少 OpenAI API Key：请配置参数或设置环境变量 OPENAI_API_KEY")
    url_base = (base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
    url = url_base if url_base.endswith("/chat/completions") else f"{url_base}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    eff_model = model or "gpt-4o-mini"
    if not stream or on_chunk is None:
        payload = build_openai_payload(
            hctx, model=eff_model, tools=tools, temperature=temperature, max_tokens=max_tokens, stream=False
        )
        return parse_openai_response(post_json(url, headers, payload, timeout_s))

    payload = build_openai_payload(
        hctx, model=eff_model, tools=tools, temperature=temperature, max_tokens=max_tokens, stream=True
    )
    texts: list[str] = []
    thinkings: list[str] = []
    tc_acc: dict[int, dict[str, Any]] = {}
    usage: dict[str, Any] = {}
    stop_reason = ""

    for _, raw_data in iter_sse_events(url, headers, payload, timeout_s, cancel_token=cancel_token):
        if raw_data.strip() == "[DONE]":
            break
        try:
            ev = json.loads(raw_data)
        except Exception:
            continue
        if isinstance(ev.get("usage"), dict):
            usage = _normalize_usage(ev["usage"])
        choices = ev.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            continue
        ch = choices[0]
        if ch.get("finish_reason"):
            stop_reason = str(ch["finish_reason"])
        delta = ch.get("delta") if isinstance(ch.get("delta"), dict) else {}
        r_txt = delta.get("reasoning_content") or delta.get("reasoning")
        if isinstance(r_txt, str) and r_txt:
            thinkings.append(r_txt)
            on_chunk(StreamChunk(kind="thinking", text=r_txt))
        c_txt = delta.get("content")
        if isinstance(c_txt, str) and c_txt:
            texts.append(c_txt)
            on_chunk(StreamChunk(kind="text", text=c_txt))
        for tc_delta in delta.get("tool_calls") or []:
            if not isinstance(tc_delta, dict):
                continue
            idx = int(tc_delta.get("index", 0))
            slot = tc_acc.setdefault(idx, {"id": "", "name": "", "arguments_parts": []})
            if tc_delta.get("id"):
                slot["id"] = str(tc_delta["id"])
            fn = tc_delta.get("function") if isinstance(tc_delta.get("function"), dict) else {}
            if fn.get("name"):
                slot["name"] += str(fn["name"])
            if fn.get("arguments"):
                slot["arguments_parts"].append(str(fn["arguments"]))

    tool_calls: list[dict[str, Any]] = []
    for idx in sorted(tc_acc.keys()):
        slot = tc_acc[idx]
        raw_args = "".join(slot["arguments_parts"]).strip()
        try:
            args = json.loads(raw_args) if raw_args else {}
        except Exception:
            args = {"_raw": raw_args}
        tool_calls.append({
            "id": slot["id"] or f"call_{idx}",
            "name": slot["name"],
            "arguments": args if isinstance(args, dict) else {"value": args},
        })

    return ModelTurnResult(
        text="".join(texts),
        thinking="".join(thinkings),
        tool_calls=tool_calls,
        usage=usage,
        stop_reason=stop_reason,
    )
