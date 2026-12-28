"""轻量级多模型 Provider 适配器（零重型 SDK 依赖）。

支持：
- openai / openai_compatible（OpenAI、DeepSeek、OpenRouter、Ollama、vLLM 等）
- anthropic（Claude Messages API，原生支持 thinking & tool_use）
- gemini（Google Gemini generateContent API，原生支持 functionCall）
- mock（离线确定性模拟 Provider，方便无 Key 调试编排与单测）
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ModelTurnResult:
    text: str = ""
    thinking: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    stop_reason: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


def _post_json(url: str, headers: dict[str, str], payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return json.loads(body) if body.strip() else {}
    except urllib.error.HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} 调用模型接口失败: {err_body[:600]}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"网络请求失败 ({url}): {e.reason}") from e


# ───────────────────────── OpenAI / OpenAI-Compatible ─────────────────────────

def build_openai_payload(
    ctx: dict[str, Any],
    *,
    model: str,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    messages: list[dict[str, Any]] = []
    system_blocks = [str(s).strip() for s in (ctx.get("system") or []) if str(s).strip()]
    if system_blocks:
        messages.append({"role": "system", "content": "\n\n---\n\n".join(system_blocks)})

    for m in ctx.get("messages") or []:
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
            messages.append({"role": role, "content": str(m.get("content") or "")})

    payload: dict[str, Any] = {"model": model, "messages": messages}
    if temperature is not None:
        payload["temperature"] = float(temperature)
    if max_tokens is not None and int(max_tokens) > 0:
        payload["max_tokens"] = int(max_tokens)

    tools = ctx.get("tools") or []
    if tools:
        payload["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": t["name"],
                    "description": t.get("description") or "",
                    "parameters": t.get("parameters") or {"type": "object", "properties": {}},
                },
            }
            for t in tools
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
    return ModelTurnResult(
        text=text,
        thinking=thinking,
        tool_calls=tool_calls,
        usage=data.get("usage") if isinstance(data.get("usage"), dict) else {},
        stop_reason=str(choice.get("finish_reason") or ""),
        raw=data,
    )


# ───────────────────────── Anthropic Messages API ─────────────────────────

def build_anthropic_payload(
    ctx: dict[str, Any],
    *,
    model: str,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    system_blocks = [str(s).strip() for s in (ctx.get("system") or []) if str(s).strip()]
    messages: list[dict[str, Any]] = []

    for m in ctx.get("messages") or []:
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
            block = {
                "type": "tool_result",
                "tool_use_id": str(m.get("tool_call_id") or ""),
                "content": str(m.get("content") or ""),
            }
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
    if system_blocks:
        payload["system"] = "\n\n---\n\n".join(system_blocks)
    if temperature is not None:
        payload["temperature"] = float(temperature)
    tools = ctx.get("tools") or []
    if tools:
        payload["tools"] = [
            {
                "name": t["name"],
                "description": t.get("description") or "",
                "input_schema": t.get("parameters") or {"type": "object", "properties": {}},
            }
            for t in tools
            if isinstance(t, dict) and t.get("name")
        ]
    return payload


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
        usage=data.get("usage") if isinstance(data.get("usage"), dict) else {},
        stop_reason=str(data.get("stop_reason") or ""),
        raw=data,
    )


# ───────────────────────── Gemini generateContent API ─────────────────────────

def build_gemini_payload(
    ctx: dict[str, Any],
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> dict[str, Any]:
    system_blocks = [str(s).strip() for s in (ctx.get("system") or []) if str(s).strip()]
    contents: list[dict[str, Any]] = []

    for m in ctx.get("messages") or []:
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
            contents.append({
                "role": "user",
                "parts": [
                    {
                        "functionResponse": {
                            "name": str(m.get("name") or "tool"),
                            "response": resp_obj,
                        }
                    }
                ],
            })
        else:
            contents.append({"role": "user", "parts": [{"text": str(m.get("content") or "")}]})

    payload: dict[str, Any] = {"contents": contents}
    if system_blocks:
        payload["systemInstruction"] = {"parts": [{"text": "\n\n---\n\n".join(system_blocks)}]}

    gen_cfg: dict[str, Any] = {}
    if temperature is not None:
        gen_cfg["temperature"] = float(temperature)
    if max_tokens is not None and int(max_tokens) > 0:
        gen_cfg["maxOutputTokens"] = int(max_tokens)
    if gen_cfg:
        payload["generationConfig"] = gen_cfg

    tools = ctx.get("tools") or []
    if tools:
        payload["tools"] = [
            {
                "functionDeclarations": [
                    {
                        "name": t["name"],
                        "description": t.get("description") or "",
                        "parameters": t.get("parameters") or {"type": "object", "properties": {}},
                    }
                    for t in tools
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
        "input_tokens": usage_meta.get("promptTokenCount", 0),
        "output_tokens": usage_meta.get("candidatesTokenCount", 0),
        "total_tokens": usage_meta.get("totalTokenCount", 0),
    } if usage_meta else {}
    return ModelTurnResult(
        text="\n".join(t for t in texts if t),
        thinking="\n".join(t for t in thinkings if t),
        tool_calls=tool_calls,
        usage=usage,
        stop_reason=str(cand.get("finishReason") or ""),
        raw=data,
    )


# ───────────────────────── Unified Dispatcher ─────────────────────────

def call_provider(
    *,
    provider: str,
    model: str,
    ctx: dict[str, Any],
    api_key: str = "",
    base_url: str = "",
    temperature: float | None = None,
    max_tokens: int | None = None,
    timeout_s: float = 120.0,
    mock_response: dict[str, Any] | None = None,
) -> ModelTurnResult:
    prov = (provider or "openai").strip().lower()

    if prov == "mock":
        return _run_mock_provider(ctx, mock_response=mock_response)

    if prov in ("openai", "openai_compatible"):
        key = api_key or os.environ.get("OPENAI_API_KEY", "")
        if not key and prov == "openai":
            raise RuntimeError("缺少 OpenAI API Key：请配置参数 api_key 或设置环境变量 OPENAI_API_KEY")
        url_base = (base_url or os.environ.get("OPENAI_BASE_URL") or "https://api.openai.com/v1").rstrip("/")
        url = url_base if url_base.endswith("/chat/completions") else f"{url_base}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        payload = build_openai_payload(ctx, model=model or "gpt-4o-mini", temperature=temperature, max_tokens=max_tokens)
        return parse_openai_response(_post_json(url, headers, payload, timeout_s))

    if prov == "anthropic":
        key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        if not key:
            raise RuntimeError("缺少 Anthropic API Key：请配置参数 api_key 或设置环境变量 ANTHROPIC_API_KEY")
        url_base = (base_url or os.environ.get("ANTHROPIC_BASE_URL") or "https://api.anthropic.com/v1").rstrip("/")
        url = url_base if url_base.endswith("/messages") else f"{url_base}/messages"
        headers = {
            "Content-Type": "application/json",
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
        }
        payload = build_anthropic_payload(
            ctx, model=model or "claude-3-5-sonnet-latest", temperature=temperature, max_tokens=max_tokens
        )
        return parse_anthropic_response(_post_json(url, headers, payload, timeout_s))

    if prov == "gemini":
        key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY", "")
        if not key:
            raise RuntimeError("缺少 Gemini API Key：请配置参数 api_key 或设置环境变量 GEMINI_API_KEY")
        mdl = model or "gemini-2.5-flash"
        url_base = (base_url or "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
        url = f"{url_base}/models/{mdl}:generateContent?key={key}"
        headers = {"Content-Type": "application/json"}
        payload = build_gemini_payload(ctx, temperature=temperature, max_tokens=max_tokens)
        return parse_gemini_response(_post_json(url, headers, payload, timeout_s))

    raise ValueError(f"不支持的 provider: {provider}（可选 openai / openai_compatible / anthropic / gemini / mock）")


def _run_mock_provider(ctx: dict[str, Any], mock_response: dict[str, Any] | None = None) -> ModelTurnResult:
    """确定性离线 Mock：
    - 若传入 mock_response，按脚本返回；
    - 否则若尚未调用过工具且 context 里有 tools，先发起一次 tool_call；
    - 若已有 tool 返回结果，汇总并输出 final 回答。
    """
    if isinstance(mock_response, dict) and mock_response:
        return ModelTurnResult(
            text=str(mock_response.get("text") or ""),
            thinking=str(mock_response.get("thinking") or ""),
            tool_calls=list(mock_response.get("tool_calls") or []),
            usage=mock_response.get("usage") or {"input_tokens": 20, "output_tokens": 15, "total_tokens": 35},
            stop_reason="tool_calls" if mock_response.get("tool_calls") else "stop",
        )

    messages = ctx.get("messages") or []
    tools = ctx.get("tools") or []
    has_tool_result = any(isinstance(m, dict) and m.get("role") == "tool" for m in messages)

    if tools and not has_tool_result:
        first_tool = tools[0]
        tname = str(first_tool.get("name") or "tool")
        return ModelTurnResult(
            text="",
            thinking=f"准备调用工具 {tname} 获取上下文信息。",
            tool_calls=[{"id": "mock_call_1", "name": tname, "arguments": {}}],
            usage={"input_tokens": 42, "output_tokens": 18, "total_tokens": 60},
            stop_reason="tool_calls",
        )

    last_tool_msg = next(
        (str(m.get("content") or "") for m in reversed(messages) if isinstance(m, dict) and m.get("role") == "tool"),
        "",
    )
    last_user_msg = next(
        (str(m.get("content") or "") for m in reversed(messages) if isinstance(m, dict) and m.get("role") == "user"),
        "",
    )
    summary = f"已完成分析。用户任务：{last_user_msg[:120]}"
    if last_tool_msg:
        summary += f"\n\n工具返回摘要：{last_tool_msg[:300]}"
    return ModelTurnResult(
        text=summary,
        thinking="已获取全部所需工具结果，整理最终回复。",
        tool_calls=[],
        usage={"input_tokens": 64, "output_tokens": 36, "total_tokens": 100},
        stop_reason="stop",
    )
