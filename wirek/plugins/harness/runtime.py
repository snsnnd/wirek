# -*- coding: utf-8 -*-
"""白盒 Agent 运行时内核（流式 SSE、并发工具、死循环检测、结构化输出校验、统一预算与指标）。"""

from __future__ import annotations

import json
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from wirek.core.contracts import Metric, StepResult
from wirek.sdk.helpers import badge as sdk_badge
from wirek.sdk.views import table_view, view as output_view


def _fmt_tok(n: int) -> str:
    n = max(0, int(n or 0))
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)
from wirek.core.utils import validate_params

from .compaction import compact_context_in_place, is_context_overflow_error, spill_tool_output_if_needed
from .coordination import format_goal_markdown, format_todo_markdown
from .graph_binder import CapabilityGraphRuntime
from .providers import StreamChunk, call_provider, resolve_llm_config, resolve_llm_fallbacks
from .providers.base import is_cancelled
from .state import (
    build_trace_from_context,
    estimate_context_tokens,
    extract_total_tokens,
    prepare_cache_friendly_context,
    resolve_harness_storage_dir,
    save_session_context,
)


def _extract_json_from_text(text: str) -> Any:
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        pass
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(raw[start : end + 1])
        except Exception:
            pass
    return None


def _format_tool_output_for_model(tname: str, res_obj: Any) -> str:
    """将工具结果格式化为紧凑、可读、无双重 JSON 转义的文本，避免 Artifact 套娃与行号失真。"""
    if isinstance(res_obj, str):
        return res_obj
    if isinstance(res_obj, dict):
        if (
            tname == "harness_read_artifact"
            and res_obj.get("ok")
            and isinstance(res_obj.get("content"), str)
            and res_obj.get("artifact_id")
        ):
            trunc = ", truncated" if res_obj.get("truncated") else ""
            nxt = f", next_start_line={res_obj['next_start_line']}" if res_obj.get("next_start_line") else ""
            header = (
                f"[Artifact {res_obj['artifact_id']} "
                f"lines {res_obj.get('start_line', 1)}-{res_obj.get('end_line', 1)}/"
                f"{res_obj.get('total_lines', 1)}{trunc}{nxt}]"
            )
            return f"{header}\n{res_obj['content']}"
        if (
            isinstance(res_obj.get("content"), str)
            and res_obj.get("path")
            and "start_line" in res_obj
            and "total_lines" in res_obj
            and not res_obj.get("unchanged")
        ):
            trunc = ", truncated" if res_obj.get("truncated") else ""
            header = (
                f"[File {res_obj['path']} "
                f"lines {res_obj.get('start_line', 1)}-{res_obj.get('end_line', 1)}/"
                f"{res_obj.get('total_lines', 1)}{trunc}]"
            )
            body_txt = res_obj["content"]
            if not res_obj.get("line_numbers"):
                s_ln = int(res_obj.get("start_line") or 1)
                body_txt = "\n".join(f"{s_ln + i}: {ln}" for i, ln in enumerate(body_txt.splitlines()))
            return f"{header}\n{body_txt}"
        if isinstance(res_obj.get("matches"), list) and "pattern" in res_obj and not res_obj.get("artifact_id"):
            matches = res_obj["matches"]
            lines = [f"[grep '{res_obj['pattern']}': {res_obj.get('count', len(matches))} matches]"]
            for m in matches:
                if isinstance(m, dict) and "path" in m and "line" in m:
                    lines.append(f"{m['path']}:{m['line']}: {m.get('text', '')}")
                else:
                    lines.append(json.dumps(m, ensure_ascii=False, default=str))
            return "\n".join(lines)
    return json.dumps(res_obj, ensure_ascii=False, default=str)


_NO_SPILL_TOOLS = frozenset({"harness_read_artifact", "harness_search_artifact"})


