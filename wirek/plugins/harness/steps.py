# -*- coding: utf-8 -*-
"""Harness v2 极简画布积木（4 个核心节点；Skill/MCP 资产卡由菜单「MCP / Skills」点选生成）。

核心节点（在「添加节点 → Agent Harness」中展示）：
1. `harness.agent`   — 标准一键 Agent Loop（横向 in -> out，顶部 cap / hook）
2. `harness.model`   — 单步模型推理（单次会话 / 换模型接力 / 配合 control.while 自建 Loop，顶部 cap / hook）
3. `harness.context` — 独立上下文/记忆盒（默认继承环境配置，支持节点覆盖、独立小模型压缩与 .harness/sessions/ 落盘）
4. `harness.kit`     — 渐进式能力包入口卡（在子 Flow 中通过并联/串联编排大量工具、Skills 与 MCP）

内部资产卡（`hidden_in_palette = True`，通过顶部菜单「MCP / Skills」直接点选生成）：
5. `harness.skill`   — Skill 资产卡
6. `harness.mcp`     — MCP 工具资产卡
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from wirek.core.contracts import StepPlugin, StepResult
from wirek.core.registry import get_default_registry

from .compaction import compact_context_in_place
from wirek.sdk.helpers import badge as sdk_badge
from wirek.sdk.views import kv_view, table_view


def _fmt_tok(n: int) -> str:
    n = max(0, int(n or 0))
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)
from .graph_binder import CapabilityGraphRuntime
from .memory import HarnessMemoryStore, format_memories_for_context
from .providers import resolve_llm_config
from .runtime import AgentRuntime
from .state import (
    append_system_block,
    estimate_context_tokens,
    load_session_context,
    looks_like_context,
    normalize_context,
    resolve_harness_storage_dir,
    save_session_context,
)


def _resolve_root_dir(ctx: Any) -> Path:
    vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
    for key in ("root_dir", "workdir"):
        val = vars_map.get(key)
        if val and Path(str(val)).is_dir():
            return Path(str(val))
    return Path.cwd()


def _resolve_context_input(val: Any, ctx: Any) -> dict[str, Any]:
    """解析上游上下文；留空时自动继承上一步输出的 harness 上下文。"""
    obj: Any = None
    if isinstance(val, dict):
        obj = val
    elif isinstance(val, str) and val.strip():
        key = val.strip()
        vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
        if isinstance(vars_map, dict) and key in vars_map:
            obj = vars_map[key]
        elif key.startswith("{") and key.endswith("}"):
            try:
                obj = json.loads(key)
            except Exception:
                obj = None
    if obj is None:
        vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
        last = vars_map.get("last") if isinstance(vars_map, dict) else None
        if looks_like_context(last):
            obj = last
    return normalize_context(obj)


def _env_var(ctx: Any, key: str, default: Any = None) -> Any:
    vars_map = getattr(ctx, "vars", None)
    if isinstance(vars_map, dict) and vars_map.get(key) not in (None, ""):
        return vars_map.get(key)
    return default


def _run_with_scoped_system(
    hctx: dict[str, Any],
    ctx: Any,
    params: dict[str, Any],
    source: str,
    runner: Any,
) -> StepResult:
    """将节点的 system_prompt（留空则继承环境默认）仅作用于当前节点，执行完自动剥离，不污染下游节点。"""
    eff_sys = str(params.get("system_prompt") or "").strip()
    if not eff_sys:
        eff_sys = str(_env_var(ctx, "context_system_prompt", "") or "").strip()
    scoped_tag = f"scoped_{source}"
    if eff_sys:
        append_system_block(hctx, eff_sys, source=scoped_tag)
    try:
        sr = runner()
    finally:
        if isinstance(hctx.get("system"), list):
            hctx["system"] = [b for b in hctx["system"] if not (isinstance(b, dict) and b.get("source") == scoped_tag)]
    if isinstance(sr.actual, dict):
        if isinstance(sr.actual.get("context"), dict) and isinstance(sr.actual["context"].get("system"), list):
            sr.actual["context"]["system"] = [
                b for b in sr.actual["context"]["system"] if not (isinstance(b, dict) and b.get("source") == scoped_tag)
            ]
        if eff_sys:
            sr.actual["system_prompt"] = eff_sys
    if hctx.get("session_id") and isinstance(hctx.get("meta"), dict) and hctx["meta"].get("persisted") and not hctx["meta"].get("readonly"):
        try:
            root_dir = _resolve_root_dir(ctx)
            vars_map = getattr(ctx, "vars", None)
            project_id = str((vars_map or {}).get("project_id") or "") if isinstance(vars_map, dict) else ""
            save_session_context(hctx, resolve_harness_storage_dir(root_dir, project_id))
        except Exception:
            pass
    return sr


# ───────────────────────── 1. harness.agent（标准一键 Agent Loop） ─────────────────────────

class HarnessAgentStep(StepPlugin):
    action = "harness.agent"
    label = "Agent"
    group = "Agent Harness"
    lane = "agent"
    color = "#5b21b6"
    ports = ["out"]
    top_ports = ["cap", "hook"]
    description = (
        "标准一键 Agent Loop：默认继承当前环境的模型与上下文配置，顶部「能力」口直连任意画布节点/子 Flow/Kit/Skill/MCP，"
        "顶部「钩子」口直连审批（manual.decide）或验收（testing.assert）节点，右侧单出口 out"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "prompt": {
                "type": "string",
                "title": "任务 Prompt (可选，支持 {{var}})",
                "description": "留空则直接沿用上游上下文中的用户消息",
                "x_widget": "textarea",
                "default": "",
            },
            "system_prompt": {
                "type": "string",
                "title": "System 规则（留空继承环境）",
                "x_widget": "textarea",
                "default": "",
            },
            "max_turns": {
                "type": "integer",
                "title": "最大循环轮数",
                "default": 12,
            },
            # ── 高级 / 覆盖环境配置（前端默认折叠） ──
            "provider": {
                "type": "string",
                "title": "覆盖模型提供商 (留空继承环境)",
                "enum": ["", "openai", "openai_compatible", "openai_siwc", "anthropic", "gemini", "mock"],
                "x_advanced": True,
                "default": "",
            },
            "model": {
                "type": "string",
                "title": "覆盖模型名称 (留空继承环境)",
                "x_advanced": True,
                "default": "",
            },
            "context": {
                "type": ["string", "object"],
                "title": "上游上下文变量（留空自动继承）",
                "x_advanced": True,
                "default": "",
            },
            "output_schema": {
                "type": "object",
                "title": "结构化输出 JSON Schema (可选)",
                "x_advanced": True,
            },
            "temperature": {"type": "number", "title": "覆盖温度 (留空继承环境)", "x_advanced": True},
            "max_tokens": {"type": "integer", "title": "覆盖单次最大输出 Token", "x_advanced": True},
            "fail_on_max_turns": {
                "type": "boolean",
                "title": "超最大轮数未收敛时判失败",
                "x_advanced": True,
                "default": True,
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        root_dir = _resolve_root_dir(ctx)
        reg = getattr(ctx, "registry", None) or get_default_registry(auto_discover=True, root_dir=root_dir)
        vars_map = getattr(ctx, "vars", None)
        project_id = str((vars_map or {}).get("project_id") or "") if isinstance(vars_map, dict) else ""

        hctx = _resolve_context_input(params.get("context"), ctx)
        user_p = str(params.get("prompt") or "").strip()
        if user_p:
            # 断点续跑时若最近一条 user 消息与本次 prompt 相同，避免重复追加
            last_user = next(
                (str(m.get("content") or "").strip() for m in reversed(hctx.get("messages") or []) if isinstance(m, dict) and m.get("role") == "user"),
                "",
            )
            resuming_ckpt = bool(isinstance(hctx.get("meta"), dict) and hctx["meta"].get("checkpoint_turn"))
            if not (resuming_ckpt and last_user == user_p):
                hctx["messages"].append({"role": "user", "content": user_p})

        owner_nid = str(getattr(ctx, "current_node_id", "") or "")
        rt = AgentRuntime(
            ctx=ctx,
            reg=reg,
            root_dir=root_dir,
            project_id=project_id,
            hctx=hctx,
            params=params,
            owner_node_id=owner_nid,
        )
        return _run_with_scoped_system(hctx, ctx, params, "agent", rt.run)


# ───────────────────────── 2. harness.model（单步模型推理 / 自建 Loop 积木） ─────────────────────────

class HarnessModelStep(StepPlugin):
    action = "harness.model"
    label = "模型推理 (Model)"
    group = "Agent Harness"
    lane = "agent"
    color = "#6d28d9"
    ports = ["out"]
    top_ports = ["cap", "hook"]
    description = (
        "单步模型推理：默认继承环境模型配置，既可直接用于单次问答/评审/异构模型接力，"
        "也可放进 control.while 中自建白盒 Loop（开启执行工具后自动跑完本轮工具并触发 hook 审批）"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "prompt": {
                "type": "string",
                "title": "本轮 Prompt (可选，留空沿用上游上下文)",
                "x_widget": "textarea",
                "default": "",
            },
            "system_prompt": {
                "type": "string",
                "title": "System 规则（留空继承环境）",
                "x_widget": "textarea",
                "default": "",
            },
            "execute_tools": {
                "type": "boolean",
                "title": "自动执行本轮模型调用的工具 (并触发 hook 审批)",
                "default": True,
            },
            # ── 高级 / 覆盖环境配置 ──
            "provider": {
                "type": "string",
                "title": "覆盖模型提供商 (留空继承环境)",
                "enum": ["", "openai", "openai_compatible", "openai_siwc", "anthropic", "gemini", "mock"],
                "x_advanced": True,
                "default": "",
            },
            "model": {
                "type": "string",
                "title": "覆盖模型名称 (留空继承环境)",
                "x_advanced": True,
                "default": "",
            },
            "context": {
                "type": ["string", "object"],
                "title": "上游上下文变量（留空自动继承）",
                "x_advanced": True,
                "default": "",
            },
            "output_schema": {
                "type": "object",
                "title": "结构化输出 JSON Schema (可选)",
                "x_advanced": True,
            },
            "temperature": {"type": "number", "title": "覆盖温度 (留空继承环境)", "x_advanced": True},
            "max_tokens": {"type": "integer", "title": "覆盖单次最大输出 Token", "x_advanced": True},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        root_dir = _resolve_root_dir(ctx)
        reg = getattr(ctx, "registry", None) or get_default_registry(auto_discover=True, root_dir=root_dir)
        vars_map = getattr(ctx, "vars", None)
        project_id = str((vars_map or {}).get("project_id") or "") if isinstance(vars_map, dict) else ""

        hctx = _resolve_context_input(params.get("context"), ctx)
        user_p = str(params.get("prompt") or "").strip()
        if user_p:
            hctx["messages"].append({"role": "user", "content": user_p})

        owner_nid = str(getattr(ctx, "current_node_id", "") or "")
        rt = AgentRuntime(
            ctx=ctx,
            reg=reg,
            root_dir=root_dir,
            project_id=project_id,
            hctx=hctx,
            params=params,
            owner_node_id=owner_nid,
        )
        return _run_with_scoped_system(hctx, ctx, params, "model", rt.run_single_model_turn)


# ───────────────────────── 3. harness.context（独立上下文/记忆盒） ─────────────────────────

class HarnessContextStep(StepPlugin):
    action = "harness.context"
    label = "上下文"
    group = "Agent Harness"
    lane = "agent"
    color = "#7c3aed"
    ports = ["out"]
    top_ports = ["cap", "hook"]
    description = (
        "会话记忆与窗口治理盒：通常放在 Agent/Model 上游，用于创建/恢复会话并向下游注入上下文与共享能力/钩子；"
        "按 session_id 读写独立会话 JSON、支持安全压缩与清空历史；运行后最终会话状态会从落盘会话刷新显示"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "session_id": {
                "type": "string",
                "title": "会话 ID (可选，填写后自动读写 .harness/sessions/ 独立 JSON)",
                "default": "",
            },
            "parent_session_id": {
                "type": "string",
                "title": "父会话 ID (可选，子流程挂载到根会话下显示为树形子会话)",
                "default": "",
                "x_advanced": True,
            },
            "role_label": {
                "type": "string",
                "title": "子会话角色名称 (可选，如「只读复核官」)",
                "default": "",
                "x_advanced": True,
            },
            "persist": {
                "type": "boolean",
                "title": "自动保存为会话记录（未填写 session_id 时每次运行创建新会话）",
                "default": False,
                "x_advanced": True,
            },
            "readonly": {
                "type": "boolean",
                "title": "只读分叉（加载已有会话到内存副本，下游运行不覆写原会话文件）",
                "default": False,
                "x_advanced": True,
            },
            "compact": {
                "type": "boolean",
                "title": "立即执行安全压缩（推荐直接连顶部 hook 挂压缩节点）",
                "default": False,
                "x_advanced": True,
            },
            "compact_strategy": {
                "type": "string",
                "title": "压缩策略 (留空继承环境)",
                "enum": ["", "rule", "llm"],
                "x_visible_when": {"compact": True},
                "x_advanced": True,
                "default": "",
            },
            "keep_recent": {
                "type": "integer",
                "title": "保留最近消息条数 (留空继承环境)",
                "x_visible_when": {"compact": True},
                "x_advanced": True,
            },
            # ── 高级 ──
            "context": {
                "type": ["string", "object"],
                "title": "上游上下文变量（留空自动继承）",
                "x_advanced": True,
                "default": "",
            },
            "reset_messages": {
                "type": "boolean",
                "title": "清空历史消息",
                "x_advanced": True,
                "default": False,
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        root_dir = _resolve_root_dir(ctx)
        reg = getattr(ctx, "registry", None) or get_default_registry(auto_discover=True, root_dir=root_dir)
        vars_map = getattr(ctx, "vars", None)
        project_id = str((vars_map or {}).get("project_id") or "") if isinstance(vars_map, dict) else ""

        storage_dir = resolve_harness_storage_dir(root_dir, project_id)
        req_sid = str(params.get("session_id") or "").strip()
        is_readonly = bool(params.get("readonly", False))
        should_persist = (not is_readonly) and (bool(params.get("persist")) or bool(req_sid))
        raw_ctx_arg = params.get("context")
        loaded_from_disk = False

        if not raw_ctx_arg and req_sid:
            disk_ctx = load_session_context(req_sid, storage_dir)
            if disk_ctx is not None:
                hctx = disk_ctx
                loaded_from_disk = True
            else:
                hctx = normalize_context(None)
                hctx["session_id"] = req_sid
        else:
            # persist=true 且未指定 session_id / 显式 context 时始终创建一个全新会话，
            # 避免多 Flow/子流程连续执行时误继承上一步残留的上下文
            if should_persist and not req_sid and not raw_ctx_arg:
                hctx = normalize_context(None)
            else:
                hctx = _resolve_context_input(raw_ctx_arg, ctx)
                # 显式 persist=false 且未指定 session_id / context 时，禁止静默劫持上游已持久化会话
                if (
                    not should_persist
                    and not is_readonly
                    and not req_sid
                    and not raw_ctx_arg
                    and isinstance(hctx.get("meta"), dict)
                    and hctx["meta"].get("persisted")
                ):
                    hctx = normalize_context(None)
            if req_sid:
                hctx["session_id"] = req_sid

        if bool(params.get("reset_messages")):
            hctx["messages"] = []
            meta = hctx.setdefault("meta", {})
            meta["turns"] = 0
            meta["compactions"] = 0
            meta["usage"] = {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cached_tokens": 0}

        flow_id = str((vars_map or {}).get("flow_id") or "") if isinstance(vars_map, dict) else ""
        if flow_id:
            hctx.setdefault("meta", {})["flow_id"] = flow_id
        parent_sid = str(params.get("parent_session_id") or "").strip()
        if parent_sid and parent_sid != hctx.get("session_id"):
            hctx.setdefault("meta", {})["parent_session_id"] = parent_sid
        role_label = str(params.get("role_label") or "").strip()
        if role_label:
            hctx.setdefault("meta", {})["role_label"] = role_label

        # Context 仅负责会话记忆读写、窗口压缩与共享能力绑定；角色规则与任务输入统一归属下游 Agent / Model

        # 绑定挂在 harness.context 顶部的公共能力/钩子，供下游 Agent / Model 继承
        owner_nid = str(getattr(ctx, "current_node_id", "") or "")
        graph = getattr(ctx, "graph", {}) if ctx is not None else {}
        if owner_nid and isinstance(graph, dict) and graph.get("nodes"):
            cap_rt = CapabilityGraphRuntime(
                ctx=ctx, reg=reg, root_dir=root_dir, project_id=project_id, hctx=hctx
            )
            cap_rt.bind_from_context_and_graph(owner_nid, graph)

        compact_info: dict[str, Any] | None = None
        if bool(params.get("compact")):
            cmp_params = dict(params)
            eff_provider = str(params.get("compact_provider") or _env_var(ctx, "context_compact_provider", "") or "").strip()
            eff_model = str(params.get("compact_model") or _env_var(ctx, "context_compact_model", "") or "").strip()
            if eff_provider:
                cmp_params["provider"] = eff_provider
            if eff_model:
                cmp_params["model"] = eff_model
            sum_cfg = resolve_llm_config(ctx, cmp_params, role="summary")
            eff_strategy = str(
                params.get("compact_strategy") or _env_var(ctx, "context_compact_strategy", "rule") or "rule"
            ).strip().lower()
            eff_keep = max(1, int(params.get("keep_recent") or _env_var(ctx, "context_keep_recent", 6) or 6))
            compact_info = compact_context_in_place(
                hctx,
                keep_recent=eff_keep,
                strategy=eff_strategy,
                summary_provider=sum_cfg["provider"],
                summary_model=sum_cfg["model"],
                api_key=sum_cfg["api_key"],
                base_url=sum_cfg["base_url"],
                force=True,
            )

        session_file = ""
        if is_readonly:
            hctx.setdefault("meta", {})["readonly"] = True
            hctx["meta"]["persisted"] = False
        elif should_persist:
            hctx.setdefault("meta", {})["readonly"] = False
            hctx["meta"]["persisted"] = True
            session_file = str(save_session_context(hctx, storage_dir))
        else:
            hctx.setdefault("meta", {})["persisted"] = False

        hctx["meta"]["estimated_tokens"] = estimate_context_tokens(hctx)
        dur = int((time.monotonic() - t0) * 1000)
        actual: dict[str, Any] = {
            "session_id": hctx["session_id"],
            "context": hctx,
            "messages_count": len(hctx["messages"]),
            "tools_count": len(hctx["capabilities"].get("active_tools") or []),
            "estimated_tokens": hctx["meta"]["estimated_tokens"],
            "loaded_from_disk": loaded_from_disk,
            "session_file": session_file,
        }
        if compact_info is not None:
            actual["compaction"] = compact_info
        compactions_cnt = int(hctx["meta"].get("compactions") or 0)
        est_tok = int(hctx["meta"]["estimated_tokens"] or 0)
        ctx_badges = [
            sdk_badge("消息", f"{len(hctx['messages'])}条"),
            sdk_badge("Tokens", f"~{_fmt_tok(est_tok)}"),
        ]
        if compactions_cnt > 0:
            ctx_badges.append(sdk_badge("压缩", f"{compactions_cnt}次", tone="warn"))
        return StepResult(
            ok=True,
            duration_ms=dur,
            next_port="out",
            actual=actual,
            output_var=hctx,
            meta={"badges": ctx_badges},
            views=[
                kv_view(
                    {
                        "session_id": hctx["session_id"],
                        "messages": len(hctx["messages"]),
                        "estimated_tokens": est_tok,
                        "compactions": compactions_cnt,
                        "persisted": bool(should_persist),
                    },
                    title="会话上下文摘要",
                )
            ],
        )


# ───────────────────────── 4. harness.kit（能力包 / 渐进式入口卡） ─────────────────────────

class HarnessKitStep(StepPlugin):
    action = "harness.kit"
    label = "能力包 (Kit)"
    group = "Agent Harness"
    lane = "agent"
    color = "#0ea5e9"
    ports = ["out"]
    top_ports = ["cap"]
    description = (
        "渐进式能力包入口卡：放在独立子 Flow 或直接挂在 Agent 顶部，用并联/串联组织大量工具、Skills 与 MCP；"
        "启动时仅暴露一句话目录，模型调用 harness_open(id) 后动态解锁下游"
    )

    params_schema = {
        "type": "object",
        "required": ["name"],
        "properties": {
            "name": {
                "type": "string",
                "title": "能力包名称 / ID",
                "description": "例如 coding_kit、qa_kit",
            },
            "description": {
                "type": "string",
                "title": "一句话简介（供模型决定是否展开）",
                "default": "",
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        return StepResult(
            ok=True,
            next_port="out",
            actual={"kit": str(params.get("name") or ""), "description": str(params.get("description") or "")},
        )


class HarnessCompactStep(StepPlugin):
    action = "harness.compact"
    label = "上下文压缩"
    group = "Agent Harness"
    lane = "agent"
    color = "#0891b2"
    ports = ["out"]
    description = (
        "可插拔的上下文压缩节点（默认 strategy=auto，按连线自动决定策略）："
        "串主干（ctx -> compact -> agent）或挂 harness.context 的 `hook` 口自动走零成本 `rule`；"
        "挂 harness.agent / harness.model 的 `hook` 口自动走 `hybrid`（先折叠大输出，超阈值再调该节点模型摘要）。"
        "如需强制指定策略，可在「高级配置」里覆写。"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "max_tokens_threshold": {
                "type": "integer",
                "title": "触发压缩 Token 阈值（force=true 时忽略）",
                "default": 16000,
                "minimum": 0,
            },
            "max_messages": {
                "type": "integer",
                "title": "触发压缩消息条数阈值",
                "default": 40,
                "minimum": 0,
            },
            "keep_recent": {
                "type": "integer",
                "title": "保留最近消息条数（原子 Turn 保护）",
                "default": 6,
                "minimum": 1,
            },
            "force": {
                "type": "boolean",
                "title": "强制立即压缩（忽略阈值检查）",
                "default": False,
            },
            "summary_prompt": {
                "type": "string",
                "title": "自定义摘要提示词（hybrid / llm 生效，留空用默认）",
                "x_widget": "textarea",
                "default": "",
            },
            "strategy": {
                "type": "string",
                "title": "覆写压缩策略（默认 auto 按连线自动选择）",
                "enum": ["auto", "rule", "hybrid", "llm"],
                "x_advanced": True,
                "default": "auto",
            },
            "provider": {
                "type": "string",
                "title": "摘要模型厂商（留空继承环境 compact_provider / 主模型）",
                "enum": ["", "openai", "openai_compatible", "openai_siwc", "anthropic", "gemini"],
                "x_advanced": True,
                "default": "",
            },
            "model": {
                "type": "string",
                "title": "摘要模型名称（留空继承环境 compact_model / 主模型）",
                "x_advanced": True,
                "default": "",
            },
            "context": {
                "type": ["string", "object"],
                "title": "上游上下文（挂 hook 口时自动接管 hook_context）",
                "x_advanced": True,
                "default": "",
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        vars_map = getattr(ctx, "vars", None) if ctx is not None else None
        vmap = vars_map if isinstance(vars_map, dict) else {}
        is_hook_mode = isinstance(vmap.get("hook_context"), dict) and not params.get("context")

        if is_hook_mode:
            hctx = vmap["hook_context"]
        else:
            hctx = _resolve_context_input(params.get("context"), ctx)

        raw_strategy = str(params.get("strategy") or "auto").strip().lower()
        owner_action = str(vmap.get("hook_owner_action") or "").strip().lower()
        if raw_strategy in ("rule", "hybrid", "llm"):
            strategy = raw_strategy
        elif is_hook_mode and owner_action in ("harness.agent", "harness.model"):
            strategy = "hybrid"
        else:
            strategy = "rule"
        max_tokens_threshold = max(0, int(params.get("max_tokens_threshold") if params.get("max_tokens_threshold") is not None else (_env_var(ctx, "context_auto_compact_tokens", 16000) or 16000)))
        max_messages = max(0, int(params.get("max_messages") if params.get("max_messages") is not None else 40))
        keep_recent = max(1, int(params.get("keep_recent") if params.get("keep_recent") is not None else (_env_var(ctx, "context_keep_recent", 6) or 6)))
        force = bool(params.get("force", False))
        summary_prompt = str(params.get("summary_prompt") or "").strip()

        sum_cfg: dict[str, Any] = {"provider": "openai", "model": "", "api_key": "", "base_url": ""}
        if strategy in ("llm", "hybrid"):
            cmp_params = dict(params)
            eff_provider = str(params.get("provider") or _env_var(ctx, "context_compact_provider", "") or "").strip()
            eff_model = str(params.get("model") or _env_var(ctx, "context_compact_model", "") or "").strip()
            if eff_provider:
                cmp_params["provider"] = eff_provider
            if eff_model:
                cmp_params["model"] = eff_model
            sum_cfg = resolve_llm_config(ctx, cmp_params, role="summary")

        cmp_res = compact_context_in_place(
            hctx,
            max_tokens_threshold=max_tokens_threshold,
            max_messages=max_messages,
            keep_recent=keep_recent,
            strategy=strategy,
            summary_prompt=summary_prompt,
            summary_provider=sum_cfg["provider"],
            summary_model=sum_cfg["model"],
            api_key=sum_cfg["api_key"],
            base_url=sum_cfg["base_url"],
            force=force,
        )
        if cmp_res["compacted"] and isinstance(vars_map, dict) and isinstance(vars_map.get("_fs_read_cache"), dict):
            vars_map["_fs_read_cache"].clear()

        saved_tokens = max(0, int(cmp_res.get("before_tokens", 0)) - int(cmp_res.get("after_tokens", 0)))
        out: dict[str, Any] = {
            **cmp_res,
            "resolved_strategy": strategy,
            "owner_action": owner_action,
            "saved_tokens": saved_tokens,
            "allow": True,
            "session_id": str(hctx.get("session_id") or ""),
            "messages_count": len(hctx.get("messages") or []),
            "estimated_tokens": int((hctx.get("meta") or {}).get("estimated_tokens") or cmp_res.get("after_tokens", 0)),
        }
        if not is_hook_mode:
            out["context"] = hctx
        kv_items = [
            {"label": "是否触发压缩", "value": "是" if cmp_res["compacted"] else "否", "tone": "emerald" if cmp_res["compacted"] else "default"},
            {"label": "实际策略", "value": str(cmp_res.get("strategy_used") or "none")},
            {"label": "压缩前 Token", "value": cmp_res.get("before_tokens", 0)},
            {"label": "压缩后 Token", "value": cmp_res.get("after_tokens", 0)},
            {"label": "节省 Token", "value": saved_tokens, "tone": "emerald" if saved_tokens > 0 else "default"},
            {"label": "折叠消息数", "value": cmp_res.get("dropped_messages", 0)},
        ]
        return StepResult(
            ok=True,
            actual=out,
            output_var=out,
            metrics={
                "before_tokens": cmp_res.get("before_tokens", 0),
                "after_tokens": cmp_res.get("after_tokens", 0),
                "saved_tokens": saved_tokens,
                "dropped_messages": cmp_res.get("dropped_messages", 0),
            },
            views=[{"schema_version": 1, "kind": "kv", "title": "上下文压缩结果", "data": {"items": kv_items}}],
            next_port="out",
        )


# ───────────────────────── 内部资产卡（通过「MCP / Skills」菜单点选生成） ─────────────────────────

class HarnessSkillStep(StepPlugin):
    action = "harness.skill"
    label = "Skill"
    group = "Agent Harness"
    lane = "agent"
    color = "#8b5cf6"
    ports = ["out"]
    hidden_in_palette = True
    description = "通过「MCP / Skills」菜单生成的 Skill 卡片：连到 Agent / Context / Kit 上按需加载"

    params_schema = {
        "type": "object",
        "required": ["name"],
        "properties": {
            "name": {
                "type": "string",
                "title": "Skill 名称",
                "x_widget": "skill_select",
            },
            "progressive": {
                "type": "boolean",
                "title": "渐进式按需加载",
                "default": True,
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        return StepResult(ok=True, next_port="out", actual={"skill": str(params.get("name") or "")})


class HarnessMcpStep(StepPlugin):
    action = "harness.mcp"
    label = "MCP 工具"
    group = "Agent Harness"
    lane = "agent"
    color = "#10b981"
    ports = ["out"]
    hidden_in_palette = True
    description = "通过「MCP / Skills」菜单生成的 MCP 工具卡片：连到 Agent / Context / Kit 上直接暴露给模型"

    params_schema = {
        "type": "object",
        "properties": {
            "tool": {
                "type": "string",
                "title": "MCP 工具名称",
                "x_widget": "mcp_tool_select",
                "default": "",
            },
            "include_all": {
                "type": "boolean",
                "title": "挂载全部已注册 MCP 工具",
                "x_advanced": True,
                "default": False,
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        return StepResult(
            ok=True,
            next_port="out",
            actual={"tool": str(params.get("tool") or ""), "include_all": bool(params.get("include_all"))},
        )


# ───────────────────────── 5. harness.memory（跨会话长期记忆节点 / 能力卡） ─────────────────────────

class HarnessMemoryStep(StepPlugin):
    action = "harness.memory"
    label = "长期记忆 (Memory)"
    group = "Agent Harness"
    lane = "agent"
    color = "#0f766e"
    ports = ["out"]
    top_ports = ["hook"]
    description = (
        "跨会话长期记忆节点：落盘在项目 .harness/memory.sqlite3，支持按关键词/标签检索（recall）、"
        "写入/覆盖（store）、列举（list）与删除（delete）。既可横向放进流程（自动注入上下文），"
        "也可挂到 Agent 顶部「能力」口让模型自主读写记忆"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "title": "操作模式",
                "enum": ["recall", "store", "list", "delete"],
                "default": "recall",
            },
            "namespace": {
                "type": "string",
                "title": "命名空间（如 default / project_rules / user_prefs，* 表示全部）",
                "default": "default",
            },
            "query": {
                "type": "string",
                "title": "检索关键词（recall 模式）",
                "x_visible_when": {"mode": "recall"},
                "default": "",
            },
            "content": {
                "type": "string",
                "title": "记忆内容（store 模式，支持 {{var}}）",
                "x_widget": "textarea",
                "x_visible_when": {"mode": "store"},
                "default": "",
            },
            "key": {
                "type": "string",
                "title": "唯一键 / 记忆 ID（store 时同 key 覆盖，delete 时支持按 key 或 mem_xxx ID 删除）",
                "default": "",
            },
            "tags": {
                "type": "string",
                "title": "标签（逗号分隔，用于归类或过滤）",
                "default": "",
            },
            "top_k": {
                "type": "integer",
                "title": "最多返回条数",
                "default": 5,
                "minimum": 1,
                "maximum": 50,
                "x_advanced": True,
            },
            "inject_to_context": {
                "type": "boolean",
                "title": "recall 命中后自动注入上游上下文（供下游 Agent 继承）",
                "default": True,
                "x_advanced": True,
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        root_dir = _resolve_root_dir(ctx)
        vars_map = getattr(ctx, "vars", None)
        project_id = str((vars_map or {}).get("project_id") or "") if isinstance(vars_map, dict) else ""
        storage_dir = resolve_harness_storage_dir(root_dir, project_id)
        store = HarnessMemoryStore(storage_dir / "memory.sqlite3")

        mode = str(params.get("mode") or "recall").strip().lower()
        namespace = str(params.get("namespace") or "default").strip() or "default"
        tags = params.get("tags")

        try:
            if mode == "store":
                write_content = str(params.get("content") or "")
                write_key = str(params.get("key") or "")
                write_tags = tags
                write_imp = float(params.get("importance") or 1.0)
                dedup_th = float(params.get("dedup_threshold") or 0.0)

                # 若当前 harness.memory 节点自身的 `hook` 端口挂载了写入策略节点，先执行策略过滤/提炼
                cur_nid = str(getattr(ctx, "current_node_id", "") or "")
                plan_graph = getattr(ctx, "graph", None) if ctx is not None else None
                if not (isinstance(plan_graph, dict) and plan_graph.get("nodes")) and isinstance(vars_map, dict):
                    plan_graph = vars_map.get("_current_plan") or vars_map.get("_harness_plan_graph")
                if cur_nid and isinstance(plan_graph, dict) and plan_graph.get("nodes"):
                    from .hooks import execute_hook_chain, resolve_hook_spec
                    raw_nodes = plan_graph.get("nodes")
                    if isinstance(raw_nodes, dict):
                        node_map = {str(k): v for k, v in raw_nodes.items() if isinstance(v, dict)}
                        p_edges = list(plan_graph.get("edges") or [])
                    else:
                        from wirek.core.engine import normalize_graph
                        p_nodes, p_edges = normalize_graph(plan_graph)
                        node_map = {str(n.get("id") or ""): n for n in p_nodes if isinstance(n, dict)}
                    hook_chain = []
                    for ed in p_edges:
                        if not isinstance(ed, dict):
                            continue
                        if str(ed.get("from") or "") == cur_nid and str(ed.get("port") or "") == "hook":
                            tid = str(ed.get("to") or "")
                            tnd = node_map.get(tid)
                            if tnd:
                                spec = resolve_hook_spec(tnd, ed)
                                hook_chain.append({
                                    "node_id": tid,
                                    "action": str(tnd.get("action") or ""),
                                    "params": spec["params"],
                                    "event": "before_memory_write",
                                    "match_tools": [],
                                })
                    if hook_chain:
                        reg = getattr(ctx, "registry", None) or get_default_registry(auto_discover=True, root_dir=root_dir)
                        allowed, reason, patch = execute_hook_chain(
                            hook_chain,
                            "before_memory_write",
                            {
                                "hook_event": "before_memory_write",
                                "hook_memory_namespace": namespace,
                                "hook_memory_content": write_content,
                                "hook_memory_key": write_key,
                                "hook_memory_tags": write_tags,
                                "hook_memory_importance": write_imp,
                                "memory_namespace": namespace,
                                "memory_content": write_content,
                                "memory_key": write_key,
                                "memory_tags": write_tags,
                                "memory_importance": write_imp,
                            },
                            ctx=ctx,
                            reg=reg,
                            root_dir=root_dir,
                            project_id=project_id,
                            emit_progress=lambda *_a, **_kw: None,
                        )
                        if not allowed:
                            dur = int((time.monotonic() - t0) * 1000)
                            skip_out = {
                                "stored": False,
                                "skipped_by_policy": True,
                                "reason": reason or "rejected_by_memory_policy",
                                "namespace": namespace,
                            }
                            return StepResult(
                                ok=True,
                                duration_ms=dur,
                                next_port="out",
                                actual=skip_out,
                                output_var=skip_out,
                                meta={"badges": [sdk_badge("记忆", "策略跳过", tone="warn")]},
                                views=[kv_view(skip_out, title="记忆写入已被策略跳过")],
                            )
                        if isinstance(patch, dict):
                            if "content" in patch and str(patch["content"]).strip():
                                write_content = str(patch["content"]).strip()
                            if "key" in patch:
                                write_key = str(patch["key"] or "")
                            if "tags" in patch:
                                write_tags = patch["tags"]
                            if "importance" in patch:
                                write_imp = float(patch["importance"])

                item = store.store(
                    write_content,
                    namespace=namespace,
                    key=write_key,
                    tags=write_tags,
                    importance=write_imp,
                    dedup_threshold=dedup_th,
                )
                dur = int((time.monotonic() - t0) * 1000)
                st_label = "已合并" if item.get("deduped") else ("已更新" if item.get("updated") else "已写入")
                return StepResult(
                    ok=True,
                    duration_ms=dur,
                    next_port="out",
                    actual=item,
                    output_var=item,
                    meta={"badges": [sdk_badge("记忆", st_label, tone="ok")]},
                    views=[
                        kv_view(
                            {
                                "key": item["key"] or item["id"],
                                "tags": ", ".join(item["tags"]) or "-",
                                "status": st_label,
                                "content": item["content"],
                            },
                            title=f"长期记忆（{st_label}）",
                        )
                    ],
                )

            if mode == "delete":
                deleted = store.delete(
                    mem_id=str(params.get("mem_id") or ""),
                    key=str(params.get("key") or ""),
                    namespace=namespace,
                )
                dur = int((time.monotonic() - t0) * 1000)
                out = {"deleted": deleted, "namespace": namespace}
                return StepResult(
                    ok=True,
                    duration_ms=dur,
                    next_port="out",
                    actual=out,
                    output_var=out,
                    meta={"badges": [sdk_badge("记忆", "已删除" if deleted else "未找到", tone="ok" if deleted else "neutral")]},
                    views=[kv_view(out, title="删除长期记忆")],
                )

            if mode == "list":
                items = store.list_items(
                    namespace=namespace,
                    tags=tags,
                    limit=int(params.get("top_k") or 20),
                )
                dur = int((time.monotonic() - t0) * 1000)
                out = {"namespace": namespace, "count": len(items), "items": items}
                rows = [
                    {
                        "id": it["id"],
                        "key": it["key"] or "-",
                        "tags": ", ".join(it["tags"]),
                        "content": it["content"],
                        "hits": it["hit_count"],
                    }
                    for it in items
                ]
                return StepResult(
                    ok=True,
                    duration_ms=dur,
                    next_port="out",
                    actual=out,
                    output_var=items,
                    meta={"badges": [sdk_badge("记忆", f"{len(items)}条")]},
                    views=[table_view(rows, title=f"长期记忆列表 ({len(items)})")],
                )

            if mode != "recall":
                dur = int((time.monotonic() - t0) * 1000)
                return StepResult(
                    ok=False,
                    duration_ms=dur,
                    next_port="out",
                    error=f"不支持的记忆操作模式: {mode!r}（仅支持 recall / store / list / delete）",
                )

            query = str(params.get("query") or "").strip()
            top_k = max(1, int(params.get("top_k") or 5))
            items = store.recall(query=query, namespace=namespace, tags=tags, top_k=top_k)
            formatted = format_memories_for_context(items, namespace=namespace)

            # 若上游存在 harness.context 且开启 inject_to_context，则注入并透传上下文
            inject = bool(params.get("inject_to_context", True))
            injected = False
            hctx: dict[str, Any] | None = None
            raw_ctx_arg = params.get("context")
            has_upstream_ctx = bool(raw_ctx_arg) or (
                isinstance(vars_map, dict) and looks_like_context(vars_map.get("last"))
            )
            if inject and has_upstream_ctx:
                hctx = _resolve_context_input(raw_ctx_arg, ctx)
                if formatted:
                    append_system_block(hctx, formatted, source="harness:memory", cache=True)
                    injected = True

            dur = int((time.monotonic() - t0) * 1000)
            actual: dict[str, Any] = {
                "namespace": namespace,
                "query": query,
                "count": len(items),
                "items": items,
                "formatted": formatted,
                "injected_to_context": injected,
            }
            if hctx is not None:
                actual["context"] = hctx

            rows = [
                {
                    "key": it["key"] or it["id"],
                    "score": it.get("score", it["importance"]),
                    "tags": ", ".join(it["tags"]),
                    "content": it["content"],
                }
                for it in items
            ]
            return StepResult(
                ok=True,
                duration_ms=dur,
                next_port="out",
                actual=actual,
                output_var=hctx if hctx is not None else items,
                meta={"badges": [sdk_badge("命中", f"{len(items)}条", tone="ok" if items else "neutral")]},
                views=[table_view(rows, title=f"命中长期记忆 ({len(items)})")],
            )
        except Exception as exc:
            dur = int((time.monotonic() - t0) * 1000)
            return StepResult(ok=False, duration_ms=dur, next_port="out", error=str(exc))


class HarnessMemoryPolicyStep(StepPlugin):
    action = "harness.memory_policy"
    label = "记忆写入策略"
    group = "Agent Harness"
    lane = "agent"
    color = "#0d9488"
    ports = ["out"]
    description = (
        "挂在「长期记忆 (harness.memory)」顶部 hook 口的写入策略节点："
        "自动过滤低价值短句/寒暄噪音、规范化文本并补充标签，也可选调轻量模型提炼为可复用结论后再落盘"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "strategy": {
                "type": "string",
                "title": "清洗策略",
                "enum": ["rule", "llm"],
                "default": "rule",
            },
            "min_chars": {
                "type": "integer",
                "title": "最短保留字数（低于此长度跳过写入）",
                "default": 12,
                "minimum": 0,
            },
            "drop_patterns": {
                "type": "string",
                "title": "噪音拦截词（逗号分隔，命中则跳过写入）",
                "default": "好的,收到,谢谢,明白,ok,thanks,哈哈",
            },
            "auto_tags": {
                "type": "string",
                "title": "自动补充标签（逗号分隔，可选）",
                "default": "",
            },
            "max_chars": {
                "type": "integer",
                "title": "单条记忆最大字符数",
                "default": 800,
                "minimum": 50,
                "x_advanced": True,
            },
            "distill_prompt": {
                "type": "string",
                "title": "模型提炼提示词（strategy=llm 时生效）",
                "default": "请将下面内容提炼为 1~2 句简洁、可跨会话复用的事实或规则；若纯属寒暄无复用价值请只回复 SKIP：",
                "x_advanced": True,
            },
            "provider": {
                "type": "string",
                "title": "提炼模型 Provider（留空继承环境）",
                "default": "",
                "x_advanced": True,
            },
            "model": {
                "type": "string",
                "title": "提炼模型名称（留空继承环境）",
                "default": "",
                "x_advanced": True,
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        vars_map = getattr(ctx, "vars", None) if ctx is not None else None
        raw_content = str(
            (vars_map.get("hook_memory_content") if isinstance(vars_map, dict) else "")
            or (vars_map.get("memory_content") if isinstance(vars_map, dict) else "")
            or params.get("content")
            or ""
        ).strip()
        raw_tags = (
            vars_map.get("hook_memory_tags")
            if isinstance(vars_map, dict) and vars_map.get("hook_memory_tags") is not None
            else (vars_map.get("memory_tags") if isinstance(vars_map, dict) else None)
        )
        if isinstance(raw_tags, str):
            tag_list = [t.strip() for t in raw_tags.split(",") if t.strip()]
        elif isinstance(raw_tags, (list, tuple, set)):
            tag_list = [str(t).strip() for t in raw_tags if str(t).strip()]
        else:
            tag_list = []

        # 规范化空白
        cleaned = " ".join(raw_content.split())
        min_chars = max(0, int(params.get("min_chars") if params.get("min_chars") is not None else 12))
        max_chars = max(50, int(params.get("max_chars") or 800))
        drop_raw = str(params.get("drop_patterns") if params.get("drop_patterns") is not None else "好的,收到,谢谢,明白,ok,thanks,哈哈")
        drop_terms = [x.strip().lower() for x in drop_raw.replace("，", ",").split(",") if x.strip()]

        if not cleaned or len(cleaned) < min_chars:
            reason = f"内容过短（{len(cleaned)} < {min_chars} 字），跳过写入"
            out = {"action": "reject", "reason": reason}
            return StepResult(
                ok=True,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="out",
                actual=out,
                output_var=out,
                meta={"badges": [sdk_badge("策略", "已过滤", tone="warn")]},
                views=[kv_view(out, title="记忆写入策略（拦截）")],
            )

        low = cleaned.lower()
        for term in drop_terms:
            if low == term or (len(cleaned) <= 24 and term in low):
                reason = f"命中噪音拦截词「{term}」，跳过写入"
                out = {"action": "reject", "reason": reason}
                return StepResult(
                    ok=True,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    next_port="out",
                    actual=out,
                    output_var=out,
                    meta={"badges": [sdk_badge("策略", "已过滤", tone="warn")]},
                    views=[kv_view(out, title="记忆写入策略（拦截）")],
                )

        strategy = str(params.get("strategy") or "rule").strip().lower()
        distilled = False
        if strategy == "llm":
            try:
                from .providers import call_provider
                from .state import empty_context

                cfg = resolve_llm_config(ctx, params, role="summary")
                if cfg.get("api_key") or cfg.get("provider") in ("ollama", "mock"):
                    prompt_prefix = str(
                        params.get("distill_prompt")
                        or "请将下面内容提炼为 1~2 句简洁、可跨会话复用的事实或规则；若纯属寒暄无复用价值请只回复 SKIP："
                    ).strip()
                    tmp_ctx = empty_context("你是长期记忆提炼器，只输出精炼结果或 SKIP。")
                    tmp_ctx["messages"].append({"role": "user", "content": f"{prompt_prefix}\n\n{cleaned}"})
                    turn = call_provider(
                        provider=cfg["provider"],
                        model=cfg["model"],
                        hctx=tmp_ctx,
                        tools=[],
                        api_key=cfg["api_key"],
                        base_url=cfg["base_url"],
                        temperature=0.1,
                        max_tokens=256,
                        timeout_s=30.0,
                        stream=False,
                    )
                    cand = str(getattr(turn, "text", "") or "").strip()
                    if cand.upper() == "SKIP":
                        out = {"action": "reject", "reason": "模型判定无长期复用价值 (SKIP)"}
                        return StepResult(
                            ok=True,
                            duration_ms=int((time.monotonic() - t0) * 1000),
                            next_port="out",
                            actual=out,
                            output_var=out,
                            meta={"badges": [sdk_badge("策略", "已过滤", tone="warn")]},
                            views=[kv_view(out, title="记忆写入策略（拦截）")],
                        )
                    if cand:
                        cleaned = cand
                        distilled = True
            except Exception:
                # 模型不可用时优雅降级为 rule 清洗
                pass

        if len(cleaned) > max_chars:
            cleaned = cleaned[:max_chars].rstrip() + "…"

        auto_tags_raw = str(params.get("auto_tags") or "").replace("，", ",")
        for at in (x.strip() for x in auto_tags_raw.split(",") if x.strip()):
            if at not in tag_list:
                tag_list.append(at)

        out_ok = {
            "action": "allow",
            "content": cleaned,
            "tags": tag_list,
            "distilled": distilled,
        }
        badge_val = "已提炼" if distilled else "已放行"
        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out",
            actual=out_ok,
            output_var=out_ok,
            meta={"badges": [sdk_badge("策略", badge_val, tone="ok")]},
            views=[kv_view({"status": badge_val, "tags": ", ".join(tag_list) or "-", "content": cleaned}, title=f"记忆写入策略（{badge_val}）")],
        )
