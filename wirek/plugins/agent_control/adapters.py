# -*- coding: utf-8 -*-
"""
外部 CLI Agent 适配器层（agent_control）：
将不同命令行 Agent（Claude Code、Gemini/Antigravity CLI、Codex、自定义命令）
统一抽象为 (build_agent_spec, StreamEventAccumulator, parse_agent_output)：
  - 支持 stream-json 逐行增量解析（实时吐出 thinking / action 事件）
  - 支持自动降级（兼容不支持 stream-json 的旧版 CLI）
  - 支持会话续聊（resume_session_id）与 MCP 注入
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_THINK_TAG_RE = re.compile(r"<think(?:ing)?>([\s\S]*?)</think(?:ing)?>", re.IGNORECASE)
_UNKNOWN_FLAG_RE = re.compile(
    r"(unknown option|unrecognized option|unexpected argument|invalid choice|stream-json|unknown flag)",
    re.IGNORECASE,
)
_AUTH_ERR_RE = re.compile(
    r"(not logged in|api key|unauthorized|authentication|invalid_api_key|login required|401)",
    re.IGNORECASE,
)


@dataclass
class AgentCliSpec:
    argv: list[str]
    stdin_text: str | None = None
    binary: str = ""
    streaming: bool = False


def extract_json_payload(text: str) -> Any:
    """尝试从文本中提取结构化 JSON（支持纯 JSON 或 ```json 代码块）。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        pass
    for match in _JSON_BLOCK_RE.finditer(raw):
        block = match.group(1).strip()
        if not block:
            continue
        try:
            return json.loads(block)
        except Exception:
            continue
    for open_ch, close_ch in (("{", "}"), ("[", "]")):
        start = raw.find(open_ch)
        end = raw.rfind(close_ch)
        if start != -1 and end > start:
            try:
                return json.loads(raw[start : end + 1])
            except Exception:
                continue
    return None


def is_stream_flag_unsupported(stderr_text: str, stdout_text: str = "") -> bool:
    """判断失败是否因为本机旧版 CLI 不支持 stream-json 等参数。"""
    combined = f"{stderr_text}\n{stdout_text}"
    return bool(_UNKNOWN_FLAG_RE.search(combined))


def diagnose_cli_error(harness: str, exit_code: int, stderr_text: str, stdout_text: str = "") -> str:
    """给出更友好的 CLI 报错诊断（登录态 / API Key / 通用退出码）。"""
    tail = (stderr_text or stdout_text).strip()[-500:]
    if _AUTH_ERR_RE.search(f"{stderr_text}\n{stdout_text}"):
        return (
            f"{harness} CLI 认证失败或未登录（exit={exit_code}），"
            f"请先在终端完成登录或配置对应 API Key。原始信息: {tail}"
        )
    return f"{harness} 退出码非 0 ({exit_code}): {tail}"


def build_wirek_mcp_config(root_dir: Path | None, project_id: str = "") -> dict[str, Any]:
    """生成指向当前 wirek MCP Server 的标准 mcpServers 配置字典。"""
    args = ["-m", "wirek.adapters.mcp_server"]
    env: dict[str, str] = {}
    if root_dir is not None:
        env["WIREK_ROOT"] = str(root_dir)
    if project_id:
        env["WIREK_PROJECT_ID"] = str(project_id)
    cfg: dict[str, Any] = {
        "command": sys.executable,
        "args": args,
    }
    if env:
        cfg["env"] = env
    return {"mcpServers": {"wirek": cfg}}


def build_agent_spec(
    harness: str,
    *,
    prompt: str,
    system_prompt: str = "",
    model: str = "",
    cwd: str = "",
    output_format: str = "text",
    permission_mode: str = "",
    extra_args: list[str] | None = None,
    command: str = "",
    mcp_config_path: str = "",
    resume_session_id: str = "",
    plain_fallback: bool = False,
    allowed_tools: list[str] | None = None,
    disallowed_tools: list[str] | None = None,
    effort: str = "",
    fallback_model: str = "",
    json_schema: Any = None,
    add_dirs: list[str] | None = None,
    strict_mcp: bool = False,
) -> AgentCliSpec:
    kind = str(harness or "claude").strip().lower()
    extras = [str(x) for x in (extra_args or []) if str(x)]
    resume_id = str(resume_session_id or "").strip()
    effective_prompt = prompt
    if system_prompt and kind not in ("claude",):
        effective_prompt = f"{system_prompt.strip()}\n\n---\n\n{prompt}"

    if kind == "claude":
        if plain_fallback:
            argv = ["claude", "-p"]
        else:
            argv = ["claude", "-p", "--output-format", "stream-json", "--verbose"]
        if resume_id:
            argv.extend(["--resume", resume_id])
        if model:
            argv.extend(["--model", model])
        if system_prompt:
            argv.extend(["--append-system-prompt", system_prompt])
        if permission_mode:
            argv.extend(["--permission-mode", permission_mode])
        if mcp_config_path:
            argv.extend(["--mcp-config", mcp_config_path])
        if strict_mcp:
            argv.append("--strict-mcp-config")
        if allowed_tools:
            clean_at = [str(x).strip() for x in allowed_tools if str(x).strip()]
            if clean_at:
                argv.extend(["--allowedTools", *clean_at])
        if disallowed_tools:
            clean_dt = [str(x).strip() for x in disallowed_tools if str(x).strip()]
            if clean_dt:
                argv.extend(["--disallowedTools", *clean_dt])
        if effort:
            argv.extend(["--effort", str(effort).strip()])
        if fallback_model:
            argv.extend(["--fallback-model", str(fallback_model).strip()])
        if json_schema:
            schema_str = json.dumps(json_schema, ensure_ascii=False) if isinstance(json_schema, (dict, list)) else str(json_schema).strip()
            if schema_str:
                argv.extend(["--json-schema", schema_str])
        if add_dirs:
            clean_dirs = [str(d).strip() for d in add_dirs if str(d).strip()]
            if clean_dirs:
                argv.extend(["--add-dir", *clean_dirs])
        argv.extend(extras)
        # 通过 stdin 传入 prompt，避免 Windows cmd.exe 解析 < > | & 及命令行长度限制
        return AgentCliSpec(argv=argv, stdin_text=prompt, binary=argv[0], streaming=not plain_fallback)

    if kind in ("gemini", "antigravity"):
        if plain_fallback:
            argv = ["gemini", "-p", effective_prompt]
        else:
            argv = ["gemini", "-p", effective_prompt, "--output-format", "stream-json"]
        if resume_id:
            argv.extend(["--resume", resume_id])
        if model:
            argv.extend(["-m", model])
        if permission_mode in ("bypassPermissions", "acceptEdits"):
            argv.append("-y")
        argv.extend(extras)
        return AgentCliSpec(argv=argv, stdin_text=None, binary=argv[0], streaming=not plain_fallback)

    if kind == "codex":
        if resume_id:
            argv = ["codex", "exec", "resume", resume_id, effective_prompt]
        else:
            argv = ["codex", "exec", effective_prompt]
        if model:
            argv.extend(["--model", model])
        argv.extend(extras)
        return AgentCliSpec(argv=argv, stdin_text=None, binary=argv[0], streaming=False)

    if kind == "custom":
        cmd_tpl = str(command or "").strip()
        if not cmd_tpl:
            raise ValueError("custom agent 必须提供 command 参数（支持 {prompt}、{cwd}、{model}、{session_id} 占位符）")
        has_prompt_ph = "{prompt}" in cmd_tpl
        is_win = os.name == "nt"
        raw_parts = shlex.split(cmd_tpl, posix=not is_win)
        argv = []
        for part in raw_parts:
            if is_win and len(part) >= 2 and part[0] == part[-1] and part[0] in ('"', "'"):
                part = part[1:-1]
            replaced = (
                part.replace("{prompt}", effective_prompt)
                .replace("{cwd}", cwd)
                .replace("{model}", model)
                .replace("{mcp_config}", mcp_config_path)
                .replace("{session_id}", resume_id)
            )
            argv.append(replaced)
        argv.extend(extras)
        stdin_text = None if has_prompt_ph else effective_prompt
        return AgentCliSpec(argv=argv, stdin_text=stdin_text, binary=argv[0] if argv else "", streaming=True)

    raise ValueError(f"不支持的 agent 类型: {harness}（可选：claude / gemini / codex / custom）")


def _summarize_tool_output(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
            else:
                parts.append(json.dumps(item, ensure_ascii=False, default=str))
        return "\n".join(parts)
    return json.dumps(content, ensure_ascii=False, default=str)


class StreamEventAccumulator:
    """逐行增量解析 stream-json / JSON 事件，支持实时回调新产生的 thinking / action 事件。"""

    def __init__(self, kind: str) -> None:
        self.kind = str(kind or "claude").strip().lower()
        self.thinking: list[str] = []
        self.actions: list[dict[str, Any]] = []
        self.trace: list[dict[str, Any]] = []
        self._action_by_id: dict[str, dict[str, Any]] = {}
        self._assistant_texts: list[str] = []
        self.final_result_text: str | None = None
        self.session_id: str = ""
        self.usage: dict[str, Any] = {}
        self.structured_output: Any = None
        self.parsed_event_count: int = 0

    def feed_line(self, line: str) -> list[dict[str, Any]]:
        """喂入单行 stdout，返回本行新产生的流式事件摘要（供实时 on_progress 推送）。"""
        ls = str(line or "").strip()
        if not (ls.startswith("{") and ls.endswith("}")):
            return []
        try:
            ev = json.loads(ls)
        except Exception:
            return []
        if not isinstance(ev, dict):
            return []
        if not (
            self.kind in ("claude", "gemini", "antigravity")
            or any(k in ev for k in ("type", "result", "response", "thinking", "actions"))
        ):
            return []
        self.parsed_event_count += 1
        return self._consume_event(ev)

    def _consume_event(self, ev: dict[str, Any]) -> list[dict[str, Any]]:
        emitted: list[dict[str, Any]] = []
        ev_type = str(ev.get("type") or "").strip().lower()
        if not self.session_id and ev.get("session_id"):
            self.session_id = str(ev["session_id"])

        # Claude Code stream-json
        if ev_type == "assistant" and isinstance(ev.get("message"), dict):
            msg = ev["message"]
            if isinstance(msg.get("usage"), dict):
                self.usage = msg["usage"]
            blocks = msg.get("content")
            if isinstance(blocks, list):
                for blk in blocks:
                    if not isinstance(blk, dict):
                        continue
                    btype = str(blk.get("type") or "").lower()
                    if btype in ("thinking", "thought"):
                        t = str(blk.get("thinking") or blk.get("text") or "").strip()
                        if t:
                            self.thinking.append(t)
                            item = {"type": "thinking", "text": t}
                            self.trace.append(item)
                            emitted.append({"event": "thinking", "kind": "thinking", "text": t, "preview": t[:160]})
                    elif btype == "tool_use":
                        tid = str(blk.get("id") or f"act_{len(self.actions) + 1}")
                        act = {
                            "id": tid,
                            "tool": str(blk.get("name") or "tool"),
                            "input": blk.get("input"),
                            "output": "",
                            "is_error": False,
                        }
                        self.actions.append(act)
                        self._action_by_id[tid] = act
                        self.trace.append({"type": "action", "action": act})
                        emitted.append({"event": "action_start", "kind": "action_start", "tool": act["tool"], "id": tid, "input": act["input"]})
                    elif btype == "text":
                        t = str(blk.get("text") or "")
                        if t:
                            self._assistant_texts.append(t)
                            if t.strip():
                                self.trace.append({"type": "text", "text": t.strip()})
            return emitted

        if ev_type == "user" and isinstance(ev.get("message"), dict):
            blocks = ev["message"].get("content")
            if isinstance(blocks, list):
                for blk in blocks:
                    if not isinstance(blk, dict):
                        continue
                    if str(blk.get("type") or "").lower() == "tool_result":
                        tid = str(blk.get("tool_use_id") or "")
                        out_str = _summarize_tool_output(blk.get("content"))
                        is_err = bool(blk.get("is_error", False))
                        if tid and tid in self._action_by_id:
                            self._action_by_id[tid]["output"] = out_str
                            self._action_by_id[tid]["is_error"] = is_err
                            emitted.append({
                                "event": "action_end",
                                "kind": "action_end",
                                "tool": self._action_by_id[tid]["tool"],
                                "id": tid,
                                "ok": not is_err,
                                "is_error": is_err,
                                "output": out_str[:300],
                            })
                        else:
                            act = {
                                "id": tid or f"res_{len(self.actions) + 1}",
                                "tool": "tool_result",
                                "input": None,
                                "output": out_str,
                                "is_error": is_err,
                            }
                            self.actions.append(act)
                            self.trace.append({"type": "action", "action": act})
            return emitted

        # Gemini CLI stream-json
        if ev_type in ("message", "delta") and str(ev.get("role") or "").lower() in ("assistant", "model", ""):
            t = str(ev.get("content") or ev.get("text") or ev.get("delta") or "")
            if t:
                self._assistant_texts.append(t)
            return emitted

        if ev_type in ("thought", "thinking"):
            t = str(ev.get("content") or ev.get("thinking") or ev.get("text") or "").strip()
            if t:
                self.thinking.append(t)
                self.trace.append({"type": "thinking", "text": t})
                emitted.append({"event": "thinking", "kind": "thinking", "text": t, "preview": t[:160]})
            return emitted

        if ev_type == "tool_use":
            tid = str(ev.get("tool_id") or ev.get("id") or f"act_{len(self.actions) + 1}")
            act = {
                "id": tid,
                "tool": str(ev.get("tool_name") or ev.get("name") or "tool"),
                "input": ev.get("parameters") if "parameters" in ev else ev.get("input"),
                "output": "",
                "is_error": False,
            }
            self.actions.append(act)
            self._action_by_id[tid] = act
            self.trace.append({"type": "action", "action": act})
            emitted.append({"event": "action_start", "kind": "action_start", "tool": act["tool"], "id": tid, "input": act["input"]})
            return emitted

        if ev_type == "tool_result":
            tid = str(ev.get("tool_id") or ev.get("tool_use_id") or "")
            out_str = _summarize_tool_output(ev.get("output") if "output" in ev else ev.get("content"))
            is_err = bool(ev.get("is_error") or str(ev.get("status") or "").lower() == "error")
            if tid and tid in self._action_by_id:
                self._action_by_id[tid]["output"] = out_str
                self._action_by_id[tid]["is_error"] = is_err
                emitted.append({
                    "event": "action_end",
                    "kind": "action_end",
                    "tool": self._action_by_id[tid]["tool"],
                    "id": tid,
                    "ok": not is_err,
                    "is_error": is_err,
                    "output": out_str[:300],
                })
            return emitted

        if ev_type == "result":
            if ev.get("result") is not None:
                self.final_result_text = str(ev["result"])
            elif ev.get("response") is not None:
                self.final_result_text = str(ev["response"])
            if isinstance(ev.get("usage"), dict):
                self.usage = ev["usage"]
            elif isinstance(ev.get("stats"), dict):
                self.usage = ev["stats"]
            if ev.get("structured_output") is not None:
                self.structured_output = ev["structured_output"]
            return emitted

        # 兼容单对象 JSON
        if "result" in ev and ev.get("result") is not None and not ev_type:
            self.final_result_text = str(ev["result"])
            if isinstance(ev.get("usage"), dict):
                self.usage = ev["usage"]
            if ev.get("structured_output") is not None:
                self.structured_output = ev["structured_output"]
        elif "response" in ev and ev.get("response") is not None and not ev_type:
            self.final_result_text = str(ev["response"])
            if isinstance(ev.get("stats"), dict):
                self.usage = ev["stats"]
        return emitted

    def finalize(self, raw_stdout: str, *, output_format: str = "text") -> dict[str, Any]:
        raw = str(raw_stdout or "").strip()
        if self.parsed_event_count > 0 and (
            self.final_result_text is not None
            or self._assistant_texts
            or self.thinking
            or self.actions
            or self.session_id
        ):
            text = (
                self.final_result_text
                if self.final_result_text is not None
                else "".join(self._assistant_texts)
            )
        else:
            text = raw

        if text:
            tag_matches = [m.group(1).strip() for m in _THINK_TAG_RE.finditer(text) if m.group(1).strip()]
            if tag_matches:
                self.thinking.extend(tag_matches)
                for tm in tag_matches:
                    self.trace.append({"type": "thinking", "text": tm})
                text = _THINK_TAG_RE.sub("", text).strip()

        data: Any = None
        if self.structured_output is not None:
            data = self.structured_output
        elif str(output_format or "text").strip().lower() == "json":
            data = extract_json_payload(text)

        # 标准化 Claude Code 缓存 Token 字段，让 UI 统一的「缓存 XX%」和总 Token 统计生效
        norm_usage = dict(self.usage) if isinstance(self.usage, dict) else {}
        if norm_usage:
            cache_read = int(norm_usage.get("cache_read_input_tokens") or 0)
            cache_create = int(norm_usage.get("cache_creation_input_tokens") or 0)
            raw_in = int(norm_usage.get("input_tokens") or 0)
            raw_out = int(norm_usage.get("output_tokens") or 0)
            if (cache_read > 0 or cache_create > 0) and "cached_tokens" not in norm_usage:
                eff_in = raw_in + cache_read + cache_create
                norm_usage["cached_tokens"] = cache_read
                norm_usage["input_tokens"] = eff_in
                norm_usage.setdefault("total_tokens", eff_in + raw_out)
            elif "total_tokens" not in norm_usage and (raw_in > 0 or raw_out > 0):
                norm_usage["total_tokens"] = raw_in + raw_out

        return {
            "text": text,
            "data": data,
            "thinking": self.thinking,
            "actions": self.actions,
            "trace": self.trace,
            "session_id": self.session_id,
            "usage": norm_usage,
        }


def parse_agent_output(
    harness: str,
    stdout: str,
    *,
    output_format: str = "text",
) -> dict[str, Any]:
    """一次性解析完整 CLI 输出（内部复用 StreamEventAccumulator）。"""
    acc = StreamEventAccumulator(harness)
    raw = str(stdout or "").strip()
    if raw:
        if raw.startswith("{") and raw.endswith("}"):
            if not acc.feed_line(raw):
                for line in raw.splitlines():
                    acc.feed_line(line)
        else:
            for line in raw.splitlines():
                acc.feed_line(line)
    return acc.finalize(raw, output_format=output_format)


def extract_total_tokens(usage: dict[str, Any] | None) -> int:
    """从各家 CLI usage/stats 字典中提取总 Token 数，用于预算累计上限检查。"""
    if not isinstance(usage, dict):
        return 0
    for total_key in ("total_tokens", "totalTokens", "tokens"):
        val = usage.get(total_key)
        if isinstance(val, (int, float)) and val > 0:
            return int(val)
    total = 0
    for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "prompt_tokens", "completion_tokens"):
        v = usage.get(k)
        if isinstance(v, (int, float)) and v > 0:
            total += int(v)
    return total
