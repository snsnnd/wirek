# -*- coding: utf-8 -*-
"""
Agent Client Protocol (ACP) 通用轻量客户端（零第三方依赖，stdio JSON-RPC 2.0）。

兼容所有实现 Zed / JetBrains Agent Client Protocol 的本地 Coding Agent CLI：
  - OpenCode（原生 `opencode acp`，Windows 上自动探测 WSL `~/.opencode/bin/opencode`）
  - Gemini CLI（原生 `gemini --acp`）
  - 任意 ACP 兼容命令（`harness="acp"` + `command` 参数，如 `@agentclientprotocol/codex-acp`）

核心协议流程：
  1. `initialize` (protocolVersion=1)
  2. `session/resume` / `session/load`（指定 resume_session_id 时）或 `session/new`
  3. 可选 `session/set_config_option`（指定 model 时）
  4. `session/prompt`，期间实时接收 `session/update` 通知与 `session/request_permission` 请求
  5. 取消时发送 `session/cancel` 并清理子进程树
"""
from __future__ import annotations

import json
import os
import queue
import re
import shlex
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

_WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):[\\/](.*)$")
_WSL_OPENCODE_CACHE: str | None = None
_WSL_CACHE_CHECKED = False


def to_wsl_path(raw_path: str) -> str:
    """将 Windows 盘符路径（如 D:\\wirek）转换为 WSL 路径（/mnt/d/wirek）。"""
    s = str(raw_path or "").strip()
    if not s:
        return "."
    m = _WIN_DRIVE_RE.match(s)
    if m:
        drive = m.group(1).lower()
        rest = m.group(2).replace("\\", "/")
        return f"/mnt/{drive}/{rest}" if rest else f"/mnt/{drive}"
    return s.replace("\\", "/")


