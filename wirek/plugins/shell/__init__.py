# -*- coding: utf-8 -*-
"""通用命令行执行插件（UTF-8 安全解码、进程树超时清理、环境变量透传、结构化 JSON 结果契约）。"""
from __future__ import annotations

from ...sdk.views import code_view, kv_view

import json
import mimetypes
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from ...core.contracts import Attachment, Metric, StepPlugin, StepResult
from ...core.registry import PluginRegistry


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
            )
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _build_env(ctx: Any, result_path: Path | None) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if ctx is None:
        return env
    env["SCPTEST_RUN_ID"] = str(getattr(ctx, "run_id", "") or "")
    vmap = getattr(ctx, "vars", {}) or {}
    for var_k, env_k in (
        ("root_dir", "SCPTEST_ROOT_DIR"),
        ("project_dir", "SCPTEST_PROJECT_DIR"),
        ("python_exe", "SCPTEST_PYTHON_EXE"),
    ):
        if vmap.get(var_k):
            env[env_k] = str(vmap[var_k])
    resources = getattr(ctx, "resources", {}) or {}
    def_res = resources.get("default")
    if def_res is None and len(resources) == 1:
        def_res = next(iter(resources.values()))
    if def_res is not None:
        for attr_k, env_k in (
            ("host", "SCPTEST_HOST"),
            ("port", "SCPTEST_PORT"),
            ("source_ip", "SCPTEST_SOURCE_IP"),
        ):
            val = getattr(def_res, attr_k, "")
            if val not in (None, ""):
                env[env_k] = str(val)
    if result_path is not None:
        env["SCPTEST_RESULT_FILE"] = str(result_path)
    return env


