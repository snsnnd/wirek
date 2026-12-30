# -*- coding: utf-8 -*-
"""
wirek SDK 函数积木装饰器与逻辑原语（wirek.sdk.action）

将普通 Python 函数声明为标准 StepPlugin，并提供统一返回值包装与错误定位：
  - port(name, value=None)   — 指定后续分支输出端口与返回值
  - fail(message)            — 主动终止并返回 ok=False
  - @action("ns.name", ...)  — 自动从函数签名与类型注解推导 params_schema
"""
from __future__ import annotations

import inspect
import time
import traceback
import types
from dataclasses import dataclass
from typing import Any, Callable, Literal, NoReturn, Union, get_args, get_origin, get_type_hints

from ..core.context import RunContext
from ..core.contracts import StepPlugin, StepResult


@dataclass
class PortReturn:
    """用于在 logic.script 或 @action 函数中显式指定输出端口与返回值。"""
    port: str
    value: Any = None


class LogicFailError(Exception):
    """用于在逻辑代码中主动声明业务失败（非未捕获崩溃）。"""


def port(name: str, value: Any = None) -> PortReturn:
    """返回指定端口路由信号：return port('slow_down', {'speed': 130})。"""
    p = str(name or "").strip() or "out"
    return PortReturn(port=p, value=value)


def fail(message: str = "逻辑执行失败") -> NoReturn:
    """主动中止当前逻辑步骤并标记 ok=False。"""
    raise LogicFailError(str(message or "逻辑执行失败"))


def wrap_return_value(
    val: Any,
    *,
    sub_steps: list[dict[str, Any]] | None = None,
    duration_ms: float = 0.0,
) -> StepResult:
    """将普通 Python 返回值、PortReturn 或 StepResult 统一包装为 StepResult。"""
    subs = list(sub_steps or [])
    if isinstance(val, StepResult):
        if subs and not val.sub_steps:
            val.sub_steps = subs
        if duration_ms > 0 and not val.duration_ms:
            val.duration_ms = round(duration_ms, 2)
        return val
    if isinstance(val, PortReturn):
        return StepResult(
            ok=True,
            actual=val.value,
            output_var=val.value,
            next_port=val.port,
            duration_ms=round(duration_ms, 2),
            sub_steps=subs,
        )
    return StepResult(
        ok=True,
        actual=val,
        output_var=val,
        duration_ms=round(duration_ms, 2),
        sub_steps=subs,
    )


def format_user_error(
    exc: BaseException,
    *,
    code_lines: list[str] | None = None,
    filename: str = "<logic.script>",
    line_offset: int = 0,
) -> str:
    """提取用户逻辑代码中的精确行号与源码片段，避免暴露冗长框架堆栈。"""
    if isinstance(exc, LogicFailError):
        return str(exc)
    if isinstance(exc, SyntaxError) and exc.lineno is not None:
        u_line = max(1, exc.lineno - line_offset)
        src = ""
        if code_lines and 1 <= u_line <= len(code_lines):
            src = f" -> {code_lines[u_line - 1].strip()}"
        return f"语法错误 (第 {u_line} 行): {exc.msg}{src}"

    tb_frames = traceback.extract_tb(exc.__traceback__)
    user_frame = None
    for fr in reversed(tb_frames):
        if fr.filename == filename:
            user_frame = fr
            break
    if user_frame is not None and user_frame.lineno is not None:
        u_line = max(1, user_frame.lineno - line_offset)
        src = ""
        if code_lines and 1 <= u_line <= len(code_lines):
            src = f" -> {code_lines[u_line - 1].strip()}"
        return f"{type(exc).__name__} (第 {u_line} 行): {exc}{src}"
    return f"{type(exc).__name__}: {exc}"


def _annotation_to_schema(ann: Any) -> dict[str, Any]:
    """将 Python 类型注解转为轻量 JSON Schema 字段描述。"""
    if ann is inspect.Parameter.empty or ann is Any:
        return {}
    origin = get_origin(ann)
    args = get_args(ann)

    if origin is Literal:
        vals = list(args)
        schema: dict[str, Any] = {"enum": vals}
        if vals and all(isinstance(v, str) for v in vals):
            schema["type"] = "string"
        elif vals and all(isinstance(v, bool) for v in vals):
            schema["type"] = "boolean"
        elif vals and all(isinstance(v, int) and not isinstance(v, bool) for v in vals):
            schema["type"] = "integer"
        return schema

    if origin is Union or origin is types.UnionType:
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1:
            return _annotation_to_schema(non_none[0])
        return {}

    if ann is bool:
        return {"type": "boolean"}
    if ann is int:
        return {"type": "integer"}
    if ann is float:
        return {"type": "number"}
    if ann is str:
        return {"type": "string"}
    if ann in (list, tuple) or origin in (list, tuple):
        return {"type": "array"}
    if ann is dict or origin is dict:
        return {"type": "object"}
    return {}


