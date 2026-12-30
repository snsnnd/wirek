# -*- coding: utf-8 -*-
"""
受管子进程执行器（wirek.core.proc_exec）

统一为 shell.exec、SubprocessStepPlugin 及多语言脚本提供：
  - 独立进程组隔离（POSIX start_new_session=True / Windows CREATE_NEW_PROCESS_GROUP）
  - CancelToken 可中断轮询（用户停止任务时立即终止整棵进程树）
  - 超时整棵进程树强杀（POSIX os.killpg SIGTERM -> SIGKILL / Windows taskkill /F /T /PID）
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import Any, Sequence

from .context import CancelToken


@dataclass
class ManagedProcResult:
    returncode: int
    stdout: str
    stderr: str
    duration_ms: float
    timed_out: bool = False
    cancelled: bool = False


def kill_process_tree(proc: subprocess.Popen[Any], *, grace_s: float = 0.25) -> None:
    """强杀子进程及其全部后代进程，杜绝僵尸/孤儿进程残留。"""
    if proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
            )
            return
        try:
            pgid = os.getpgid(proc.pid)
        except Exception:
            pgid = proc.pid
        try:
            os.killpg(pgid, signal.SIGTERM)
        except ProcessLookupError:
            return
        except Exception:
            proc.terminate()
        deadline = time.monotonic() + max(0.05, float(grace_s))
        while proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        try:
            os.killpg(pgid, signal.SIGKILL)
        except ProcessLookupError:
            return
        except Exception:
            if proc.poll() is None:
                proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def run_subprocess_managed(
    cmd: str | Sequence[str],
    *,
    shell: bool = False,
    input_text: str | None = None,
    timeout_s: float = 30.0,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    cancel_token: CancelToken | None = None,
    poll_interval_s: float = 0.05,
) -> ManagedProcResult:
    """以独立进程组运行外部命令，支持超时整棵进程树强杀与 CancelToken 即时取消。"""
    popen_kwargs: dict[str, Any] = {
        "shell": shell,
        "cwd": cwd,
        "env": env,
        "stdin": subprocess.PIPE if input_text is not None else None,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    t0 = time.perf_counter()
    proc = subprocess.Popen(cmd, **popen_kwargs)

    out_chunks: list[str] = []
    err_chunks: list[str] = []

    def _communicate_worker() -> None:
        try:
            out, err = proc.communicate(input=input_text)
            if out:
                out_chunks.append(out)
            if err:
                err_chunks.append(err)
        except Exception:
            pass

    comm_thread = threading.Thread(target=_communicate_worker, daemon=True)
    comm_thread.start()

    timeout_val = float(timeout_s) if timeout_s and float(timeout_s) > 0 else 0.0
    deadline = (time.monotonic() + timeout_val) if timeout_val > 0 else None
    step = max(0.01, float(poll_interval_s))

    timed_out = False
    cancelled = False
    while comm_thread.is_alive():
        if cancel_token is not None and cancel_token.cancelled:
            cancelled = True
            kill_process_tree(proc)
            break
        if deadline is not None and time.monotonic() >= deadline:
            timed_out = True
            kill_process_tree(proc)
            break
        comm_thread.join(timeout=step)

    comm_thread.join(timeout=1.0)
    dur = (time.perf_counter() - t0) * 1000
    rc = proc.returncode if proc.returncode is not None else -1
    return ManagedProcResult(
        returncode=rc,
        stdout="".join(out_chunks),
        stderr="".join(err_chunks),
        duration_ms=dur,
        timed_out=timed_out,
        cancelled=cancelled,
    )
