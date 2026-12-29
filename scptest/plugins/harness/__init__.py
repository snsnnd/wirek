"""TestHub 原生 Harness 原子节点插件 — 白盒可编排 Agent 运行时。

核心设计：
- **节点注入**：`harness.skill` / `harness.mcp` / `harness.tool` / `harness.hook` 各自通过画布节点串联注入上下文，
  上下文节点与循环节点不再重复暴露 Skills/MCP/工具/钩子参数；
- **节点即工具（Node-as-Tool）**：`harness.tool` 可将任意 TestHub 已注册节点（如 `fs.read`、`fs.edit`、`http.request`、项目 `@action` 脚本）
  或工作区预设挂载为模型工具；
- **Flow 即钩子（Flow-as-Hook）**：`harness.hook` 把子流程绑定为 `before_model` / `before_tool` / `after_tool` / `finish` 生命周期钩子；
- **上下文与模型解耦**：所有节点通过 `harness.context.v1` 协作，留空 context 自动继承上一步输出；
- **API 配置归环境**：provider/model/api_key/base_url 统一从环境/流程变量读取；
- **Agent Flow = Harness**：用本插件拼出的任意 Flow 都可被 `agent_control.run(harness="flow")` 或 Agent Team 当作标准 Agent 后端调度。

提供节点：
- `harness.context`   — 创建/继承上下文（System Prompt、用户消息）
- `harness.skill`     — 注入单个 Skill（渐进式索引或全文）
- `harness.mcp`       — 挂载 MCP 工具
- `harness.tool`      — 绑定节点工具（Node-as-Tool，支持工作区预设）
- `harness.hook`      — 绑定生命周期 Flow 钩子
- `harness.loop`      — 白盒原生 Agent Loop（推理 → Hook → 节点/MCP 工具执行 → 自动压缩 → 验收钩子）
- `harness.model`     — 纯单步模型推理（适合多模型对比、路由或手动编排循环）
- `harness.compact`   — 上下文压缩（规则压缩 / 轻量模型摘要压缩）
- `harness.tool_exec` — 手动单步工具分发器（配合 `harness.model` 手动连线场景）
"""

from __future__ import annotations

import json
import os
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


def _first_nonempty(*vals: Any) -> str:
    for v in vals:
        if v is None:
            continue
        s = str(v).strip()
        if s:
            return s
    return ""


