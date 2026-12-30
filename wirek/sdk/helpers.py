# -*- coding: utf-8 -*-
"""
wirek Plugin SDK 可选复用工具集

完全按需选用（opt-in），不限制插件内部实现或 UI 扩展：
  - ok(...) / err(...)       快速构造带波形图、卡片、徽章、指标、附件的标准 StepResult
  - metric(...)              自动按上下限判定 passed 的 Metric 构造器
  - card(...) / badge(...)   声明式结构化卡片与节点底部徽章协议构造器
  - request_input(...)       一键唤起 Web 工作台节点级人工交互/审批弹窗（支持选项归一化）
  - retry(...)               带指数退避与 CancelToken 可中断的重试封装
  - run_with_timeout(...)    线程级超时保护
  - poll_until(...)          周期轮询直到条件满足、取消或超时
  - require_params(...)      必填参数快速校验
"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from typing import Any, Callable, Sequence, TypeVar

from ..core.context import CancelToken
from ..core.contracts import Attachment, Metric, StepResult

T = TypeVar("T")


def metric(
    name: str,
    value: float | int | str | bool,
    *,
    unit: str = "",
    limit_min: float | None = None,
    limit_max: float | None = None,
    passed: bool | None = None,
) -> Metric:
    """构造统一 Metric，若提供 limit_min / limit_max 且未显式指定 passed，则自动判定上下限。"""
    auto_passed = passed
    if auto_passed is None and isinstance(value, (int, float)) and not isinstance(value, bool):
        if limit_min is not None or limit_max is not None:
            ok_min = True if limit_min is None else float(value) >= float(limit_min)
            ok_max = True if limit_max is None else float(value) <= float(limit_max)
            auto_passed = ok_min and ok_max
    return Metric(
        name=str(name),
        value=value,
        unit=str(unit or ""),
        passed=auto_passed,
        limit_min=limit_min,
        limit_max=limit_max,
    )


def card(
    title: str,
    content: Any,
    *,
    kind: str = "markdown",
    subtitle: str = "",
    tone: str = "neutral",
) -> dict[str, Any]:
    """构造声明式输出卡片（挂载到 StepResult.meta["cards"]），供工作台自动渲染。

    支持 kind: "markdown" | "kv" | "code" | "log"。
    """
    return {
        "kind": str(kind or "markdown").strip(),
        "title": str(title or "").strip(),
        "subtitle": str(subtitle or "").strip(),
        "tone": str(tone or "neutral").strip(),
        "content": content,
    }


def badge(
    label: str,
    value: Any,
    *,
    tone: str = "neutral",
) -> dict[str, Any]:
    """构造声明式节点底部徽章（挂载到 StepResult.meta["badges"]），供 NodeBottomStack 自动展示。"""
    return {
        "label": str(label or "").strip(),
        "value": "" if value is None else str(value),
        "tone": str(tone or "neutral").strip(),
    }


def normalize_options(raw: Any) -> list[dict[str, str]]:
    """把任意形式的 options（字符串数组、对象数组、JSON 字符串）统一为 [{value, label, description}]。"""
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            raw = json.loads(s)
        except Exception:
            raw = [line.strip() for line in s.splitlines() if line.strip()]
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    for idx, item in enumerate(raw):
        if isinstance(item, dict):
            val = str(
                item.get("value")
                if item.get("value") is not None
                else item.get("id") or item.get("label") or f"opt_{idx + 1}"
            )
            lbl = str(item.get("label") if item.get("label") is not None else item.get("title") or val)
            desc = str(item.get("description") or item.get("desc") or "")
            out.append({"value": val, "label": lbl, "description": desc})
        else:
            s = str(item).strip()
            if s:
                out.append({"value": s, "label": s, "description": ""})
    return out


def request_input(
    ctx: Any,
    title: str,
    *,
    message: str = "",
    options: Any = None,
    allow_input: bool = True,
    input_placeholder: str = "",
    confirm_label: str = "确认继续",
    reject_label: str = "驳回 / 打回",
    timeout_s: float = 0.0,
    kind: str = "sdk.input",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """通用节点级人工交互弹窗辅助函数：挂起当前步骤并等待前端用户提交决策或输入。"""
    payload: dict[str, Any] = {
        "kind": str(kind or "sdk.input"),
        "title": str(title or "需要人工确认").strip(),
        "message": str(message or "").strip(),
        "options": normalize_options(options),
        "allow_input": bool(allow_input),
        "input_placeholder": str(input_placeholder or ""),
        "confirm_label": str(confirm_label or "确认继续"),
        "reject_label": str(reject_label or "驳回 / 打回"),
    }
    if extra:
        payload.update(extra)
    req_method = getattr(ctx, "request_input", None)
    if callable(req_method):
        return req_method(payload, timeout_s=float(timeout_s or 0.0))
    return {"unsupported": True}


def ok(
    actual: Any = None,
    *,
    output_var: Any = None,
    next_port: str = "out",
    metrics: dict[str, float | int | str | bool] | None = None,
    measurements: Sequence[Metric] | None = None,
    charts: Sequence[dict[str, Any]] | None = None,
    cards: Sequence[dict[str, Any]] | None = None,
    badges: Sequence[dict[str, Any]] | None = None,
    attachments: Sequence[Attachment] | None = None,
    meta: dict[str, Any] | None = None,
    views: list[dict[str, Any]] | None = None,
    duration_ms: float = 0.0,
) -> StepResult:
    """快速构造成功的 StepResult，支持直接挂载标准波形/图表、卡片与节点徽章。"""
    merged_meta = dict(meta or {})
    if charts:
        merged_meta["charts"] = list(charts)
    if cards:
        merged_meta["cards"] = list(cards)
    if badges:
        merged_meta["badges"] = list(badges)
    out_val = actual if output_var is None else output_var
    return StepResult(
        ok=True,
        actual=actual,
        output_var=out_val,
        next_port=str(next_port or "out"),
        metrics=dict(metrics or {}),
        measurements=list(measurements or []),
        attachments=list(attachments or []),
        meta=merged_meta,
        views=list(views or []),
        duration_ms=float(duration_ms),
    )


def err(
    message: str,
    *,
    actual: Any = None,
    next_port: str = "fail",
    metrics: dict[str, float | int | str | bool] | None = None,
    charts: Sequence[dict[str, Any]] | None = None,
    cards: Sequence[dict[str, Any]] | None = None,
    badges: Sequence[dict[str, Any]] | None = None,
    attachments: Sequence[Attachment] | None = None,
    meta: dict[str, Any] | None = None,
    views: list[dict[str, Any]] | None = None,
    duration_ms: float = 0.0,
) -> StepResult:
    """快速构造失败的 StepResult，可附带异常现场波形、卡片或截图附件。"""
    merged_meta = dict(meta or {})
    if charts:
        merged_meta["charts"] = list(charts)
    if cards:
        merged_meta["cards"] = list(cards)
    if badges:
        merged_meta["badges"] = list(badges)
    return StepResult(
        ok=False,
        actual=actual,
        error=str(message or "步骤执行失败"),
        next_port=str(next_port or "fail"),
        metrics=dict(metrics or {}),
        attachments=list(attachments or []),
        meta=merged_meta,
        views=list(views or []),
        duration_ms=float(duration_ms),
    )


def require_params(params: dict[str, Any], *keys: str) -> None:
    """校验必填参数是否存在且非空，缺失时抛出可读 ValueError。"""
    missing = [k for k in keys if params.get(k) is None or (isinstance(params.get(k), str) and not params[k].strip())]
    if missing:
        raise ValueError(f"缺少必填参数: {', '.join(missing)}")


def _interruptible_sleep(seconds: float, cancel_token: CancelToken | None) -> None:
    if seconds <= 0:
        return
    if cancel_token is not None:
        if cancel_token.wait(seconds):
            raise InterruptedError(cancel_token.reason or "操作已取消")
        return
    time.sleep(seconds)


def retry(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    delay_s: float = 0.5,
    backoff: float = 2.0,
    retry_on: tuple[type[BaseException], ...] = (Exception,),
    cancel_token: CancelToken | None = None,
) -> T:
    """指数退避重试执行函数，适合不稳定硬件/网络接口，支持 CancelToken 可中断等待。"""
    total = max(1, int(attempts))
    wait = max(0.0, float(delay_s))
    last_exc: BaseException | None = None
    for idx in range(total):
        if cancel_token is not None and cancel_token.cancelled:
            raise InterruptedError(cancel_token.reason or "操作已取消")
        try:
            return fn()
        except retry_on as exc:
            last_exc = exc
            if idx + 1 >= total:
                raise
            if wait > 0:
                _interruptible_sleep(wait, cancel_token)
                wait *= max(1.0, float(backoff))
    assert last_exc is not None
    raise last_exc


def run_with_timeout(
    fn: Callable[[], T],
    timeout_s: float,
    *,
    error_msg: str = "操作超时",
) -> T:
    """在独立工作线程中执行函数并在超时时抛出 TimeoutError。"""
    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(fn)
        try:
            return fut.result(timeout=max(0.01, float(timeout_s)))
        except FuturesTimeoutError as exc:
            raise TimeoutError(f"{error_msg} ({timeout_s}s)") from exc


def poll_until(
    check_fn: Callable[[], T],
    *,
    timeout_s: float = 10.0,
    interval_s: float = 0.2,
    error_msg: str = "轮询等待超时",
    cancel_token: CancelToken | None = None,
) -> T:
    """以固定间隔轮询 check_fn，直到返回真值、被取消或超时。"""
    deadline = time.monotonic() + max(0.01, float(timeout_s))
    step = max(0.01, float(interval_s))
    while True:
        if cancel_token is not None and cancel_token.cancelled:
            raise InterruptedError(cancel_token.reason or "操作已取消")
        val = check_fn()
        if val:
            return val
        rem = deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError(f"{error_msg} ({timeout_s}s)")
        _interruptible_sleep(min(step, rem), cancel_token)
