# -*- coding: utf-8 -*-
"""统一模型调用入口：流式 SSE + 瞬时错误退避重试 + 主备 Fallback 路由。"""

from __future__ import annotations

import json
import os
from typing import Any, Callable

from .anthropic import build_anthropic_payload, invoke_anthropic, parse_anthropic_response
from .base import ModelTurnResult, StreamChunk, with_retries
from .gemini import build_gemini_payload, invoke_gemini, parse_gemini_response
from .mock import invoke_mock
from .openai import build_openai_payload, invoke_openai, parse_openai_response
from .openai_siwc import build_responses_payload, invoke_openai_siwc, parse_responses_sse_events


def _first_nonempty(*vals: Any) -> str:
    for v in vals:
        if v is None:
            continue
        s = str(v).strip()
        if s:
            return s
    return ""


def resolve_llm_config(ctx: Any, params: dict[str, Any], *, role: str = "main") -> dict[str, str]:
    """统一解析模型配置：节点参数（可选）> 流程/环境变量 > 系统环境变量。"""
    p = params or {}
    vars_map = getattr(ctx, "vars", None)
    if not isinstance(vars_map, dict):
        vars_map = {}

    def _v(*keys: str) -> str:
        return _first_nonempty(*(vars_map.get(k) for k in keys))

    def _e(*keys: str) -> str:
        return _first_nonempty(*(os.environ.get(k) for k in keys))

    if role == "summary":
        provider = _first_nonempty(
            p.get("summary_provider"), p.get("provider"),
            _v("harness_summary_provider", "harness_provider", "llm_provider"),
            _e("WIREK_LLM_SUMMARY_PROVIDER", "WIREK_LLM_PROVIDER", "HARNESS_LLM_PROVIDER"),
            "openai",
        )
        model = _first_nonempty(
            p.get("summary_model"), p.get("model"),
            _v("harness_summary_model", "harness_model", "llm_model"),
            _e("WIREK_LLM_SUMMARY_MODEL", "WIREK_LLM_MODEL", "HARNESS_LLM_MODEL"),
        )
        api_key = _first_nonempty(
            p.get("summary_api_key"), p.get("api_key"),
            _v("harness_summary_api_key", "harness_api_key", "llm_api_key"),
            _e("WIREK_LLM_SUMMARY_API_KEY", "WIREK_LLM_API_KEY"),
        )
        base_url = _first_nonempty(
            p.get("summary_base_url"), p.get("base_url"),
            _v("harness_summary_base_url", "harness_base_url", "llm_base_url"),
            _e("WIREK_LLM_SUMMARY_BASE_URL", "WIREK_LLM_BASE_URL"),
        )
    else:
        provider = _first_nonempty(
            p.get("provider"),
            _v("harness_provider", "llm_provider"),
            _e("WIREK_LLM_PROVIDER", "HARNESS_LLM_PROVIDER", "LLM_PROVIDER"),
            "openai",
        )
        model = _first_nonempty(
            p.get("model"),
            _v("harness_model", "llm_model"),
            _e("WIREK_LLM_MODEL", "HARNESS_LLM_MODEL", "LLM_MODEL"),
        )
        api_key = _first_nonempty(
            p.get("api_key"),
            _v("harness_api_key", "llm_api_key"),
            _e("WIREK_LLM_API_KEY", "HARNESS_LLM_API_KEY"),
        )
        base_url = _first_nonempty(
            p.get("base_url"),
            _v("harness_base_url", "llm_base_url"),
            _e("WIREK_LLM_BASE_URL", "HARNESS_LLM_BASE_URL", "LLM_BASE_URL"),
        )

    prov = provider.strip().lower() or "openai"
    key_names_map = {
        "openai": ("OPENAI_API_KEY",),
        "openai_compatible": ("OPENAI_API_KEY",),
        "openai_siwc": ("OPENAI_SIWC_ACCESS_TOKEN",),
        "anthropic": ("ANTHROPIC_API_KEY",),
        "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    }
    base_names_map = {
        "openai": ("OPENAI_BASE_URL",),
        "openai_compatible": ("OPENAI_BASE_URL",),
        "openai_siwc": ("OPENAI_SIWC_BASE_URL",),
        "anthropic": ("ANTHROPIC_BASE_URL",),
    }
    provider_key = _first_nonempty(_v(f"{prov}_api_key", f"harness_{prov}_api_key"))
    api_key = _first_nonempty(api_key, provider_key, _e(*key_names_map.get(prov, ())))
    base_url = _first_nonempty(
        base_url,
        _v(f"{prov}_base_url", f"harness_{prov}_base_url"),
        _e(*base_names_map.get(prov, ())),
    )
    return {
        "provider": prov,
        "model": model,
        "api_key": api_key,
        "base_url": base_url,
    }


def _invoke_once(
    *,
    provider: str,
    model: str,
    hctx: dict[str, Any],
    tools: list[dict[str, Any]] | None,
    api_key: str,
    base_url: str,
    temperature: float | None,
    max_tokens: int | None,
    timeout_s: float,
    stream: bool,
    on_chunk: Callable[[StreamChunk], None] | None,
    cancel_token: Any,
    mock_response: dict[str, Any] | None,
) -> ModelTurnResult:
    prov = (provider or "openai").strip().lower()
    if prov == "mock":
        return invoke_mock(hctx=hctx, mock_response=mock_response, on_chunk=on_chunk)
    if prov in ("openai_siwc", "chatgpt_oauth", "siwc"):
        return invoke_openai_siwc(
            model=model,
            hctx=hctx,
            tools=tools,
            api_key=api_key,
            base_url=base_url,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout_s=timeout_s,
            stream=stream,
            on_chunk=on_chunk,
            cancel_token=cancel_token,
        )
    if prov in ("openai", "openai_compatible"):
        return invoke_openai(
            provider=prov,
            model=model,
            hctx=hctx,
            tools=tools,
            api_key=api_key,
            base_url=base_url,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout_s=timeout_s,
            stream=stream,
            on_chunk=on_chunk,
            cancel_token=cancel_token,
        )
    if prov == "anthropic":
        return invoke_anthropic(
            model=model,
            hctx=hctx,
            tools=tools,
            api_key=api_key,
            base_url=base_url,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout_s=timeout_s,
            stream=stream,
            on_chunk=on_chunk,
            cancel_token=cancel_token,
        )
    if prov == "gemini":
        return invoke_gemini(
            model=model,
            hctx=hctx,
            tools=tools,
            api_key=api_key,
            base_url=base_url,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout_s=timeout_s,
            stream=stream,
            on_chunk=on_chunk,
            cancel_token=cancel_token,
        )
    raise ValueError(f"不支持的模型提供商: {provider}（可选：openai / openai_compatible / openai_siwc / anthropic / gemini / mock）")


def resolve_llm_fallbacks(ctx: Any, params: dict[str, Any] | None = None) -> list[dict[str, str]]:
    """从参数或环境配置（llm_fallbacks）解析统一主备模型链（支持 list[dict] 或 JSON 字符串）。"""
    raw: Any = None
    if isinstance(params, dict) and params.get("fallbacks") is not None:
        raw = params.get("fallbacks")
    else:
        vars_map = getattr(ctx, "vars", None)
        if isinstance(vars_map, dict) and vars_map.get("llm_fallbacks") not in (None, ""):
            raw = vars_map.get("llm_fallbacks")
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except Exception:
            raw = None
    out: list[dict[str, str]] = []
    if isinstance(raw, list):
        for fb in raw:
            if isinstance(fb, dict) and fb.get("provider"):
                out.append({
                    "provider": str(fb.get("provider") or "").strip(),
                    "model": str(fb.get("model") or "").strip(),
                    "api_key": str(fb.get("api_key") or "").strip(),
                    "base_url": str(fb.get("base_url") or "").strip(),
                })
    return out


def call_provider(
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
    max_retries: int = 2,
    fallbacks: list[dict[str, str]] | None = None,
    mock_response: dict[str, Any] | None = None,
) -> ModelTurnResult:
    """统一模型调用（自动重试 + 可选 Fallback 备选模型链）。"""
    candidates: list[dict[str, str]] = [
        {"provider": provider, "model": model, "api_key": api_key, "base_url": base_url}
    ]
    for fb in fallbacks or []:
        if isinstance(fb, dict) and fb.get("provider"):
            candidates.append({
                "provider": str(fb.get("provider") or ""),
                "model": str(fb.get("model") or ""),
                "api_key": str(fb.get("api_key") or ""),
                "base_url": str(fb.get("base_url") or ""),
            })

    last_exc: Exception | None = None
    for cand in candidates:
        try:
            return with_retries(
                lambda c=cand: _invoke_once(
                    provider=c["provider"],
                    model=c["model"],
                    hctx=hctx,
                    tools=tools,
                    api_key=c["api_key"],
                    base_url=c["base_url"],
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout_s=timeout_s,
                    stream=stream,
                    on_chunk=on_chunk,
                    cancel_token=cancel_token,
                    mock_response=mock_response,
                ),
                max_retries=max_retries if cand["provider"] != "mock" else 0,
                cancel_token=cancel_token,
            )
        except Exception as exc:
            last_exc = exc
            if "任务已取消" in str(exc):
                raise
            continue
    assert last_exc is not None
    raise last_exc


__all__ = [
    "ModelTurnResult",
    "StreamChunk",
    "build_anthropic_payload",
    "build_gemini_payload",
    "build_openai_payload",
    "call_provider",
    "parse_anthropic_response",
    "parse_gemini_response",
    "parse_openai_response",
    "resolve_llm_config",
    "resolve_llm_fallbacks",
]
