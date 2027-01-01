# -*- coding: utf-8 -*-
"""流程静态预检与拓扑/环路/参数/资源校验器（wirek.core.engine.validator）。"""
from __future__ import annotations

from typing import Any

from ..expr import check_expr_syntax
from ..runtime_registry import RuntimeRegistry
from ..utils import validate_params
from .graph import (
    _BUILTIN_ACTIONS,
    _VALID_MODES,
    _detect_cycles,
    _is_template,
    normalize_graph,
)

# 非控制流挂载端口（如 Agent 工具/钩子子图）：这些节点的必填参数由宿主在运行时动态注入
_NON_CONTROL_PORTS = frozenset({"cap", "hook", "hooks", "tool", "tools"})


def _validate_static_params(
    schema: dict[str, Any],
    raw_params: dict[str, Any],
    *,
    has_node_resource: bool = False,
    check_required: bool = True,
) -> str:
    """对静态参数做模板感知的 JSON Schema 预检（跳过含 {{...}} 的动态值，避免误报）。"""
    if not isinstance(schema, dict):
        return ""
    params = dict(raw_params or {})
    if has_node_resource and "resource" not in params:
        params["resource"] = "__node_resource__"

    if check_required:
        required = schema.get("required") or []
        missing = [k for k in required if k not in params or params[k] is None]
        if missing:
            return f"缺少必填参数: {', '.join(missing)}"

    # 只把非模板的静态值送进 validate_params 做 type/enum/minimum/maximum 校验
    static_params = {k: v for k, v in params.items() if not _is_template(v)}
    schema_no_req = {k: v for k, v in schema.items() if k != "required"}
    return validate_params(schema_no_req, static_params)


def _validate_node_common(
    registry: RuntimeRegistry,
    n: dict[str, Any],
    nid: str,
    *,
    configured_resources: dict[str, dict[str, Any]],
    resources_checked: bool,
    errors: list[str],
    warnings: list[str],
    prefix: str = "",
    check_required_params: bool = True,
) -> None:
    tag = f"{prefix}节点 {nid!r}"
    action = str(n.get("action") or "").strip()
    if not action:
        errors.append(f"{tag} 缺少 action")
    elif action not in _BUILTIN_ACTIONS and not registry.has_step(action):
        warnings.append(f"{tag} 引用的插件尚未注册: {action!r}")

    if "retry" in n and n["retry"] is not None:
        try:
            if int(n["retry"]) < 0:
                errors.append(f"{tag} 的 retry 不能为负数")
        except (TypeError, ValueError):
            errors.append(f"{tag} 的 retry 非法数值: {n['retry']!r}")

    if "retry_delay_ms" in n and n["retry_delay_ms"] is not None:
        try:
            if int(n["retry_delay_ms"]) < 0:
                errors.append(f"{tag} 的 retry_delay_ms 不能为负数")
        except (TypeError, ValueError):
            errors.append(f"{tag} 的 retry_delay_ms 非法数值: {n['retry_delay_ms']!r}")

    if "retry_backoff" in n and n["retry_backoff"] is not None:
        try:
            if float(n["retry_backoff"]) < 1.0:
                errors.append(f"{tag} 的 retry_backoff 必须 >= 1.0")
        except (TypeError, ValueError):
            errors.append(f"{tag} 的 retry_backoff 非法数值: {n['retry_backoff']!r}")

    if "retry_max_delay_ms" in n and n["retry_max_delay_ms"] is not None:
        try:
            if int(n["retry_max_delay_ms"]) < 0:
                errors.append(f"{tag} 的 retry_max_delay_ms 不能为负数")
        except (TypeError, ValueError):
            errors.append(f"{tag} 的 retry_max_delay_ms 非法数值: {n['retry_max_delay_ms']!r}")

    if "retry_on_status" in n and n["retry_on_status"] is not None:
        ros = n["retry_on_status"]
        if not isinstance(ros, (list, tuple)):
            errors.append(f"{tag} 的 retry_on_status 必须为状态码数组")
        else:
            for code in ros:
                try:
                    int(code)
                except (TypeError, ValueError):
                    errors.append(f"{tag} 的 retry_on_status 包含非法状态码: {code!r}")
                    break

    if "timeout_s" in n and n["timeout_s"] is not None:
        try:
            if float(n["timeout_s"]) < 0:
                errors.append(f"{tag} 的 timeout_s 不能为负数")
        except (TypeError, ValueError):
            errors.append(f"{tag} 的 timeout_s 非法数值: {n['timeout_s']!r}")

    when_expr = n.get("when")
    if when_expr not in (None, ""):
        werr = check_expr_syntax(str(when_expr))
        if werr:
            errors.append(f"{tag} 的 when 表达式非法: {werr}")

    raw_params = n.get("params") if isinstance(n.get("params"), dict) else {}

    if action == "control.loop":
        cnt = raw_params.get("count", 1)
        if not _is_template(cnt):
            try:
                if int(cnt) < 0:
                    errors.append(f"{prefix}循环节点 {nid!r} 的 count 不能为负数")
            except (TypeError, ValueError):
                errors.append(f"{prefix}循环节点 {nid!r} 的 count 非法数值: {cnt!r}")

    if action == "control.for_each":
        if "items" not in raw_params:
            errors.append(f"{prefix}遍历节点 {nid!r} 缺少必填参数: items")
        if "max_items" in raw_params and raw_params["max_items"] is not None and not _is_template(raw_params["max_items"]):
            try:
                if int(raw_params["max_items"]) < 1:
                    errors.append(f"{prefix}遍历节点 {nid!r} 的 max_items 必须 >= 1")
            except (TypeError, ValueError):
                errors.append(f"{prefix}遍历节点 {nid!r} 的 max_items 非法数值: {raw_params['max_items']!r}")

    if action == "control.while":
        cond_s = str(raw_params.get("condition") or "").strip()
        if not cond_s:
            errors.append(f"{prefix}条件循环节点 {nid!r} 缺少必填参数: condition")
        elif not _is_template(cond_s):
            cerr = check_expr_syntax(cond_s)
            if cerr:
                errors.append(f"{prefix}条件循环节点 {nid!r} 的 condition 非法: {cerr}")
        for wk in ("max_iters", "interval_ms"):
            if wk in raw_params and raw_params[wk] is not None and not _is_template(raw_params[wk]):
                try:
                    wv = int(raw_params[wk])
                    if wk == "max_iters" and wv < 1:
                        errors.append(f"{prefix}条件循环节点 {nid!r} 的 max_iters 必须 >= 1")
                    if wk == "interval_ms" and wv < 0:
                        errors.append(f"{prefix}条件循环节点 {nid!r} 的 interval_ms 不能为负数")
                except (TypeError, ValueError):
                    errors.append(f"{prefix}条件循环节点 {nid!r} 的 {wk} 非法数值: {raw_params[wk]!r}")

    # 静态 Schema 校验（已注册插件）
    if action and action not in _BUILTIN_ACTIONS and registry.has_step(action):
        plugin = registry.get_step(action)
        conditional_node = bool(n.get("when") not in (None, "") or n.get("skip_if_undefined"))
        val_err = _validate_static_params(
            plugin.params_schema,
            raw_params,
            has_node_resource=bool(n.get("resource")),
            check_required=check_required_params and (not conditional_node),
        )
        if val_err:
            errors.append(f"{tag} 参数校验失败: {val_err}")

        # 资源声明静态校验
        explicit_res = str(n.get("resource") or raw_params.get("resource") or "").strip()
        if explicit_res and not _is_template(explicit_res) and configured_resources:
            if explicit_res not in configured_resources:
                warnings.append(f"{tag} 引用了未配置的资源: {explicit_res!r}")
        elif plugin.required_resource and resources_checked:
            configured_types = {
                str(cfg.get("type") or "").strip()
                for cfg in configured_resources.values()
                if isinstance(cfg, dict)
            }
            if plugin.required_resource not in configured_types:
                warnings.append(
                    f"{tag} 需要资源类型 {plugin.required_resource!r}，但当前资源配置中未提供"
                )