def infer_params_schema(fn: Callable[..., Any]) -> dict[str, Any]:
    """从 Python 函数签名与类型注解自动推导标准 params_schema（跳过首参 ctx/context）。"""
    sig = inspect.signature(fn)
    try:
        hints = get_type_hints(fn)
    except Exception:
        hints = getattr(fn, "__annotations__", {}) or {}

    props: dict[str, Any] = {}
    required: list[str] = []
    params_list = list(sig.parameters.values())

    for idx, p in enumerate(params_list):
        if idx == 0 and p.name in ("ctx", "context"):
            continue
        if p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        ann = hints.get(p.name, p.annotation)
        field_schema = _annotation_to_schema(ann)
        field_schema.setdefault("title", p.name)
        if p.default is not inspect.Parameter.empty:
            if isinstance(p.default, (str, int, float, bool, list, dict)) or p.default is None:
                field_schema["default"] = p.default
        else:
            required.append(p.name)
        props[p.name] = field_schema

    out: dict[str, Any] = {"type": "object", "properties": props}
    if required:
        out["required"] = required
    return out


class FunctionStepPlugin(StepPlugin):
    """由 @action 装饰器自动生成的 StepPlugin 包装类。"""

    def __init__(
        self,
        fn: Callable[..., Any],
        action_name: str,
        *,
        label: str = "",
        group: str = "自定义逻辑",
        description: str = "",
        ports: list[str] | None = None,
        required_resource: str | None = None,
        params_schema: dict[str, Any] | None = None,
    ) -> None:
        self._fn = fn
        self.action = action_name
        self.group = group or "自定义逻辑"
        self.label = label or fn.__name__
        doc_first = (inspect.getdoc(fn) or "").splitlines()[0].strip() if inspect.getdoc(fn) else ""
        self.description = description or doc_first
        self.ports = list(ports) if ports else ["out"]
        self.required_resource = required_resource
        self.params_schema = params_schema if params_schema is not None else infer_params_schema(fn)

        sig = inspect.signature(fn)
        p_list = list(sig.parameters.values())
        self._takes_ctx = bool(p_list and p_list[0].name in ("ctx", "context"))
        self._accepts_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in p_list)
        self._param_names = {
            p.name
            for idx, p in enumerate(p_list)
            if not (idx == 0 and self._takes_ctx)
            and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        }

    def execute(self, ctx: RunContext, params: dict[str, Any]) -> StepResult:
        call_kwargs = dict(params) if self._accepts_varkw else {k: v for k, v in params.items() if k in self._param_names}
        t0 = time.perf_counter()
        ctx._begin_sub_steps()
        try:
            ret = self._fn(ctx, **call_kwargs) if self._takes_ctx else self._fn(**call_kwargs)
            sub_steps = ctx._end_sub_steps()
            dur = (time.perf_counter() - t0) * 1000
            return wrap_return_value(ret, sub_steps=sub_steps, duration_ms=dur)
        except Exception as exc:
            sub_steps = ctx._end_sub_steps()
            dur = (time.perf_counter() - t0) * 1000
            return StepResult(
                ok=False,
                error=format_user_error(exc, filename=inspect.getsourcefile(self._fn) or "<action>"),
                duration_ms=round(dur, 2),
                sub_steps=sub_steps,
            )


def action(
    name: str,
    *,
    label: str = "",
    group: str = "自定义逻辑",
    description: str = "",
    ports: list[str] | None = None,
    required_resource: str | None = None,
    params_schema: dict[str, Any] | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """装饰器：将普通 Python 函数声明为 wirek 积木步骤，自动推导 params_schema。"""
    act_name = str(name or "").strip()
    if not act_name:
        raise ValueError("@action 必须指定非空 action 名称（如 'pid.auto_tune'）")

    def _decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        step_obj = FunctionStepPlugin(
            fn,
            act_name,
            label=label,
            group=group,
            description=description,
            ports=ports,
            required_resource=required_resource,
            params_schema=params_schema,
        )
        setattr(fn, "_wirek_step", step_obj)
        return fn

    return _decorator
