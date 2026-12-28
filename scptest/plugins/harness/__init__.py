"""TestHub 原生 Harness 原子节点插件 — 白盒可编排 Agent 运行时。

核心设计：
- **节点即工具（Node-as-Tool）**：任何 TestHub 已注册节点（如 `fs.read`、`fs.write`、`fs.edit`、`fs.list`、`fs.grep`、`http.request`、项目 `@action` 脚本）
  以及已启用插件的 MCP 工具、渐进式 Skills 都可以直接挂载给模型调用；
- **Flow 即钩子（Flow-as-Hook）**：可将任意 TestHub 画布子流程挂为 `on_before_model` / `on_before_tool` / `on_after_tool` / `on_finish` 生命周期钩子；
- **上下文与模型解耦**：所有节点通过 `harness.context.v1` 协作；
- **Agent Flow = Harness**：用本插件拼出的任意 Flow 都可被 `agent_control.run(harness="flow")` 或 Agent Team 当作标准 Agent 后端调度。

提供节点：
- `harness.context`   — 装配上下文（System Prompt、消息、Skills/渐进式索引、MCP 工具、节点即工具）
- `harness.loop`      — 白盒原生 Agent Loop（推理 → Hook → 节点/MCP 工具执行 → 自动压缩 → 验收钩子）
- `harness.model`     — 纯单步模型推理（适合多模型对比、路由或手动编排循环）
- `harness.compact`   — 上下文压缩（规则压缩 / 轻量模型摘要压缩）
- `harness.tool_exec` — 手动单步工具分发器（配合 `harness.model` 手动连线场景）
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from scptest.core.contracts import StepPlugin, StepResult
from scptest.core.registry import PluginRegistry, get_default_registry
from scptest.plugins.harness.flow_runner import run_flow_by_id
from scptest.plugins.harness.protocol import (
    LOAD_SKILL_TOOL_DEF,
    WORKSPACE_STEP_TOOLS,
    build_trace_from_context,
    collect_step_tools,
    dedupe_tools,
    dispatch_tool_call,
    estimate_context_tokens,
    load_skill_doc,
    normalize_context,
)
from scptest.plugins.harness.providers import call_provider

PACK_META = {
    "id": "harness",
    "name": "Agent Harness",
    "description": "白盒原生 Agent 运行时：节点即工具（Node-as-Tool）、Flow 即钩子（Flow-as-Hook）、上下文与模型解耦及白盒 Agent Loop",
    "order": 13,
}


def _resolve_registry_root(ctx: Any) -> Path:
    vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
    for key in ("root_dir", "workdir"):
        val = vars_map.get(key)
        if val and Path(str(val)).is_dir():
            return Path(str(val))
    return Path.cwd()


def _resolve_var_or_obj(val: Any, ctx: Any) -> Any:
    if isinstance(val, dict):
        return val
    if isinstance(val, str):
        key = val.strip()
        if not key:
            return None
        vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
        if key in vars_map:
            return vars_map[key]
        if key.startswith("{") and key.endswith("}"):
            try:
                return json.loads(key)
            except Exception:
                return None
    return None


def _as_str_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x).strip() for x in val if str(x).strip()]
    if isinstance(val, str) and val.strip():
        return [x.strip() for x in val.split(",") if x.strip()]
    return []


def _collect_mcp_tools(selected_names: list[str], include_all: bool, reg: Any) -> tuple[list[dict[str, Any]], list[str]]:
    all_tools = reg.list_mcp_tools()
    by_name = {str(t.get("name") or ""): t for t in all_tools if t.get("name")}
    picked: list[dict[str, Any]] = []
    missing: list[str] = []

    names_to_pick = list(by_name.keys()) if include_all else selected_names
    for name in names_to_pick:
        meta = by_name.get(name)
        if meta:
            picked.append({
                "name": name,
                "description": str(meta.get("description") or ""),
                "parameters": meta.get("inputSchema")
                if isinstance(meta.get("inputSchema"), dict)
                else {"type": "object", "properties": {}},
                "source": "mcp",
            })
        else:
            missing.append(name)
    return picked, missing


def _extract_total_tokens(usage: dict[str, Any]) -> int:
    if not isinstance(usage, dict):
        return 0
    if isinstance(usage.get("total_tokens"), (int, float)):
        return int(usage["total_tokens"])
    return int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0) + int(
        usage.get("output_tokens") or usage.get("completion_tokens") or 0
    )


def _compact_context_in_place(
    hctx: dict[str, Any],
    *,
    max_tokens_threshold: int,
    max_messages: int,
    keep_recent: int,
    strategy: str = "rule",
    summary_provider: str = "openai",
    summary_model: str = "",
    api_key: str = "",
    base_url: str = "",
) -> dict[str, Any]:
    before_tokens = estimate_context_tokens(hctx)
    messages = list(hctx.get("messages") or [])
    need_compact = (before_tokens > max_tokens_threshold or len(messages) > max_messages) and len(messages) > keep_recent
    if not need_compact:
        return {
            "compacted": False,
            "strategy_used": "none",
            "before_tokens": before_tokens,
            "after_tokens": before_tokens,
            "dropped_messages": 0,
        }

    older = messages[:-keep_recent]
    recent = messages[-keep_recent:]
    strategy_used = "rule"

    lines = ["[历史对话压缩摘要]"]
    for m in older:
        role = str(m.get("role") or "user")
        text = str(m.get("content") or "").strip().replace("\n", " ")
        if len(text) > 160:
            text = text[:160] + "..."
        if role == "tool":
            lines.append(f"- tool({m.get('name', 'tool')}): {text}")
        elif role == "assistant" and m.get("tool_calls"):
            tnames = ", ".join(str(tc.get("name") or "") for tc in m["tool_calls"])
            lines.append(f"- assistant 调用工具 [{tnames}]: {text}")
        else:
            lines.append(f"- {role}: {text}")
    summary_text = "\n".join(lines)

    if strategy == "llm":
        try:
            sum_ctx = normalize_context({
                "system": ["你是上下文压缩助手。请将以下早期对话和工具输出压缩为简明、保留关键事实与结论的中文要点摘要。"],
                "messages": [{"role": "user", "content": summary_text}],
            })
            res = call_provider(
                provider=summary_provider,
                model=summary_model,
                ctx=sum_ctx,
                api_key=api_key,
                base_url=base_url,
                max_tokens=800,
                timeout_s=60.0,
            )
            if res.text.strip():
                summary_text = "[历史对话 LLM 压缩摘要]\n" + res.text.strip()
                strategy_used = "llm"
        except Exception:
            strategy_used = "rule_fallback"

    hctx["messages"] = [{"role": "user", "content": summary_text}] + recent
    hctx["meta"]["compactions"] = int(hctx["meta"].get("compactions") or 0) + 1
    after_tokens = estimate_context_tokens(hctx)
    hctx["meta"]["estimated_tokens"] = after_tokens
    return {
        "compacted": True,
        "strategy_used": strategy_used,
        "before_tokens": before_tokens,
        "after_tokens": after_tokens,
        "dropped_messages": len(older),
        "summary": summary_text,
    }


def _extract_hook_decision(hook_res: dict[str, Any]) -> tuple[bool, str, dict[str, Any] | None]:
    """解析 Hook Flow 的结果：
    - 若 Flow 失败，或最终节点输出包含 action='reject' / decision='reject' / allow=False，则视为拦截；
    - 支持通过 modified_args / arguments 改写工具参数，通过 reason / feedback / comment 传递反馈。
    """
    last = hook_res.get("last_actual") if isinstance(hook_res.get("last_actual"), dict) else {}
    rejected = (
        not hook_res.get("ok", True)
        or str(last.get("action") or "").lower() == "reject"
        or str(last.get("decision") or "").lower() in ("reject", "deny", "block")
        or last.get("allow") is False
        or last.get("approved") is False
    )
    reason = str(
        last.get("reason")
        or last.get("feedback")
        or last.get("comment")
        or hook_res.get("error")
        or ""
    ).strip()
    mod_args = last.get("modified_args") if isinstance(last.get("modified_args"), dict) else None
    return (not rejected), reason, mod_args


# ───────────────────────── 1. harness.context ─────────────────────────

class HarnessContextStep(StepPlugin):
    action = "harness.context"
    label = "Harness 上下文装配"
    group = "Agent Harness"
    lane = "agent"
    color = "#7c3aed"
    ports = ["out"]
    description = "装配标准 harness.context：支持注入 Skills（全量或渐进式按需加载）、已启用 MCP 工具以及任意 TestHub 节点（Node-as-Tool）"

    params_schema = {
        "type": "object",
        "properties": {
            "base_context": {
                "type": "string",
                "title": "继承上游上下文 (可选)",
                "description": "上游上下文变量名（或 {{var}}），留空则新建上下文",
            },
            "system_prompt": {
                "type": "string",
                "title": "System 规则 / 角色设定",
            },
            "user_message": {
                "type": "string",
                "title": "用户消息 (可选)",
            },
            "skills": {
                "type": "array",
                "title": "注入 Skills",
                "x_widget": "skills_multiselect",
                "items": {"type": "string"},
            },
            "progressive_skills": {
                "type": "boolean",
                "title": "渐进式加载 Skills (省 Token)",
                "default": False,
                "description": "开启后仅在 System 中注入 Skill 索引，并挂载 harness.load_skill 工具供模型按需拉取全文",
            },
            "mcp_tools": {
                "type": "array",
                "title": "挂载 MCP 工具",
                "x_widget": "mcp_tools_multiselect",
                "items": {"type": "string"},
            },
            "include_all_mcp": {
                "type": "boolean",
                "title": "挂载全部已启用 MCP 工具",
                "default": False,
            },
            "step_tools": {
                "type": "array",
                "title": "节点即工具 (Node-as-Tool)",
                "items": {"type": "string"},
                "description": "直接将任意已注册节点作为 LLM 工具挂载，如 [\"fs.read\", \"fs.edit\", \"http.request\"]",
            },
            "include_workspace_tools": {
                "type": "boolean",
                "title": "一键挂载工作区读写工具",
                "default": False,
                "description": "自动挂载 fs.list / fs.read / fs.write / fs.edit / fs.grep（受 workspace.open 工作区防护）",
            },
            "include_builtin_fs": {
                "type": "boolean",
                "title": "兼容旧参数：挂载只读文件工具",
                "default": False,
                "description": "等价于挂载 fs.list 与 fs.read",
            },
            "extra_tools": {
                "type": "array",
                "title": "自定义工具定义 (JSON Schema)",
                "items": {"type": "object"},
            },
            "reset_messages": {
                "type": "boolean",
                "title": "清空历史消息",
                "default": False,
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        root_dir = _resolve_registry_root(ctx)
        reg = get_default_registry(auto_discover=True, root_dir=root_dir)

        base_obj = _resolve_var_or_obj(params.get("base_context"), ctx)
        hctx = normalize_context(base_obj)

        if bool(params.get("reset_messages")):
            hctx["messages"] = []

        sys_prompt = str(params.get("system_prompt") or "").strip()
        if sys_prompt:
            hctx["system"].append(sys_prompt)

        skill_names = _as_str_list(params.get("skills"))
        progressive = bool(params.get("progressive_skills"))
        loaded_skills: list[str] = []
        missing_skills: list[str] = []
        index_lines: list[str] = []

        for sname in skill_names:
            doc = load_skill_doc(sname, reg, root_dir)
            if doc is None:
                missing_skills.append(sname)
                continue
            loaded_skills.append(sname)
            if sname not in hctx["skills"]:
                hctx["skills"].append(sname)
            if progressive:
                index_lines.append(f"- `{sname}`: {doc.get('description') or '按需调用 harness.load_skill 获取全文'}")
            else:
                hctx["system"].append(f"## Skill: {sname}\n\n{doc['content'].strip()}")

        tools = list(hctx.get("tools") or [])
        if progressive and index_lines:
            hctx["system"].append(
                "## 可按需加载的 Skills 索引\n需要某个领域的详细规范时，请调用 `harness.load_skill(name=...)` 获取全文：\n"
                + "\n".join(index_lines)
            )
            tools.append(LOAD_SKILL_TOOL_DEF)

        mcp_names = _as_str_list(params.get("mcp_tools"))
        mcp_defs, missing_mcp = _collect_mcp_tools(mcp_names, bool(params.get("include_all_mcp")), reg)
        tools.extend(mcp_defs)

        step_actions = _as_str_list(params.get("step_tools"))
        if bool(params.get("include_workspace_tools")):
            for act in WORKSPACE_STEP_TOOLS:
                if act not in step_actions:
                    step_actions.append(act)
        elif bool(params.get("include_builtin_fs")):
            for act in ("fs.list", "fs.read"):
                if act not in step_actions:
                    step_actions.append(act)

        step_defs, missing_steps = collect_step_tools(step_actions, reg)
        tools.extend(step_defs)

        if isinstance(params.get("extra_tools"), list):
            tools.extend([t for t in params["extra_tools"] if isinstance(t, dict)])
        hctx["tools"] = dedupe_tools(tools)

        user_msg = str(params.get("user_message") or "").strip()
        if user_msg:
            hctx["messages"].append({"role": "user", "content": user_msg})

        hctx["meta"]["estimated_tokens"] = estimate_context_tokens(hctx)
        dur = int((time.monotonic() - t0) * 1000)

        return StepResult(
            ok=True,
            duration_ms=dur,
            next_port="out",
            actual={
                "context": hctx,
                "skills_loaded": loaded_skills,
                "skills_missing": missing_skills,
                "progressive_skills": progressive,
                "tools_count": len(hctx["tools"]),
                "tools_missing": missing_mcp + missing_steps,
                "messages_count": len(hctx["messages"]),
                "estimated_tokens": hctx["meta"]["estimated_tokens"],
            },
        )


# ───────────────────────── 2. harness.loop (White-box Agent Loop) ─────────────────────────

class HarnessLoopStep(StepPlugin):
    action = "harness.loop"
    label = "Harness 白盒 Agent 循环"
    group = "Agent Harness"
    lane = "agent"
    color = "#5b21b6"
    ports = ["pass", "fail"]
    description = (
        "原生白盒 Agent Loop：直接调度节点即工具（Node-as-Tool）与 MCP 工具，支持用任意 TestHub Flow 作为 "
        "on_before_model / on_before_tool / on_after_tool / on_finish 钩子，内置超阈值自动压缩与 Token 预算熔断"
    )

    params_schema = {
        "type": "object",
        "required": ["provider"],
        "properties": {
            "context": {
                "type": "string",
                "title": "输入上下文 (可选)",
                "description": "上游 harness.context 变量名；留空时可直接使用下方 prompt / skills / step_tools",
            },
            "prompt": {
                "type": "string",
                "title": "任务提示词 (可选)",
                "description": "追加为本轮 user 消息（可配合 {{prompt}} 接收 agent_control.run 传入的任务）",
            },
            "system_prompt": {
                "type": "string",
                "title": "附加 System 规则 (可选)",
            },
            "provider": {
                "type": "string",
                "title": "模型提供商",
                "enum": ["openai", "openai_compatible", "anthropic", "gemini", "mock"],
                "default": "openai",
            },
            "model": {
                "type": "string",
                "title": "模型名称",
            },
            "api_key": {
                "type": "string",
                "title": "API Key (可选)",
            },
            "base_url": {
                "type": "string",
                "title": "自定义 Base URL (可选)",
            },
            "skills": {
                "type": "array",
                "title": "注入 Skills",
                "x_widget": "skills_multiselect",
                "items": {"type": "string"},
            },
            "progressive_skills": {
                "type": "boolean",
                "title": "渐进式加载 Skills",
                "default": True,
            },
            "mcp_tools": {
                "type": "array",
                "title": "挂载 MCP 工具",
                "x_widget": "mcp_tools_multiselect",
                "items": {"type": "string"},
            },
            "include_all_mcp": {
                "type": "boolean",
                "title": "挂载全部已启用 MCP 工具",
                "default": False,
            },
            "step_tools": {
                "type": "array",
                "title": "节点即工具 (Node-as-Tool)",
                "items": {"type": "string"},
                "description": "直接暴露为 LLM 工具的节点 action 列表",
            },
            "include_workspace_tools": {
                "type": "boolean",
                "title": "一键挂载工作区读写工具",
                "default": True,
            },
            "allowed_tools": {
                "type": "array",
                "title": "工具白名单 (可选)",
                "items": {"type": "string"},
            },
            "blocked_tools": {
                "type": "array",
                "title": "工具黑名单 (可选)",
                "items": {"type": "string"},
            },
            "max_turns": {
                "type": "integer",
                "title": "最大循环轮数",
                "default": 12,
            },
            "max_budget_tokens": {
                "type": "integer",
                "title": "Flow 累计 Token 上限 (0=不限)",
                "default": 0,
            },
            "auto_compact_tokens": {
                "type": "integer",
                "title": "自动压缩 Token 阈值 (0=关闭)",
                "default": 16000,
            },
            "keep_recent": {
                "type": "integer",
                "title": "自动压缩保留最近条数",
                "default": 6,
            },
            "on_before_model": {
                "type": "string",
                "title": "钩子 Flow：模型推理前 (on_before_model)",
                "description": "可选 Flow ID；返回 reject 可中止循环",
            },
            "on_before_tool": {
                "type": "string",
                "title": "钩子 Flow：工具执行前 (on_before_tool)",
                "description": "可选 Flow ID（如挂 manual.decide 审批）；接收 hook_tool / hook_args，返回 reject 可拦截工具并反馈给模型",
            },
            "on_after_tool": {
                "type": "string",
                "title": "钩子 Flow：工具执行后 (on_after_tool)",
                "description": "可选 Flow ID；接收 hook_tool / hook_output / hook_ok",
            },
            "on_finish": {
                "type": "string",
                "title": "钩子 Flow：结束验收 (on_finish)",
                "description": "可选 Flow ID；返回 reject + feedback 时会把验收意见回灌给模型继续修改",
            },
            "temperature": {"type": "number", "title": "温度"},
            "max_tokens": {"type": "integer", "title": "单次最大输出 Token"},
            "timeout_s": {"type": "number", "title": "单次请求超时 (秒)", "default": 120},
            "mock_script": {
                "type": "array",
                "title": "Mock 多轮脚本 (仅 provider=mock)",
                "items": {"type": "object"},
                "description": "按轮次返回 [{thinking, text, tool_calls, usage}, ...]",
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        reg_root = _resolve_registry_root(ctx)
        reg = get_default_registry(auto_discover=True, root_dir=reg_root)
        vars_map = getattr(ctx, "vars", None)
        if not isinstance(vars_map, dict):
            vars_map = {}
        project_id = str(vars_map.get("project_id") or "")
        on_progress = getattr(ctx, "on_progress", None)
        cancel_token = getattr(ctx, "cancel_token", None)

        provider = str(params.get("provider") or "openai").strip().lower()
        model = str(params.get("model") or "").strip()
        harness_tag = f"harness:{provider}/{model or 'default'}"
        max_turns = max(1, int(params.get("max_turns") or 12))
        max_budget = int(params.get("max_budget_tokens") or 0)
        auto_compact_tokens = int(params.get("auto_compact_tokens") or 0)
        keep_recent = max(2, int(params.get("keep_recent") or 6))
        allowed = set(_as_str_list(params.get("allowed_tools")))
        blocked = set(_as_str_list(params.get("blocked_tools")))

        # Assemble initial context (reusing HarnessContextStep logic cleanly)
        ctx_params = {
            "base_context": params.get("context"),
            "system_prompt": params.get("system_prompt") or "",
            "user_message": params.get("prompt") or "",
            "skills": params.get("skills") or [],
            "progressive_skills": bool(params.get("progressive_skills", True)),
            "mcp_tools": params.get("mcp_tools") or [],
            "include_all_mcp": bool(params.get("include_all_mcp")),
            "step_tools": params.get("step_tools") or [],
            "include_workspace_tools": bool(params.get("include_workspace_tools", True)),
        }
        hctx = HarnessContextStep().execute(ctx, ctx_params).actual["context"]

        budget_state = vars_map.setdefault("_harness_budget", {"tokens": 0, "calls": 0})
        hooks_log: list[dict[str, Any]] = []
        total_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        final_text = ""
        stop_reason = ""
        mock_script = params.get("mock_script") if isinstance(params.get("mock_script"), list) else []

        hook_before_model = str(params.get("on_before_model") or "").strip()
        hook_before_tool = str(params.get("on_before_tool") or "").strip()
        hook_after_tool = str(params.get("on_after_tool") or "").strip()
        hook_on_finish = str(params.get("on_finish") or "").strip()

        def _emit(ev: dict[str, Any]) -> None:
            if callable(on_progress):
                try:
                    on_progress({"phase": "stream", "harness": harness_tag, **ev})
                except Exception:
                    pass

        for turn_idx in range(1, max_turns + 1):
            if cancel_token is not None and getattr(cancel_token, "is_cancelled", lambda: False)():
                thinking_list, actions_list, trace_list = build_trace_from_context(hctx)
                return StepResult(
                    ok=False,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    next_port="fail",
                    error="任务已取消",
                    actual={
                        "harness": harness_tag,
                        "cancelled": True,
                        "turns": turn_idx - 1,
                        "text": final_text,
                        "thinking": thinking_list,
                        "actions": actions_list,
                        "trace": trace_list,
                        "hooks_log": hooks_log,
                        "context": hctx,
                    },
                )

            if max_budget > 0 and int(budget_state.get("tokens", 0)) >= max_budget:
                thinking_list, actions_list, trace_list = build_trace_from_context(hctx)
                return StepResult(
                    ok=False,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    next_port="fail",
                    error=f"已达到 Flow 累计 Token 上限 ({budget_state['tokens']}/{max_budget})，触发预算熔断",
                    actual={
                        "harness": harness_tag,
                        "budget_exceeded": True,
                        "budget_state": dict(budget_state),
                        "turns": turn_idx - 1,
                        "text": final_text,
                        "thinking": thinking_list,
                        "actions": actions_list,
                        "trace": trace_list,
                        "hooks_log": hooks_log,
                        "context": hctx,
                    },
                )

            # Auto-compact before model call if context exceeds threshold
            if auto_compact_tokens > 0:
                cmp_res = _compact_context_in_place(
                    hctx,
                    max_tokens_threshold=auto_compact_tokens,
                    max_messages=9999,
                    keep_recent=keep_recent,
                    strategy="rule",
                )
                if cmp_res["compacted"]:
                    hooks_log.append({"event": "auto_compact", "turn": turn_idx, **cmp_res})

            # Hook 1: on_before_model
            if hook_before_model:
                hr = run_flow_by_id(
                    hook_before_model,
                    ctx=ctx,
                    root_dir=reg_root,
                    project_id=project_id,
                    registry=reg,
                    extra_vars={"hook_event": "before_model", "hook_turn": turn_idx, "hook_context": hctx},
                )
                allowed_go, reason, _ = _extract_hook_decision(hr)
                hooks_log.append({"event": "before_model", "flow_id": hook_before_model, "turn": turn_idx, "allowed": allowed_go, "reason": reason})
                if not allowed_go:
                    thinking_list, actions_list, trace_list = build_trace_from_context(hctx)
                    return StepResult(
                        ok=False,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        next_port="fail",
                        error=f"on_before_model 钩子中止执行: {reason or hook_before_model}",
                        actual={
                            "harness": harness_tag,
                            "turns": turn_idx,
                            "text": final_text,
                            "thinking": thinking_list,
                            "actions": actions_list,
                            "trace": trace_list,
                            "hooks_log": hooks_log,
                            "context": hctx,
                        },
                    )

            temp_raw = params.get("temperature")
            temperature = float(temp_raw) if temp_raw not in (None, "") else None
            max_tok_raw = params.get("max_tokens")
            max_tokens = int(max_tok_raw) if max_tok_raw not in (None, "") else None
            timeout_s = float(params.get("timeout_s") or 120.0)
            turn_mock = mock_script[turn_idx - 1] if (turn_idx - 1) < len(mock_script) and isinstance(mock_script[turn_idx - 1], dict) else None

            try:
                turn = call_provider(
                    provider=provider,
                    model=model,
                    ctx=hctx,
                    api_key=str(params.get("api_key") or "").strip(),
                    base_url=str(params.get("base_url") or "").strip(),
                    temperature=temperature,
                    max_tokens=max_tokens,
                    timeout_s=timeout_s,
                    mock_response=turn_mock,
                )
            except Exception as exc:
                thinking_list, actions_list, trace_list = build_trace_from_context(hctx)
                return StepResult(
                    ok=False,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    next_port="fail",
                    error=str(exc),
                    actual={
                        "harness": harness_tag,
                        "turns": turn_idx,
                        "text": final_text,
                        "thinking": thinking_list,
                        "actions": actions_list,
                        "trace": trace_list,
                        "hooks_log": hooks_log,
                        "context": hctx,
                    },
                )

            if turn.thinking:
                _emit({"event": "thinking", "text": turn.thinking, "turn": turn_idx})

            assistant_msg: dict[str, Any] = {"role": "assistant", "content": turn.text}
            if turn.thinking:
                assistant_msg["thinking"] = turn.thinking
            if turn.tool_calls:
                assistant_msg["tool_calls"] = turn.tool_calls
            hctx["messages"].append(assistant_msg)
            hctx["meta"]["turns"] = int(hctx["meta"].get("turns") or 0) + 1
            hctx["meta"]["estimated_tokens"] = estimate_context_tokens(hctx)

            used = _extract_total_tokens(turn.usage)
            budget_state["tokens"] = int(budget_state.get("tokens", 0)) + used
            budget_state["calls"] = int(budget_state.get("calls", 0)) + 1
            total_usage["input_tokens"] += int(turn.usage.get("input_tokens") or turn.usage.get("prompt_tokens") or 0)
            total_usage["output_tokens"] += int(turn.usage.get("output_tokens") or turn.usage.get("completion_tokens") or 0)
            total_usage["total_tokens"] += used
            final_text = turn.text
            stop_reason = turn.stop_reason

            # No tool calls -> check on_finish hook
            if not turn.tool_calls:
                if hook_on_finish:
                    hr = run_flow_by_id(
                        hook_on_finish,
                        ctx=ctx,
                        root_dir=reg_root,
                        project_id=project_id,
                        registry=reg,
                        extra_vars={
                            "hook_event": "finish",
                            "hook_turn": turn_idx,
                            "hook_text": final_text,
                            "hook_context": hctx,
                        },
                    )
                    accepted, feedback, _ = _extract_hook_decision(hr)
                    hooks_log.append({"event": "finish", "flow_id": hook_on_finish, "turn": turn_idx, "accepted": accepted, "feedback": feedback})
                    if not accepted and turn_idx < max_turns:
                        hctx["messages"].append({
                            "role": "user",
                            "content": f"[验收钩子未通过，请继续修复] {feedback or '请重新检查结果'}",
                        })
                        continue
                break

            # Execute each tool call (with on_before_tool & on_after_tool hooks)
            for idx, tc in enumerate(turn.tool_calls):
                tc_id = str(tc.get("id") or f"call_{turn_idx}_{idx}")
                tname = str(tc.get("name") or "").strip()
                targs = tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {}

                _emit({"event": "action_start", "id": tc_id, "tool": tname, "input": targs, "turn": turn_idx})

                tool_allowed = True
                reject_reason = ""
                if hook_before_tool:
                    hr = run_flow_by_id(
                        hook_before_tool,
                        ctx=ctx,
                        root_dir=reg_root,
                        project_id=project_id,
                        registry=reg,
                        extra_vars={
                            "hook_event": "before_tool",
                            "hook_turn": turn_idx,
                            "hook_tool": tname,
                            "hook_args": targs,
                            "hook_context": hctx,
                        },
                    )
                    tool_allowed, reject_reason, mod_args = _extract_hook_decision(hr)
                    if mod_args is not None:
                        targs = mod_args
                    hooks_log.append({
                        "event": "before_tool",
                        "flow_id": hook_before_tool,
                        "turn": turn_idx,
                        "tool": tname,
                        "allowed": tool_allowed,
                        "reason": reject_reason,
                    })

                if not tool_allowed:
                    ok_flag = False
                    raw_out = json.dumps(
                        {"ok": False, "blocked_by_hook": hook_before_tool, "error": reject_reason or "被 on_before_tool 钩子拦截"},
                        ensure_ascii=False,
                    )
                else:
                    ok_flag, raw_out, _ = dispatch_tool_call(
                        tname,
                        targs,
                        ctx=ctx,
                        reg=reg,
                        reg_root=reg_root,
                        project_id=project_id,
                        allowed=allowed or None,
                        blocked=blocked or None,
                    )

                if hook_after_tool:
                    hr = run_flow_by_id(
                        hook_after_tool,
                        ctx=ctx,
                        root_dir=reg_root,
                        project_id=project_id,
                        registry=reg,
                        extra_vars={
                            "hook_event": "after_tool",
                            "hook_turn": turn_idx,
                            "hook_tool": tname,
                            "hook_ok": ok_flag,
                            "hook_output": raw_out,
                        },
                    )
                    hooks_log.append({"event": "after_tool", "flow_id": hook_after_tool, "turn": turn_idx, "tool": tname, "ok": hr.get("ok", True)})
                    last_after = hr.get("last_actual") if isinstance(hr.get("last_actual"), dict) else {}
                    if isinstance(last_after.get("modified_output"), str):
                        raw_out = last_after["modified_output"]

                _emit({"event": "action_end", "id": tc_id, "tool": tname, "ok": ok_flag, "output": raw_out[:300], "turn": turn_idx})
                hctx["messages"].append({
                    "role": "tool",
                    "tool_call_id": tc_id,
                    "name": tname,
                    "content": raw_out,
                })

            hctx["meta"]["estimated_tokens"] = estimate_context_tokens(hctx)

        thinking_list, actions_list, trace_list = build_trace_from_context(hctx)
        dur = int((time.monotonic() - t0) * 1000)

        return StepResult(
            ok=True,
            duration_ms=dur,
            next_port="pass",
            actual={
                "harness": harness_tag,
                "provider": provider,
                "model": model or "default",
                "text": final_text,
                "thinking": thinking_list,
                "actions": actions_list,
                "trace": trace_list,
                "turns": hctx["meta"]["turns"],
                "stop_reason": stop_reason,
                "usage": total_usage,
                "budget_state": dict(budget_state),
                "hooks_log": hooks_log,
                "context": hctx,
            },
        )


# ───────────────────────── 3. harness.model ─────────────────────────

class HarnessModelStep(StepPlugin):
    action = "harness.model"
    label = "Harness 单步模型推理"
    group = "Agent Harness"
    lane = "agent"
    color = "#6d28d9"
    ports = ["tool_call", "final", "fail"]
    description = "纯单步 LLM 推理（不自带循环）：适合多模型并行对比、路由或手动编排循环，按结果分流到 tool_call / final / fail"

    params_schema = {
        "type": "object",
        "required": ["provider"],
        "properties": {
            "context": {
                "type": "string",
                "title": "输入上下文 (context)",
            },
            "provider": {
                "type": "string",
                "title": "模型提供商",
                "enum": ["openai", "openai_compatible", "anthropic", "gemini", "mock"],
                "default": "openai",
            },
            "model": {"type": "string", "title": "模型名称"},
            "api_key": {"type": "string", "title": "API Key (可选)"},
            "base_url": {"type": "string", "title": "自定义 Base URL (可选)"},
            "temperature": {"type": "number", "title": "温度 (temperature)"},
            "max_tokens": {"type": "integer", "title": "单次最大输出 Token"},
            "timeout_s": {"type": "number", "title": "请求超时 (秒)", "default": 120},
            "max_budget_tokens": {"type": "integer", "title": "Flow 累计 Token 上限 (0=不限)", "default": 0},
            "mock_response": {"type": "object", "title": "Mock 模拟返回 (仅 provider=mock)"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        provider = str(params.get("provider") or "openai").strip().lower()
        model = str(params.get("model") or "").strip()
        max_budget = int(params.get("max_budget_tokens") or 0)

        vars_map = getattr(ctx, "vars", None)
        if not isinstance(vars_map, dict):
            vars_map = {}
        budget_state = vars_map.setdefault("_harness_budget", {"tokens": 0, "calls": 0})
        if max_budget > 0 and int(budget_state.get("tokens", 0)) >= max_budget:
            return StepResult(
                ok=False,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="fail",
                error=f"已达到 Flow 累计 Token 上限 ({budget_state['tokens']}/{max_budget})，触发预算熔断",
                actual={
                    "harness": f"harness:{provider}/{model or 'default'}",
                    "budget_exceeded": True,
                    "budget_state": dict(budget_state),
                },
            )

        hctx = normalize_context(_resolve_var_or_obj(params.get("context"), ctx))
        temp_raw = params.get("temperature")
        temperature = float(temp_raw) if temp_raw not in (None, "") else None
        max_tok_raw = params.get("max_tokens")
        max_tokens = int(max_tok_raw) if max_tok_raw not in (None, "") else None
        timeout_s = float(params.get("timeout_s") or 120.0)

        try:
            turn = call_provider(
                provider=provider,
                model=model,
                ctx=hctx,
                api_key=str(params.get("api_key") or "").strip(),
                base_url=str(params.get("base_url") or "").strip(),
                temperature=temperature,
                max_tokens=max_tokens,
                timeout_s=timeout_s,
                mock_response=params.get("mock_response") if isinstance(params.get("mock_response"), dict) else None,
            )
        except Exception as e:
            return StepResult(
                ok=False,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="fail",
                error=str(e),
                actual={"harness": f"harness:{provider}/{model or 'default'}", "context": hctx, "error": str(e)},
            )

        assistant_msg: dict[str, Any] = {"role": "assistant", "content": turn.text}
        if turn.thinking:
            assistant_msg["thinking"] = turn.thinking
        if turn.tool_calls:
            assistant_msg["tool_calls"] = turn.tool_calls
        hctx["messages"].append(assistant_msg)
        hctx["meta"]["turns"] = int(hctx["meta"].get("turns") or 0) + 1
        hctx["meta"]["estimated_tokens"] = estimate_context_tokens(hctx)

        used_tokens = _extract_total_tokens(turn.usage)
        budget_state["tokens"] = int(budget_state.get("tokens", 0)) + used_tokens
        budget_state["calls"] = int(budget_state.get("calls", 0)) + 1

        thinking_list, actions_list, trace_list = build_trace_from_context(hctx)
        next_port = "tool_call" if turn.tool_calls else "final"

        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port=next_port,
            actual={
                "harness": f"harness:{provider}/{model or 'default'}",
                "provider": provider,
                "model": model or "default",
                "text": turn.text,
                "thinking": thinking_list,
                "actions": actions_list,
                "trace": trace_list,
                "tool_calls": turn.tool_calls,
                "stop_reason": turn.stop_reason,
                "usage": turn.usage,
                "budget_state": dict(budget_state),
                "context": hctx,
            },
        )


# ───────────────────────── 4. harness.tool_exec ─────────────────────────

class HarnessToolExecStep(StepPlugin):
    action = "harness.tool_exec"
    label = "Harness 工具执行器 (手动分步)"
    group = "Agent Harness"
    lane = "agent"
    color = "#059669"
    ports = ["out", "fail"]
    description = "配合 harness.model 手动分步使用：执行上游 tool_calls（支持节点即工具、MCP 工具与渐进式 Skill 加载）并写回 context"

    params_schema = {
        "type": "object",
        "properties": {
            "model_output": {"type": "string", "title": "上游模型输出 / 上下文"},
            "allowed_tools": {"type": "array", "title": "允许工具白名单 (可选)", "x_widget": "mcp_tools_multiselect", "items": {"type": "string"}},
            "blocked_tools": {"type": "array", "title": "禁止工具黑名单 (可选)", "items": {"type": "string"}},
            "max_output_chars": {"type": "integer", "title": "单条工具输出最大字符数", "default": 6000},
            "fail_on_tool_error": {"type": "boolean", "title": "工具报错时走 fail 端口", "default": False},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        src_obj = _resolve_var_or_obj(params.get("model_output"), ctx)
        hctx = normalize_context(src_obj)

        tool_calls: list[dict[str, Any]] = []
        if isinstance(src_obj, dict) and isinstance(src_obj.get("tool_calls"), list):
            tool_calls = list(src_obj["tool_calls"])
        else:
            for m in reversed(hctx.get("messages") or []):
                if isinstance(m, dict) and m.get("role") == "assistant" and m.get("tool_calls"):
                    tool_calls = list(m["tool_calls"])
                    break

        allowed = set(_as_str_list(params.get("allowed_tools")))
        blocked = set(_as_str_list(params.get("blocked_tools")))
        max_chars = int(params.get("max_output_chars") or 6000)
        fail_on_err = bool(params.get("fail_on_tool_error"))

        reg_root = _resolve_registry_root(ctx)
        reg = get_default_registry(auto_discover=True, root_dir=reg_root)
        project_id = str(getattr(ctx, "vars", {}).get("project_id") or "")

        executed: list[dict[str, Any]] = []
        any_error = False

        for idx, tc in enumerate(tool_calls):
            tc_id = str(tc.get("id") or f"call_{idx}")
            tname = str(tc.get("name") or "").strip()
            targs = tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {}

            ok_flag, raw_text, _ = dispatch_tool_call(
                tname,
                targs,
                ctx=ctx,
                reg=reg,
                reg_root=reg_root,
                project_id=project_id,
                allowed=allowed or None,
                blocked=blocked or None,
                max_chars=max_chars,
            )
            if not ok_flag:
                any_error = True

            hctx["messages"].append({
                "role": "tool",
                "tool_call_id": tc_id,
                "name": tname,
                "content": raw_text,
            })
            executed.append({"id": tc_id, "tool": tname, "ok": ok_flag, "input": targs, "output": raw_text})

        hctx["meta"]["estimated_tokens"] = estimate_context_tokens(hctx)
        thinking_list, actions_list, trace_list = build_trace_from_context(hctx)
        step_ok = not (any_error and fail_on_err)

        return StepResult(
            ok=step_ok,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out" if step_ok else "fail",
            error="部分工具执行失败" if not step_ok else "",
            actual={
                "harness": "harness:tool_exec",
                "executed": executed,
                "executed_count": len(executed),
                "has_error": any_error,
                "thinking": thinking_list,
                "actions": actions_list,
                "trace": trace_list,
                "context": hctx,
            },
        )


# ───────────────────────── 5. harness.compact ─────────────────────────

class HarnessCompactStep(StepPlugin):
    action = "harness.compact"
    label = "Harness 上下文压缩"
    group = "Agent Harness"
    lane = "agent"
    color = "#0284c7"
    ports = ["out"]
    description = "当上下文 Token 或消息条数超过阈值时，自动将早期对话与冗长工具输出折叠为结构化摘要，保留最近 N 条原文"

    params_schema = {
        "type": "object",
        "properties": {
            "context": {"type": "string", "title": "输入上下文 (context)"},
            "max_tokens_threshold": {"type": "integer", "title": "触发压缩 Token 阈值", "default": 12000},
            "max_messages": {"type": "integer", "title": "触发压缩消息条数阈值", "default": 20},
            "keep_recent": {"type": "integer", "title": "保留最近原文消息条数", "default": 6},
            "strategy": {"type": "string", "title": "压缩策略", "enum": ["rule", "llm"], "default": "rule"},
            "summary_provider": {"type": "string", "title": "摘要模型提供商 (strategy=llm)", "enum": ["openai", "openai_compatible", "anthropic", "gemini", "mock"], "default": "openai"},
            "summary_model": {"type": "string", "title": "摘要模型名称 (strategy=llm)"},
            "api_key": {"type": "string", "title": "摘要模型 API Key (可选)"},
            "base_url": {"type": "string", "title": "摘要模型 Base URL (可选)"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        hctx = normalize_context(_resolve_var_or_obj(params.get("context"), ctx))
        res = _compact_context_in_place(
            hctx,
            max_tokens_threshold=int(params.get("max_tokens_threshold") or 12000),
            max_messages=int(params.get("max_messages") or 20),
            keep_recent=max(1, int(params.get("keep_recent") or 6)),
            strategy=str(params.get("strategy") or "rule").strip().lower(),
            summary_provider=str(params.get("summary_provider") or "openai"),
            summary_model=str(params.get("summary_model") or ""),
            api_key=str(params.get("api_key") or "").strip(),
            base_url=str(params.get("base_url") or "").strip(),
        )
        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out",
            actual={**res, "context": hctx},
        )


def register(registry: PluginRegistry) -> None:
    registry.register_step(HarnessContextStep())
    registry.register_step(HarnessLoopStep())
    registry.register_step(HarnessModelStep())
    registry.register_step(HarnessToolExecStep())
    registry.register_step(HarnessCompactStep())


__all__ = [
    "HarnessContextStep",
    "HarnessLoopStep",
    "HarnessModelStep",
    "HarnessToolExecStep",
    "HarnessCompactStep",
    "PACK_META",
    "register",
]
