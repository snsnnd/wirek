# -*- coding: utf-8 -*-
"""
受管后台进程 / 持久服务节点（shell.bg）。

支持：
  - start  — 后台启动服务/命令（自动继承 _workspace_root），输出落盘到受管临时日志文件，支持可选 wait_ready_pattern
  - status — 查询运行状态、PID、退出码与运行时长
  - logs   — 读取最新输出行或增量字节偏移（offset -> next_offset），适合 dev server 日志跟踪
  - stop   — 递归终止进程树（Windows taskkill /T /F，POSIX terminate/kill）
  - list   — 列出当前受管后台进程

进程注册表绑定 atexit 自动清理，避免遗留僵尸进程。
"""
from __future__ import annotations

import atexit
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from wirek.core.contracts import StepPlugin, StepResult

_BG_LOCK = threading.RLock()
_BG_PROCS: dict[str, dict[str, Any]] = {}


def _kill_tree(proc: subprocess.Popen[Any]) -> None:
    try:
        if proc.poll() is not None:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=5)
        else:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def stop_all_bg_processes() -> int:
    with _BG_LOCK:
        items = list(_BG_PROCS.values())
        _BG_PROCS.clear()
    stopped = 0
    for entry in items:
        proc = entry.get("proc")
        if proc is not None and proc.poll() is None:
            _kill_tree(proc)
            stopped += 1
        fh = entry.get("log_fh")
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass
    return stopped


atexit.register(stop_all_bg_processes)


