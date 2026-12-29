# -*- coding: utf-8 -*-
"""白盒 Agent 运行时内核（流式 SSE、并发工具、死循环检测、结构化输出校验、统一预算与指标）。"""

from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from wirek.core.contracts import Metric, StepResult
from wirek.core.utils import validate_params

from .compaction import compact_context_in_place, spill_tool_output_if_needed
from .graph_binder import CapabilityGraphRuntime
from .providers import StreamChunk, call_provider, resolve_llm_config
from .providers.base import is_cancelled
from .state import (
    build_trace_from_context,
    estimate_context_tokens,
    extract_total_tokens,
    resolve_harness_storage_dir,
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
        self.artifact_dir = (
            resolve_harness_storage_dir(root_dir, project_id)
            / "artifacts"
            / str(hctx.get("session_id") or "default")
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
        fallbacks = self.params.get("fallbacks") if isinstance(self.params.get("fallbacks"), list) else None
        allowed = set(str(x).strip() for x in (self.params.get("allowed_tools") or []) if str(x).strip()) or None
        blocked = set(str(x).strip() for x in (self.params.get("blocked_tools") or []) if str(x).strip()) or None
        mock_script = self.params.get("mock_script") if isinstance(self.params.get("mock_script"), list) else []

        budget_ledger = self._get_budget_ledger()
        hooks_log: list[dict[str, Any]] = []
        total_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cached_tokens": 0}
        final_text = ""
        parsed_data: Any = None
        stop_reason = ""
        recent_error_sigs: list[str] = []
        schema_repairs = 0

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

            # 1. 自动安全压缩（不拆散 tool_calls / tool_result 原子组）
            if auto_compact_tokens > 0:
                cmp_res = compact_context_in_place(
                    self.hctx,
                    max_tokens_threshold=auto_compact_tokens,
                    max_messages=9999,
                    keep_recent=keep_recent,
                    strategy="rule",
                )
                if cmp_res["compacted"]:
                    hooks_log.append({"event": "auto_compact", "turn": turn_idx, **cmp_res})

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

            # 3. 构造本轮请求上下文（动态附加渐进目录，不污染持久化 system）
            eff_tools = self.cap_runtime.get_effective_tools()
            dir_prompt = self.cap_runtime.build_directory_prompt()
            call_ctx = self.hctx
            if dir_prompt:
                call_ctx = {
                    **self.hctx,
                    "system": list(self.hctx.get("system") or []) + [
                        {"text": dir_prompt, "source": "harness:directory", "cache": False}
                    ],
                }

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
                turn = call_provider(
                    provider=self.provider,
                    model=self.model,
                    hctx=call_ctx,
                    tools=eff_tools,
                    api_key=self.llm_cfg["api_key"],
                    base_url=self.llm_cfg["base_url"],
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout_s=timeout_s,
                    stream=stream_enabled,
                    on_chunk=_on_chunk if stream_enabled else None,
                    cancel_token=cancel_token,
                    fallbacks=fallbacks,
                    mock_response=turn_mock,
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
                    )
                break

            # 5. 执行本轮工具调用（多工具支持并发，带钩子时串行保证审批顺序）
            has_tool_hooks = bool(self.cap_runtime.hooks.get("before_tool") or self.cap_runtime.hooks.get("after_tool"))
            use_parallel = parallel_tools and len(turn.tool_calls) > 1 and not has_tool_hooks

            def _run_one_tool(idx_tc: tuple[int, dict[str, Any]]) -> dict[str, Any]:
                idx, tc = idx_tc
                tc_id = str(tc.get("id") or f"call_{turn_idx}_{idx}")
                tname = str(tc.get("name") or "").strip()
                targs = tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {}

                self._emit_stream({"event": "action_start", "id": tc_id, "tool": tname, "input": targs, "turn": turn_idx})

                allowed_go = True
                reject_reason = ""
                if self.cap_runtime.hooks.get("before_tool"):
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

                raw_out = res_obj if isinstance(res_obj, str) else json.dumps(res_obj, ensure_ascii=False, default=str)
                if unlocked_list:
                    raw_out += f"\n[已自动解锁下游能力: {', '.join(unlocked_list)}]"

                if self.cap_runtime.hooks.get("after_tool"):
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

                spilled = spill_tool_output_if_needed(
                    self.hctx,
                    tool_name=tname,
                    raw_output=raw_out,
                    max_inline_chars=max_tool_chars,
                    artifact_dir=self.artifact_dir,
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

            indexed = list(enumerate(turn.tool_calls))
            if use_parallel:
                with ThreadPoolExecutor(max_workers=min(8, len(indexed))) as pool:
                    results = list(pool.map(_run_one_tool, indexed))
            else:
                results = [_run_one_tool(item) for item in indexed]

            # 写回工具消息 + 死循环检测
            stuck_detected = False
            for r in results:
                self.hctx["messages"].append({
                    "role": "tool",
                    "tool_call_id": r["tc_id"],
                    "name": r["name"],
                    "content": r["content"],
                    "is_error": not r["ok"],
                })
                if not r["ok"]:
                    sig = f"{r['name']}:{json.dumps(r['args'], sort_keys=True, ensure_ascii=False, default=str)}"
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

            self.hctx["meta"]["estimated_tokens"] = estimate_context_tokens(self.hctx)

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
        fallbacks = self.params.get("fallbacks") if isinstance(self.params.get("fallbacks"), list) else None
        mock_script = self.params.get("mock_script") if isinstance(self.params.get("mock_script"), list) else []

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

        if auto_compact_tokens > 0:
            cmp_res = compact_context_in_place(
                self.hctx,
                max_tokens_threshold=auto_compact_tokens,
                max_messages=9999,
                keep_recent=keep_recent,
                strategy="rule",
            )
            if cmp_res["compacted"]:
                hooks_log.append({"event": "auto_compact", "turn": turn_idx, **cmp_res})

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
        call_ctx = self.hctx
        if dir_prompt:
            call_ctx = {
                **self.hctx,
                "system": list(self.hctx.get("system") or []) + [
                    {"text": dir_prompt, "source": "harness:directory", "cache": False}
                ],
            }

        temp_raw = self._cfg("temperature", "llm_temperature", None)
        temperature = float(temp_raw) if temp_raw not in (None, "") else None
        max_tok_raw = self._cfg("max_tokens", "llm_max_tokens", None)
        max_tokens = int(max_tok_raw) if max_tok_raw not in (None, "") else None
        timeout_s = float(self._cfg("timeout_s", "llm_timeout_s", 120.0) or 120.0)
        script_idx = turn_idx - 1
        turn_mock = (
            mock_script[script_idx]
            if 0 <= script_idx < len(mock_script) and isinstance(mock_script[script_idx], dict)
            else None
        )

        def _on_chunk(chunk: StreamChunk) -> None:
            if chunk.kind == "thinking" and chunk.text:
                self._emit_stream({"event": "thinking", "text": chunk.text, "turn": turn_idx})
            elif chunk.kind == "text" and chunk.text:
                self._emit_stream({"event": "text", "text": chunk.text, "turn": turn_idx})

        try:
            turn = call_provider(
                provider=self.provider,
                model=self.model,
                hctx=call_ctx,
                tools=eff_tools,
                api_key=self.llm_cfg["api_key"],
                base_url=self.llm_cfg["base_url"],
                temperature=temperature,
                max_tokens=max_tokens,
                timeout_s=timeout_s,
                stream=stream_enabled,
                on_chunk=_on_chunk if stream_enabled else None,
                cancel_token=cancel_token,
                fallbacks=fallbacks,
                mock_response=turn_mock,
            )
        except Exception as exc:
            return self._finish(
                ok=False, t0=t0, error=str(exc), final_text="", parsed_data=None,
                stop_reason="provider_error", total_usage=total_usage, budget_ledger=budget_ledger,
                hooks_log=hooks_log, extra={"has_tool_calls": False, "tool_calls": []},
            )

        assistant_msg: dict[str, Any] = {"role": "assistant", "content": turn.text}
        if turn.thinking:
            assistant_msg["thinking"] = turn.thinking
        if turn.tool_calls:
            assistant_msg["tool_calls"] = turn.tool_calls
        self.hctx["messages"].append(assistant_msg)
        self.hctx["meta"]["turns"] = turn_idx

        used = extract_total_tokens(turn.usage)
        budget_ledger["tokens"] = int(budget_ledger.get("tokens", 0)) + used
        budget_ledger["calls"] = int(budget_ledger.get("calls", 0)) + 1
        for k in ("input_tokens", "output_tokens", "cached_tokens"):
            total_usage[k] += int(turn.usage.get(k) or 0)
        total_usage["total_tokens"] += used
        for k in total_usage:
            self.hctx["meta"]["usage"][k] = int(self.hctx["meta"]["usage"].get(k) or 0) + int(turn.usage.get(k) or 0)

        parsed_data: Any = None
        if not turn.tool_calls and output_schema is not None:
            cand = _extract_json_from_text(turn.text)
            val_err = (
                "输出不是合法 JSON 对象"
                if not isinstance(cand, dict)
                else validate_params(output_schema, cand)
            )
            if val_err:
                return self._finish(
                    ok=False, t0=t0, error=f"结构化输出校验失败: {val_err}",
                    final_text=turn.text, parsed_data=cand, stop_reason="schema_validation_failed",
                    total_usage=total_usage, budget_ledger=budget_ledger, hooks_log=hooks_log,
                    extra={"has_tool_calls": False, "tool_calls": []},
                )
            parsed_data = cand

        executed_tools: list[dict[str, Any]] = []
        if turn.tool_calls and bool(self.params.get("execute_tools", True)):
            act_res = self.run_tool_calls_turn()
            if isinstance(act_res.actual, dict):
                executed_tools = list(act_res.actual.get("results") or [])
                if isinstance(act_res.actual.get("hooks_log"), list):
                    hooks_log.extend(act_res.actual["hooks_log"])

        return self._finish(
            ok=True, t0=t0, error="", final_text=turn.text, parsed_data=parsed_data,
            stop_reason=turn.stop_reason or ("tool_calls" if turn.tool_calls else "stop"),
            total_usage=total_usage, budget_ledger=budget_ledger, hooks_log=hooks_log,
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

        has_tool_hooks = bool(self.cap_runtime.hooks.get("before_tool") or self.cap_runtime.hooks.get("after_tool"))
        use_parallel = parallel_tools and len(pending_tcs) > 1 and not has_tool_hooks

        def _exec_one(idx_tc: tuple[int, dict[str, Any]]) -> dict[str, Any]:
            idx, tc = idx_tc
            tc_id = str(tc.get("id") or f"call_{turn_idx}_{idx}")
            tname = str(tc.get("name") or "").strip()
            targs = tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {}

            self._emit_stream({"event": "action_start", "id": tc_id, "tool": tname, "input": targs, "turn": turn_idx})
            allowed_go = True
            reject_reason = ""
            if self.cap_runtime.hooks.get("before_tool"):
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

            raw_out = res_obj if isinstance(res_obj, str) else json.dumps(res_obj, ensure_ascii=False, default=str)
            if unlocked_list:
                raw_out += f"\n[已自动解锁下游能力: {', '.join(unlocked_list)}]"

            if self.cap_runtime.hooks.get("after_tool"):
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

            spilled = spill_tool_output_if_needed(
                self.hctx,
                tool_name=tname,
                raw_output=raw_out,
                max_inline_chars=max_tool_chars,
                artifact_dir=self.artifact_dir,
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
            "context": self.hctx,
        }
        if extra:
            payload.update(extra)

        measurements = [
            Metric(name="agent.turns", value=int(self.hctx["meta"]["turns"]), unit="turns"),
            Metric(name="agent.total_tokens", value=int(total_usage["total_tokens"]), unit="tokens"),
            Metric(name="agent.cached_tokens", value=int(total_usage["cached_tokens"]), unit="tokens"),
            Metric(name="agent.duration_ms", value=dur_ms, unit="ms"),
        ]
        return StepResult(
            ok=ok,
            duration_ms=dur_ms,
            next_port="out",
            error=error,
            actual=payload,
            output_var=payload,
            metrics={
                "turns": int(self.hctx["meta"]["turns"]),
                "total_tokens": int(total_usage["total_tokens"]),
                "cached_tokens": int(total_usage["cached_tokens"]),
                "actions": len(actions_list),
            },
            measurements=measurements,
        )
