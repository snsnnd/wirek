# -*- coding: utf-8 -*-
"""流程静态预检与拓扑/环路校验器（wirek.core.engine.validator）。"""
from __future__ import annotations

import re
from typing import Any

from ..expr import check_expr_syntax
from ..registry import PluginRegistry
from ..utils import validate_params
from .graph import (
    DEFAULT_MAX_LOOPS,
    DEFAULT_MAX_PARALLEL_WORKERS,
    DEFAULT_MAX_STEPS,
    HARD_MAX_LOOPS,
    _BUILTIN_ACTIONS,
    _VALID_MODES,
    _detect_cycles,
    _is_template,
    normalize_graph,
)


def validate_plan_graph(
    registry: PluginRegistry,
    plan: dict[str, Any],
    resources_config: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """静态预检测试计划（可在连接资源前独立调用 / --dry-run）。"""
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(plan, dict):
        return {"ok": False, "errors": ["plan 必须为字典对象"], "warnings": []}

    mode = str(plan.get("mode") or "once")
    if mode not in _VALID_MODES:
        errors.append(f"不支持的运行模式: {mode!r}（可选: once / repeat / dataset）")

    if "max_steps" in plan and plan["max_steps"] is not None:
        try:
            if int(plan["max_steps"]) < 1:
                errors.append("max_steps 必须为正整数")
        except (TypeError, ValueError):
            errors.append(f"max_steps 非法数值: {plan['max_steps']!r}")

    if "timeout_s" in plan and plan["timeout_s"] is not None:
        try:
            if float(plan["timeout_s"]) <= 0:
                errors.append("timeout_s 必须为正数")
        except (TypeError, ValueError):
            errors.append(f"timeout_s 非法数值: {plan['timeout_s']!r}")

    if mode == "repeat":
        rcfg = plan.get("repeat") or {}
        if not isinstance(rcfg, dict):
            errors.append("repeat 配置必须为字典对象")
        else:
            for key in ("count", "interval_ms"):
                if key in rcfg and rcfg[key] is not None:
                    try:
                        val = int(rcfg[key])
                        if key == "count" and val < 1:
                            errors.append("repeat.count 必须 >= 1")
                        if key == "interval_ms" and val < 0:
                            errors.append("repeat.interval_ms 不能为负数")
                    except (TypeError, ValueError):
                        errors.append(f"repeat.{key} 非法数值: {rcfg[key]!r}")

    nodes, edges = normalize_graph(plan)
    seen_ids: set[str] = set()
    node_ids: list[str] = []
    node_map: dict[str, dict[str, Any]] = {}
    for i, n in enumerate(nodes, 1):
        if not isinstance(n, dict):
            errors.append(f"第 {i} 个节点必须为字典对象")
            continue
        nid = str(n.get("id") or "").strip()
        if not nid:
            errors.append(f"第 {i} 个节点缺少 id")
            continue
        if nid in seen_ids:
            errors.append(f"节点 id 重复: {nid!r}")
            continue
        seen_ids.add(nid)
        node_ids.append(nid)
        node_map[nid] = n

        action = str(n.get("action") or "").strip()
        if not action:
            errors.append(f"节点 {nid!r} 缺少 action")
        elif action not in _BUILTIN_ACTIONS and not registry.has_step(action):
            warnings.append(f"节点 {nid!r} 引用的插件尚未注册: {action!r}")

        if "retry" in n and n["retry"] is not None:
            try:
                if int(n["retry"]) < 0:
                    errors.append(f"节点 {nid!r} 的 retry 不能为负数")
            except (TypeError, ValueError):
                errors.append(f"节点 {nid!r} 的 retry 非法数值: {n['retry']!r}")

        if "retry_delay_ms" in n and n["retry_delay_ms"] is not None:
            try:
                if int(n["retry_delay_ms"]) < 0:
                    errors.append(f"节点 {nid!r} 的 retry_delay_ms 不能为负数")
            except (TypeError, ValueError):
                errors.append(f"节点 {nid!r} 的 retry_delay_ms 非法数值: {n['retry_delay_ms']!r}")

        if "retry_backoff" in n and n["retry_backoff"] is not None:
            try:
                if float(n["retry_backoff"]) < 1.0:
                    errors.append(f"节点 {nid!r} 的 retry_backoff 必须 >= 1.0")
            except (TypeError, ValueError):
                errors.append(f"节点 {nid!r} 的 retry_backoff 非法数值: {n['retry_backoff']!r}")

        if "retry_max_delay_ms" in n and n["retry_max_delay_ms"] is not None:
            try:
                if int(n["retry_max_delay_ms"]) < 0:
                    errors.append(f"节点 {nid!r} 的 retry_max_delay_ms 不能为负数")
            except (TypeError, ValueError):
                errors.append(f"节点 {nid!r} 的 retry_max_delay_ms 非法数值: {n['retry_max_delay_ms']!r}")

        if "retry_on_status" in n and n["retry_on_status"] is not None:
            ros = n["retry_on_status"]
            if not isinstance(ros, (list, tuple)):
                errors.append(f"节点 {nid!r} 的 retry_on_status 必须为状态码数组")
            else:
                for code in ros:
                    try:
                        int(code)
                    except (TypeError, ValueError):
                        errors.append(f"节点 {nid!r} 的 retry_on_status 包含非法状态码: {code!r}")
                        break

        if "timeout_s" in n and n["timeout_s"] is not None:
            try:
                if float(n["timeout_s"]) < 0:
                    errors.append(f"节点 {nid!r} 的 timeout_s 不能为负数")
            except (TypeError, ValueError):
                errors.append(f"节点 {nid!r} 的 timeout_s 非法数值: {n['timeout_s']!r}")

        when_expr = n.get("when")
        if when_expr not in (None, ""):
            werr = check_expr_syntax(str(when_expr))
            if werr:
                errors.append(f"节点 {nid!r} 的 when 表达式非法: {werr}")

        if action == "control.loop":
            lparams = n.get("params") or {}
            cnt = lparams.get("count", 1)
            if not _is_template(cnt):
                try:
                    if int(cnt) < 0:
                        errors.append(f"循环节点 {nid!r} 的 count 不能为负数")
                except (TypeError, ValueError):
                    errors.append(f"循环节点 {nid!r} 的 count 非法数值: {cnt!r}")

        if action == "control.for_each":
            fparams = n.get("params") or {}
            if "items" not in fparams:
                errors.append(f"遍历节点 {nid!r} 缺少必填参数: items")
            if "max_items" in fparams and fparams["max_items"] is not None and not _is_template(fparams["max_items"]):
                try:
                    if int(fparams["max_items"]) < 1:
                        errors.append(f"遍历节点 {nid!r} 的 max_items 必须 >= 1")
                except (TypeError, ValueError):
                    errors.append(f"遍历节点 {nid!r} 的 max_items 非法数值: {fparams['max_items']!r}")

        if action == "control.while":
            wparams = n.get("params") or {}
            cond_s = str(wparams.get("condition") or "").strip()
            if not cond_s:
                errors.append(f"条件循环节点 {nid!r} 缺少必填参数: condition")
            elif not _is_template(cond_s):
                cerr = check_expr_syntax(cond_s)
                if cerr:
                    errors.append(f"条件循环节点 {nid!r} 的 condition 非法: {cerr}")
            for wk in ("max_iters", "interval_ms"):
                if wk in wparams and wparams[wk] is not None and not _is_template(wparams[wk]):
                    try:
                        wv = int(wparams[wk])
                        if wk == "max_iters" and wv < 1:
                            errors.append(f"条件循环节点 {nid!r} 的 max_iters 必须 >= 1")
                        if wk == "interval_ms" and wv < 0:
                            errors.append(f"条件循环节点 {nid!r} 的 interval_ms 不能为负数")
                    except (TypeError, ValueError):
                        errors.append(f"条件循环节点 {nid!r} 的 {wk} 非法数值: {wparams[wk]!r}")

    out_edges: dict[str, dict[str, list[str]]] = {}
    in_deg: dict[str, int] = {nid: 0 for nid in node_ids}
    for e in edges:
        if not isinstance(e, dict):
            warnings.append("存在非字典格式的边定义")
            continue
        fr, to, port = str(e.get("from") or ""), str(e.get("to") or ""), str(e.get("port") or "out")
        if fr not in node_map or to not in node_map:
            warnings.append(f"边引用了不存在的节点: {fr!r} -> {to!r}")
            continue
        out_edges.setdefault(fr, {}).setdefault(port, []).append(to)
        in_deg[to] = in_deg.get(to, 0) + 1

    cycles = _detect_cycles(node_ids, out_edges)
    for cyc in cycles:
        errors.append(f"检测到有向环路: {cyc}（请改用 control.loop 节点表达循环）")

    # 检查孤立节点或不可达节点（从入度为 0 的根出发）
    roots = [nid for nid, deg in in_deg.items() if deg == 0]
    if node_ids and roots and not cycles:
        reached: set[str] = set()
        stack = list(roots)
        while stack:
            cur = stack.pop()
            if cur in reached:
                continue
            reached.add(cur)
            for tgts in out_edges.get(cur, {}).values():
                stack.extend(tgts)
        for nid in node_ids:
            if nid not in reached:
                warnings.append(f"节点 {nid!r} 不可达")

    return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings}
