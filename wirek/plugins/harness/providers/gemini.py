# -*- coding: utf-8 -*-
"""Google Gemini generateContent / streamGenerateContent 适配器。"""

from __future__ import annotations

import json
import os
from typing import Any, Callable

from ..state import get_system_texts
from .base import ModelTurnResult, StreamChunk, iter_sse_events, post_json


def build_gemini_payload(
    hctx: dict[str, Any],
    *,
    tools: list[dict[str, Any]] | None = None,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    sys_texts = get_system_texts(hctx)
    contents: list[dict[str, Any]] = []

    for m in hctx.get("messages") or []:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user")
        if role == "assistant":
            parts: list[dict[str, Any]] = []
            if m.get("content"):
                parts.append({"text": str(m["content"])})
            for tc in m.get("tool_calls") or []:
                parts.append({
                    "functionCall": {
                        "name": str(tc.get("name") or ""),
                        "args": tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {},
                    }
                })
            contents.append({"role": "model", "parts": parts or [{"text": ""}]})
        elif role == "tool":
            raw_content = str(m.get("content") or "")
            try:
                parsed = json.loads(raw_content)
                resp_obj = parsed if isinstance(parsed, dict) else {"result": parsed}
            except Exception:
                resp_obj = {"result": raw_content}
            fr_part = {
                "functionResponse": {
                    "name": str(m.get("name") or "tool"),
                    "response": resp_obj,
                }
            }
            if contents and contents[-1]["role"] == "user" and contents[-1]["parts"] and "functionResponse" in contents[-1]["parts"][0]:
                contents[-1]["parts"].append(fr_part)
            else:
                contents.append({"role": "user", "parts": [fr_part]})
        else:
            contents.append({"role": "user", "parts": [{"text": str(m.get("content") or "")}]})

    payload: dict[str, Any] = {"contents": contents}
    if sys_texts:
        payload["systemInstruction"] = {"parts": [{"text": "\n\n---\n\n".join(sys_texts)}]}

    gen_cfg: dict[str, Any] = {}
    if temperature is not None:
        gen_cfg["temperature"] = float(temperature)
    if max_tokens is not None and int(max_tokens) > 0:
        gen_cfg["maxOutputTokens"] = int(max_tokens)
    if gen_cfg:
        payload["generationConfig"] = gen_cfg

    eff_tools = tools if tools is not None else (hctx.get("capabilities", {}).get("active_tools") or [])
    if eff_tools:
        payload["tools"] = [
            {
                "functionDeclarations": [
                    {
                        "name": t["name"],
                        "description": t.get("description") or "",
                        "parameters": t.get("parameters") or {"type": "object", "properties": {}},
                    }
                    for t in eff_tools
                    if isinstance(t, dict) and t.get("name")
                ]
            }
        ]
    return payload


def parse_gemini_response(data: dict[str, Any]) -> ModelTurnResult:
    cands = data.get("candidates") or []
    cand = cands[0] if cands and isinstance(cands[0], dict) else {}
    content = cand.get("content") if isinstance(cand.get("content"), dict) else {}
    texts: list[str] = []
    thinkings: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    for idx, part in enumerate(content.get("parts") or []):
        if not isinstance(part, dict):
            continue
        if part.get("thought") and part.get("text"):
            thinkings.append(str(part["text"]))
        elif "text" in part and part.get("text") is not None:
            texts.append(str(part["text"]))
        elif isinstance(part.get("functionCall"), dict):
            fc = part["functionCall"]
            tool_calls.append({
                "id": f"gemini_call_{idx}",
                "name": str(fc.get("name") or ""),
                "arguments": fc.get("args") if isinstance(fc.get("args"), dict) else {},
            })
    usage_meta = data.get("usageMetadata") if isinstance(data.get("usageMetadata"), dict) else {}
    usage = {
        "input_tokens": int(usage_meta.get("promptTokenCount") or 0),
        "output_tokens": int(usage_meta.get("candidatesTokenCount") or 0),
        "total_tokens": int(usage_meta.get("totalTokenCount") or 0),
        "cached_tokens": int(usage_meta.get("cachedContentTokenCount") or 0),
    } if usage_meta else {}
    return ModelTurnResult(
        text="\n".join(t for t in texts if t),
        thinking="\n".join(t for t in thinkings if t),
        tool_calls=tool_calls,
        usage=usage,
        stop_reason=str(cand.get("finishReason") or ""),
        raw=data,
    )


def invoke_gemini(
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
    key = api_key or os.environ.get("GEMINI_API_KEY", "") or os.environ.get("GOOGLE_API_KEY", "")
    if not key:
        raise RuntimeError("缺少 Gemini API Key：请配置参数或设置环境变量 GEMINI_API_KEY")
    eff_model = model or "gemini-2.5-flash"
    root = (base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
    headers = {"Content-Type": "application/json"}
    payload = build_gemini_payload(hctx, tools=tools, temperature=temperature, max_tokens=max_tokens)

    if not stream or on_chunk is None:
        url = f"{root}/models/{eff_model}:generateContent?key={key}"
        return parse_gemini_response(post_json(url, headers, payload, timeout_s))

    url = f"{root}/models/{eff_model}:streamGenerateContent?alt=sse&key={key}"
    texts: list[str] = []
    thinkings: list[str] = []
    tool_calls: list[dict[str, Any]] = []
    usage: dict[str, Any] = {}
    stop_reason = ""

    for _, raw_data in iter_sse_events(url, headers, payload, timeout_s, cancel_token=cancel_token):
        try:
            ev = json.loads(raw_data)
        except Exception:
            continue
        parsed = parse_gemini_response(ev)
        if parsed.thinking:
            thinkings.append(parsed.thinking)
            on_chunk(StreamChunk(kind="thinking", text=parsed.thinking))
        if parsed.text:
            texts.append(parsed.text)
            on_chunk(StreamChunk(kind="text", text=parsed.text))
        if parsed.tool_calls:
            for tc in parsed.tool_calls:
                tc["id"] = f"gemini_call_{len(tool_calls)}"
                tool_calls.append(tc)
        if parsed.usage:
            usage = parsed.usage
        if parsed.stop_reason:
            stop_reason = parsed.stop_reason

    return ModelTurnResult(
        text="".join(texts),
        thinking="".join(thinkings),
        tool_calls=tool_calls,
        usage=usage,
        stop_reason=stop_reason,
    )
