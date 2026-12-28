# -*- coding: utf-8 -*-
"""
TestHub Plugin SDK 可选复用工具集

完全按需选用（opt-in），不限制插件内部实现或 UI 扩展：
  - ok(...) / err(...)       快速构造带波形图、指标、附件的标准 StepResult
  - metric(...)              自动按上下限判定 passed 的 Metric 构造器
  - retry(...)               带指数退避的重试封装（硬件通信/网络抖动常用）
  - run_with_timeout(...)    线程级超时保护
  - poll_until(...)          周期轮询直到条件满足或超时
  - require_params(...)      必填参数快速校验
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from typing import Any, Callable, Sequence, TypeVar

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


def ok(
    actual: Any = None,
    *,
    output_var: Any = None,
    next_port: str = "out",
    metrics: dict[str, float | int | str | bool] | None = None,
    measurements: Sequence[Metric] | None = None,
    charts: Sequence[dict[str, Any]] | None = None,
    attachments: Sequence[Attachment] | None = None,
    meta: dict[str, Any] | None = None,
    duration_ms: float = 0.0,
) -> StepResult:
    """快速构造成功的 StepResult，支持直接挂载标准波形/图表列表。"""
    merged_meta = dict(meta or {})
    if charts:
        merged_meta["charts"] = list(charts)
    out_val = actual if output_var is None else output_var
    return StepResult(
        ok=True,
        passed=True,
        actual=actual,
        output_var=out_val,
        next_port=str(next_port or "out"),
        metrics=dict(metrics or {}),
        measurements=list(measurements or []),
        attachments=list(attachments or []),
        meta=merged_meta,
        duration_ms=float(duration_ms),
    )


def err(
    message: str,
    *,
    actual: Any = None,
    next_port: str = "fail",
    metrics: dict[str, float | int | str | bool] | None = None,
    charts: Sequence[dict[str, Any]] | None = None,
    attachments: Sequence[Attachment] | None = None,
    meta: dict[str, Any] | None = None,
    duration_ms: float = 0.0,
) -> StepResult:
    """快速构造失败的 StepResult，可附带异常现场波形或截图附件。"""
    merged_meta = dict(meta or {})
    if charts:
        merged_meta["charts"] = list(charts)
    return StepResult(
        ok=False,
        passed=False,
        actual=actual,
        error=str(message or "步骤执行失败"),
        next_port=str(next_port or "fail"),
        metrics=dict(metrics or {}),
        attachments=list(attachments or []),
        meta=merged_meta,
        duration_ms=float(duration_ms),
    )


def require_params(params: dict[str, Any], *keys: str) -> None:
    """校验必填参数是否存在且非空，缺失时抛出可读 ValueError。"""
    missing = [k for k in keys if params.get(k) is None or (isinstance(params.get(k), str) and not params[k].strip())]
    if missing:
        raise ValueError(f"缺少必填参数: {', '.join(missing)}")


def retry(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    delay_s: float = 0.5,
    backoff: float = 2.0,
    retry_on: tuple[type[BaseException], ...] = (Exception,),
) -> T:
    """指数退避重试执行函数，适合不稳定硬件/网络接口。"""
    total = max(1, int(attempts))
    wait = max(0.0, float(delay_s))
    last_exc: BaseException | None = None
    for idx in range(total):
        try:
            return fn()
        except retry_on as exc:
            last_exc = exc
            if idx + 1 >= total:
                raise
            if wait > 0:
                time.sleep(wait)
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
) -> T:
    """以固定间隔轮询 check_fn，直到返回真值；超时抛出 TimeoutError。"""
    deadline = time.monotonic() + max(0.01, float(timeout_s))
    step = max(0.01, float(interval_s))
    while True:
        val = check_fn()
        if val:
            return val
        if time.monotonic() >= deadline:
            raise TimeoutError(f"{error_msg} ({timeout_s}s)")
        time.sleep(min(step, max(0.0, deadline - time.monotonic())))
