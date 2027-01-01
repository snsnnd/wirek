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
from wirek.sdk.helpers import badge as sdk_badge, card as sdk_card


def _fmt_tok(n: int) -> str:
    n = max(0, int(n or 0))
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def _extract_node_hook_edges(ctx: Any, event: str) -> list[dict[str, Any]]:
    """从当前运行图提取挂在当前节点顶部 hook 口上的钩子定义（兼容 normalized ctx.graph 与 raw _current_plan）。"""
    from .hooks import resolve_hook_spec

    vars_map = getattr(ctx, "vars", None) if ctx is not None else None
    cur_nid = str(
        getattr(ctx, "current_node_id", "") or (vars_map.get("_current_node_id") if isinstance(vars_map, dict) else "") or ""
    ).strip()
    if not cur_nid:
        return []
    plan_graph = getattr(ctx, "graph", None) if ctx is not None else None
    if not (isinstance(plan_graph, dict) and plan_graph.get("nodes")) and isinstance(vars_map, dict):
        plan_graph = vars_map.get("_current_plan") or vars_map.get("_harness_plan_graph")
    if not (isinstance(plan_graph, dict) and plan_graph.get("nodes")):
        return []

    raw_nodes = plan_graph.get("nodes")
    if isinstance(raw_nodes, dict):
        nodes = {str(k): v for k, v in raw_nodes.items() if isinstance(v, dict)}
    else:
        nodes = {str(n.get("id") or ""): n for n in (raw_nodes or []) if isinstance(n, dict)}

    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for edge in plan_graph.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        if str(edge.get("from") or "") == cur_nid and str(edge.get("port") or "") == "hook":
            tid = str(edge.get("to") or "")
            nd = nodes.get(tid)
            if nd and tid not in seen_ids:
                spec = resolve_hook_spec(nd, edge)
                out.append({
                    "node_id": tid,
                    "action": str(nd.get("action") or ""),
                    "label": str(nd.get("label") or nd.get("action") or tid),
                    "event": event,
                    "match_tools": spec["match_tools"],
                    "params": spec["params"],
                })
                seen_ids.add(tid)
    return out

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


