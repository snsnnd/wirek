# -*- coding: utf-8 -*-
"""行内 Python 业务逻辑节点（logic.script）：直接写函数体，支持 return / ctx.call / ctx.ops / port / fail。"""
from __future__ import annotations

import textwrap
import time
from typing import Any

from ...core.context import RunContext
from ...core.contracts import StepPlugin, StepResult
from ...sdk.action import (
    LogicFailError,
    PortReturn,
    fail,
    format_user_error,
    port,
    wrap_return_value,
)


class LogicScriptStep(StepPlugin):
    action = "logic.script"
    group = "业务逻辑"
    label = "Python 逻辑脚本"
    description = (
        "执行行内 Python 函数体。内置变量: ctx, vars(dict), params(dict), port(name, value), fail(msg)。"
        "用 return 返回 dict/值（下游通过 save_as 变量访问）；常见坑: 读取 vars/params 后勿用同名局部变量赋值以免触发 UnboundLocalError。"
    )
    ports = ["out"]
    params_schema = {
        "type": "object",
        "properties": {
            "code": {
                "type": "string",
                "title": "Python 逻辑代码",
                "description": (
                    "直接写函数体（不要写 def）。通过 vars.get('k') 或 params.get('k') 取输入；"
                    "用 return {...} 返回结果（勿对外部变量名做同名赋值）；支持 port('branch', val) 与 fail('原因')。"
                ),
            },
            "inputs": {
                "type": "object",
                "title": "额外入参字典",
                "description": "可选：注入为脚本内 params 字典（支持 {{var}} 模板渲染）。",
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
