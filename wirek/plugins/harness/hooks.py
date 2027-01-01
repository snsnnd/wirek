# -*- coding: utf-8 -*-
"""Harness 钩子解析、工具过滤匹配与链式执行器（从 graph_binder 解耦）。

支持在钩子连线或节点上显式声明：
- `hook_event`: `before_model` | `before_tool` | `after_tool` | `finish` | `task_completed`
  （未显式声明时回退到启发式默认值，并标注 `event_source="inferred"` 便于画布/日志提示）
- `match_tools`: 工具名或通配符列表（如 `["shell.*", "fs.write"]` 或 `"shell.*,fs.write"`）；
  仅对命中的工具触发 `before_tool` / `after_tool`，未命中的只读工具可保持并发执行且零审批打扰。
"""

from __future__ import annotations

import copy
import fnmatch
import re
import time
from pathlib import Path
from typing import Any, Callable

from wirek.core.contracts import StepResult

from .flow_runner import run_flow_by_id

VALID_HOOK_EVENTS = ("before_model", "before_tool", "after_tool", "finish", "task_completed", "before_memory_write")
_HOOK_META_KEYS = frozenset({"hook_event", "match_tools"})


def normalize_match_tools(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [x.strip() for x in re.split(r"[,;\s]+", raw) if x.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = [str(x).strip() for x in raw if str(x).strip()]
    else:
        items = [str(raw).strip()] if str(raw).strip() else []
    return list(dict.fromkeys(items))


def resolve_hook_spec(node: dict[str, Any], edge_meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """解析钩子节点的触发时机、来源（explicit/inferred）与工具过滤模式。"""
    params = node.get("params") if isinstance(node.get("params"), dict) else {}
    edge = edge_meta if isinstance(edge_meta, dict) else {}

    explicit = str(
        edge.get("hook_event")
        or node.get("hook_event")
        or params.get("hook_event")
        or edge.get("label")
        or ""
    ).strip().lower()

    if explicit in VALID_HOOK_EVENTS:
        ev = explicit
        event_source = "explicit"
    else:
        action = str(node.get("action") or "").strip().lower()
        if action == "harness.compact":
            ev = "before_model"
        elif action in ("manual.decide", "manual.check"):
            ev = "before_tool"
        elif action.startswith("testing.") or action in ("shell.exec",):
            ev = "finish"
        else:
            ev = "before_tool"
        event_source = "inferred"

    raw_match = (
        edge.get("match_tools")
        if edge.get("match_tools") not in (None, "")
        else (
            node.get("match_tools")
            if node.get("match_tools") not in (None, "")
            else params.get("match_tools")
        )
    )
    match_tools = normalize_match_tools(raw_match)

    # 剥离仅用于钩子路由的内部元字段，避免触发目标积木的严格 params_schema 校验错误
    clean_params = {k: v for k, v in copy.deepcopy(params).items() if k not in _HOOK_META_KEYS}
    return {
        "event": ev,
        "event_source": event_source,
        "match_tools": match_tools,
        "params": clean_params,
    }


def _tool_variants(name: str) -> set[str]:
    s = str(name or "").strip().lower()
    if not s:
        return set()
    return {s, s.replace(".", "_"), s.replace("_", ".")}


def hook_matches_tool(hook_item: dict[str, Any], tool_name: str) -> bool:
    """判断单个工具钩子是否匹配指定工具名（支持 glob 通配符与 `.` / `_` 等价匹配）。"""
    patterns = hook_item.get("match_tools") or []
    if not patterns:
        return True
    variants = _tool_variants(tool_name)
    if not variants:
        return False
    for pat in patterns:
        p = str(pat or "").strip().lower()
        if not p:
            continue
        pat_variants = {p, p.replace(".", "_")}
        for tv in variants:
            for pv in pat_variants:
                if fnmatch.fnmatch(tv, pv):
                    return True
    return False


def has_matching_tool_hooks(
    hooks: dict[str, list[dict[str, Any]]],
    tool_names: list[str],
    *,
    event: str | None = None,
) -> bool:
    """检查给定工具列表中是否存在至少一个命中 before_tool/after_tool 钩子的工具。"""
    events = (event,) if event else ("before_tool", "after_tool")
    for ev in events:
        chain = hooks.get(ev) or []
        if not chain:
            continue
        for tname in tool_names:
            for h in chain:
                if hook_matches_tool(h, tname):
                    return True
    return False


def execute_hook_chain(
    chain: list[dict[str, Any]],
    event: str,
    extra_vars: dict[str, Any],
    *,
    ctx: Any,
    reg: Any,
    root_dir: Path,
    project_id: str,
    emit_progress: Callable[..., None],
) -> tuple[bool, str, dict[str, Any]]:
    """按顺序执行指定事件下的钩子链；工具类钩子自动按 `match_tools` 过滤。"""
    if not chain:
        return True, "", {}

    tool_name = str(extra_vars.get("hook_tool") or "")
    effective_chain = (
        [h for h in chain if hook_matches_tool(h, tool_name)]
        if event in ("before_tool", "after_tool") and tool_name
        else list(chain)
    )
    if not effective_chain:
        return True, "", {}

    merged_patch: dict[str, Any] = {}
    for h in effective_chain:
        nid = h.get("node_id") or ""
        action = h.get("action") or ""
        label = h.get("label") or action
        params = copy.deepcopy(h.get("params") or {})

        emit_progress(nid, "start", action=action, label=label)
        t0 = time.perf_counter()
        ok_flag = True
        actual_dict: dict[str, Any] = {}
        err_msg = ""
        try:
            if action == "control.call_flow":
                fid = str(params.get("flow_id") or "").strip()
                hr = run_flow_by_id(
                    fid,
                    ctx=ctx,
                    root_dir=root_dir,
                    project_id=project_id,
                    registry=reg,
                    extra_vars=extra_vars,
                )
                ok_flag = bool(hr.get("ok"))
                actual_dict = hr.get("last_actual") if isinstance(hr.get("last_actual"), dict) else {}
                err_msg = str(hr.get("error") or "")
            elif reg.has_step(action):
                vars_map = getattr(ctx, "vars", None)
                saved_keys: dict[str, Any] = {}
                eff_extra_vars = dict(extra_vars)
                if h.get("owner_action") and "hook_owner_action" not in eff_extra_vars:
                    eff_extra_vars["hook_owner_action"] = str(h["owner_action"])
                if isinstance(vars_map, dict):
                    for k, v in eff_extra_vars.items():
                        if k in vars_map:
                            saved_keys[k] = vars_map[k]
                        vars_map[k] = v
                try:
                    interp_params = ctx.interpolate(params) if hasattr(ctx, "interpolate") else params
                    if hasattr(ctx, "call") and getattr(ctx, "registry", None) is not None:
                        sres: StepResult = ctx.call(action, interp_params)
                    else:
                        sres = reg.get_step(action).execute(ctx, interp_params)
                    ok_flag = bool(sres.ok)
                    actual_dict = sres.actual if isinstance(sres.actual, dict) else {}
                    err_msg = str(sres.error or "")
                finally:
                    if isinstance(vars_map, dict):
                        for k in eff_extra_vars:
                            if k in saved_keys:
                                vars_map[k] = saved_keys[k]
                            else:
                                vars_map.pop(k, None)
        except Exception as exc:
            ok_flag = False
            err_msg = str(exc)
        finally:
            dur_ms = round((time.perf_counter() - t0) * 1000, 2)
            emit_progress(nid, "end", action=action, label=label, ok=ok_flag, duration_ms=dur_ms, actual=actual_dict)

        rejected = (
            not ok_flag
            or str(actual_dict.get("action") or "").lower() == "reject"
            or str(actual_dict.get("decision") or "").lower() in ("reject", "deny", "block")
            or actual_dict.get("allow") is False
            or actual_dict.get("approved") is False
        )
        reason = str(
            actual_dict.get("reason")
            or actual_dict.get("feedback")
            or actual_dict.get("comment")
            or err_msg
            or ""
        ).strip()
        if isinstance(actual_dict.get("modified_args"), dict):
            merged_patch["modified_args"] = actual_dict["modified_args"]
        if isinstance(actual_dict.get("modified_output"), str):
            merged_patch["modified_output"] = actual_dict["modified_output"]
        if event == "before_memory_write":
            for _mk in ("content", "key", "tags", "importance"):
                if _mk in actual_dict and actual_dict[_mk] is not None:
                    merged_patch[_mk] = actual_dict[_mk]
        if rejected:
            return False, reason, merged_patch

    return True, "", merged_patch