class AgentRuntime:
    """图原生白盒 Agent 循环执行器。"""

    def __init__(
        self,
        *,
        ctx: Any,
        reg: Any,
        root_dir: Path,
        project_id: str,
        hctx: dict[str, Any],
        params: dict[str, Any],
        owner_node_id: str,
    ) -> None:
        self.ctx = ctx
        self.reg = reg
        self.root_dir = root_dir
        self.project_id = project_id
        self.hctx = hctx
        self.params = params or {}
        self.owner_node_id = owner_node_id

        self.llm_cfg = resolve_llm_config(ctx, self.params, role="main")
        self.provider = self.llm_cfg["provider"]
        self.model = self.llm_cfg["model"]
        self.harness_tag = f"harness:{self.provider}/{self.model or 'default'}"

        self.cap_runtime = CapabilityGraphRuntime(
            ctx=ctx,
            reg=reg,
            root_dir=root_dir,
            project_id=project_id,
            hctx=hctx,
        )
        graph = getattr(ctx, "graph", {}) if ctx is not None else {}
        self.cap_runtime.bind_from_context_and_graph(owner_node_id, graph)
        # 继承上游 harness.goal 顶部 hook 口挂载的验收门禁钩子到 finish 事件
        vars_map_init = getattr(ctx, "vars", None) if ctx is not None else None
        goal_hooks = vars_map_init.get("_harness_goal_hooks") if isinstance(vars_map_init, dict) else None
        if isinstance(goal_hooks, list) and goal_hooks:
            fin_list = self.cap_runtime.hooks.setdefault("finish", [])
            seen_fin = {str(h.get("node_id") or "") for h in fin_list if isinstance(h, dict)}
            for gh in goal_hooks:
                if isinstance(gh, dict) and str(gh.get("node_id") or "") not in seen_fin:
                    fin_list.append(dict(gh))
                    seen_fin.add(str(gh.get("node_id") or ""))
        if ctx is not None and isinstance(getattr(ctx, "vars", None), dict):
            tc_hooks = list((self.cap_runtime.hooks or {}).get("task_completed") or [])
            if tc_hooks:
                ctx.vars["_harness_task_completed_hooks"] = tc_hooks
        meta = hctx.get("meta") if isinstance(hctx.get("meta"), dict) else {}
        sid = str(hctx.get("session_id") or "default")
        if meta.get("persisted") and not meta.get("readonly"):
            self.artifact_dir = resolve_harness_storage_dir(root_dir, project_id) / "artifacts" / sid
        else:
            self.artifact_dir = Path(tempfile.gettempdir()) / "wirek_harness_artifacts" / sid
        vars_map = getattr(ctx, "vars", None) if ctx is not None else None
        ws_ctx = str((vars_map or {}).get("_workspace_context") or "").strip() if isinstance(vars_map, dict) else ""
        self._workspace_sys_block: dict[str, Any] | None = (
            {"text": f"## 当前工作区环境与项目约定\n{ws_ctx}", "source": "workspace:context", "cache": True}
            if ws_ctx
            else None
        )

    def _cfg(self, param_key: str, env_key: str, default: Any = None) -> Any:
        val = self.params.get(param_key)
        if val not in (None, ""):
            return val
        vars_map = getattr(self.ctx, "vars", None)
        if isinstance(vars_map, dict) and vars_map.get(env_key) not in (None, ""):
            return vars_map.get(env_key)
        return default

    def _emit_stream(self, ev: dict[str, Any]) -> None:
        if hasattr(self.ctx, "emit_stream"):
            extra = dict(ev)
            if self.owner_node_id:
                extra["node_id"] = self.owner_node_id
            try:
                self.ctx.emit_stream(
                    "harness",
                    ev,
                    kind=str(ev.get("event") or "stream"),
                    harness=self.harness_tag,
                    **extra,
                )
            except Exception:
                pass
            return
        on_progress = getattr(self.ctx, "on_progress", None)
        if not callable(on_progress):
            return
        payload = {"phase": "stream", "harness": self.harness_tag, **ev}
        if self.owner_node_id:
            payload["node_id"] = self.owner_node_id
        try:
            on_progress(payload)
        except Exception:
            pass

    def _get_budget_ledger(self) -> dict[str, int]:
        vars_map = getattr(self.ctx, "vars", None)
        if isinstance(vars_map, dict):
            ledger = vars_map.get("_agent_budget")
            if not isinstance(ledger, dict):
                ledger = {"tokens": 0, "calls": 0}
                vars_map["_agent_budget"] = ledger
            return ledger
        return {"tokens": 0, "calls": 0}

    def _execute_turn_tools(
        self,
        turn_idx: int,
        tool_calls: list[dict[str, Any]],
        hooks_log: list[dict[str, Any]],
        *,
        parallel_tools: bool,
        allowed: set[str] | None,
        blocked: set[str] | None,
        max_tool_chars: int,
    ) -> list[dict[str, Any]]:
        """执行本轮全部工具调用（无钩子时并发，有钩子时串行以保证审批顺序）。"""
        turn_tool_names = [str(tc.get("name") or "").strip() for tc in tool_calls if isinstance(tc, dict)]
        has_tool_hooks = self.cap_runtime.has_matching_tool_hooks(turn_tool_names)
        use_parallel = parallel_tools and len(tool_calls) > 1 and not has_tool_hooks

        def _run_one_tool(idx_tc: tuple[int, dict[str, Any]]) -> dict[str, Any]:
            idx, tc = idx_tc
            tc_id = str(tc.get("id") or f"call_{turn_idx}_{idx}")
            tname = str(tc.get("name") or "").strip()
            targs = tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {}

            self._emit_stream({"event": "action_start", "id": tc_id, "tool": tname, "input": targs, "turn": turn_idx})

            allowed_go = True
            reject_reason = ""
            if self.cap_runtime.has_matching_tool_hooks([tname], event="before_tool"):
                allowed_go, reject_reason, patch = self.cap_runtime.run_hooks(
                    "before_tool",
                    {
                        "hook_event": "before_tool",
                        "hook_turn": turn_idx,
                        "hook_tool": tname,
                        "hook_args": targs,
                        "hook_context": self.hctx,
                    },
                )
                if isinstance(patch.get("modified_args"), dict):
                    targs = patch["modified_args"]
                hooks_log.append({
                    "event": "before_tool",
                    "turn": turn_idx,
                    "tool": tname,
                    "allowed": allowed_go,
                    "reason": reject_reason,
                })

            unlocked_list: list[str] = []
            if not allowed_go:
                ok_flag = False
                res_obj: Any = {"ok": False, "blocked_by_hook": True, "error": reject_reason or "被 before_tool 钩子拦截"}
            else:
                ok_flag, res_obj, unlocked_list = self.cap_runtime.execute_tool(
                    tname, targs, allowed=allowed, blocked=blocked
                )

            raw_out = _format_tool_output_for_model(tname, res_obj)
            if unlocked_list:
                raw_out += f"\n[已自动解锁下游能力: {', '.join(unlocked_list)}]"

            if self.cap_runtime.has_matching_tool_hooks([tname], event="after_tool"):
                _, _, patch_after = self.cap_runtime.run_hooks(
                    "after_tool",
                    {
                        "hook_event": "after_tool",
                        "hook_turn": turn_idx,
                        "hook_tool": tname,
                        "hook_ok": ok_flag,
                        "hook_output": raw_out,
                    },
                )
                if isinstance(patch_after.get("modified_output"), str):
                    raw_out = patch_after["modified_output"]

            spilled = (
                raw_out
                if tname in _NO_SPILL_TOOLS
                else spill_tool_output_if_needed(
                    self.hctx,
                    tool_name=tname,
                    raw_output=raw_out,
                    max_inline_chars=max_tool_chars,
                    artifact_dir=self.artifact_dir,
                )
            )
            self._emit_stream({
                "event": "action_end",
                "id": tc_id,
                "tool": tname,
                "ok": ok_flag,
                "output": spilled[:300],
                "turn": turn_idx,
            })
            return {
                "tc_id": tc_id,
                "name": tname,
                "args": targs,
                "ok": ok_flag,
                "content": spilled,
            }

        indexed = list(enumerate(tool_calls))
        if use_parallel:
            with ThreadPoolExecutor(max_workers=min(8, len(indexed))) as pool:
                results = list(pool.map(_run_one_tool, indexed))
        else:
            results = [_run_one_tool(item) for item in indexed]
        return results

    def _auto_compact(
        self,
        turn_idx: int,
        hooks_log: list[dict[str, Any]],
        auto_compact_tokens: int,
        keep_recent: int,
    ) -> None:
        """自动安全压缩（唯一实现）。

        若顶部 hook 端口已挂载 harness.compact 节点，则完全交由该节点接管，
        避免「自动压缩」和「节点压缩」重复执行。
        """
        if auto_compact_tokens <= 0:
            return
        hooks = (getattr(self.cap_runtime, "hooks", None) or {}).get("before_model") or []
        if any(str(h.get("action") or "") == "harness.compact" for h in hooks):
            return
        strategy = str(self._cfg("compact_strategy", "context_compact_strategy", "rule") or "rule").strip().lower()
        sum_cfg: dict[str, Any] = {"provider": "openai", "model": "", "api_key": "", "base_url": ""}
        if strategy in ("llm", "hybrid"):
            cmp_params = dict(self.params)
            provider = str(self._cfg("compact_provider", "context_compact_provider", "") or "").strip()
            model = str(self._cfg("compact_model", "context_compact_model", "") or "").strip()
            if provider:
                cmp_params["provider"] = provider
            if model:
                cmp_params["model"] = model
            sum_cfg = resolve_llm_config(self.ctx, cmp_params, role="summary")
        res = compact_context_in_place(
            self.hctx,
            max_tokens_threshold=auto_compact_tokens,
            max_messages=9999,
            keep_recent=keep_recent,
            strategy=strategy,
            summary_provider=sum_cfg["provider"],
            summary_model=sum_cfg["model"],
            api_key=sum_cfg["api_key"],
            base_url=sum_cfg["base_url"],
        )
        if not res["compacted"]:
            return
        hooks_log.append({"event": "auto_compact", "turn": turn_idx, **res})
        vars_map = getattr(self.ctx, "vars", None) if self.ctx is not None else None
        if isinstance(vars_map, dict) and isinstance(vars_map.get("_fs_read_cache"), dict):
            vars_map["_fs_read_cache"].clear()

    def _call_provider_with_overflow_recovery(
        self,
        *,
        extra_sys_list: list[dict[str, Any]] | None,
        eff_tools: list[dict[str, Any]],
        temperature: float | None,
        max_tokens: int | None,
        timeout_s: float,
        stream_enabled: bool,
        on_chunk: Any,
        cancel_token: Any,
        max_retries: int,
        fallbacks: list[dict[str, Any]],
        turn_mock: dict[str, Any] | None,
        turn_idx: int,
        hooks_log: list[dict[str, Any]],
    ) -> Any:
        """调用模型 Provider；若触发上下文/Token 溢出错误，自动原地紧急压缩上下文并重试（最多 2 次）。"""
        max_recoveries = 2
        keep_schedule = (4, 2)
        for recovery_idx in range(max_recoveries + 1):
            call_ctx, ordered_tools = prepare_cache_friendly_context(
                self.hctx, extra_system=extra_sys_list or None, tools=eff_tools
            )
            try:
                return call_provider(
                    provider=self.provider,
                    model=self.model,
                    hctx=call_ctx,
                    tools=ordered_tools,
                    api_key=self.llm_cfg["api_key"],
                    base_url=self.llm_cfg["base_url"],
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout_s=timeout_s,
                    stream=stream_enabled,
                    on_chunk=on_chunk,
                    cancel_token=cancel_token,
                    max_retries=max_retries,
                    fallbacks=fallbacks,
                    mock_response=turn_mock,
                )
            except Exception as exc:
                if recovery_idx >= max_recoveries or not is_context_overflow_error(exc):
                    raise
                keep_recent = keep_schedule[min(recovery_idx, len(keep_schedule) - 1)]
                cmp_res = compact_context_in_place(
                    self.hctx,
                    max_tokens_threshold=1,
                    max_messages=max(2, keep_recent),
                    keep_recent=keep_recent,
                    strategy="rule",
                    force=True,
                )
                vars_map = getattr(self.ctx, "vars", None) if self.ctx is not None else None
                if isinstance(vars_map, dict) and isinstance(vars_map.get("_fs_read_cache"), dict):
                    vars_map["_fs_read_cache"].clear()
                hooks_log.append(
                    {
                        "event": "overflow_emergency_compact",
                        "turn": turn_idx,
                        "attempt": recovery_idx + 1,
                        "error": str(exc)[:240],
                        **cmp_res,
                    }
                )
                self._emit_stream(
                    {
                        "event": "overflow_compact",
                        "turn": turn_idx,
                        "attempt": recovery_idx + 1,
                        "compacted": bool(cmp_res.get("compacted")),
                        "tokens_after": int(cmp_res.get("tokens_after") or 0),
                    }
                )
                if not cmp_res.get("compacted") and len(self.hctx.get("messages") or []) <= 2:
                    raise

    def _checkpoint_session(self, turn_idx: int) -> None:
        """每轮结束后将持久化会话增量落盘（readonly 只读分叉不落盘），支持中断后从断点续跑。"""
        meta = self.hctx.get("meta")
        if not isinstance(meta, dict):
            return
        if meta.get("readonly") or not meta.get("persisted"):
            return
        if not self.hctx.get("session_id"):
            return
        try:
            storage_dir = resolve_harness_storage_dir(self.root_dir, self.project_id)
            save_session_context(self.hctx, storage_dir)
        except Exception as exc:
            # 断点保存失败必须留痕：否则「可续跑」只是一个无法验证的承诺
            msg = f"{type(exc).__name__}: {exc}"
            meta["checkpoint_error"] = msg
            meta["checkpoint_ok"] = False
            try:
                self.ctx.log("harness.checkpoint", f"第 {turn_idx} 轮断点保存失败: {msg}")
            except Exception:
                pass
            return
        meta["checkpoint_turn"] = int(turn_idx)
        meta["checkpoint_ok"] = True
        meta.pop("checkpoint_error", None)

    def run(self) -> StepResult:
        t0 = time.monotonic()
        cancel_token = getattr(self.ctx, "cancel_token", None)
        max_turns = max(1, int(self.params.get("max_turns") or 12))
        max_budget = max(0, int(self._cfg("max_budget_tokens", "context_max_budget_tokens", 0) or 0))
        auto_compact_tokens = max(0, int(self._cfg("auto_compact_tokens", "context_auto_compact_tokens", 16000) or 0))
        keep_recent = max(2, int(self._cfg("keep_recent", "context_keep_recent", 6) or 6))
        max_tool_chars = max(500, int(self.params.get("max_tool_output_chars") or 4000))
        parallel_tools = bool(self.params.get("parallel_tools", True))
        stream_enabled = bool(self.params.get("stream", True))
        output_schema = self.params.get("output_schema") if isinstance(self.params.get("output_schema"), dict) else None
        fallbacks = resolve_llm_fallbacks(self.ctx, self.params) or None
        max_retries = max(0, int(self._cfg("max_retries", "llm_max_retries", 2) or 2))
        allowed = set(str(x).strip() for x in (self.params.get("allowed_tools") or []) if str(x).strip()) or None
        blocked = set(str(x).strip() for x in (self.params.get("blocked_tools") or []) if str(x).strip()) or None
        mock_script = self.params.get("mock_script") if isinstance(self.params.get("mock_script"), list) else []

        budget_ledger = self._get_budget_ledger()
        hooks_log: list[dict[str, Any]] = []
        turn_traces: list[dict[str, Any]] = []
        total_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cached_tokens": 0}
        final_text = ""
        parsed_data: Any = None
        stop_reason = ""
        recent_error_sigs: list[str] = []
        identical_call_counts: dict[str, int] = {}
        artifact_read_counts: dict[str, int] = {}
        schema_repairs = 0
        converged = False

        for turn_idx in range(1, max_turns + 1):
            if is_cancelled(cancel_token):
                return self._finish(
                    ok=False,
                    t0=t0,
                    error="任务已取消",
                    final_text=final_text,
                    parsed_data=parsed_data,
                    stop_reason="cancelled",
                    total_usage=total_usage,
                    budget_ledger=budget_ledger,
                    hooks_log=hooks_log,
                    extra={"cancelled": True},
                )

            if max_budget > 0 and int(budget_ledger.get("tokens", 0)) >= max_budget:
                return self._finish(
                    ok=False,
                    t0=t0,
                    error=f"已达到 Flow 累计 Token 上限 ({budget_ledger['tokens']}/{max_budget})，触发预算熔断",
                    final_text=final_text,
                    parsed_data=parsed_data,
                    stop_reason="budget_exceeded",
                    total_usage=total_usage,
                    budget_ledger=budget_ledger,
                    hooks_log=hooks_log,
                    extra={"budget_exceeded": True},
                )

            # 1. 自动安全压缩（与单轮执行共用同一实现）
            self._auto_compact(turn_idx, hooks_log, auto_compact_tokens, keep_recent)

            # 2. before_model 钩子链
            ok_bm, reason_bm, _ = self.cap_runtime.run_hooks(
                "before_model",
                {"hook_event": "before_model", "hook_turn": turn_idx, "hook_context": self.hctx},
            )
            if not ok_bm:
                hooks_log.append({"event": "before_model", "turn": turn_idx, "allowed": False, "reason": reason_bm})
                return self._finish(
                    ok=False,
                    t0=t0,
                    error=f"before_model 钩子中止执行: {reason_bm or 'rejected'}",
                    final_text=final_text,
                    parsed_data=parsed_data,
                    stop_reason="hook_rejected",
                    total_usage=total_usage,
                    budget_ledger=budget_ledger,
                    hooks_log=hooks_log,
                )

            # 3. 构造本轮请求上下文（Prompt Caching 友好排序：静态块前置、动态块后置、工具按名稳定排序）
            turn_t0 = time.monotonic()
            turn_hooks_before = len(hooks_log)
            eff_tools = self.cap_runtime.get_effective_tools()
            dir_prompt = self.cap_runtime.build_directory_prompt()
            extra_sys_list: list[dict[str, Any]] = []
            if self._workspace_sys_block:
                extra_sys_list.append(self._workspace_sys_block)
            vars_map_sys = getattr(self.ctx, "vars", None) if self.ctx is not None else None
            if isinstance(vars_map_sys, dict):
                goal_md = format_goal_markdown(vars_map_sys.get("_harness_goal"))
                if goal_md:
                    extra_sys_list.append({"text": goal_md, "source": "harness:goal", "cache": True})
                todo_md = format_todo_markdown(vars_map_sys.get("_harness_todo"))
                if todo_md:
                    extra_sys_list.append({"text": todo_md, "source": "harness:todo", "cache": False})
            if dir_prompt:
                extra_sys_list.append({"text": dir_prompt, "source": "harness:directory", "cache": False})
            temp_raw = self._cfg("temperature", "llm_temperature", None)
            temperature = float(temp_raw) if temp_raw not in (None, "") else None
            max_tok_raw = self._cfg("max_tokens", "llm_max_tokens", None)
            max_tokens = int(max_tok_raw) if max_tok_raw not in (None, "") else None
            timeout_s = float(self._cfg("timeout_s", "llm_timeout_s", 120.0) or 120.0)
            turn_mock = (
                mock_script[turn_idx - 1]
                if (turn_idx - 1) < len(mock_script) and isinstance(mock_script[turn_idx - 1], dict)
                else None
            )

            def _on_chunk(chunk: StreamChunk) -> None:
                if chunk.kind == "thinking" and chunk.text:
                    self._emit_stream({"event": "thinking", "text": chunk.text, "turn": turn_idx})
                elif chunk.kind == "text" and chunk.text:
                    self._emit_stream({"event": "text", "text": chunk.text, "turn": turn_idx})

            try:
                turn = self._call_provider_with_overflow_recovery(
                    extra_sys_list=extra_sys_list,
                    eff_tools=eff_tools,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout_s=timeout_s,
                    stream_enabled=stream_enabled,
                    on_chunk=_on_chunk if stream_enabled else None,
                    cancel_token=cancel_token,
                    max_retries=max_retries,
                    fallbacks=fallbacks,
                    turn_mock=turn_mock,
                    turn_idx=turn_idx,
                    hooks_log=hooks_log,
                )
            except Exception as exc:
                return self._finish(
                    ok=False,
                    t0=t0,
                    error=str(exc),
                    final_text=final_text,
                    parsed_data=parsed_data,
                    stop_reason="provider_error",
                    total_usage=total_usage,
                    budget_ledger=budget_ledger,
                    hooks_log=hooks_log,
                )

            assistant_msg: dict[str, Any] = {"role": "assistant", "content": turn.text}
            if turn.thinking:
                assistant_msg["thinking"] = turn.thinking
            if turn.tool_calls:
                assistant_msg["tool_calls"] = turn.tool_calls
            self.hctx["messages"].append(assistant_msg)
            self.hctx["meta"]["turns"] = int(self.hctx["meta"].get("turns") or 0) + 1

            used = extract_total_tokens(turn.usage)
            budget_ledger["tokens"] = int(budget_ledger.get("tokens", 0)) + used
            budget_ledger["calls"] = int(budget_ledger.get("calls", 0)) + 1
            for k in ("input_tokens", "output_tokens", "cached_tokens"):
                total_usage[k] += int(turn.usage.get(k) or 0)
            total_usage["total_tokens"] += used
            for k in total_usage:
                self.hctx["meta"]["usage"][k] = int(self.hctx["meta"]["usage"].get(k) or 0) + int(turn.usage.get(k) or 0)
            final_text = turn.text
            stop_reason = turn.stop_reason

            # 4. 无工具调用 -> 结构化输出校验 + finish 验收钩子
            if not turn.tool_calls:
                if output_schema is not None:
                    cand = _extract_json_from_text(final_text)
                    val_err = (
                        "输出不是合法 JSON 对象"
                        if not isinstance(cand, dict)
                        else validate_params(output_schema, cand)
                    )
                    if val_err:
                        if schema_repairs < 2 and turn_idx < max_turns:
                            schema_repairs += 1
                            self.hctx["messages"].append({
                                "role": "user",
                                "content": f"[结构化输出校验失败，请仅输出符合 Schema 的纯 JSON] {val_err}",
                            })
                            continue
                        return self._finish(
                            ok=False,
                            t0=t0,
                            error=f"结构化输出校验失败: {val_err}",
                            final_text=final_text,
                            parsed_data=cand,
                            stop_reason="schema_validation_failed",
                            total_usage=total_usage,
                            budget_ledger=budget_ledger,
                            hooks_log=hooks_log,
                        )
                    parsed_data = cand

                ok_fin, fb_fin, _ = self.cap_runtime.run_hooks(
                    "finish",
                    {
                        "hook_event": "finish",
                        "hook_turn": turn_idx,
                        "hook_text": final_text,
                        "hook_data": parsed_data,
                        "hook_context": self.hctx,
                    },
                )
                if not ok_fin:
                    hooks_log.append({"event": "finish", "turn": turn_idx, "accepted": False, "feedback": fb_fin})
                    if turn_idx < max_turns:
                        self.hctx["messages"].append({
                            "role": "user",
                            "content": f"[验收钩子未通过，请继续修复] {fb_fin or '请检查并修正输出'}",
                        })
                        continue
                    return self._finish(
                        ok=False,
                        t0=t0,
                        error=f"验收钩子未通过: {fb_fin or 'finish hook rejected'}",
                        final_text=final_text,
                        parsed_data=parsed_data,
                        stop_reason="finish_rejected",
                        total_usage=total_usage,
                        budget_ledger=budget_ledger,
                        hooks_log=hooks_log,
                        turn_traces=turn_traces,
                    )
                turn_blocked = sum(1 for h in hooks_log[turn_hooks_before:] if h.get("allowed") is False)
                turn_traces.append({
                    "turn": turn_idx,
                    "latency_ms": int((time.monotonic() - turn_t0) * 1000),
                    "in_tokens": int(turn.usage.get("input_tokens") or 0),
                    "out_tokens": int(turn.usage.get("output_tokens") or 0),
                    "cached_tokens": int(turn.usage.get("cached_tokens") or 0),
                    "tools": "-",
                    "hooks_blocked": turn_blocked,
                    "stop_reason": stop_reason or "stop",
                })
                self._checkpoint_session(turn_idx)
                converged = True
                break

            # 5. 执行本轮工具调用（实现见 _execute_turn_tools）
            results = self._execute_turn_tools(
                turn_idx,
                turn.tool_calls,
                hooks_log,
                parallel_tools=parallel_tools,
                allowed=allowed,
                blocked=blocked,
                max_tool_chars=max_tool_chars,
            )

            # 写回工具消息 + 死循环检测（同时覆盖连续失败与重复相同参数的空转调用）
            stuck_detected = False
            repeat_loop_info: tuple[str, int] | None = None
            artifact_loop_id = ""
            for r in results:
                self.hctx["messages"].append({
                    "role": "tool",
                    "tool_call_id": r["tc_id"],
                    "name": r["name"],
                    "content": r["content"],
                    "is_error": not r["ok"],
                })
                if r["name"] == "harness_read_artifact":
                    aid = str((r.get("args") or {}).get("artifact_id") or "")
                    if aid:
                        artifact_read_counts[aid] = artifact_read_counts.get(aid, 0) + 1
                        if artifact_read_counts[aid] >= 3:
                            artifact_loop_id = aid
                sig = f"{r['name']}:{json.dumps(r['args'], sort_keys=True, ensure_ascii=False, default=str)}"
                if r["name"] not in ("harness_read_artifact", "harness_search_artifact"):
                    identical_call_counts[sig] = identical_call_counts.get(sig, 0) + 1
                    if identical_call_counts[sig] >= 3:
                        repeat_loop_info = (r["name"], identical_call_counts[sig])
                if not r["ok"]:
                    recent_error_sigs.append(sig)
                    if len(recent_error_sigs) >= 3 and len(set(recent_error_sigs[-3:])) == 1:
                        stuck_detected = True
                else:
                    recent_error_sigs.clear()

            if stuck_detected:
                self.hctx["messages"].append({
                    "role": "user",
                    "content": "[系统提示] 检测到连续 3 次以相同参数调用工具均失败，请改变思路或直接总结当前受阻原因，勿重复相同调用。",
                })
            elif repeat_loop_info is not None:
                rname, rcnt = repeat_loop_info
                self.hctx["messages"].append({
                    "role": "user",
                    "content": (
                        f"[系统提示] 检测到你已以完全相同的参数重复调用 `{rname}` 达 {rcnt} 次，"
                        "工具返回值不会改变。请立即停止重复调用，更换搜索词/子目录，或直接基于已读信息输出最终报告。"
                    ),
                })
            elif artifact_loop_id:
                self.hctx["messages"].append({
                    "role": "user",
                    "content": f"[系统提示] 检测到你已重复读取 Artifact `{artifact_loop_id}` 达 {artifact_read_counts[artifact_loop_id]} 次，请立即停止分页读取，改用精简/过滤参数（如 compact=true、actions=[...]）重新查询或直接推进任务。",
                })
            if max_turns >= 6 and turn_idx == max_turns - 2:
                self.hctx["messages"].append({
                    "role": "user",
                    "content": "[系统提示] 剩余执行轮数仅剩 2 轮。请停止继续扩展调研，立即完成必要收尾并输出最终结论。",
                })

            turn_blocked = sum(1 for h in hooks_log[turn_hooks_before:] if h.get("allowed") is False)
            turn_traces.append({
                "turn": turn_idx,
                "latency_ms": int((time.monotonic() - turn_t0) * 1000),
                "in_tokens": int(turn.usage.get("input_tokens") or 0),
                "out_tokens": int(turn.usage.get("output_tokens") or 0),
                "cached_tokens": int(turn.usage.get("cached_tokens") or 0),
                "tools": ", ".join(r["name"] for r in results) or "-",
                "hooks_blocked": turn_blocked,
                "stop_reason": stop_reason or "tool_calls",
            })
            self.hctx["meta"]["estimated_tokens"] = estimate_context_tokens(self.hctx)
            self._checkpoint_session(turn_idx)

        if not converged:
            fail_on_max_turns = bool(self.params.get("fail_on_max_turns", True))
            return self._finish(
                ok=not fail_on_max_turns,
                t0=t0,
                error=f"达到最大轮数 ({max_turns}) 仍未收敛完成" if fail_on_max_turns else "",
                final_text=final_text,
                parsed_data=parsed_data,
                stop_reason="max_turns",
                total_usage=total_usage,
                budget_ledger=budget_ledger,
                hooks_log=hooks_log,
                turn_traces=turn_traces,
                extra={"max_turns_reached": True},
            )

        return self._finish(
            ok=True,
            t0=t0,
            error="",
            final_text=final_text,
            parsed_data=parsed_data,
            stop_reason=stop_reason or "stop",
            total_usage=total_usage,
            budget_ledger=budget_ledger,
            hooks_log=hooks_log,
            turn_traces=turn_traces,
        )

    def run_single_model_turn(self) -> StepResult:
        """单次模型推理步（供 `harness.model` 节点与自定义 Flow Loop 使用）。"""
        t0 = time.monotonic()
        cancel_token = getattr(self.ctx, "cancel_token", None)
        max_budget = max(0, int(self._cfg("max_budget_tokens", "context_max_budget_tokens", 0) or 0))
        auto_compact_tokens = max(0, int(self._cfg("auto_compact_tokens", "context_auto_compact_tokens", 0) or 0))
        keep_recent = max(2, int(self._cfg("keep_recent", "context_keep_recent", 6) or 6))
        stream_enabled = bool(self.params.get("stream", True))
        output_schema = self.params.get("output_schema") if isinstance(self.params.get("output_schema"), dict) else None
        fallbacks = resolve_llm_fallbacks(self.ctx, self.params) or None
        max_retries = max(0, int(self._cfg("max_retries", "llm_max_retries", 2) or 2))
        mock_script = self.params.get("mock_script") if isinstance(self.params.get("mock_script"), list) else []
        turn_traces: list[dict[str, Any]] = []

        budget_ledger = self._get_budget_ledger()
        hooks_log: list[dict[str, Any]] = []
        total_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cached_tokens": 0}
        turn_idx = int(self.hctx["meta"].get("turns") or 0) + 1

        if is_cancelled(cancel_token):
            return self._finish(
                ok=False, t0=t0, error="任务已取消", final_text="", parsed_data=None,
                stop_reason="cancelled", total_usage=total_usage, budget_ledger=budget_ledger,
                hooks_log=hooks_log, extra={"cancelled": True, "has_tool_calls": False, "tool_calls": []},
            )

        if max_budget > 0 and int(budget_ledger.get("tokens", 0)) >= max_budget:
            return self._finish(
                ok=False, t0=t0,
                error=f"已达到 Flow 累计 Token 上限 ({budget_ledger['tokens']}/{max_budget})，触发预算熔断",
                final_text="", parsed_data=None, stop_reason="budget_exceeded",
                total_usage=total_usage, budget_ledger=budget_ledger, hooks_log=hooks_log,
                extra={"budget_exceeded": True, "has_tool_calls": False, "tool_calls": []},
            )

        self._auto_compact(turn_idx, hooks_log, auto_compact_tokens, keep_recent)

        ok_bm, reason_bm, _ = self.cap_runtime.run_hooks(
            "before_model",
            {"hook_event": "before_model", "hook_turn": turn_idx, "hook_context": self.hctx},
        )
        if not ok_bm:
            hooks_log.append({"event": "before_model", "turn": turn_idx, "allowed": False, "reason": reason_bm})
            return self._finish(
                ok=False, t0=t0, error=f"before_model 钩子中止执行: {reason_bm or 'rejected'}",
                final_text="", parsed_data=None, stop_reason="hook_rejected",
                total_usage=total_usage, budget_ledger=budget_ledger, hooks_log=hooks_log,
                extra={"has_tool_calls": False, "tool_calls": []},
            )

        eff_tools = self.cap_runtime.get_effective_tools()
        dir_prompt = self.cap_runtime.build_directory_prompt()
        extra_sys = [{"text": dir_prompt, "source": "harness:directory", "cache": False}] if dir_prompt else None

        temp_raw = self._cfg("temperature", "llm_temperature", None)
        temperature = float(temp_raw) if temp_raw not in (None, "") else None
        max_tok_raw = self._cfg("max_tokens", "llm_max_tokens", None)
        max_tokens = int(max_tok_raw) if max_tok_raw not in (None, "") else None
        timeout_s = float(self._cfg("timeout_s", "llm_timeout_s", 120.0) or 120.0)

        def _on_chunk(chunk: StreamChunk) -> None:
            if chunk.kind == "thinking" and chunk.text:
                self._emit_stream({"event": "thinking", "text": chunk.text, "turn": turn_idx})
            elif chunk.kind == "text" and chunk.text:
                self._emit_stream({"event": "text", "text": chunk.text, "turn": turn_idx})

        parsed_data: Any = None
        turn = None
        max_schema_attempts = 3 if output_schema is not None else 1
        for attempt_idx in range(max_schema_attempts):
            attempt_t0 = time.monotonic()
            eff_extra_sys: list[dict[str, Any]] = []
            if self._workspace_sys_block:
                eff_extra_sys.append(self._workspace_sys_block)
            vars_map_single = getattr(self.ctx, "vars", None) if self.ctx is not None else None
            if isinstance(vars_map_single, dict):
                goal_md_s = format_goal_markdown(vars_map_single.get("_harness_goal"))
                if goal_md_s:
                    eff_extra_sys.append({"text": goal_md_s, "source": "harness:goal", "cache": True})
                todo_md_s = format_todo_markdown(vars_map_single.get("_harness_todo"))
                if todo_md_s:
                    eff_extra_sys.append({"text": todo_md_s, "source": "harness:todo", "cache": False})
            if extra_sys:
                eff_extra_sys.extend(extra_sys)
            script_idx = (turn_idx - 1) + attempt_idx
            turn_mock = (
                mock_script[script_idx]
                if 0 <= script_idx < len(mock_script) and isinstance(mock_script[script_idx], dict)
                else None
            )
            try:
                turn = self._call_provider_with_overflow_recovery(
                    extra_sys_list=eff_extra_sys,
                    eff_tools=eff_tools,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout_s=timeout_s,
                    stream_enabled=stream_enabled,
                    on_chunk=_on_chunk if stream_enabled else None,
                    cancel_token=cancel_token,
                    max_retries=max_retries,
                    fallbacks=fallbacks,
                    turn_mock=turn_mock,
                    turn_idx=turn_idx + attempt_idx,
                    hooks_log=hooks_log,
                )
            except Exception as exc:
                return self._finish(
                    ok=False, t0=t0, error=str(exc), final_text="", parsed_data=None,
                    stop_reason="provider_error", total_usage=total_usage, budget_ledger=budget_ledger,
                    hooks_log=hooks_log, turn_traces=turn_traces, extra={"has_tool_calls": False, "tool_calls": []},
                )

            assistant_msg: dict[str, Any] = {"role": "assistant", "content": turn.text}
            if turn.thinking:
                assistant_msg["thinking"] = turn.thinking
            if turn.tool_calls:
                assistant_msg["tool_calls"] = turn.tool_calls
            self.hctx["messages"].append(assistant_msg)
            self.hctx["meta"]["turns"] = turn_idx + attempt_idx

            used = extract_total_tokens(turn.usage)
            budget_ledger["tokens"] = int(budget_ledger.get("tokens", 0)) + used
            budget_ledger["calls"] = int(budget_ledger.get("calls", 0)) + 1
            for k in ("input_tokens", "output_tokens", "cached_tokens"):
                total_usage[k] += int(turn.usage.get(k) or 0)
            total_usage["total_tokens"] += used
            for k in total_usage:
                self.hctx["meta"]["usage"][k] = int(self.hctx["meta"]["usage"].get(k) or 0) + int(turn.usage.get(k) or 0)

            turn_traces.append({
                "turn": turn_idx + attempt_idx,
                "latency_ms": int((time.monotonic() - attempt_t0) * 1000),
                "in_tokens": int(turn.usage.get("input_tokens") or 0),
                "out_tokens": int(turn.usage.get("output_tokens") or 0),
                "cached_tokens": int(turn.usage.get("cached_tokens") or 0),
                "tools": ", ".join(str(tc.get("name") or "") for tc in (turn.tool_calls or [])) or "-",
                "hooks_blocked": 0,
                "stop_reason": turn.stop_reason or ("tool_calls" if turn.tool_calls else "stop"),
            })

            if not turn.tool_calls and output_schema is not None:
                cand = _extract_json_from_text(turn.text)
                val_err = (
                    "输出不是合法 JSON 对象"
                    if not isinstance(cand, dict)
                    else validate_params(output_schema, cand)
                )
                if val_err:
                    if attempt_idx + 1 < max_schema_attempts:
                        self.hctx["messages"].append({
                            "role": "user",
                            "content": f"[结构化输出校验失败] {val_err}。请严格仅输出符合 JSON Schema 的合法 JSON 对象。",
                        })
                        continue
                    return self._finish(
                        ok=False, t0=t0, error=f"结构化输出校验失败: {val_err}",
                        final_text=turn.text, parsed_data=cand, stop_reason="schema_validation_failed",
                        total_usage=total_usage, budget_ledger=budget_ledger, hooks_log=hooks_log,
                        turn_traces=turn_traces, extra={"has_tool_calls": False, "tool_calls": []},
                    )
                parsed_data = cand
            break

        assert turn is not None
        executed_tools: list[dict[str, Any]] = []
        if turn.tool_calls and bool(self.params.get("execute_tools", True)):
            act_res = self.run_tool_calls_turn()
            if isinstance(act_res.actual, dict):
                executed_tools = list(act_res.actual.get("results") or [])
                if isinstance(act_res.actual.get("hooks_log"), list):
                    hooks_log.extend(act_res.actual["hooks_log"])

        self._checkpoint_session(self.hctx["meta"]["turns"])
        return self._finish(
            ok=True, t0=t0, error="", final_text=turn.text, parsed_data=parsed_data,
            stop_reason=turn.stop_reason or ("tool_calls" if turn.tool_calls else "stop"),
            total_usage=total_usage, budget_ledger=budget_ledger, hooks_log=hooks_log,
            turn_traces=turn_traces,
            extra={
                "has_tool_calls": bool(turn.tool_calls),
                "tool_calls": list(turn.tool_calls or []),
                "executed_tools": executed_tools,
                "executed_count": len(executed_tools),
            },
        )

    def run_tool_calls_turn(self) -> StepResult:
        """执行上下文中最近一条 assistant 消息里的 tool_calls（供 `harness.act` 与自定义 Flow Loop 使用）。"""
        t0 = time.monotonic()
        max_tool_chars = max(500, int(self.params.get("max_tool_output_chars") or 4000))
        parallel_tools = bool(self.params.get("parallel_tools", True))
        allowed = set(str(x).strip() for x in (self.params.get("allowed_tools") or []) if str(x).strip()) or None
        blocked = set(str(x).strip() for x in (self.params.get("blocked_tools") or []) if str(x).strip()) or None
        budget_ledger = self._get_budget_ledger()
        hooks_log: list[dict[str, Any]] = []
        turn_idx = int(self.hctx["meta"].get("turns") or 1)

        # 查找最后一条带 tool_calls 且尚未全部回写结果的 assistant 消息
        pending_tcs: list[dict[str, Any]] = []
        existing_tool_ids = {
            str(m.get("tool_call_id") or "")
            for m in (self.hctx.get("messages") or [])
            if isinstance(m, dict) and m.get("role") == "tool"
        }
        for m in reversed(self.hctx.get("messages") or []):
            if isinstance(m, dict) and m.get("role") == "assistant" and m.get("tool_calls"):
                pending_tcs = [
                    tc for tc in m["tool_calls"]
                    if isinstance(tc, dict) and str(tc.get("id") or "") not in existing_tool_ids
                ]
                break

        if not pending_tcs:
            return self._finish(
                ok=True, t0=t0, error="", final_text="", parsed_data=None, stop_reason="no_pending_tools",
                total_usage={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cached_tokens": 0},
                budget_ledger=budget_ledger, hooks_log=hooks_log,
                extra={"executed_count": 0, "all_ok": True, "results": [], "has_tool_calls": False},
            )

        pending_tool_names = [str(tc.get("name") or "").strip() for tc in pending_tcs if isinstance(tc, dict)]
        has_tool_hooks = self.cap_runtime.has_matching_tool_hooks(pending_tool_names)
        use_parallel = parallel_tools and len(pending_tcs) > 1 and not has_tool_hooks

        def _exec_one(idx_tc: tuple[int, dict[str, Any]]) -> dict[str, Any]:
            idx, tc = idx_tc
            tc_id = str(tc.get("id") or f"call_{turn_idx}_{idx}")
            tname = str(tc.get("name") or "").strip()
            targs = tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {}

            self._emit_stream({"event": "action_start", "id": tc_id, "tool": tname, "input": targs, "turn": turn_idx})
            allowed_go = True
            reject_reason = ""
            if self.cap_runtime.has_matching_tool_hooks([tname], event="before_tool"):
                allowed_go, reject_reason, patch = self.cap_runtime.run_hooks(
                    "before_tool",
                    {
                        "hook_event": "before_tool",
                        "hook_turn": turn_idx,
                        "hook_tool": tname,
                        "hook_args": targs,
                        "hook_context": self.hctx,
                    },
                )
                if isinstance(patch.get("modified_args"), dict):
                    targs = patch["modified_args"]
                hooks_log.append({
                    "event": "before_tool",
                    "turn": turn_idx,
                    "tool": tname,
                    "allowed": allowed_go,
                    "reason": reject_reason,
                })

            unlocked_list: list[str] = []
            if not allowed_go:
                ok_flag = False
                res_obj: Any = {"ok": False, "blocked_by_hook": True, "error": reject_reason or "被 before_tool 钩子拦截"}
            else:
                ok_flag, res_obj, unlocked_list = self.cap_runtime.execute_tool(
                    tname, targs, allowed=allowed, blocked=blocked
                )

            raw_out = _format_tool_output_for_model(tname, res_obj)
            if unlocked_list:
                raw_out += f"\n[已自动解锁下游能力: {', '.join(unlocked_list)}]"

            if self.cap_runtime.has_matching_tool_hooks([tname], event="after_tool"):
                _, _, patch_after = self.cap_runtime.run_hooks(
                    "after_tool",
                    {
                        "hook_event": "after_tool",
                        "hook_turn": turn_idx,
                        "hook_tool": tname,
                        "hook_ok": ok_flag,
                        "hook_output": raw_out,
                    },
                )
                if isinstance(patch_after.get("modified_output"), str):
                    raw_out = patch_after["modified_output"]

            spilled = (
                raw_out
                if tname in _NO_SPILL_TOOLS
                else spill_tool_output_if_needed(
                    self.hctx,
                    tool_name=tname,
                    raw_output=raw_out,
                    max_inline_chars=max_tool_chars,
                    artifact_dir=self.artifact_dir,
                )
            )
            self._emit_stream({
                "event": "action_end",
                "id": tc_id,
                "tool": tname,
                "ok": ok_flag,
                "output": spilled[:300],
                "turn": turn_idx,
            })
            return {"tc_id": tc_id, "name": tname, "args": targs, "ok": ok_flag, "content": spilled, "unlocked": unlocked_list}

        indexed = list(enumerate(pending_tcs))
        if use_parallel:
            with ThreadPoolExecutor(max_workers=min(8, len(indexed))) as pool:
                results = list(pool.map(_exec_one, indexed))
        else:
            results = [_exec_one(item) for item in indexed]

        for r in results:
            self.hctx["messages"].append({
                "role": "tool",
                "tool_call_id": r["tc_id"],
                "name": r["name"],
                "content": r["content"],
                "is_error": not r["ok"],
            })

        return self._finish(
            ok=True, t0=t0, error="", final_text="", parsed_data=None, stop_reason="tools_executed",
            total_usage={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cached_tokens": 0},
            budget_ledger=budget_ledger, hooks_log=hooks_log,
            extra={
                "executed_count": len(results),
                "all_ok": all(r["ok"] for r in results),
                "results": results,
                "has_tool_calls": False,
            },
        )

    def _finish(
        self,
        *,
        ok: bool,
        t0: float,
        error: str,
        final_text: str,
        parsed_data: Any,
        stop_reason: str,
        total_usage: dict[str, int],
        budget_ledger: dict[str, int],
        hooks_log: list[dict[str, Any]],
        turn_traces: list[dict[str, Any]] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> StepResult:
        dur_ms = int((time.monotonic() - t0) * 1000)
        self.hctx["meta"]["estimated_tokens"] = estimate_context_tokens(self.hctx)
        thinking_list, actions_list, trace_list = build_trace_from_context(self.hctx)

        payload: dict[str, Any] = {
            "harness": self.harness_tag,
            "session_id": self.hctx.get("session_id", ""),
            "provider": self.provider,
            "model": self.model or "default",
            "text": final_text,
            "data": parsed_data,
            "thinking": thinking_list,
            "actions": actions_list,
            "trace": trace_list,
            "turns": self.hctx["meta"]["turns"],
            "stop_reason": stop_reason,
            "usage": total_usage,
            "budget_state": dict(budget_ledger),
            "hooks_log": hooks_log,
            "turn_traces": list(turn_traces or []),
            "context": self.hctx,
        }
        if extra:
            payload.update(extra)
        # 断点保存异常需浮到结果里，避免「可续跑」变成无法验证的承诺
        checkpoint_error = self.hctx["meta"].get("checkpoint_error")
        if checkpoint_error:
            payload["checkpoint_error"] = str(checkpoint_error)
            payload["resume_available"] = False

        measurements = [
            Metric(name="agent.turns", value=int(self.hctx["meta"]["turns"]), unit="turns"),
            Metric(name="agent.total_tokens", value=int(total_usage["total_tokens"]), unit="tokens"),
            Metric(name="agent.cached_tokens", value=int(total_usage["cached_tokens"]), unit="tokens"),
            Metric(name="agent.duration_ms", value=dur_ms, unit="ms"),
        ]
        turns_int = int(self.hctx["meta"]["turns"])
        tot_tok = int(total_usage["total_tokens"])
        overflow_cnt = sum(1 for h in hooks_log if isinstance(h, dict) and h.get("event") == "overflow_emergency_compact")
        rt_badges = []
        if tot_tok > 0:
            rt_badges.append(sdk_badge("Tokens", _fmt_tok(tot_tok)))
        if turns_int > 0:
            rt_badges.append(sdk_badge("轮数", f"{turns_int}轮"))
        if actions_list:
            rt_badges.append(sdk_badge("工具", f"{len(actions_list)}次"))
        if overflow_cnt > 0:
            rt_badges.append(sdk_badge("溢出抢救", f"{overflow_cnt}次", tone="warn"))

        # 输出弹窗视图仅保留关键内容（回答、工具摘要、用量、停止原因），不把整坨 context/graph_bindings 重复塞进弹窗
        concise_chat_view: dict[str, Any] = {
            "harness": self.harness_tag,
            "session_id": self.hctx.get("session_id", ""),
            "provider": self.provider,
            "model": self.model or "default",
            "text": final_text,
            "data": parsed_data,
            "actions": actions_list,
            "turns": turns_int,
            "stop_reason": stop_reason,
            "usage": total_usage,
            "hooks_log": hooks_log,
        }
        if checkpoint_error:
            concise_chat_view["checkpoint_error"] = str(checkpoint_error)

        return StepResult(
            ok=ok,
            duration_ms=dur_ms,
            next_port="out",
            error=error,
            actual=payload,
            output_var=payload,
            meta={"badges": rt_badges},
            metrics={
                "turns": turns_int,
                "total_tokens": tot_tok,
                "cached_tokens": int(total_usage["cached_tokens"]),
                "actions": len(actions_list),
            },
            measurements=measurements,
            views=[
                output_view(
                    "harness_chat",
                    data=concise_chat_view,
                    title=f"{self.provider}/{self.model or 'default'}",
                    fallback=final_text or stop_reason,
                ),
                *(
                    [table_view(turn_traces, title="Turn 时间线 & Token 明细")]
                    if turn_traces
                    else []
                ),
            ],
        )