def _find_wsl_opencode() -> str:
    """在 Windows 上自动探测 WSL 内安装的 opencode 可执行路径。"""
    global _WSL_OPENCODE_CACHE, _WSL_CACHE_CHECKED
    if _WSL_CACHE_CHECKED:
        return _WSL_OPENCODE_CACHE or ""
    _WSL_CACHE_CHECKED = True
    if shutil.which("wsl") is None:
        return ""
    try:
        r = subprocess.run(
            [
                "wsl",
                "bash",
                "-lc",
                'export PATH="$HOME/.opencode/bin:$HOME/.local/bin:$HOME/.bun/bin:$PATH"; command -v opencode',
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        found = (r.stdout or "").strip().splitlines()
        if r.returncode == 0 and found and found[-1].startswith("/"):
            _WSL_OPENCODE_CACHE = found[-1].strip()
            return _WSL_OPENCODE_CACHE
    except Exception:
        pass
    return ""


def resolve_acp_argv(harness: str, command: str = "") -> tuple[list[str], bool]:
    """解析 ACP 启动命令，返回 `(argv, via_wsl)`。"""
    kind = str(harness or "acp").strip().lower()
    cmd_str = str(command or "").strip()
    if cmd_str:
        is_win = os.name == "nt"
        parts = shlex.split(cmd_str, posix=not is_win)
        if is_win:
            parts = [p[1:-1] if len(p) >= 2 and p[0] == p[-1] and p[0] in ('"', "'") else p for p in parts]
        via_wsl = bool(parts and Path(parts[0]).name.lower() in ("wsl", "wsl.exe"))
        return parts, via_wsl

    if kind == "opencode":
        local_oc = shutil.which("opencode")
        if local_oc:
            return [local_oc, "acp"], False
        if os.name == "nt":
            wsl_oc = _find_wsl_opencode()
            if wsl_oc:
                return ["wsl", wsl_oc, "acp"], True
        raise FileNotFoundError(
            "未找到 OpenCode CLI（已检查本机 PATH 与 WSL ~/.opencode/bin/opencode）；"
            "也可通过 command 参数显式指定 ACP 启动命令"
        )

    raise ValueError(f"harness={kind!r} 启动 ACP 需要提供 command 参数（如 'gemini --acp'）")


def _normalize_acp_usage(raw_usage: dict[str, Any] | None, cost: dict[str, Any] | None = None) -> dict[str, Any]:
    if not isinstance(raw_usage, dict):
        raw_usage = {}
    in_tok = int(raw_usage.get("inputTokens") or raw_usage.get("input_tokens") or 0)
    out_tok = int(raw_usage.get("outputTokens") or raw_usage.get("output_tokens") or 0)
    cached_tok = int(raw_usage.get("cachedReadTokens") or raw_usage.get("cached_tokens") or 0)
    thought_tok = int(raw_usage.get("thoughtTokens") or raw_usage.get("thinking_tokens") or 0)
    total_tok = int(raw_usage.get("totalTokens") or raw_usage.get("total_tokens") or (in_tok + out_tok))
    out: dict[str, Any] = {
        "input_tokens": in_tok,
        "output_tokens": out_tok,
        "total_tokens": total_tok,
        "cached_tokens": cached_tok,
    }
    if thought_tok:
        out["thought_tokens"] = thought_tok
    if isinstance(cost, dict) and cost:
        out["cost"] = cost
    return out


def _pick_permission_option(options: list[dict[str, Any]], permission_mode: str) -> str:
    mode = str(permission_mode or "").strip().lower()
    allow = mode in ("bypasspermissions", "acceptedits", "auto", "allow")
    preferred = ("allow_once", "allow_always") if allow else ("reject_once", "reject_always")
    for kind in preferred:
        for opt in options:
            if isinstance(opt, dict) and str(opt.get("kind") or "").lower() == kind and opt.get("optionId"):
                return str(opt["optionId"])
    if allow:
        for opt in options:
            if isinstance(opt, dict) and "allow" in str(opt.get("kind") or "").lower() and opt.get("optionId"):
                return str(opt["optionId"])
    return ""


def _extract_chunk_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return str(content.get("text") or "")
    if isinstance(content, list):
        return "".join(_extract_chunk_text(x) for x in content)
    return ""


def _summarize_acp_content(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                ctype = str(item.get("type") or "")
                if ctype == "content" and isinstance(item.get("content"), dict):
                    parts.append(_extract_chunk_text(item["content"]))
                elif ctype == "diff":
                    parts.append(f"[diff {item.get('path', '')}]")
                elif item.get("text"):
                    parts.append(str(item["text"]))
                else:
                    parts.append(json.dumps(item, ensure_ascii=False, default=str))
            else:
                parts.append(str(item))
        return "\n".join(p for p in parts if p)
    if isinstance(content, dict):
        if content.get("text"):
            return str(content["text"])
        return json.dumps(content, ensure_ascii=False, default=str)
    return str(content)


def _kill_proc(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        try:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
            else:
                proc.terminate()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    try:
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
            proc.wait(timeout=2)
        except Exception:
            pass
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            try:
                stream.close()
            except Exception:
                pass


@dataclass
class AcpRunResult:
    ok: bool
    exit_code: int = 0
    text: str = ""
    thinking: list[str] = field(default_factory=list)
    actions: list[dict[str, Any]] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    session_id: str = ""
    stop_reason: str = ""
    usage: dict[str, Any] = field(default_factory=dict)
    agent_info: dict[str, Any] = field(default_factory=dict)
    stderr: str = ""
    error: str = ""
    cancelled: bool = False
    timed_out: bool = False
    duration_ms: int = 0


def run_acp_agent(
    *,
    argv: list[str],
    prompt: str,
    cwd: str,
    via_wsl: bool = False,
    system_prompt: str = "",
    model: str = "",
    resume_session_id: str = "",
    permission_mode: str = "",
    mcp_servers: list[dict[str, Any]] | None = None,
    env: dict[str, str] | None = None,
    timeout_s: int = 300,
    cancel_token: Any = None,
    on_progress: Callable[[dict[str, Any]], None] | None = None,
) -> AcpRunResult:
    """启动 ACP Agent 子进程并完成一次（或续聊）session/prompt 交互。"""
    t0 = time.monotonic()
    deadline = t0 + max(5, int(timeout_s))
    eff_cwd = to_wsl_path(cwd) if via_wsl else str(Path(cwd).resolve())
    eff_prompt = f"{system_prompt.strip()}\n\n---\n\n{prompt}" if system_prompt.strip() else prompt

    launch_argv = list(argv)
    if launch_argv and not Path(launch_argv[0]).is_file():
        found = shutil.which(launch_argv[0])
        if found:
            launch_argv[0] = found

    popen_kwargs: dict[str, Any] = {
        "cwd": str(Path(cwd).resolve()),
        "env": env if env is not None else dict(os.environ),
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "bufsize": 1,
    }
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True
    elif hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

    try:
        proc = subprocess.Popen(launch_argv, **popen_kwargs)
    except Exception as exc:
        return AcpRunResult(
            ok=False,
            exit_code=-1,
            error=f"启动 ACP Agent 失败: {exc}",
            duration_ms=int((time.monotonic() - t0) * 1000),
        )

    msg_q: queue.Queue[dict[str, Any] | None] = queue.Queue()
    stderr_lines: list[str] = []

    def _read_stdout() -> None:
        if proc.stdout is None:
            msg_q.put(None)
            return
        try:
            for line in iter(proc.stdout.readline, ""):
                s = line.strip()
                if not s:
                    continue
                if s.startswith("{") and s.endswith("}"):
                    try:
                        obj = json.loads(s)
                        if isinstance(obj, dict):
                            msg_q.put(obj)
                    except Exception:
                        continue
        finally:
            msg_q.put(None)

    def _read_stderr() -> None:
        if proc.stderr is None:
            return
        for line in iter(proc.stderr.readline, ""):
            if line:
                stderr_lines.append(line)

    t_out = threading.Thread(target=_read_stdout, daemon=True)
    t_err = threading.Thread(target=_read_stderr, daemon=True)
    t_out.start()
    t_err.start()

    write_lock = threading.Lock()
    next_id = 1
    thinking_parts: list[str] = []
    message_parts: list[str] = []
    trace: list[dict[str, Any]] = []
    actions: list[dict[str, Any]] = []
    action_by_id: dict[str, dict[str, Any]] = {}
    last_cost: dict[str, Any] = {}
    last_usage_update: dict[str, Any] = {}
    session_id = ""
    agent_info: dict[str, Any] = {}
    cancel_sent = False

    def _emit(ev: dict[str, Any]) -> None:
        if callable(on_progress):
            try:
                on_progress(ev)
            except Exception:
                pass

    def _send(obj: dict[str, Any]) -> None:
        if proc.stdin is None or proc.poll() is not None:
            return
        with write_lock:
            proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
            proc.stdin.flush()

    def _handle_update(upd: dict[str, Any]) -> None:
        nonlocal last_cost, last_usage_update
        kind = str(upd.get("sessionUpdate") or "").strip()
        if kind == "agent_thought_chunk":
            txt = _extract_chunk_text(upd.get("content"))
            if txt:
                if thinking_parts and trace and trace[-1].get("type") == "thinking":
                    thinking_parts[-1] += txt
                    trace[-1]["text"] += txt
                else:
                    thinking_parts.append(txt)
                    trace.append({"type": "thinking", "text": txt})
                _emit({"event": "thinking", "kind": "thinking", "text": txt, "preview": txt[:160]})
        elif kind == "agent_message_chunk":
            txt = _extract_chunk_text(upd.get("content"))
            if txt:
                message_parts.append(txt)
        elif kind == "tool_call":
            tcid = str(upd.get("toolCallId") or f"act_{len(actions) + 1}")
            title = str(upd.get("title") or upd.get("kind") or "tool")
            raw_in = upd.get("rawInput")
            act = {
                "id": tcid,
                "tool": title,
                "input": raw_in,
                "output": "",
                "is_error": str(upd.get("status") or "").lower() == "failed",
            }
            actions.append(act)
            action_by_id[tcid] = act
            trace.append({"type": "action", "action": act})
            _emit({"event": "action_start", "kind": "action_start", "tool": title, "id": tcid, "input": raw_in})
        elif kind == "tool_call_update":
            tcid = str(upd.get("toolCallId") or "")
            act = action_by_id.get(tcid)
            status = str(upd.get("status") or "").lower()
            out_txt = _summarize_acp_content(upd.get("rawOutput") if upd.get("rawOutput") is not None else upd.get("content"))
            if act is not None:
                if upd.get("title") and act["tool"] in ("tool", ""):
                    act["tool"] = str(upd["title"])
                if upd.get("rawInput") is not None and act.get("input") is None:
                    act["input"] = upd["rawInput"]
                if out_txt:
                    act["output"] = out_txt
                if status == "failed":
                    act["is_error"] = True
                if status in ("completed", "failed"):
                    _emit({
                        "event": "action_end",
                        "kind": "action_end",
                        "tool": act["tool"],
                        "id": tcid,
                        "ok": status == "completed",
                        "is_error": status == "failed",
                        "output": (act.get("output") or "")[:300],
                    })
        elif kind == "usage_update":
            if isinstance(upd.get("cost"), dict):
                last_cost = upd["cost"]
            last_usage_update = upd

    def _handle_server_request(msg: dict[str, Any]) -> None:
        rid = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if method == "session/request_permission":
            options = params.get("options") if isinstance(params.get("options"), list) else []
            chosen = _pick_permission_option(options, permission_mode)
            if chosen:
                _send({"jsonrpc": "2.0", "id": rid, "result": {"outcome": {"outcome": "selected", "optionId": chosen}}})
            else:
                _send({"jsonrpc": "2.0", "id": rid, "result": {"outcome": {"outcome": "cancelled"}}})
        else:
            _send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"Method not supported: {method}"}})

    def _rpc(method: str, params: dict[str, Any]) -> tuple[dict[str, Any] | None, bool, bool]:
        nonlocal next_id, cancel_sent
        req_id = next_id
        next_id += 1
        _send({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
        while True:
            if cancel_token is not None and bool(getattr(cancel_token, "cancelled", False)):
                if session_id and not cancel_sent:
                    cancel_sent = True
                    try:
                        _send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session_id}})
                    except Exception:
                        pass
                return None, True, False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None, False, True
            try:
                msg = msg_q.get(timeout=min(0.25, remaining))
            except queue.Empty:
                continue
            if msg is None:
                return None, False, False
            if msg.get("method") == "session/update":
                upd = (msg.get("params") or {}).get("update")
                if isinstance(upd, dict):
                    _handle_update(upd)
                continue
            if "method" in msg and "id" in msg:
                _handle_server_request(msg)
                continue
            if msg.get("id") == req_id:
                return msg, False, False

    try:
        init_res, cancelled, timed_out = _rpc(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {},
                "clientInfo": {"name": "wirek", "version": "0.1.0"},
            },
        )
        if cancelled or timed_out or not init_res or "error" in init_res:
            err_msg = (
                "用户已取消 ACP Agent 运行"
                if cancelled
                else f"ACP Agent 初始化超时（>{timeout_s}s）"
                if timed_out
                else f"ACP initialize 失败: {(init_res or {}).get('error') or ''.join(stderr_lines)[-300:]}"
            )
            return AcpRunResult(
                ok=False,
                exit_code=-1,
                error=err_msg,
                stderr="".join(stderr_lines),
                cancelled=cancelled,
                timed_out=timed_out,
                duration_ms=int((time.monotonic() - t0) * 1000),
            )

        init_result = init_res.get("result") if isinstance(init_res.get("result"), dict) else {}
        agent_info = init_result.get("agentInfo") if isinstance(init_result.get("agentInfo"), dict) else {}
        agent_caps = init_result.get("agentCapabilities") if isinstance(init_result.get("agentCapabilities"), dict) else {}
        session_caps = agent_caps.get("sessionCapabilities") if isinstance(agent_caps.get("sessionCapabilities"), dict) else {}
        srv_list = list(mcp_servers or [])

        # 新建或恢复会话
        sess_res: dict[str, Any] | None = None
        if resume_session_id:
            if "resume" in session_caps:
                sess_res, cancelled, timed_out = _rpc(
                    "session/resume",
                    {"sessionId": resume_session_id, "cwd": eff_cwd, "mcpServers": srv_list},
                )
            elif agent_caps.get("loadSession"):
                sess_res, cancelled, timed_out = _rpc(
                    "session/load",
                    {"sessionId": resume_session_id, "cwd": eff_cwd, "mcpServers": srv_list},
                )
            if sess_res and "result" in sess_res:
                session_id = str((sess_res.get("result") or {}).get("sessionId") or resume_session_id)

        if not session_id and not cancelled and not timed_out:
            sess_res, cancelled, timed_out = _rpc(
                "session/new",
                {"cwd": eff_cwd, "mcpServers": srv_list},
            )
            if sess_res and "result" in sess_res:
                session_id = str((sess_res.get("result") or {}).get("sessionId") or "")

        if cancelled or timed_out or not session_id:
            err_msg = (
                "用户已取消 ACP Agent 运行"
                if cancelled
                else f"ACP 会话创建超时（>{timeout_s}s）"
                if timed_out
                else f"ACP session/new 失败: {(sess_res or {}).get('error') or ''.join(stderr_lines)[-300:]}"
            )
            return AcpRunResult(
                ok=False,
                exit_code=-1,
                error=err_msg,
                agent_info=agent_info,
                stderr="".join(stderr_lines),
                cancelled=cancelled,
                timed_out=timed_out,
                duration_ms=int((time.monotonic() - t0) * 1000),
            )

        if model:
            _rpc(
                "session/set_config_option",
                {"sessionId": session_id, "configId": "model", "value": model},
            )

        prompt_res, cancelled, timed_out = _rpc(
            "session/prompt",
            {"sessionId": session_id, "prompt": [{"type": "text", "text": eff_prompt}]},
        )
        duration_ms = int((time.monotonic() - t0) * 1000)
        stderr_txt = "".join(stderr_lines)
        if cancelled:
            return AcpRunResult(
                ok=False,
                exit_code=-1,
                session_id=session_id,
                text="".join(message_parts).strip(),
                thinking=thinking_parts,
                actions=actions,
                trace=trace,
                agent_info=agent_info,
                stderr=stderr_txt,
                error="用户已取消 ACP Agent 运行",
                cancelled=True,
                duration_ms=duration_ms,
            )
        if timed_out:
            return AcpRunResult(
                ok=False,
                exit_code=-1,
                session_id=session_id,
                text="".join(message_parts).strip(),
                thinking=thinking_parts,
                actions=actions,
                trace=trace,
                agent_info=agent_info,
                stderr=stderr_txt,
                error=f"ACP Agent 执行超时（>{timeout_s}s）",
                timed_out=True,
                duration_ms=duration_ms,
            )
        if not prompt_res or "error" in prompt_res:
            return AcpRunResult(
                ok=False,
                exit_code=1,
                session_id=session_id,
                text="".join(message_parts).strip(),
                thinking=thinking_parts,
                actions=actions,
                trace=trace,
                agent_info=agent_info,
                stderr=stderr_txt,
                error=f"ACP session/prompt 失败: {(prompt_res or {}).get('error') or stderr_txt[-400:]}",
                duration_ms=duration_ms,
            )

        res_body = prompt_res.get("result") if isinstance(prompt_res.get("result"), dict) else {}
        usage = _normalize_acp_usage(res_body.get("usage") or last_usage_update, cost=last_cost)
        return AcpRunResult(
            ok=True,
            exit_code=0,
            text="".join(message_parts).strip(),
            thinking=thinking_parts,
            actions=actions,
            trace=trace,
            session_id=session_id,
            stop_reason=str(res_body.get("stopReason") or ""),
            usage=usage,
            agent_info=agent_info,
            stderr=stderr_txt,
            duration_ms=duration_ms,
        )
    finally:
        _kill_proc(proc)
        t_out.join(timeout=1.0)
        t_err.join(timeout=1.0)