class ShellExecStep(StepPlugin):
    action = "shell.exec"
    group = "系统与命令"
    label = "执行命令"
    description = "执行命令或项目脚本（cwd 留空时自动在当前工作区 _workspace_root 执行）；支持 result_file 结构化 JSON 契约。"
    color = "#334155"
    lane = "channel"
    params_schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "title": "命令（支持 {{var}}）"},
            "cwd": {"type": "string", "title": "工作目录（留空自动继承工作区根目录）"},
            "timeout_s": {"type": "number", "title": "超时(秒)", "default": 30},
            "expect_exit_code": {"type": "integer", "title": "期望退出码", "default": 0},
            "expect_contains": {"type": "string", "title": "输出包含（可选）"},
            "result_file": {
                "type": "string",
                "title": "结构化 JSON 结果路径（填 'auto' 自动分配临时文件，通过 SCPTEST_RESULT_FILE 透传）",
                "default": "",
            },
            "require_cases": {
                "type": "boolean",
                "title": "启用 result_file 时强制校验 cases[] 非空（防空跑误判）",
                "default": True,
            },
        },
        "required": ["command"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        cmd = str(params.get("command") or "").strip()
        cwd = str(params.get("cwd") or "").strip() or None
        if cwd is None and ctx is not None and isinstance(getattr(ctx, "vars", None), dict):
            ws_root = str(ctx.vars.get("_workspace_root") or "").strip()
            if ws_root and Path(ws_root).is_dir():
                cwd = ws_root
        timeout_s = float(params.get("timeout_s", 30))
        expect_code = int(params.get("expect_exit_code", 0))
        expect_contains = str(params.get("expect_contains") or "")
        rf_param = str(params.get("result_file") or "").strip()
        require_cases = bool(params.get("require_cases", True))

        auto_tmp = False
        result_path: Path | None = None
        if rf_param:
            if rf_param.lower() in ("auto", "true"):
                fd, tmp_name = tempfile.mkstemp(prefix="wirek_res_", suffix=".json")
                os.close(fd)
                os.unlink(tmp_name)
                result_path = Path(tmp_name)
                auto_tmp = True
            else:
                rp = Path(rf_param)
                if not rp.is_absolute() and cwd:
                    rp = Path(cwd) / rp
                elif not rp.is_absolute() and getattr(ctx, "vars", {}).get("project_dir"):
                    rp = Path(str(ctx.vars["project_dir"])) / rp
                result_path = rp
                result_path.parent.mkdir(parents=True, exist_ok=True)
                if result_path.exists():
                    result_path.unlink(missing_ok=True)

        env = _build_env(ctx, result_path)
        from ...core.proc_exec import run_subprocess_managed

        t0 = time.perf_counter()
        try:
            proc = run_subprocess_managed(
                cmd,
                shell=True,
                timeout_s=float(timeout_s),
                cwd=cwd,
                env=env,
                cancel_token=getattr(ctx, "cancel_token", None),
            )
            if proc.cancelled:
                return StepResult(
                    ok=False,
                    error="命令执行已取消，已终止整个进程树",
                    duration_ms=proc.duration_ms,
                )
            if proc.timed_out:
                return StepResult(
                    ok=False,
                    error=f"命令执行超时 (>{timeout_s}s)，已终止整个进程树",
                    duration_ms=proc.duration_ms,
                )

            dt = proc.duration_ms
            stdout = (proc.stdout or "").strip()
            stderr = (proc.stderr or "").strip()
            code_ok = proc.returncode == expect_code
            body_ok = (not expect_contains) or (expect_contains in stdout or expect_contains in stderr)
            passed = code_ok and body_ok
            err_parts: list[str] = []
            if not code_ok:
                err_parts.append(f"退出码期望 {expect_code}，实际 {proc.returncode}" + (f": {stderr[:160]}" if stderr else ""))
            if not body_ok:
                err_parts.append(f"输出未包含 '{expect_contains}'")

            metrics: dict[str, float | int | str | bool] = {
                "exit_code": proc.returncode,
                "latency_ms": round(dt, 2),
            }
            measurements: list[Metric] = [Metric(name="shell_latency", value=round(dt, 2), unit="ms", passed=True)]
            attachments: list[Attachment] = []
            sub_steps: list[dict[str, Any]] = []
            meta: dict[str, Any] = {"exit_code": proc.returncode}
            actual_val = stdout or stderr or f"exit={proc.returncode}"

            if result_path is not None:
                if not result_path.is_file():
                    passed = False
                    err_parts.append(f"未生成结构化结果文件: {result_path}")
                else:
                    try:
                        payload = json.loads(result_path.read_text(encoding="utf-8-sig"))
                    except Exception as exc:
                        passed = False
                        err_parts.append(f"结构化结果文件 JSON 解析失败: {exc}")
                        payload = None
                    if isinstance(payload, dict):
                        cases = payload.get("cases")
                        if not isinstance(cases, list):
                            cases = []
                        sub_steps = [c for c in cases if isinstance(c, dict)]
                        for c in sub_steps:
                            # 兼容旧外部脚本 result_file 的 passed 字段，内部子步骤统一使用 ok
                            c["ok"] = bool(c.get("ok", c.get("passed", False)))
                        if require_cases and len(sub_steps) == 0:
                            passed = False
                            err_parts.append("结构化结果 cases[] 为空（防空跑误判）")
                        failed_cases = [c for c in sub_steps if not bool(c.get("ok", False))]
                        if failed_cases:
                            passed = False
                            names = ", ".join(str(c.get("id") or c.get("label") or "?") for c in failed_cases[:5])
                            err_parts.append(f"子用例失败 {len(failed_cases)}/{len(sub_steps)}: {names}")
                        if payload.get("ok") is False or payload.get("passed") is False:
                            passed = False
                            if not failed_cases:
                                err_parts.append(str(payload.get("error") or "脚本声明 ok=false"))
                        p_metrics = payload.get("metrics") or {}
                        if isinstance(p_metrics, dict):
                            for mk, mv in p_metrics.items():
                                if isinstance(mv, (int, float, bool, str)):
                                    metrics[str(mk)] = mv
                                    if isinstance(mv, (int, float)) and not isinstance(mv, bool):
                                        measurements.append(Metric(name=str(mk), value=mv))
                        for att in (payload.get("attachments") or []):
                            if isinstance(att, dict) and att.get("path"):
                                ap = Path(str(att["path"]))
                                if ap.is_file():
                                    ctype = str(att.get("content_type") or mimetypes.guess_type(ap.name)[0] or "application/octet-stream")
                                    attachments.append(Attachment(name=str(att.get("name") or ap.name), content_type=ctype, content=ap.read_bytes()))
                        if sub_steps:
                            ok_cnt = len(sub_steps) - len(failed_cases)
                            actual_val = str(payload.get("summary") or f"子用例 {ok_cnt}/{len(sub_steps)} 通过")
                            meta["cases_total"] = len(sub_steps)
                            meta["cases_ok"] = ok_cnt
                            meta["cases_failed"] = len(failed_cases)
                    elif payload is not None:
                        passed = False
                        err_parts.append("结构化结果 JSON 顶层必须是对象")

            # 结果变量合并 stdout 与 stderr（等价终端 2>&1）：部分命令只写 stderr
            # （如 python -m unittest -q），只取 stdout 会让 save_as 得到空串。
            if stdout and stderr:
                merged_output = f"{stdout}\n{stderr}"
            else:
                merged_output = stdout or stderr

            views = [
                kv_view([
                    {"label": "exit_code", "value": proc.returncode, "tone": "emerald" if proc.returncode == 0 else "rose"},
                    {"label": "duration_ms", "value": round(dt, 1)},
                ], title="命令摘要"),
            ]
            if stdout:
                views.append(code_view(stdout, language="text", title="stdout"))
            if stderr:
                views.append(code_view(stderr, language="text", title="stderr"))
            return StepResult(
                ok=passed,
                actual=actual_val,
                error="; ".join(err_parts),
                duration_ms=dt,
                output_var=actual_val if result_path is not None else merged_output,
                metrics=metrics,
                measurements=measurements,
                attachments=attachments,
                meta=meta,
                views=views,
                sub_steps=sub_steps,
            )
        except Exception as exc:
            return StepResult(ok=False, error=str(exc), duration_ms=(time.perf_counter() - t0) * 1000.0)
        finally:
            if auto_tmp and result_path is not None:
                try:
                    result_path.unlink(missing_ok=True)
                except OSError:
                    pass


PACK_META = {
    "id": "shell",
    "name": "Shell / 命令行",
    "description": "本机命令执行、脚本调用与退出码/输出断言",
    "order": 20,
}


from .bg import ShellBgStep, stop_all_bg_processes


def register(registry: PluginRegistry) -> None:
    registry.register_step(ShellExecStep())
    registry.register_step(ShellBgStep())


__all__ = [
    "PACK_META",
    "ShellExecStep",
    "ShellBgStep",
    "stop_all_bg_processes",
    "register",
]