class ShellBgStep(StepPlugin):
    action = "shell.bg"
    label = "管理后台进程"
    group = "系统与命令"
    lane = "channel"
    color = "#475569"
    ports = ["out", "fail"]
    description = (
        "受管后台进程与持久服务控制（start / status / logs / stop / list）："
        "适合启动 dev server / 监听进程并增量读取日志，退出时自动清理进程树。"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "title": "操作模式",
                "enum": ["start", "status", "logs", "stop", "list"],
                "default": "list",
            },
            "command": {"type": "string", "title": "要启动的命令（mode=start 必填）"},
            "proc_id": {"type": "string", "title": "后台进程 ID（status / logs / stop 必填）"},
            "cwd": {"type": "string", "title": "工作目录（留空自动继承 _workspace_root）"},
            "wait_ready_pattern": {"type": "string", "title": "可选就绪日志正则（start 时等待匹配）"},
            "wait_ready_s": {"type": "number", "title": "等待就绪超时(秒)", "default": 10.0},
            "tail_lines": {"type": "integer", "title": "logs 返回末尾行数", "default": 80},
            "offset": {"type": "integer", "title": "logs 增量字节偏移（>=0 时按偏移读取）", "default": -1},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        from . import _build_env

        t0 = time.monotonic()
        mode = str(params.get("mode") or "list").strip().lower()
        cancel_token = getattr(ctx, "cancel_token", None)

        if mode == "list":
            with _BG_LOCK:
                rows = [
                    {
                        "proc_id": pid,
                        "pid": e["proc"].pid,
                        "command": e["command"],
                        "cwd": e["cwd"],
                        "running": e["proc"].poll() is None,
                        "exit_code": e["proc"].poll(),
                        "elapsed_s": round(time.monotonic() - e["started_at"], 2),
                        "log_path": str(e["log_path"]),
                    }
                    for pid, e in _BG_PROCS.items()
                ]
            return StepResult(
                ok=True,
                duration_ms=round((time.monotonic() - t0) * 1000, 2),
                next_port="out",
                actual={"count": len(rows), "processes": rows},
                output_var={"count": len(rows), "processes": rows},
            )

        if mode == "start":
            cmd = str(params.get("command") or "").strip()
            if not cmd:
                return StepResult(ok=False, error="mode=start 需要提供 command", next_port="fail")
            cwd = str(params.get("cwd") or "").strip() or None
            if cwd is None and ctx is not None and isinstance(getattr(ctx, "vars", None), dict):
                ws_root = str(ctx.vars.get("_workspace_root") or "").strip()
                if ws_root and Path(ws_root).is_dir():
                    cwd = ws_root
            proc_id = str(params.get("proc_id") or f"bg_{uuid.uuid4().hex[:8]}").strip()
            log_dir = Path(tempfile.gettempdir()) / "wirek_bg_logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_path = log_dir / f"{proc_id}.log"
            log_fh = open(log_path, "wb")
            env = _build_env(ctx, None)
            try:
                proc = subprocess.Popen(
                    cmd,
                    shell=True,
                    cwd=cwd,
                    env=env,
                    stdout=log_fh,
                    stderr=subprocess.STDOUT,
                )
            except Exception as exc:
                log_fh.close()
                return StepResult(ok=False, error=f"启动后台进程失败: {exc}", next_port="fail")

            entry = {
                "proc": proc,
                "command": cmd,
                "cwd": cwd or str(Path.cwd()),
                "log_path": log_path,
                "log_fh": log_fh,
                "started_at": time.monotonic(),
            }
            with _BG_LOCK:
                old = _BG_PROCS.pop(proc_id, None)
                if old is not None:
                    _kill_tree(old["proc"])
                    try:
                        old["log_fh"].close()
                    except Exception:
                        pass
                _BG_PROCS[proc_id] = entry

            ready_pat = str(params.get("wait_ready_pattern") or "").strip()
            ready_matched = False
            if ready_pat:
                rx = re.compile(ready_pat)
                wait_s = max(0.2, float(params.get("wait_ready_s") or 10.0))
                deadline = time.monotonic() + wait_s
                while time.monotonic() < deadline:
                    if cancel_token is not None and getattr(cancel_token, "cancelled", False):
                        _kill_tree(proc)
                        return StepResult(ok=False, error="等待后台进程就绪时被取消", next_port="fail")
                    log_txt = log_path.read_text(encoding="utf-8", errors="replace")
                    if rx.search(log_txt):
                        ready_matched = True
                        break
                    if proc.poll() is not None:
                        return StepResult(
                            ok=False,
                            error=f"后台进程提前退出 (code={proc.returncode})",
                            actual={"proc_id": proc_id, "exit_code": proc.returncode, "logs": log_txt[-2000:]},
                            next_port="fail",
                        )
                    if cancel_token is not None:
                        cancel_token.wait(0.1)
                    else:
                        time.sleep(0.1)
                if not ready_matched:
                    log_txt = log_path.read_text(encoding="utf-8", errors="replace")
                    return StepResult(
                        ok=False,
                        error=f"等待就绪标志 '{ready_pat}' 超时 ({wait_s}s)",
                        actual={"proc_id": proc_id, "running": proc.poll() is None, "logs": log_txt[-2000:]},
                        next_port="fail",
                    )

            out = {
                "proc_id": proc_id,
                "pid": proc.pid,
                "command": cmd,
                "cwd": entry["cwd"],
                "running": proc.poll() is None,
                "exit_code": proc.poll(),
                "ready": ready_matched if ready_pat else True,
                "log_path": str(log_path),
            }
            return StepResult(ok=True, actual=out, output_var=out, duration_ms=round((time.monotonic() - t0) * 1000, 2), next_port="out")

        proc_id = str(params.get("proc_id") or "").strip()
        if not proc_id:
            return StepResult(ok=False, error=f"mode={mode} 需要提供 proc_id", next_port="fail")
        with _BG_LOCK:
            entry = _BG_PROCS.get(proc_id)
        if entry is None:
            return StepResult(ok=False, error=f"未找到后台进程: {proc_id}", next_port="fail")
        proc = entry["proc"]
        log_path: Path = entry["log_path"]

        if mode == "status":
            out = {
                "proc_id": proc_id,
                "pid": proc.pid,
                "running": proc.poll() is None,
                "exit_code": proc.poll(),
                "elapsed_s": round(time.monotonic() - entry["started_at"], 2),
                "log_path": str(log_path),
            }
            return StepResult(ok=True, actual=out, output_var=out, next_port="out")

        if mode == "logs":
            offset = int(params.get("offset") if params.get("offset") is not None else -1)
            raw_bytes = log_path.read_bytes() if log_path.is_file() else b""
            next_offset = len(raw_bytes)
            if offset >= 0:
                chunk = raw_bytes[offset:].decode("utf-8", errors="replace")
            else:
                tail_n = max(1, min(500, int(params.get("tail_lines") or 80)))
                lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
                chunk = "\n".join(lines[-tail_n:])
            out = {
                "proc_id": proc_id,
                "running": proc.poll() is None,
                "exit_code": proc.poll(),
                "next_offset": next_offset,
                "content": chunk[:12000],
                "truncated": len(chunk) > 12000,
            }
            return StepResult(ok=True, actual=out, output_var=out, next_port="out")

        if mode == "stop":
            with _BG_LOCK:
                _BG_PROCS.pop(proc_id, None)
            was_running = proc.poll() is None
            if was_running:
                _kill_tree(proc)
            try:
                entry["log_fh"].close()
            except Exception:
                pass
            out = {"proc_id": proc_id, "stopped": True, "was_running": was_running, "exit_code": proc.poll()}
            return StepResult(ok=True, actual=out, output_var=out, next_port="out")

        return StepResult(ok=False, error=f"不支持的 shell.bg mode: {mode}", next_port="fail")
