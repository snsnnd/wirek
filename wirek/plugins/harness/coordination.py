# -*- coding: utf-8 -*-
"""
Harness 协作与长程状态积木（独立于消息历史自动压缩）：
  - `harness.goal`     — 共享目标锚点盒（objective / acceptance_criteria / constraints），多 Agent 与复核节点共用
  - `harness.todo`     — 独立任务清单状态盒（pending / in_progress / done / blocked），压缩不丢失
  - `harness.subagent` — 隔离上下文的轻量只读/受限子 Agent，防止大调研噪音污染主上下文
"""
from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path
from typing import Any

from wirek.core.contracts import StepPlugin, StepResult
from wirek.core.registry import get_default_registry
from wirek.core.utils import default_root_dir

_TODO_LOCK = threading.Lock()
_VALID_TODO_STATUS = frozenset({"pending", "in_progress", "done", "blocked"})
_DEFAULT_READONLY_TOOLS = [
    "fs_list",
    "fs_grep",
    "fs_read",
    "git_history",
    "web_search",
    "web_fetch",
    "harness_read_artifact",
    "harness_search_artifact",
]


def format_goal_markdown(goal: dict[str, Any] | None) -> str:
    if not isinstance(goal, dict) or not str(goal.get("objective") or "").strip():
        return ""
    lines = ["## 当前共享目标 (Goal)", f"**目标**: {str(goal['objective']).strip()}"]
    criteria = goal.get("acceptance_criteria") or []
    if isinstance(criteria, list) and criteria:
        lines.append("**验收标准**:")
        for c in criteria:
            s = str(c).strip()
            if s:
                lines.append(f"- {s}")
    constraints = goal.get("constraints") or []
    if isinstance(constraints, list) and constraints:
        lines.append("**约束边界**:")
        for c in constraints:
            s = str(c).strip()
            if s:
                lines.append(f"- {s}")
    return "\n".join(lines)


def format_todo_markdown(items: list[dict[str, Any]] | None) -> str:
    if not isinstance(items, list) or not items:
        return ""
    icon_map = {"pending": "[ ]", "in_progress": "[~]", "done": "[x]", "blocked": "[!]"}
    lines = ["## 当前任务清单 (Todo，独立于压缩持久化)"]
    for it in items:
        if not isinstance(it, dict):
            continue
        st = str(it.get("status") or "pending")
        mark = icon_map.get(st, "[ ]")
        tid = str(it.get("id") or "")
        title = str(it.get("title") or "").strip()
        owner = f" @{it['owner']}" if it.get("owner") else ""
        note = f" — {it['note']}" if it.get("note") else ""
        lines.append(f"- {mark} `{tid}` {title}{owner}{note}")
    return "\n".join(lines)


def _normalize_todo_items(raw: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw, start=1):
        if isinstance(item, str):
            title = item.strip()
            if title:
                out.append({"id": f"t{idx}", "title": title, "status": "pending", "owner": "", "note": ""})
        elif isinstance(item, dict):
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            status = str(item.get("status") or "pending").strip().lower()
            if status not in _VALID_TODO_STATUS:
                status = "pending"
            tid = str(item.get("id") or f"t{idx}").strip()
            out.append({
                "id": tid,
                "title": title,
                "status": status,
                "owner": str(item.get("owner") or "").strip(),
                "note": str(item.get("note") or "").strip(),
            })
    return out