def _looks_like_harness_context(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    if obj.get("schema") == "harness.context.v1":
        return True
    inner = obj.get("context")
    return isinstance(inner, dict) and inner.get("schema") == "harness.context.v1"


def _resolve_context_input(val: Any, ctx: Any) -> dict[str, Any]:
    """解析上游上下文参数；留空时自动继承上一步输出的 harness 上下文（画布顺序连线即可）。"""
    obj = _resolve_var_or_obj(val, ctx)
    if obj is None:
        vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
        last = vars_map.get("last") if isinstance(vars_map, dict) else None
        if _looks_like_harness_context(last):
            obj = last
    return normalize_context(obj)


def _resolve_llm_config(ctx: Any, params: dict[str, Any], *, role: str = "main") -> dict[str, str]:
    """统一解析模型配置：节点参数（可选）> 环境/流程变量 > 系统环境变量。

    环境变量/流程变量约定：
      main:    harness_provider / harness_model / harness_api_key / harness_base_url
               TESTHUB_LLM_PROVIDER / TESTHUB_LLM_MODEL / TESTHUB_LLM_API_KEY / TESTHUB_LLM_BASE_URL
               以及各 provider 标准变量 OPENAI_API_KEY / ANTHROPIC_API_KEY / GEMINI_API_KEY 等
      summary: harness_summary_* 优先，否则回退 main 配置
    """
    p = params or {}
    vars_map = getattr(ctx, "vars", None)
    if not isinstance(vars_map, dict):
        vars_map = {}

    def _v(*keys: str) -> str:
        return _first_nonempty(*(vars_map.get(k) for k in keys))

    def _e(*keys: str) -> str:
        return _first_nonempty(*(os.environ.get(k) for k in keys))

    if role == "summary":
        provider = _first_nonempty(
            p.get("summary_provider"), p.get("provider"),
            _v("harness_summary_provider", "harness_provider", "llm_provider"),
            _e("TESTHUB_LLM_SUMMARY_PROVIDER", "TESTHUB_LLM_PROVIDER", "HARNESS_LLM_PROVIDER"),
            "openai",
        )
        model = _first_nonempty(
            p.get("summary_model"), p.get("model"),
            _v("harness_summary_model", "harness_model", "llm_model"),
            _e("TESTHUB_LLM_SUMMARY_MODEL", "TESTHUB_LLM_MODEL", "HARNESS_LLM_MODEL"),
        )
        api_key = _first_nonempty(
            p.get("summary_api_key"), p.get("api_key"),
            _v("harness_summary_api_key", "harness_api_key", "llm_api_key"),
            _e("TESTHUB_LLM_SUMMARY_API_KEY", "TESTHUB_LLM_API_KEY"),
        )
        base_url = _first_nonempty(
            p.get("summary_base_url"), p.get("base_url"),
            _v("harness_summary_base_url", "harness_base_url", "llm_base_url"),
            _e("TESTHUB_LLM_SUMMARY_BASE_URL", "TESTHUB_LLM_BASE_URL"),
        )
    else:
        provider = _first_nonempty(
            p.get("provider"),
            _v("harness_provider", "llm_provider"),
            _e("TESTHUB_LLM_PROVIDER", "HARNESS_LLM_PROVIDER", "LLM_PROVIDER"),
            "openai",
        )
        model = _first_nonempty(
            p.get("model"),
            _v("harness_model", "llm_model"),
            _e("TESTHUB_LLM_MODEL", "HARNESS_LLM_MODEL", "LLM_MODEL"),
        )
        api_key = _first_nonempty(
            p.get("api_key"),
            _v("harness_api_key", "llm_api_key"),
            _e("TESTHUB_LLM_API_KEY", "HARNESS_LLM_API_KEY"),
        )
        base_url = _first_nonempty(
            p.get("base_url"),
            _v("harness_base_url", "llm_base_url"),
            _e("TESTHUB_LLM_BASE_URL", "HARNESS_LLM_BASE_URL", "LLM_BASE_URL"),
        )

    prov = provider.strip().lower() or "openai"
    key_names_map = {
        "openai": ("OPENAI_API_KEY",),
        "openai_compatible": ("OPENAI_API_KEY",),
        "anthropic": ("ANTHROPIC_API_KEY",),
        "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    }
    base_names_map = {
        "openai": ("OPENAI_BASE_URL",),
        "openai_compatible": ("OPENAI_BASE_URL",),
        "anthropic": ("ANTHROPIC_BASE_URL",),
    }
    provider_key = _first_nonempty(
        _v(f"{prov}_api_key", f"harness_{prov}_api_key"),
    )
    api_key = _first_nonempty(api_key, provider_key, _e(*key_names_map.get(prov, ())))
    base_url = _first_nonempty(base_url, _v(f"{prov}_base_url", f"harness_{prov}_base_url"), _e(*base_names_map.get(prov, ())))
    return {
        "provider": prov,
        "model": model,
        "api_key": api_key,
        "base_url": base_url,
    }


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


# ───────────────────────── 1. harness.context（主上下文节点） ─────────────────────────

class HarnessContextStep(StepPlugin):
    action = "harness.context"
    label = "Harness 上下文装配"
    group = "Agent Harness"
    lane = "agent"
    color = "#7c3aed"
    ports = ["out"]
    description = "创建或继承 harness 上下文：设置 System 规则与用户消息。Skills / MCP / 节点工具 / Flow 钩子通过独立画布节点依次注入"

    params_schema = {
        "type": "object",
        "properties": {
            "base_context": {
                "type": "string",
                "title": "继承上游上下文 (可选)",
                "description": "上游上下文变量名（或 {{var}}），留空则新建上下文（若上一步输出为 harness 上下文会自动继承）",
            },
            "system_prompt": {
                "type": "string",
                "title": "System 规则 / 角色设定",
            },
            "user_message": {
                "type": "string",
                "title": "用户消息 (可选)",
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
        hctx = _resolve_context_input(params.get("base_context"), ctx)
        if bool(params.get("reset_messages")):
            hctx["messages"] = []

        sys_prompt = str(params.get("system_prompt") or "").strip()
        if sys_prompt:
            hctx["system"].append(sys_prompt)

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
                "messages_count": len(hctx["messages"]),
                "estimated_tokens": hctx["meta"]["estimated_tokens"],
            },
            output_var=hctx,
        )


# ───────────────────────── 1b. harness.skill（节点注入 Skill） ─────────────────────────

class HarnessSkillStep(StepPlugin):
    action = "harness.skill"
    label = "注入 Skill"
    group = "Agent Harness"
    lane = "agent"
    color = "#8b5cf6"
    ports = ["out", "fail"]
    description = "把指定 Agent Skill 注入上游上下文（支持渐进式索引或全文注入）；通过画布节点串联在 harness.context 与 harness.loop 之间"

    params_schema = {
        "type": "object",
        "required": ["name"],
        "properties": {
            "context": {
                "type": "string",
                "title": "输入上下文 (可选)",
                "description": "上游上下文变量或 {{var}}；留空自动继承上一步 harness 上下文",
                "default": "",
            },
            "name": {
                "type": "string",
                "title": "Skill 名称",
                "x_widget": "skill_select",
            },
            "progressive": {
                "type": "boolean",
                "title": "渐进式加载（仅注入索引，按需调用 harness.load_skill）",
                "default": True,
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        root_dir = _resolve_registry_root(ctx)
        reg = get_default_registry(auto_discover=True, root_dir=root_dir)
        hctx = _resolve_context_input(params.get("context"), ctx)
        name = str(params.get("name") or "").strip()
        if not name:
            return StepResult(
                ok=False,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="fail",
                error="Skill 名称不能为空",
                actual={"context": hctx},
            )
        doc = load_skill_doc(name, reg, root_dir)
        if doc is None:
            return StepResult(
                ok=False,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="fail",
                error=f"未找到 Skill: {name}",
                actual={"context": hctx, "skills_missing": [name]},
            )

        progressive = bool(params.get("progressive", True))
        if name not in hctx["skills"]:
            hctx["skills"].append(name)

        if progressive:
            line = f"- `{name}`: {doc.get('description') or '按需调用 harness.load_skill 获取全文'}"
            idx = next(
                (i for i, s in enumerate(hctx["system"]) if str(s).startswith("## 可按需加载的 Skills 索引")),
                None,
            )
            if idx is None:
                hctx["system"].append(
                    "## 可按需加载的 Skills 索引\n需要某个领域的详细规范时，请调用 `harness.load_skill(name=...)` 获取全文：\n"
                    + line
                )
            elif f"`{name}`" not in str(hctx["system"][idx]):
                hctx["system"][idx] = str(hctx["system"][idx]).rstrip() + "\n" + line
            tools = list(hctx.get("tools") or [])
            if not any(isinstance(t, dict) and t.get("name") == "harness.load_skill" for t in tools):
                tools.append(LOAD_SKILL_TOOL_DEF)
            hctx["tools"] = dedupe_tools(tools)
        else:
            hctx["system"].append(f"## Skill: {name}\n\n{doc['content'].strip()}")

        hctx["meta"]["estimated_tokens"] = estimate_context_tokens(hctx)
        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out",
            actual={
                "context": hctx,
                "skills_loaded": [name],
                "skills_missing": [],
                "progressive": progressive,
            },
            output_var=hctx,
        )


# ───────────────────────── 1c. harness.mcp（节点挂载 MCP 工具） ─────────────────────────

class HarnessMcpStep(StepPlugin):
    action = "harness.mcp"
    label = "挂载 MCP 工具"
    group = "Agent Harness"
    lane = "agent"
    color = "#10b981"
    ports = ["out", "fail"]
    description = "把指定已注册 MCP 工具挂载到上游上下文；通过画布节点串联在 harness.context 与 harness.loop 之间"

    params_schema = {
        "type": "object",
        "properties": {
            "context": {
                "type": "string",
                "title": "输入上下文 (可选)",
                "description": "上游上下文变量或 {{var}}；留空自动继承上一步 harness 上下文",
                "default": "",
            },
            "tool": {
                "type": "string",
                "title": "MCP 工具名称",
                "x_widget": "mcp_tool_select",
            },
            "include_all": {
                "type": "boolean",
                "title": "挂载全部已注册 MCP 工具",
                "default": False,
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        root_dir = _resolve_registry_root(ctx)
        reg = get_default_registry(auto_discover=True, root_dir=root_dir)
        hctx = _resolve_context_input(params.get("context"), ctx)
        tool_name = str(params.get("tool") or "").strip()
        include_all = bool(params.get("include_all"))
        if not tool_name and not include_all:
            return StepResult(
                ok=False,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="fail",
                error="请指定 MCP 工具名称，或开启 include_all",
                actual={"context": hctx},
            )
        defs, missing = _collect_mcp_tools([tool_name] if tool_name else [], include_all, reg)
        if missing:
            return StepResult(
                ok=False,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="fail",
                error=f"未找到 MCP 工具: {', '.join(missing)}",
                actual={"context": hctx, "tools_missing": missing},
            )
        hctx["tools"] = dedupe_tools(list(hctx.get("tools") or []) + defs)
        hctx["meta"]["estimated_tokens"] = estimate_context_tokens(hctx)
        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out",
            actual={
                "context": hctx,
                "mcp_tools_added": [d["name"] for d in defs],
                "tools_count": len(hctx["tools"]),
            },
            output_var=hctx,
        )


# ───────────────────────── 1d. harness.tool（节点绑定工具 / Node-as-Tool） ─────────────────────────

class HarnessToolStep(StepPlugin):
    action = "harness.tool"
    label = "绑定节点工具 (Node-as-Tool)"
    group = "Agent Harness"
    lane = "agent"
    color = "#0ea5e9"
    ports = ["out"]
    description = "把一个或多个画布节点 action（或工作区工具预设）暴露为 LLM 可调用工具，写入上游上下文"

    params_schema = {
        "type": "object",
        "properties": {
            "context": {
                "type": "string",
                "title": "输入上下文 (可选)",
                "description": "上游上下文变量或 {{var}}；留空自动继承上一步 harness 上下文",
                "default": "",
            },
            "action": {
                "type": "string",
                "title": "节点 action（支持逗号分隔多个）",
                "x_widget": "action_select",
                "description": "例如 fs.read,fs.edit 或 http.request",
                "default": "",
            },
            "preset": {
                "type": "string",
                "title": "工作区工具预设",
                "enum": ["none", "workspace_read", "workspace"],
                "default": "none",
                "description": "workspace_read=fs.list/fs.read；workspace=fs.list/fs.read/fs.write/fs.edit/fs.grep",
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        root_dir = _resolve_registry_root(ctx)
        reg = get_default_registry(auto_discover=True, root_dir=root_dir)
        hctx = _resolve_context_input(params.get("context"), ctx)
        actions = _as_str_list(params.get("action"))
        preset = str(params.get("preset") or "none").strip().lower()
        preset_actions: list[str] = []
        if preset == "workspace":
            preset_actions = list(WORKSPACE_STEP_TOOLS)
        elif preset == "workspace_read":
            preset_actions = ["fs.list", "fs.read"]
        for act in preset_actions:
            if act not in actions:
                actions.append(act)

        step_defs, missing_steps = collect_step_tools(actions, reg)
        hctx["tools"] = dedupe_tools(list(hctx.get("tools") or []) + step_defs)
        hctx["meta"]["estimated_tokens"] = estimate_context_tokens(hctx)
        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out",
            actual={
                "context": hctx,
                "tools_added": [d["name"] for d in step_defs],
                "tools_count": len(hctx["tools"]),
                "tools_missing": missing_steps,
            },
            output_var=hctx,
        )


# ───────────────────────── 1e. harness.hook（节点绑定 Flow 钩子） ─────────────────────────

class HarnessHookStep(StepPlugin):
    action = "harness.hook"
    label = "绑定流程钩子"
    group = "Agent Harness"
    lane = "agent"
    color = "#d97706"
    ports = ["out", "fail"]
    description = "把一个画布子流程绑定为 harness.loop 的生命周期钩子（模型前/工具前/工具后/结束验收），写入上游上下文"

    params_schema = {
        "type": "object",
        "required": ["event", "flow_id"],
        "properties": {
            "context": {
                "type": "string",
                "title": "输入上下文 (可选)",
                "description": "上游上下文变量或 {{var}}；留空自动继承上一步 harness 上下文",
                "default": "",
            },
            "event": {
                "type": "string",
                "title": "钩子事件",
                "enum": ["before_model", "before_tool", "after_tool", "finish"],
                "default": "before_tool",
            },
            "flow_id": {
                "type": "string",
                "title": "钩子子流程",
                "x_widget": "flow_select",
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        hctx = _resolve_context_input(params.get("context"), ctx)
        event = str(params.get("event") or "").strip()
        flow_id = str(params.get("flow_id") or "").strip()
        if event not in ("before_model", "before_tool", "after_tool", "finish"):
            return StepResult(
                ok=False,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="fail",
                error=f"非法钩子事件: {event!r}",
                actual={"context": hctx},
            )
        if not flow_id:
            return StepResult(
                ok=False,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="fail",
                error="钩子子流程 flow_id 不能为空",
                actual={"context": hctx},
            )
        hooks = hctx["meta"].setdefault("hooks", {})
        hooks[event] = flow_id
        hctx["meta"]["estimated_tokens"] = estimate_context_tokens(hctx)
        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out",
            actual={
                "context": hctx,
                "hook_event": event,
                "flow_id": flow_id,
                "hooks": dict(hooks),
            },
            output_var=hctx,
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
        "原生白盒 Agent Loop：消费上游画布注入好的 harness 上下文（Skills / MCP / Node-as-Tool / Flow-Hook 均由节点注入），"
        "内置超阈值自动压缩与 Token 预算熔断；模型 API 配置统一来自环境变量或流程/环境变量"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "context": {
                "type": "string",
                "title": "输入上下文 (可选)",
                "description": "上游 harness 上下文变量名或 {{var}}；留空自动继承上一步 harness 上下文",
                "default": "",
            },
            "provider": {
                "type": "string",
                "title": "模型提供商（留空读取环境配置）",
                "enum": ["", "openai", "openai_compatible", "anthropic", "gemini", "mock"],
                "default": "",
            },
            "model": {
                "type": "string",
                "title": "模型名称（留空读取环境配置）",
                "default": "",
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

        llm_cfg = _resolve_llm_config(ctx, params, role="main")
        provider = llm_cfg["provider"]
        model = llm_cfg["model"]
        harness_tag = f"harness:{provider}/{model or 'default'}"
        max_turns = max(1, int(params.get("max_turns") or 12))
        max_budget = int(params.get("max_budget_tokens") or 0)
        auto_compact_tokens = int(params.get("auto_compact_tokens") or 0)
        keep_recent = max(2, int(params.get("keep_recent") or 6))
        allowed = set(_as_str_list(params.get("allowed_tools")))
        blocked = set(_as_str_list(params.get("blocked_tools")))

        # 上下文完全由上游画布节点（harness.context / skill / mcp / tool / hook）注入
        hctx = _resolve_context_input(params.get("context"), ctx)

        budget_state = vars_map.setdefault("_harness_budget", {"tokens": 0, "calls": 0})
        hooks_log: list[dict[str, Any]] = []
        total_usage = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        final_text = ""
        stop_reason = ""
        mock_script = params.get("mock_script") if isinstance(params.get("mock_script"), list) else []

        meta_hooks = hctx.get("meta", {}).get("hooks") if isinstance(hctx.get("meta"), dict) else {}
        if not isinstance(meta_hooks, dict):
            meta_hooks = {}
        hook_before_model = str(meta_hooks.get("before_model") or params.get("on_before_model") or "").strip()
        hook_before_tool = str(meta_hooks.get("before_tool") or params.get("on_before_tool") or "").strip()
        hook_after_tool = str(meta_hooks.get("after_tool") or params.get("on_after_tool") or "").strip()
        hook_on_finish = str(meta_hooks.get("finish") or params.get("on_finish") or "").strip()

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
                    api_key=llm_cfg["api_key"],
                    base_url=llm_cfg["base_url"],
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

        loop_actual = {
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
        }
        return StepResult(
            ok=True,
            duration_ms=dur,
            next_port="pass",
            actual=loop_actual,
            output_var=loop_actual,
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
        "properties": {
            "context": {
                "type": "string",
                "title": "输入上下文 (可选)",
                "description": "留空自动继承上一步 harness 上下文",
                "default": "",
            },
            "provider": {
                "type": "string",
                "title": "模型提供商（留空读取环境配置）",
                "enum": ["", "openai", "openai_compatible", "anthropic", "gemini", "mock"],
                "default": "",
            },
            "model": {"type": "string", "title": "模型名称（留空读取环境配置）", "default": ""},
            "temperature": {"type": "number", "title": "温度 (temperature)"},
            "max_tokens": {"type": "integer", "title": "单次最大输出 Token"},
            "timeout_s": {"type": "number", "title": "请求超时 (秒)", "default": 120},
            "max_budget_tokens": {"type": "integer", "title": "Flow 累计 Token 上限 (0=不限)", "default": 0},
            "mock_response": {"type": "object", "title": "Mock 模拟返回 (仅 provider=mock)"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        llm_cfg = _resolve_llm_config(ctx, params, role="main")
        provider = llm_cfg["provider"]
        model = llm_cfg["model"]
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

        hctx = _resolve_context_input(params.get("context"), ctx)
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
                api_key=llm_cfg["api_key"],
                base_url=llm_cfg["base_url"],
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

        model_actual = {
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
        }
        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port=next_port,
            actual=model_actual,
            output_var=model_actual,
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

        exec_actual = {
            "harness": "harness:tool_exec",
            "executed": executed,
            "executed_count": len(executed),
            "has_error": any_error,
            "thinking": thinking_list,
            "actions": actions_list,
            "trace": trace_list,
            "context": hctx,
        }
        return StepResult(
            ok=step_ok,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out" if step_ok else "fail",
            error="部分工具执行失败" if not step_ok else "",
            actual=exec_actual,
            output_var=exec_actual,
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
            "context": {
                "type": "string",
                "title": "输入上下文 (可选)",
                "description": "留空自动继承上一步 harness 上下文",
                "default": "",
            },
            "max_tokens_threshold": {"type": "integer", "title": "触发压缩 Token 阈值", "default": 12000},
            "max_messages": {"type": "integer", "title": "触发压缩消息条数阈值", "default": 20},
            "keep_recent": {"type": "integer", "title": "保留最近原文消息条数", "default": 6},
            "strategy": {"type": "string", "title": "压缩策略", "enum": ["rule", "llm"], "default": "rule"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        hctx = _resolve_context_input(params.get("context"), ctx)
        summary_cfg = _resolve_llm_config(ctx, params, role="summary")
        res = _compact_context_in_place(
            hctx,
            max_tokens_threshold=int(params.get("max_tokens_threshold") or 12000),
            max_messages=int(params.get("max_messages") or 20),
            keep_recent=max(1, int(params.get("keep_recent") or 6)),
            strategy=str(params.get("strategy") or "rule").strip().lower(),
            summary_provider=summary_cfg["provider"],
            summary_model=summary_cfg["model"],
            api_key=summary_cfg["api_key"],
            base_url=summary_cfg["base_url"],
        )
        cmp_actual = {**res, "context": hctx}
        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out",
            actual=cmp_actual,
            output_var=hctx,
        )


def register(registry: PluginRegistry) -> None:
    registry.register_step(HarnessContextStep())
    registry.register_step(HarnessSkillStep())
    registry.register_step(HarnessMcpStep())
    registry.register_step(HarnessToolStep())
    registry.register_step(HarnessHookStep())
    registry.register_step(HarnessLoopStep())
    registry.register_step(HarnessModelStep())
    registry.register_step(HarnessToolExecStep())
    registry.register_step(HarnessCompactStep())


__all__ = [
    "HarnessContextStep",
    "HarnessSkillStep",
    "HarnessMcpStep",
    "HarnessToolStep",
    "HarnessHookStep",
    "HarnessLoopStep",
    "HarnessModelStep",
    "HarnessToolExecStep",
    "HarnessCompactStep",
    "PACK_META",
    "register",
]
