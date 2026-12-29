# -*- coding: utf-8 -*-
"""离线确定性 Mock Provider（支持模拟流式增量与多轮脚本）。"""

from __future__ import annotations

from typing import Any, Callable

from .base import ModelTurnResult, StreamChunk


def invoke_mock(
    *,
    hctx: dict[str, Any],
    mock_response: dict[str, Any] | None = None,
    on_chunk: Callable[[StreamChunk], None] | None = None,
) -> ModelTurnResult:
    if isinstance(mock_response, dict):
        text = str(mock_response.get("text") or "")
        thinking = str(mock_response.get("thinking") or "")
        tcs = mock_response.get("tool_calls") if isinstance(mock_response.get("tool_calls"), list) else []
        usage = mock_response.get("usage") if isinstance(mock_response.get("usage"), dict) else {
            "input_tokens": 30,
            "output_tokens": 20,
            "total_tokens": 50,
            "cached_tokens": 0,
        }
        if callable(on_chunk):
            if thinking:
                on_chunk(StreamChunk(kind="thinking", text=thinking))
            if text:
                on_chunk(StreamChunk(kind="text", text=text))
        return ModelTurnResult(
            text=text,
            thinking=thinking,
            tool_calls=tcs,
            usage=usage,
            stop_reason="tool_calls" if tcs else "stop",
            raw=mock_response,
        )

    last_user = ""
    for m in reversed(hctx.get("messages") or []):
        if isinstance(m, dict) and m.get("role") == "user":
            last_user = str(m.get("content") or "")
            break
    reply = f"[mock] 已收到任务: {last_user[:120]}" if last_user else "[mock] ok"
    if callable(on_chunk):
        on_chunk(StreamChunk(kind="text", text=reply))
    return ModelTurnResult(
        text=reply,
        thinking="",
        tool_calls=[],
        usage={"input_tokens": 16, "output_tokens": 12, "total_tokens": 28, "cached_tokens": 0},
        stop_reason="stop",
    )
