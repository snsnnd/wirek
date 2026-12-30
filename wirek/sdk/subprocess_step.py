# -*- coding: utf-8 -*-
"""
跨语言外部插件桥接基类 (SubprocessStepPlugin)

允许使用 C/C++、Rust、Go、C#、Node.js、Bash、PowerShell、MATLAB 等任意语言编写插件或脚本，
通过标准 stdin/stdout JSON 协议接入 wirek 微内核，无缝享有画布编排、参数表单、
内联图像/波形预览与 HTML 报告能力。

输入（stdin 单行 JSON）：
    {"action": "my_cpp.capture", "params": {...}, "vars": {...}}

输出（stdout 单行 JSON，支持完整协议信封或直接返回业务 JSON 对象）：
    {
      "ok": true,
      "actual": {...},
      "output_var": {...},
      "next_port": "out",
      "metrics": {"vpp": 1.12},
      "charts": [{"type": "waveform", "title": "...", "series": [...]}],
      "attachments": [{"kind": "image", "name": "frame.png", "path": "..."}],
      "error": ""
    }
"""
from __future__ import annotations

import json
import subprocess
import time
from typing import Any

from ..core.contracts import Attachment, StepPlugin, StepResult

_ENVELOPE_KEYS = frozenset({
    "ok",
    "actual",
    "output_var",
    "error",
    "next_port",
    "metrics",
    "charts",
    "meta",
    "attachments",
})


class SubprocessStepPlugin(StepPlugin):
    """通过 stdio JSON 协议调用任意语言可执行程序的步骤基类。"""

    command: list[str] = []
    timeout_s: float = 30.0
    cwd: str | None = None

    def build_command(self, ctx: Any, params: dict[str, Any]) -> list[str]:
        return list(self.command)

    def build_env(self, ctx: Any, params: dict[str, Any]) -> dict[str, str] | None:
        return None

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
        env = self.build_env(ctx, params)

        from ..core.proc_exec import run_subprocess_managed

        cancel_tok = getattr(ctx, "cancel_token", None) if ctx is not None else None
        t0 = time.perf_counter()
        try:
            proc = run_subprocess_managed(
                cmd,
                shell=False,
                input_text=stdin_text,
                timeout_s=max(0.1, timeout),
                cwd=self.cwd,
                env=env,
                cancel_token=cancel_tok,
            )
        except FileNotFoundError as exc:
            dur = (time.perf_counter() - t0) * 1000
            return StepResult(ok=False, error=f"找不到外部插件可执行文件: {cmd[0]} ({exc})", duration_ms=dur)
        except Exception as exc:
            dur = (time.perf_counter() - t0) * 1000
            return StepResult(ok=False, error=f"启动外部插件失败: {exc}", duration_ms=dur)

        dur = proc.duration_ms
        if proc.cancelled:
            return StepResult(ok=False, error="外部插件已取消（已终止整个进程树）", duration_ms=dur)
        if proc.timed_out:
            return StepResult(ok=False, error=f"外部插件执行超时 ({timeout}s)，已终止整个进程树", duration_ms=dur)
        raw_out = (proc.stdout or "").strip()
        if proc.returncode != 0:
            err_msg = (proc.stderr or raw_out or f"退出码 {proc.returncode}").strip()
            return StepResult(ok=False, error=err_msg, actual=raw_out, duration_ms=dur)

        if not raw_out:
            return StepResult(ok=True, actual="", duration_ms=dur)

        try:
            # 容错：若程序前置打印了调试日志，优先解析完整 JSON，否则解析最后一行合法 JSON
            last_line = raw_out.splitlines()[-1].strip()
            data = json.loads(raw_out) if raw_out.startswith(("{", "[")) else json.loads(last_line)
        except json.JSONDecodeError:
            return StepResult(ok=True, actual=raw_out, output_var=raw_out, duration_ms=dur)

        if not isinstance(data, dict):
            return StepResult(ok=True, actual=data, output_var=data, duration_ms=dur)

        # 若返回的是纯业务 JSON 对象（不含任何协议信封字段），直接作为 actual/output_var
        if not any(k in data for k in _ENVELOPE_KEYS):
            return StepResult(ok=True, actual=data, output_var=data, duration_ms=dur)

        meta = dict(data.get("meta") or {})
        if isinstance(data.get("charts"), list):
            meta["charts"] = data["charts"]

        attachments: list[Attachment] = []
        if isinstance(data.get("attachments"), list):
            import mimetypes
            from pathlib import Path as _Path

            for item in data["attachments"]:
                if not isinstance(item, dict):
                    continue
                if "content" in item and item.get("name"):
                    attachments.append(
                        Attachment(
                            name=str(item["name"]),
                            content_type=str(item.get("content_type") or item.get("mime") or "application/octet-stream"),
                            content=item["content"],
                        )
                    )
                elif item.get("path"):
                    ap = _Path(str(item["path"]))
                    if ap.is_file() and ap.stat().st_size <= 8 * 1024 * 1024:
                        ct = str(item.get("content_type") or item.get("mime") or mimetypes.guess_type(ap.name)[0] or "application/octet-stream")
                        attachments.append(
                            Attachment(
                                name=str(item.get("name") or ap.name),
                                content_type=ct,
                                content=ap.read_bytes(),
                            )
                        )

        actual = data.get("actual")
        output_var = data.get("output_var") if "output_var" in data else actual
        ok_flag = bool(data.get("ok", True))
        return StepResult(
            ok=ok_flag,
            actual=actual,
            output_var=output_var,
            error=str(data.get("error") or ""),
            next_port=str(data.get("next_port") or ("out" if ok_flag else "fail")),
            metrics=dict(data.get("metrics") or {}),
            meta=meta,
            views=list(data.get("views") or []) if isinstance(data.get("views"), list) else [],
            attachments=attachments,
            duration_ms=dur,
        )