class HarnessGoalStep(StepPlugin):
    action = "harness.goal"
    label = "设置共享目标"
    group = "Agent Harness"
    lane = "agent"
    color = "#4f46e5"
    ports = ["out"]
    description = (
        "声明独立于对话压缩的共享目标锚点（objective / acceptance_criteria / constraints），"
        "自动注入下游所有 Agent 与二次复核节点的系统提示词（适合单/多 Agent 协作验收）。"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "title": "操作模式", "enum": ["set", "get", "clear"], "default": "set"},
            "objective": {"type": "string", "title": "核心目标"},
            "acceptance_criteria": {
                "type": "array",
                "title": "验收标准列表",
                "items": {"type": "string"},
            },
            "constraints": {
                "type": "array",
                "title": "约束边界列表",
                "items": {"type": "string"},
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        mode = str(params.get("mode") or "set").strip().lower()
        vars_map = getattr(ctx, "vars", None)
        if not isinstance(vars_map, dict):
            return StepResult(ok=False, error="运行上下文缺少 vars 容器", next_port="out")

        if mode == "clear":
            vars_map.pop("_harness_goal", None)
            return StepResult(ok=True, actual={"goal": None}, output_var={"goal": None}, next_port="out")

        if mode == "get":
            cur = vars_map.get("_harness_goal")
            return StepResult(ok=True, actual={"goal": cur}, output_var={"goal": cur}, next_port="out")

        objective = str(params.get("objective") or "").strip()
        if not objective:
            return StepResult(ok=False, error="harness.goal mode=set 需要提供非空 objective", next_port="out")
        goal = {
            "objective": objective,
            "acceptance_criteria": [str(x).strip() for x in (params.get("acceptance_criteria") or []) if str(x).strip()],
            "constraints": [str(x).strip() for x in (params.get("constraints") or []) if str(x).strip()],
            "updated_at": int(time.time() * 1000),
        }
        vars_map["_harness_goal"] = goal
        return StepResult(ok=True, actual=goal, output_var=goal, next_port="out")


class HarnessTodoStep(StepPlugin):
    action = "harness.todo"
    label = "任务清单状态盒"
    group = "Agent Harness"
    lane = "agent"
    color = "#6366f1"
    ports = ["out"]
    description = (
        "独立于上下文压缩的任务清单状态盒（pending / in_progress / done / blocked）。"
        "既可作为画布初始化节点，也可挂到 Agent 顶部 cap 口供单/多 Agent 实时维护进度。"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "title": "操作模式",
                "enum": ["set", "add", "update", "list", "clear"],
                "default": "list",
            },
            "items": {
                "type": "array",
                "title": "完整任务列表（mode=set 用，元素为字符串或 {id,title,status,owner,note}）",
            },
            "id": {"type": "string", "title": "任务 ID（mode=update 用）"},
            "title": {"type": "string", "title": "任务标题（mode=add 或 update 用）"},
            "status": {
                "type": "string",
                "title": "任务状态",
                "enum": ["pending", "in_progress", "done", "blocked"],
            },
            "owner": {"type": "string", "title": "负责人/Agent（可选）"},
            "note": {"type": "string", "title": "备注/结论（可选）"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        mode = str(params.get("mode") or "list").strip().lower()
        vars_map = getattr(ctx, "vars", None)
        if not isinstance(vars_map, dict):
            return StepResult(ok=False, error="运行上下文缺少 vars 容器", next_port="out")

        with _TODO_LOCK:
            cur: list[dict[str, Any]] = list(vars_map.get("_harness_todo") or [])
            if mode == "clear":
                cur = []
                vars_map["_harness_todo"] = cur
            elif mode == "set":
                raw = params.get("items") or []
                cur = _normalize_todo_items(raw if isinstance(raw, list) else [])
                vars_map["_harness_todo"] = cur
            elif mode == "add":
                title = str(params.get("title") or "").strip()
                if not title:
                    return StepResult(ok=False, error="mode=add 需要提供 title", next_port="out")
                status = str(params.get("status") or "pending").strip().lower()
                if status not in _VALID_TODO_STATUS:
                    status = "pending"
                tid = str(params.get("id") or f"t{len(cur) + 1}").strip()
                cur.append({
                    "id": tid,
                    "title": title,
                    "status": status,
                    "owner": str(params.get("owner") or "").strip(),
                    "note": str(params.get("note") or "").strip(),
                })
                vars_map["_harness_todo"] = cur
            elif mode == "update":
                tid = str(params.get("id") or "").strip()
                if not tid:
                    return StepResult(ok=False, error="mode=update 需要提供 id", next_port="out")
                found = next((x for x in cur if str(x.get("id")) == tid), None)
                if found is None:
                    return StepResult(ok=False, error=f"未找到任务 ID: {tid}", next_port="out")
                if params.get("title"):
                    found["title"] = str(params["title"]).strip()
                if params.get("status"):
                    st = str(params["status"]).strip().lower()
                    if st not in _VALID_TODO_STATUS:
                        return StepResult(ok=False, error=f"非法状态: {st}", next_port="out")
                    found["status"] = st
                if params.get("owner") is not None and str(params.get("owner")) != "":
                    found["owner"] = str(params["owner"]).strip()
                if params.get("note") is not None and str(params.get("note")) != "":
                    found["note"] = str(params["note"]).strip()
                vars_map["_harness_todo"] = cur

            counts = {st: sum(1 for x in cur if x.get("status") == st) for st in ("pending", "in_progress", "done", "blocked")}
            out = {"count": len(cur), "summary": counts, "items": [dict(x) for x in cur]}
            return StepResult(ok=True, actual=out, output_var=out, next_port="out")


class HarnessSubagentStep(StepPlugin):
    action = "harness.subagent"
    label = "派生隔离子 Agent"
    group = "Agent Harness"
    lane = "agent"
    color = "#7c3aed"
    ports = ["out", "fail"]
    description = (
        "派生独立空白上下文的子 Agent 执行局部调研或子任务（默认只读工具白名单），"
        "完成后仅把精炼结论返回主 Agent，避免海量搜索结果污染主上下文。"
    )

    params_schema = {
        "type": "object",
        "required": ["prompt"],
        "properties": {
            "prompt": {"type": "string", "title": "子任务指令"},
            "system_prompt": {"type": "string", "title": "子 Agent 系统提示词（可选）"},
            "read_only": {"type": "boolean", "title": "强制只读白名单（默认开启）", "default": True},
            "allowed_tools": {
                "type": "array",
                "title": "自定义允许的工具名列表（可选）",
                "items": {"type": "string"},
            },
            "max_turns": {"type": "integer", "title": "最大轮数", "default": 12},
            "max_tokens": {"type": "integer", "title": "单轮最大输出 Token", "default": 2048},
            "max_tool_output_chars": {"type": "integer", "title": "单条工具输出上限", "default": 10000},
            "provider": {"type": "string", "title": "模型 Provider（可选，默认继承环境）"},
            "model": {"type": "string", "title": "模型名称（可选，默认继承环境）"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        from .runtime import AgentRuntime
        from .state import normalize_context

        prompt = str(params.get("prompt") or "").strip()
        if not prompt:
            return StepResult(ok=False, error="harness.subagent 需要非空 prompt", next_port="fail")

        reg = getattr(ctx, "registry", None) or get_default_registry()
        root_dir = Path(str((getattr(ctx, "vars", None) or {}).get("root_dir") or default_root_dir())).resolve()
        project_id = str((getattr(ctx, "vars", None) or {}).get("project_id") or "")

        read_only = bool(params.get("read_only", True))
        allowed = [str(x).strip() for x in (params.get("allowed_tools") or []) if str(x).strip()]
        if not allowed and read_only:
            allowed = list(_DEFAULT_READONLY_TOOLS)

        sub_sys = str(params.get("system_prompt") or "").strip() or (
            "你是专注局部调研与核查的子 Agent。完成任务后直接输出精炼、有确凿文件路径与行号证据的结论，"
            "不要输出冗长过程。"
        )
        sub_hctx = normalize_context({
            "session_id": f"sub_{uuid.uuid4().hex[:10]}",
            "system": sub_sys,
            "messages": [{"role": "user", "content": prompt}],
            "meta": {"persisted": False, "readonly": read_only},
        })

        # 子 Agent 复用父级挂在当前可用插件上的基础工具（通过临时图节点绑定）
        sub_params = dict(params)
        sub_params["prompt"] = prompt
        sub_params["max_turns"] = max(1, int(params.get("max_turns") or 12))
        sub_params["max_tokens"] = max(256, int(params.get("max_tokens") or 2048))
        sub_params["max_tool_output_chars"] = max(500, int(params.get("max_tool_output_chars") or 10000))
        if allowed:
            sub_params["allowed_tools"] = allowed

        # 若父节点有可用步骤（workspace / web / harness），自动构造轻量能力映射
        owner_id = str(getattr(ctx, "current_node_id", "") or "")
        rt = AgentRuntime(
            ctx=ctx,
            reg=reg,
            root_dir=root_dir,
            project_id=project_id,
            hctx=sub_hctx,
            params=sub_params,
            owner_node_id=owner_id,
        )
        # 在独立调用且无 cap 边时，按 allowed_tools 自动从 registry 挂载同名内置动作
        if not rt.cap_runtime.active_tool_map and allowed:
            existing_names = {s.action.replace(".", "_"): s.action for s in reg._steps.values()} if hasattr(reg, "_steps") else {}
            for tname in allowed:
                action = existing_names.get(tname)
                if not action or not reg.has_step(action):
                    continue
                step_obj = reg.get_step(action)
                ekey = f"sub_{tname}"
                rt.cap_runtime.entries[ekey] = {
                    "key": ekey,
                    "kind": "node",
                    "action": action,
                    "label": getattr(step_obj, "label", action),
                    "node_id": ekey,
                    "params": {},
                }
                rt.cap_runtime._activate_entry(ekey)
            rt.cap_runtime._sync_to_hctx()

        sres = rt.run()
        act = sres.actual if isinstance(sres.actual, dict) else {}
        summary = {
            "ok": sres.ok,
            "summary": str(act.get("text") or ""),
            "turns": act.get("turns"),
            "stop_reason": act.get("stop_reason"),
            "usage": act.get("usage"),
        }
        return StepResult(
            ok=sres.ok,
            actual=summary,
            output_var=summary,
            error=sres.error,
            duration_ms=sres.duration_ms,
            next_port="out" if sres.ok else "fail",
        )