def _normalize_depends_on(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = [x.strip() for x in raw.replace(";", ",").split(",") if x.strip()]
        return list(dict.fromkeys(parts))
    if isinstance(raw, (list, tuple, set)):
        return list(dict.fromkeys(str(x).strip() for x in raw if str(x).strip()))
    s = str(raw).strip()
    return [s] if s else []


def _unmet_dependencies(item: dict[str, Any], items: list[dict[str, Any]]) -> list[str]:
    deps = _normalize_depends_on(item.get("depends_on"))
    if not deps:
        return []
    done_ids = {str(x.get("id") or "").strip() for x in items if str(x.get("status") or "") == "done"}
    return [d for d in deps if d not in done_ids]


def _enrich_todo_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for it in items:
        d = dict(it)
        deps = _normalize_depends_on(d.get("depends_on"))
        unmet = _unmet_dependencies(d, items)
        d["depends_on"] = deps
        d["unmet_deps"] = unmet
        d["ready"] = d.get("status") == "pending" and len(unmet) == 0
        out.append(d)
    return out


def format_todo_markdown(items: list[dict[str, Any]] | None) -> str:
    if not isinstance(items, list) or not items:
        return ""
    icon_map = {"pending": "[ ]", "in_progress": "[~]", "done": "[x]", "blocked": "[!]"}
    lines = ["## 当前任务清单 (Todo，独立于压缩持久化)"]
    for it in _enrich_todo_items(items):
        st = str(it.get("status") or "pending")
        mark = icon_map.get(st, "[ ]")
        tid = str(it.get("id") or "")
        title = str(it.get("title") or "").strip()
        owner = f" @{it['owner']}" if it.get("owner") else ""
        unmet = it.get("unmet_deps") or []
        dep_str = f" (等待: {', '.join(unmet)})" if unmet else ""
        note = f" — {it['note']}" if it.get("note") else ""
        lines.append(f"- {mark} `{tid}` {title}{owner}{dep_str}{note}")
    return "\n".join(lines)


def _normalize_todo_items(raw: list[Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw, start=1):
        if isinstance(item, str):
            title = item.strip()
            if title:
                out.append({
                    "id": f"t{idx}",
                    "title": title,
                    "status": "pending",
                    "owner": "",
                    "note": "",
                    "depends_on": [],
                })
        elif isinstance(item, dict):
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            status = str(item.get("status") or "pending").strip().lower()
            if status not in _VALID_TODO_STATUS:
                status = "pending"
            tid = str(item.get("id") or f"t{idx}").strip()
            deps = _normalize_depends_on(item.get("depends_on"))
            out.append({
                "id": tid,
                "title": title,
                "status": status,
                "owner": str(item.get("owner") or "").strip(),
                "note": str(item.get("note") or "").strip(),
                "depends_on": deps,
            })
    # 自动将存在未满足依赖的 pending 项标注为 blocked（除非已 done）
    for it in out:
        if it["status"] == "pending" and _unmet_dependencies(it, out):
            it["status"] = "blocked"
    return out


class HarnessGoalStep(StepPlugin):
    action = "harness.goal"
    label = "设置共享目标"
    group = "Agent Harness"
    lane = "agent"
    color = "#4f46e5"
    ports = ["out"]
    top_ports = ["hook"]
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
            vars_map.pop("_harness_goal_hooks", None)
            out_clr = {"goal": None}
            return StepResult(
                ok=True,
                actual=out_clr,
                output_var=out_clr,
                next_port="out",
                views=[{"schema_version": 1, "kind": "harness_goal", "title": "共享目标与约束", "data": out_clr}],
            )

        if mode == "get":
            cur = vars_map.get("_harness_goal")
            out_get = {"goal": cur}
            return StepResult(
                ok=True,
                actual=out_get,
                output_var=out_get,
                next_port="out",
                views=[{"schema_version": 1, "kind": "harness_goal", "title": "共享目标与约束", "data": cur if isinstance(cur, dict) else out_get}],
            )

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
        goal_hooks = _extract_node_hook_edges(ctx, "finish")
        if goal_hooks:
            vars_map["_harness_goal_hooks"] = goal_hooks
        else:
            vars_map.pop("_harness_goal_hooks", None)
        meta_goal: dict[str, Any] = {}
        if goal_hooks:
            meta_goal["badges"] = [sdk_badge("验收门禁", f"{len(goal_hooks)}个", tone="info")]
        return StepResult(
            ok=True,
            actual=goal,
            output_var=goal,
            next_port="out",
            meta=meta_goal,
            views=[{"schema_version": 1, "kind": "harness_goal", "title": "共享目标与约束", "data": goal}],
        )


def _collect_task_completed_hooks(ctx: Any) -> list[dict[str, Any]]:
    """收集 task_completed 门禁钩子（来自 AgentRuntime 注入或当前 harness.todo 节点的 hook 端口）。"""
    from .hooks import resolve_hook_spec

    vars_map = getattr(ctx, "vars", None) if ctx is not None else None
    hooks: list[dict[str, Any]] = []
    if isinstance(vars_map, dict):
        injected = vars_map.get("_harness_task_completed_hooks")
        if isinstance(injected, list):
            hooks.extend(h for h in injected if isinstance(h, dict))
        # 同时检查挂在当前 harness.todo 节点顶部 hook 端口的门禁节点
        seen_ids = {str(h.get("node_id") or "") for h in hooks}
        for hk in _extract_node_hook_edges(ctx, "task_completed"):
            if hk["node_id"] not in seen_ids:
                hooks.append(hk)
                seen_ids.add(hk["node_id"])
    return hooks


class HarnessTodoStep(StepPlugin):
    action = "harness.todo"
    label = "可认领任务板"
    group = "Agent Harness"
    lane = "agent"
    color = "#6366f1"
    ports = ["out"]
    top_ports = ["hook"]
    description = (
        "独立于上下文压缩的可认领任务板（pending / in_progress / done / blocked），"
        "支持 depends_on 依赖阻塞自动解锁、claim_next 自动认领，以及 task_completed 门禁钩子校验。"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "title": "操作模式",
                "enum": ["set", "add", "update", "claim_next", "list", "clear"],
                "default": "list",
            },
            "items": {
                "type": "array",
                "title": "完整任务列表（mode=set 用，元素为字符串或 {id,title,status,owner,note,depends_on}）",
            },
            "id": {"type": "string", "title": "任务 ID（mode=update 用）"},
            "title": {"type": "string", "title": "任务标题（mode=add 或 update 用）"},
            "status": {
                "type": "string",
                "title": "任务状态",
                "enum": ["pending", "in_progress", "done", "blocked"],
            },
            "owner": {"type": "string", "title": "负责人/Agent（claim_next / add / update 可选）"},
            "note": {"type": "string", "title": "备注/结论（可选）"},
            "depends_on": {
                "type": "array",
                "title": "前置依赖任务 ID 列表（可选，依赖全部 done 后自动解锁）",
                "items": {"type": "string"},
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        from .hooks import execute_hook_chain

        mode = str(params.get("mode") or "list").strip().lower()
        vars_map = getattr(ctx, "vars", None)
        if not isinstance(vars_map, dict):
            return StepResult(ok=False, error="运行上下文缺少 vars 容器", next_port="out")

        with _TODO_LOCK:
            cur: list[dict[str, Any]] = [dict(x) for x in (vars_map.get("_harness_todo") or []) if isinstance(x, dict)]
            unlocked_ids: list[str] = []
            claimed_item: dict[str, Any] | None = None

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
                deps = _normalize_depends_on(params.get("depends_on"))
                new_item = {
                    "id": tid,
                    "title": title,
                    "status": status,
                    "owner": str(params.get("owner") or "").strip(),
                    "note": str(params.get("note") or "").strip(),
                    "depends_on": deps,
                }
                if new_item["status"] == "pending" and _unmet_dependencies(new_item, cur):
                    new_item["status"] = "blocked"
                cur.append(new_item)
                vars_map["_harness_todo"] = cur
            elif mode == "claim_next":
                req_owner = str(params.get("owner") or "").strip()
                for it in cur:
                    if it.get("status") != "pending":
                        continue
                    if _unmet_dependencies(it, cur):
                        continue
                    existing_owner = str(it.get("owner") or "").strip()
                    if existing_owner and req_owner and existing_owner != req_owner:
                        continue
                    if existing_owner and not req_owner:
                        continue
                    it["status"] = "in_progress"
                    if req_owner:
                        it["owner"] = req_owner
                    claimed_item = dict(it)
                    break
                vars_map["_harness_todo"] = cur
            elif mode == "update":
                tid = str(params.get("id") or "").strip()
                if not tid:
                    return StepResult(ok=False, error="mode=update 需要提供 id", next_port="out")
                found = next((x for x in cur if str(x.get("id")) == tid), None)
                if found is None:
                    return StepResult(ok=False, error=f"未找到任务 ID: {tid}", next_port="out")
                if params.get("depends_on") is not None:
                    found["depends_on"] = _normalize_depends_on(params.get("depends_on"))
                new_status = str(params.get("status") or "").strip().lower()
                if new_status:
                    if new_status not in _VALID_TODO_STATUS:
                        return StepResult(ok=False, error=f"非法状态: {new_status}", next_port="out")
                    # 任务标为 done 前执行 task_completed 门禁钩子
                    if new_status == "done" and found.get("status") != "done":
                        tc_hooks = _collect_task_completed_hooks(ctx)
                        if tc_hooks:
                            reg = getattr(ctx, "registry", None) or get_default_registry()
                            root_dir = Path(str(vars_map.get("root_dir") or default_root_dir())).resolve()
                            project_id = str(vars_map.get("project_id") or "")
                            on_prog = getattr(ctx, "on_progress", None)

                            def _emit(nid: str, phase: str, **kw: Any) -> None:
                                if callable(on_prog):
                                    try:
                                        on_prog({"node_id": nid, "phase": phase, **kw})
                                    except Exception:
                                        pass

                            candidate_note = str(params.get("note") or found.get("note") or "").strip()
                            candidate_owner = str(params.get("owner") or found.get("owner") or "").strip()
                            ok_hook, reason, _patch = execute_hook_chain(
                                tc_hooks,
                                "task_completed",
                                {
                                    "hook_event": "task_completed",
                                    "task_id": tid,
                                    "task_title": str(params.get("title") or found.get("title") or ""),
                                    "task_owner": candidate_owner,
                                    "task_note": candidate_note,
                                    "task_item": dict(found),
                                },
                                ctx=ctx,
                                reg=reg,
                                root_dir=root_dir,
                                project_id=project_id,
                                emit_progress=_emit,
                            )
                            if not ok_hook:
                                enriched = _enrich_todo_items(cur)
                                counts = {st: sum(1 for x in enriched if x.get("status") == st) for st in ("pending", "in_progress", "done", "blocked")}
                                err_text = f"task_completed 门禁拦截任务 {tid}: {reason or '验收未通过'}"
                                return StepResult(
                                    ok=False,
                                    error=err_text,
                                    actual={
                                        "blocked_by_hook": True,
                                        "task_id": tid,
                                        "reason": reason or "验收未通过",
                                        "count": len(enriched),
                                        "summary": counts,
                                        "items": enriched,
                                    },
                                    next_port="out",
                                )
                    found["status"] = new_status
                if params.get("title"):
                    found["title"] = str(params["title"]).strip()
                if params.get("owner") is not None and str(params.get("owner")) != "":
                    found["owner"] = str(params["owner"]).strip()
                if params.get("note") is not None and str(params.get("note")) != "":
                    found["note"] = str(params["note"]).strip()

                # 当任务变为 done 时，自动解锁依赖均已满足的 blocked 任务
                if found.get("status") == "done":
                    for other in cur:
                        if other.get("status") == "blocked" and _normalize_depends_on(other.get("depends_on")):
                            if not _unmet_dependencies(other, cur):
                                other["status"] = "pending"
                                unlocked_ids.append(str(other.get("id") or ""))
                vars_map["_harness_todo"] = cur

            enriched = _enrich_todo_items(cur)
            counts = {st: sum(1 for x in enriched if x.get("status") == st) for st in ("pending", "in_progress", "done", "blocked")}
            ready_count = sum(1 for x in enriched if x.get("ready"))
            out: dict[str, Any] = {
                "count": len(enriched),
                "ready_count": ready_count,
                "summary": counts,
                "items": enriched,
            }
            if mode == "claim_next":
                out["claimed"] = claimed_item
            if unlocked_ids:
                out["unlocked_ids"] = unlocked_ids
            done_cnt = sum(1 for x in enriched if x.get("status") == "done")
            blocked_cnt = sum(1 for x in enriched if x.get("status") == "blocked")
            todo_badges = [sdk_badge("进度", f"{done_cnt}/{len(enriched)}", tone="ok" if enriched and done_cnt == len(enriched) else "neutral")]
            if blocked_cnt > 0:
                todo_badges.append(sdk_badge("阻塞", f"{blocked_cnt}", tone="warn"))
            return StepResult(
                ok=True,
                actual=out,
                output_var=out,
                next_port="out",
                meta={"badges": todo_badges},
                views=[{"schema_version": 1, "kind": "harness_todo", "title": "可认领任务板", "data": out}],
            )


class HarnessSubagentStep(StepPlugin):
    action = "harness.subagent"
    label = "派生隔离子 Agent"
    group = "Agent Harness"
    lane = "agent"
    color = "#7c3aed"
    ports = ["out", "fail"]
    top_ports = ["cap", "hook"]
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
                "title": "自定义允许的工具名列表（推荐直接连顶部 cap 口）",
                "items": {"type": "string"},
                "x_advanced": True,
            },
            "max_turns": {"type": "integer", "title": "最大轮数", "default": 12},
            "max_tokens": {"type": "integer", "title": "单轮最大输出 Token", "default": 2048, "x_advanced": True},
            "max_tool_output_chars": {"type": "integer", "title": "单条工具输出上限", "default": 10000, "x_advanced": True},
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
        sub_turns = int(summary.get("turns") or 0)
        sub_tok = int((summary.get("usage") or {}).get("total_tokens") or 0)
        sub_badges = []
        if sub_turns > 0:
            sub_badges.append(sdk_badge("轮数", f"{sub_turns}轮"))
        if sub_tok > 0:
            sub_badges.append(sdk_badge("Tokens", _fmt_tok(sub_tok)))
        sub_meta: dict[str, Any] = {
            "badges": sub_badges,
            "cards": [
                sdk_card(
                    "子 Agent 结论",
                    summary["summary"] or (sres.error or "无输出"),
                    subtitle=f"{sub_turns} 轮 · {_fmt_tok(sub_tok)} tok" if sub_tok else f"{sub_turns} 轮",
                    tone="ok" if sres.ok else "error",
                )
            ],
        }
        return StepResult(
            ok=sres.ok,
            actual=summary,
            output_var=summary,
            error=sres.error,
            duration_ms=sres.duration_ms,
            next_port="out" if sres.ok else "fail",
            meta=sub_meta,
        )
