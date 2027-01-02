# -*- coding: utf-8 -*-
"""Flow 编写辅助：模板脚手架与静态预检（wirek.workspace.flow_authoring）。

对应 CLI：
  - `wirek flow new <flow_id> [--template basic|gate|while-fix]`
  - `wirek flow validate <flow_id|file> [--env <env>] [--strict-vars]`
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

import yaml

from ..core.engine import normalize_graph
from ..core.env_data import load_env_profile
from . import flow_store


def _tpl_basic(fid: str) -> dict[str, Any]:
    return {
        "id": fid,
        "name": fid,
        "description": "最小骨架：单个 shell.exec 节点，替换成你的第一个步骤即可。",
        "mode": "once",
        "vars": {},
        "nodes": [
            {
                "id": "step1",
                "action": "shell.exec",
                "label": "执行命令",
                "save_as": "step1_output",
                "params": {"command": "echo hello wirek", "timeout_s": 30},
            },
        ],
        "edges": [],
    }


def _tpl_gate(fid: str) -> dict[str, Any]:
    return {
        "id": fid,
        "name": fid,
        "description": "确定性门禁骨架：命令输出 → testing.assert 判定 → pass/fail 端口分流。",
        "mode": "once",
        "vars": {"check_output": ""},
        "nodes": [
            {
                "id": "run_check",
                "action": "shell.exec",
                "label": "运行检查命令",
                "save_as": "check_output",
                "params": {"command": "echo OK", "timeout_s": 30},
            },
            {
                "id": "gate",
                "action": "testing.assert",
                "label": "门禁：输出包含 OK",
                "params": {"actual": "{{check_output}}", "op": "contains", "expected": "OK"},
            },
            {
                "id": "on_pass",
                "action": "control.set_var",
                "label": "通过分支",
                "params": {"name": "route_taken", "value": "PASS"},
            },
            {
                "id": "on_fail",
                "action": "control.set_var",
                "label": "失败分支",
                "params": {"name": "route_taken", "value": "FAIL"},
            },
        ],
        "edges": [
            {"from": "run_check", "to": "gate", "port": "out"},
            {"from": "gate", "to": "on_pass", "port": "pass"},
            {"from": "gate", "to": "on_fail", "port": "fail"},
        ],
    }


def _tpl_while_fix(fid: str) -> dict[str, Any]:
    return {
        "id": fid,
        "name": fid,
        "description": "while 重试 + 确定性门禁骨架：把 fix / verify 换成真实动作（如 harness.agent 与验证命令）即可。",
        "mode": "once",
        "vars": {"check_output": ""},
        "nodes": [
            {
                "id": "while_fix",
                "action": "control.while",
                "label": "未通过则重试",
                "params": {
                    "condition": "{{= 'OK' not in check_output }}",
                    "max_iters": 3,
                    "var": "attempt",
                },
            },
            {
                "id": "fix",
                "action": "shell.exec",
                "label": "执行修复动作",
                "save_as": "fix_output",
                "params": {"command": "echo trying", "timeout_s": 30},
            },
            {
                "id": "verify",
                "action": "shell.exec",
                "label": "验证命令",
                "save_as": "check_output",
                "params": {"command": "echo OK", "timeout_s": 60},
            },
            {
                "id": "gate",
                "action": "testing.assert",
                "label": "门禁：输出包含 OK",
                "params": {"actual": "{{check_output}}", "op": "contains", "expected": "OK"},
            },
            {
                "id": "on_pass",
                "action": "control.set_var",
                "label": "通过分支",
                "params": {"name": "route_taken", "value": "PASS"},
            },
            {
                "id": "on_fail",
                "action": "control.set_var",
                "label": "失败分支",
                "params": {"name": "route_taken", "value": "FAIL"},
            },
        ],
        "edges": [
            {"from": "while_fix", "to": "fix", "port": "body"},
            {"from": "fix", "to": "verify", "port": "out"},
            {"from": "while_fix", "to": "gate", "port": "done"},
            {"from": "gate", "to": "on_pass", "port": "pass"},
            {"from": "gate", "to": "on_fail", "port": "fail"},
        ],
    }


FLOW_TEMPLATES: dict[str, dict[str, Any]] = {
    "basic": {"description": "最小骨架：单个 shell.exec 节点", "builder": _tpl_basic},
    "gate": {"description": "命令输出 + 确定性门禁 + pass/fail 分支", "builder": _tpl_gate},
    "while-fix": {"description": "while 重试 + 确定性门禁（未通过则重来）", "builder": _tpl_while_fix},
}


def list_flow_templates() -> list[dict[str, str]]:
    return [{"name": k, "description": str(v.get("description") or "")} for k, v in FLOW_TEMPLATES.items()]


def build_flow_template(template: str, flow_id: str) -> dict[str, Any]:
    spec = FLOW_TEMPLATES.get(str(template or "").strip())
    if spec is None:
        raise ValueError(f"未知模板: {template!r}（可选: {', '.join(FLOW_TEMPLATES)}）")
    builder: Callable[[str], dict[str, Any]] = spec["builder"]
    return builder(flow_id)


def create_flow_scaffold(
    flow_id: str,
    *,
    project_id: str = "hub",
    template: str = "basic",
    root_dir: Path | str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """按模板在 projects/<project_id>/flows/ 下生成 Flow 骨架 YAML。"""
    root = Path(root_dir) if root_dir is not None else Path(flow_store.ROOT_DIR)
    fid = flow_store._safe_id(flow_id)
    existed = True
    try:
        flow_store.load_flow(fid, project_id=project_id, root_dir=root)
    except FileNotFoundError:
        existed = False
    if existed and not overwrite:
        return {"ok": False, "flow_id": fid, "template": template, "error": f"流程已存在: {fid}（加 --force 覆盖）"}
    plan = build_flow_template(template, fid)
    saved = flow_store.save_flow(plan, project_id=project_id, root_dir=root)
    path = flow_store._flow_path(fid, project_id, root_dir=root)
    return {
        "ok": True,
        "flow_id": fid,
        "project_id": project_id,
        "template": template,
        "path": str(path),
        "node_count": len(saved.get("nodes") or []),
        "edge_count": len(saved.get("edges") or []),
    }


def _load_flow_ref(flow_ref: str, *, project_id: str, root_dir: Path) -> dict[str, Any]:
    ref = str(flow_ref or "").strip()
    if not ref:
        raise ValueError("缺少流程 ID 或文件路径")
    p = Path(ref)
    if not p.is_absolute():
        for cand in (Path.cwd() / p, root_dir / p):
            if cand.is_file():
                p = cand
                break
    if p.is_file() and p.suffix.lower() in (".yaml", ".yml", ".json"):
        raw = p.read_text(encoding="utf-8-sig")
        data = json.loads(raw) if p.suffix.lower() == ".json" else (yaml.safe_load(raw) or {})
        if not isinstance(data, dict):
            raise ValueError(f"流程文件顶层必须为对象: {p}")
        data.setdefault("id", p.stem)
        data.setdefault("name", str(data.get("id") or p.stem))
        data["project_id"] = project_id
        nodes, edges = normalize_graph(data)
        data["nodes"] = nodes
        data["edges"] = edges
        data.pop("steps", None)
        return data
    if ref.endswith((".yaml", ".yml", ".json")):
        raise FileNotFoundError(f"找不到流程文件: {ref}")
    return flow_store.load_flow(ref, project_id=project_id, root_dir=root_dir)


def _contains_ai_slot(obj: Any) -> bool:
    if isinstance(obj, str):
        return "{{ai" in obj
    if isinstance(obj, list):
        return any(_contains_ai_slot(x) for x in obj)
    if isinstance(obj, dict):
        return any(_contains_ai_slot(v) for v in obj.values())
    return False


def _ai_slot_issues(plan: dict[str, Any]) -> list[str]:
    """{{ai:...}} 占位符只对 cap/hook 挂载的工具节点有意义；直连执行会被当作字面量。"""
    nodes = plan.get("nodes") or []
    edges = plan.get("edges") or []
    node_map = {str(n.get("id")).strip(): n for n in nodes if isinstance(n, dict) and str(n.get("id") or "").strip()}
    out_edges: dict[str, dict[str, list[str]]] = {}
    in_deg: dict[str, int] = {nid: 0 for nid in node_map}
    for e in edges:
        if not isinstance(e, dict):
            continue
        fr, to, port = str(e.get("from") or ""), str(e.get("to") or ""), str(e.get("port") or "out")
        if fr in node_map and to in node_map:
            out_edges.setdefault(fr, {}).setdefault(port, []).append(to)
            in_deg[to] = in_deg.get(to, 0) + 1
    roots = [nid for nid, nd in node_map.items() if bool(nd.get("start_node"))] or [
        nid for nid, deg in in_deg.items() if deg == 0
    ]
    non_control = frozenset({"cap", "hook", "hooks", "tool", "tools"})
    direct: set[str] = set()
    stack = list(roots)
    while stack:
        cur = stack.pop()
        if cur in direct:
            continue
        direct.add(cur)
        for port, tgts in out_edges.get(cur, {}).items():
            if port not in non_control:
                stack.extend(tgts)
    issues: list[str] = []
    for nid in sorted(direct):
        if _contains_ai_slot(node_map[nid].get("params")):
            issues.append(
                f"节点 {nid!r} 使用了 {{{{ai:...}}}} 占位符，但它不在 cap/hook 挂载的工具子图中："
                "直连执行会按字面量传入，建议挂到 harness.kit 等能力节点下"
            )
    return issues


def validate_flow_ref(
    flow_ref: str,
    *,
    project_id: str = "hub",
    env: str = "",
    root_dir: Path | str | None = None,
    strict_vars: bool = False,
    registry: Any = None,
) -> dict[str, Any]:
    """静态校验一个 Flow（拓扑/端口/参数/插件开关/模板变量/{{ai}} 占位符）。"""
    from ..core import GenericEngine
    from . import (
        build_project_registry,
        find_plan_template_vars,
        load_project,
        normalize_enabled_plugins,
        plan_used_packs,
    )

    root = Path(root_dir) if root_dir is not None else Path(flow_store.ROOT_DIR)
    plan = _load_flow_ref(flow_ref, project_id=project_id, root_dir=root)

    proj_reg = build_project_registry(root, project_id, base_registry=registry)
    engine = GenericEngine(proj_reg, flow_loader=lambda fid: flow_store.load_flow(fid, project_id=project_id, root_dir=root))

    env_vars: set[str] = set()
    env_resources: dict[str, dict[str, Any]] = {}
    if env:
        prof = load_env_profile(root, env, project_id=project_id)
        env_vars = set((prof.get("vars") or {}).keys())
        env_resources = prof.get("resources") if isinstance(prof.get("resources"), dict) else {}
    merged_resources: dict[str, dict[str, Any]] = {}
    for src in (plan.get("resources") or {}, env_resources):
        if isinstance(src, dict):
            for rname, rcfg in src.items():
                if isinstance(rcfg, dict):
                    cur = dict(merged_resources.get(str(rname)) or {})
                    cur.update(rcfg)
                    merged_resources[str(rname)] = cur
    chk = engine.validate_plan(plan, resources_config=merged_resources or None)

    errors: list[str] = list(chk.get("errors") or [])
    warnings: list[str] = list(chk.get("warnings") or [])

    proj_packs = proj_reg.catalog.list_packs()
    used_packs = plan_used_packs(plan, packs=proj_packs)
    try:
        raw_enabled = load_project(root, project_id).get("enabled_plugins")
    except FileNotFoundError:
        raw_enabled = None
    enabled = normalize_enabled_plugins(raw_enabled, packs=proj_packs) if raw_enabled is not None else None
    disabled_used = [p for p in used_packs if enabled is not None and p not in enabled]
    if disabled_used:
        warnings.append(f"当前项目未启用插件包: {', '.join(disabled_used)}（可在插件中心开启）")

    needed_vars = find_plan_template_vars(plan, proj_reg.declared_writes)
    missing_vars = [v for v in needed_vars if v not in env_vars]
    if missing_vars:
        msg = (
            f"当前环境缺少变量: {', '.join(missing_vars)}"
            if env
            else f"流程引用了未定义变量（未在流程 vars 或环境中定义）: {', '.join(missing_vars)}"
        )
        if strict_vars:
            errors.append(msg)
        else:
            warnings.append(msg)

    warnings.extend(_ai_slot_issues(plan))

    return {
        "ok": not errors,
        "flow_id": str(plan.get("id") or ""),
        "project_id": project_id,
        "env": env,
        "node_count": len(plan.get("nodes") or []),
        "edge_count": len(plan.get("edges") or []),
        "used_packs": used_packs,
        "disabled_packs": disabled_used,
        "needed_vars": needed_vars,
        "missing_vars": missing_vars,
        "errors": errors,
        "warnings": warnings,
    }