def validate_plan_graph(
    registry: RuntimeRegistry,
    plan: dict[str, Any],
    resources_config: dict[str, dict[str, Any]] | None = None,
    *,
    _prefix: str = "",
) -> dict[str, Any]:
    """静态预检测试计划（可在连接资源前独立调用 / --dry-run）。"""
    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(plan, dict):
        return {"ok": False, "errors": [f"{_prefix}plan 必须为字典对象"], "warnings": []}

    mode = str(plan.get("mode") or "once")
    if mode not in _VALID_MODES:
        errors.append(f"{_prefix}不支持的运行模式: {mode!r}（可选: once / repeat / dataset）")

    if "max_steps" in plan and plan["max_steps"] is not None:
        try:
            if int(plan["max_steps"]) < 1:
                errors.append(f"{_prefix}max_steps 必须为正整数")
        except (TypeError, ValueError):
            errors.append(f"{_prefix}max_steps 非法数值: {plan['max_steps']!r}")

    if "timeout_s" in plan and plan["timeout_s"] is not None:
        try:
            if float(plan["timeout_s"]) <= 0:
                errors.append(f"{_prefix}timeout_s 必须为正数")
        except (TypeError, ValueError):
            errors.append(f"{_prefix}timeout_s 非法数值: {plan['timeout_s']!r}")

    if mode == "repeat":
        rcfg = plan.get("repeat") or {}
        if not isinstance(rcfg, dict):
            errors.append(f"{_prefix}repeat 配置必须为字典对象")
        else:
            for key in ("count", "interval_ms"):
                if key in rcfg and rcfg[key] is not None:
                    try:
                        val = int(rcfg[key])
                        if key == "count" and val < 1:
                            errors.append(f"{_prefix}repeat.count 必须 >= 1")
                        if key == "interval_ms" and val < 0:
                            errors.append(f"{_prefix}repeat.interval_ms 不能为负数")
                    except (TypeError, ValueError):
                        errors.append(f"{_prefix}repeat.{key} 非法数值: {rcfg[key]!r}")

    # 合并 plan.resources 与调用方 resources_config，校验资源类型是否已注册
    configured_resources: dict[str, dict[str, Any]] = {}
    if isinstance(plan.get("resources"), dict):
        for rname, rcfg in plan["resources"].items():
            if isinstance(rcfg, dict):
                configured_resources[str(rname)] = dict(rcfg)
    if isinstance(resources_config, dict):
        for rname, rcfg in resources_config.items():
            if isinstance(rcfg, dict):
                cur = dict(configured_resources.get(str(rname)) or {})
                cur.update(rcfg)
                configured_resources[str(rname)] = cur

    for rname, rcfg in configured_resources.items():
        rtype = str(rcfg.get("type") or "").strip()
        if rtype and not registry.has_resource(rtype):
            warnings.append(f"{_prefix}资源 {rname!r} 引用的类型尚未注册: {rtype!r}")

    resources_checked = resources_config is not None

    nodes, edges = normalize_graph(plan)
    seen_ids: set[str] = set()
    node_ids: list[str] = []
    node_map: dict[str, dict[str, Any]] = {}
    for i, n in enumerate(nodes, 1):
        if not isinstance(n, dict):
            errors.append(f"{_prefix}第 {i} 个节点必须为字典对象")
            continue
        nid = str(n.get("id") or "").strip()
        if not nid:
            errors.append(f"{_prefix}第 {i} 个节点缺少 id")
            continue
        if nid in seen_ids:
            errors.append(f"{_prefix}节点 id 重复: {nid!r}")
            continue
        seen_ids.add(nid)
        node_ids.append(nid)
        node_map[nid] = n

    out_edges: dict[str, dict[str, list[str]]] = {}
    in_deg: dict[str, int] = {nid: 0 for nid in node_ids}
    for e in edges:
        if not isinstance(e, dict):
            warnings.append(f"{_prefix}存在非字典格式的边定义")
            continue
        fr, to, port = str(e.get("from") or ""), str(e.get("to") or ""), str(e.get("port") or "out")
        if fr not in node_map or to not in node_map:
            warnings.append(f"{_prefix}边引用了不存在的节点: {fr!r} -> {to!r}")
            continue
        out_edges.setdefault(fr, {}).setdefault(port, []).append(to)
        in_deg[to] = in_deg.get(to, 0) + 1

    # 识别直接由控制流执行的节点（排除仅通过 cap/hook 等能力挂载端口可达的工具/钩子子图）
    marked_roots = [nid for nid, nd in node_map.items() if bool(nd.get("start_node"))]
    roots = marked_roots or [nid for nid, deg in in_deg.items() if deg == 0]
    direct_exec_nodes: set[str] = set()
    c_stack = list(roots)
    while c_stack:
        cur = c_stack.pop()
        if cur in direct_exec_nodes:
            continue
        direct_exec_nodes.add(cur)
        for p_name, tgts in out_edges.get(cur, {}).items():
            if p_name not in _NON_CONTROL_PORTS:
                c_stack.extend(tgts)

    for nid in node_ids:
        _validate_node_common(
            registry,
            node_map[nid],
            nid,
            configured_resources=configured_resources,
            resources_checked=resources_checked,
            errors=errors,
            warnings=warnings,
            prefix=_prefix,
            check_required_params=(nid in direct_exec_nodes) or (not roots),
        )

    cycles = _detect_cycles(node_ids, out_edges)
    for cyc in cycles:
        errors.append(f"{_prefix}检测到有向环路: {cyc}（请改用 control.loop 节点表达循环）")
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
                warnings.append(f"{_prefix}节点 {nid!r} 不可达")

    # 校验 setup / teardown 生命周期步骤
    for hook_name in ("setup", "teardown"):
        hook_steps = plan.get(hook_name)
        if not hook_steps:
            continue
        if not isinstance(hook_steps, list):
            errors.append(f"{_prefix}{hook_name} 必须为步骤列表")
            continue
        for idx, st in enumerate(hook_steps, 1):
            if not isinstance(st, dict):
                errors.append(f"{_prefix}{hook_name} 第 {idx} 步必须为字典对象")
                continue
            sid = str(st.get("id") or f"{hook_name}_{idx}")
            _validate_node_common(
                registry,
                st,
                sid,
                configured_resources=configured_resources,
                resources_checked=resources_checked,
                errors=errors,
                warnings=warnings,
                prefix=f"{_prefix}[{hook_name}] ",
            )

    # 校验内联 subflows
    subflows = plan.get("subflows")
    if isinstance(subflows, dict):
        for sf_id, sf_plan in subflows.items():
            sub_res = validate_plan_graph(
                registry,
                sf_plan,
                resources_config=resources_config,
                _prefix=f"{_prefix}[subflow:{sf_id}] ",
            )
            errors.extend(sub_res["errors"])
            warnings.extend(sub_res["warnings"])

    return {"ok": len(errors) == 0, "errors": errors, "warnings": warnings}
