# -*- coding: utf-8 -*-
"""
跨语言外部插件桥接基类 (SubprocessStepPlugin)

允许使用 C/C++、Rust、Go、C#、Node.js、MATLAB 等任意语言编写插件可执行文件，
通过标准 stdin/stdout JSON 协议接入 TestHub 微内核，无缝享有画布编排、参数表单、
内联波形图预览与 HTML 报告能力。

输入（stdin 单行 JSON）：
    {"action": "my_cpp.capture", "params": {...}, "vars": {...}}

输出（stdout 单行 JSON）：
    {
      "ok": true,
      "actual": {...},
      "output_var": {...},
      "next_port": "out",
      "metrics": {"vpp": 1.12},
      "charts": [{"type": "waveform", "title": "...", "series": [...]}],
      "error": ""
    }
"""
from __future__ import annotations

import json
import subprocess
import time
from typing import Any

from ..core.contracts import StepPlugin, StepResult


class SubprocessStepPlugin(StepPlugin):
    """通过 stdio JSON 协议调用任意语言可执行程序的步骤基类。"""

    command: list[str] = []
    timeout_s: float = 30.0
    cwd: str | None = None

    def build_command(self, ctx: Any, params: dict[str, Any]) -> list[str]:
        return list(self.command)

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        cmd = self.build_command(ctx, params)
        if not cmd:
            return StepResult(ok=False, error=f"{self.action}: 未配置外部命令 (command)")

        payload = {
            "action": self.action,
            "params": params,
            "vars": getattr(ctx, "vars", {}) if ctx is not None else {},
        }
        stdin_text = json.dumps(payload, ensure_ascii=False, default=str)
        timeout = float(params.get("timeout_s") or self.timeout_s)

        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                cmd,
                input=stdin_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=max(0.1, timeout),
                cwd=self.cwd,
            )
        except subprocess.TimeoutExpired:
            dur = (time.perf_counter() - t0) * 1000
            return StepResult(ok=False, error=f"外部插件执行超时 ({timeout}s)", duration_ms=dur)
        except FileNotFoundError as exc:
            dur = (time.perf_counter() - t0) * 1000
            return StepResult(ok=False, error=f"找不到外部插件可执行文件: {cmd[0]} ({exc})", duration_ms=dur)
        except Exception as exc:
            dur = (time.perf_counter() - t0) * 1000
            return StepResult(ok=False, error=f"启动外部插件失败: {exc}", duration_ms=dur)

        dur = (time.perf_counter() - t0) * 1000
        raw_out = (proc.stdout or "").strip()
        if proc.returncode != 0:
            err_msg = (proc.stderr or raw_out or f"退出码 {proc.returncode}").strip()
            return StepResult(ok=False, error=err_msg, actual=raw_out, duration_ms=dur)

        if not raw_out:
            return StepResult(ok=True, actual="", duration_ms=dur)

        try:
            # 容错：若程序前置打印了调试日志，优先解析最后一行合法 JSON
            last_line = raw_out.splitlines()[-1]
            data = json.loads(raw_out) if raw_out.startswith("{") else json.loads(last_line)
        except json.JSONDecodeError:
            return StepResult(ok=True, actual=raw_out, output_var=raw_out, duration_ms=dur)

        if not isinstance(data, dict):
            return StepResult(ok=True, actual=data, output_var=data, duration_ms=dur)

        meta = dict(data.get("meta") or {})
        if isinstance(data.get("charts"), list):
            meta["charts"] = data["charts"]

        actual = data.get("actual")
        output_var = data.get("output_var") if "output_var" in data else actual
        ok_flag = bool(data.get("ok", True))
        return StepResult(
            ok=ok_flag,
            passed=data.get("passed", ok_flag),
            actual=actual,
            output_var=output_var,
            error=str(data.get("error") or ""),
            next_port=str(data.get("next_port") or ("out" if ok_flag else "fail")),
            metrics=dict(data.get("metrics") or {}),
            meta=meta,
            duration_ms=dur,
        )
