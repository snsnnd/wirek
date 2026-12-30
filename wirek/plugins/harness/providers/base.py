# -*- coding: utf-8 -*-
"""模型 Provider 公共契约、流式分片、取消检查与退避重试工具。"""

from __future__ import annotations

import json
import random
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Iterator


@dataclass
class StreamChunk:
    """统一流式增量块。"""
    kind: str  # "thinking" | "text" | "tool_call" | "usage" | "done"
    text: str = ""
    tool_call: dict[str, Any] | None = None
    usage: dict[str, Any] | None = None
    stop_reason: str = ""


@dataclass
class ModelTurnResult:
    text: str = ""
    thinking: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, Any] = field(default_factory=dict)
    stop_reason: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


class ProviderTransientError(RuntimeError):
    """可重试的瞬时错误（429 / 5xx / 网络抖动）。"""


def is_cancelled(cancel_token: Any) -> bool:
    if cancel_token is None:
        return False
    if bool(getattr(cancel_token, "cancelled", False)):
        return True
    fn = getattr(cancel_token, "is_cancelled", None)
    return bool(callable(fn) and fn())


def post_json(url: str, headers: dict[str, str], payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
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
        msg = f"HTTP {e.code} 调用模型接口失败: {err_body[:600]}"
        if e.code in (408, 429, 500, 502, 503, 504):
            raise ProviderTransientError(msg) from e
        raise RuntimeError(msg) from e
    except urllib.error.URLError as e:
        raise ProviderTransientError(f"网络请求失败 ({url}): {e.reason}") from e
    except TimeoutError as e:
        raise ProviderTransientError(f"模型请求超时 ({timeout_s}s)") from e


def iter_sse_events(
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_s: float,
    cancel_token: Any = None,
) -> Iterator[tuple[str, str]]:
    """发起 POST SSE 请求并逐事件产出 (event_name, data_str)。"""
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req_headers = dict(headers)
    req_headers.setdefault("Accept", "text/event-stream")
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    try:
        resp = urllib.request.urlopen(req, timeout=timeout_s)
    except urllib.error.HTTPError as e:
        err_body = ""
        try:
            err_body = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        msg = f"HTTP {e.code} 流式调用模型接口失败: {err_body[:600]}"
        if e.code in (408, 429, 500, 502, 503, 504):
            raise ProviderTransientError(msg) from e
        raise RuntimeError(msg) from e
    except urllib.error.URLError as e:
        raise ProviderTransientError(f"流式网络请求失败 ({url}): {e.reason}") from e
    except TimeoutError as e:
        raise ProviderTransientError(f"流式模型请求超时 ({timeout_s}s)") from e

    try:
        event_name = ""
        data_lines: list[str] = []
        for raw_line in resp:
            if is_cancelled(cancel_token):
                break
            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
            if not line:
                if data_lines:
                    yield event_name, "\n".join(data_lines)
                    event_name = ""
                    data_lines = []
                continue
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
        if data_lines:
            yield event_name, "\n".join(data_lines)
    finally:
        try:
            resp.close()
        except Exception:
            pass


def with_retries(
    fn: Callable[[], ModelTurnResult],
    *,
    max_retries: int = 2,
    base_delay_s: float = 0.8,
    max_delay_s: float = 16.0,
    jitter_ratio: float = 0.2,
    cancel_token: Any = None,
) -> ModelTurnResult:
    last_exc: Exception | None = None
    for attempt in range(max(0, int(max_retries)) + 1):
        if is_cancelled(cancel_token):
            raise RuntimeError("任务已取消")
        try:
            return fn()
        except ProviderTransientError as exc:
            last_exc = exc
            if attempt >= max_retries:
                break
            raw_delay = min(max_delay_s, base_delay_s * (2 ** attempt))
            jitter = raw_delay * max(0.0, float(jitter_ratio)) * random.random()
            delay = raw_delay + jitter
            if cancel_token is not None and hasattr(cancel_token, "wait"):
                if cancel_token.wait(delay):
                    raise RuntimeError("任务已取消") from exc
            else:
                time.sleep(delay)
    assert last_exc is not None
    raise last_exc
