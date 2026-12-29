# -*- coding: utf-8 -*-
"""
业务逻辑运行时原语与行内脚本步骤（logic.script）：
  - port(name, value=None)  — 指定后续分支输出端口与返回值
  - fail(message)           — 主动终止并返回 ok=False
  - wrap_return_value(...)  — 将任意 Python 返回值自动包装为标准 StepResult
  - LogicScriptStep         — 行内 Python 逻辑节点，直接写函数体、支持 return / ctx.call / ctx.ops
"""
from __future__ import annotations

import textwrap
import time
import traceback
from dataclasses import dataclass
from typing import Any, NoReturn

from ...core.context import RunContext
from ...core.contracts import StepPlugin, StepResult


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


def format_user_error(exc: BaseException, *, code_lines: list[str] | None = None, filename: str = "<logic.script>", line_offset: int = 0) -> str:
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


class LogicScriptStep(StepPlugin):
    action = "logic.script"
    group = "业务逻辑"
    label = "Python 逻辑脚本"
    description = "直接编写 Python 逻辑代码，通过 ctx.call / ctx.ops 调用任意已注册插件，支持 return、port() 分支与 fail()"
    ports = ["out"]
    params_schema = {
        "type": "object",
        "properties": {
            "code": {
                "type": "string",
                "title": "Python 逻辑代码",
                "description": "直接写函数体，内置 ctx、vars、params、port、fail；使用 return 输出结果",
            },
            "inputs": {
                "type": "object",
                "title": "额外入参字典",
                "description": "可选：传入脚本内 params 变量",
            },
        },
        "required": ["code"],
    }

    def execute(self, ctx: RunContext, params: dict[str, Any]) -> StepResult:
        raw_code = str(params.get("code") or "")
        if not raw_code.strip():
            return StepResult(ok=False, error="logic.script 缺少可执行代码 (code)")

        dedented = textwrap.dedent(raw_code).strip("\n")
        code_lines = dedented.splitlines()
        indented_body = "\n".join(f"    {line}" if line.strip() else "" for line in code_lines)
        wrapped_src = f"def __logic_entry__(ctx, vars, params, port, fail):\n{indented_body}\n"

        filename = "<logic.script>"
        t0 = time.perf_counter()
        try:
            compiled = compile(wrapped_src, filename, "exec")
        except SyntaxError as exc:
            return StepResult(
                ok=False,
                error=format_user_error(exc, code_lines=code_lines, filename=filename, line_offset=1),
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        from ...sdk.charts import histogram, line_chart, waveform
        from ...sdk.helpers import err, metric, ok, poll_until, retry

        ns: dict[str, Any] = {
            "__builtins__": __builtins__,
            "waveform": waveform,
            "line_chart": line_chart,
            "histogram": histogram,
            "ok": ok,
            "err": err,
            "metric": metric,
            "retry": retry,
            "poll_until": poll_until,
        }
        exec(compiled, ns, ns)
        entry_fn = ns["__logic_entry__"]

        inputs = params.get("inputs") if isinstance(params.get("inputs"), dict) else {}
        ctx._begin_sub_steps()
        try:
            ret = entry_fn(ctx, ctx.vars, dict(inputs), port, fail)
            sub_steps = ctx._end_sub_steps()
            dur = (time.perf_counter() - t0) * 1000
            return wrap_return_value(ret, sub_steps=sub_steps, duration_ms=dur)
        except Exception as exc:
            sub_steps = ctx._end_sub_steps()
            dur = (time.perf_counter() - t0) * 1000
            return StepResult(
                ok=False,
                error=format_user_error(exc, code_lines=code_lines, filename=filename, line_offset=1),
                duration_ms=round(dur, 2),
                sub_steps=sub_steps,
            )
