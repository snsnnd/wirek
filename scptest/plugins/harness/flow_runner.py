"""Flow-as-Hook & Flow-as-Harness 共用子流程执行器。

让任意一条 TestHub 画布 Flow 既可以作为：
- `harness.loop` 的生命周期钩子（on_before_model / on_before_tool / on_after_tool / on_finish）
- `agent_control.run` 的内部 Agent 后端（harness="flow"）
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scptest import flow_store
from scptest.core.engine import GenericEngine
from scptest.core.registry import PluginRegistry, get_default_registry


def _load_plan(flow_id: str, *, project_id: str, root_dir: Path, inline_flows: dict[str, Any] | None = None) -> dict[str, Any] | None:
    fid = str(flow_id or "").strip()
    if not fid:
        return None
    if isinstance(inline_flows, dict) and fid in inline_flows and isinstance(inline_flows[fid], dict):
        return inline_flows[fid]
    try:
        return flow_store.load_flow(fid, project_id=project_id, root_dir=root_dir)
    except TypeError:
        try:
            return flow_store.load_flow(fid, project_id=project_id)
        except Exception:
            return None
    except Exception:
        return None


def run_flow_by_id(
    flow_id: str,
    *,
    ctx: Any = None,
    root_dir: Path | None = None,
    project_id: str = "",
    registry: PluginRegistry | None = None,
    extra_vars: dict[str, Any] | None = None,
    depth_limit: int = 6,
) -> dict[str, Any]:
    """按 flow_id 加载并运行一条 TestHub Flow，返回标准化结果。"""
    vars_map = getattr(ctx, "vars", {}) if ctx is not None and isinstance(getattr(ctx, "vars", None), dict) else {}
    cur_depth = int(vars_map.get("_harness_flow_depth") or 0)
    if cur_depth >= depth_limit:
        return {
            "ok": False,
            "error": f"Flow 递归调用深度超过上限 ({depth_limit}): {flow_id}",
            "records": [],
            "last_actual": {},
            "last_agent_actual": {},
        }

    eff_root = root_dir or Path(str(vars_map.get("root_dir") or Path.cwd()))
    eff_pid = project_id or str(vars_map.get("project_id") or "")
    inline_flows = vars_map.get("_inline_flows") if isinstance(vars_map.get("_inline_flows"), dict) else None

    plan = _load_plan(flow_id, project_id=eff_pid, root_dir=eff_root, inline_flows=inline_flows)
    if plan is None:
        return {
            "ok": False,
            "error": f"未找到指定 Flow: {flow_id}",
            "records": [],
            "last_actual": {},
            "last_agent_actual": {},
        }

    reg = registry or get_default_registry(auto_discover=True, root_dir=eff_root)
    init_vars: dict[str, Any] = {}
    for k in ("root_dir", "project_dir", "project_id", "_workspace_root", "_workspace_meta", "_inline_flows"):
        if k in vars_map:
            init_vars[k] = vars_map[k]
    init_vars["_harness_flow_depth"] = cur_depth + 1
    if extra_vars:
        init_vars.update(extra_vars)

    def _loader(fid: str) -> dict[str, Any]:
        loaded = _load_plan(fid, project_id=eff_pid, root_dir=eff_root, inline_flows=inline_flows)
        if loaded is None:
            raise FileNotFoundError(f"未找到子流程: {fid}")
        return loaded

    engine = GenericEngine(reg, flow_loader=_loader)
    res = engine.run(
        plan,
        initial_vars=init_vars,
        cancel_token=getattr(ctx, "cancel_token", None),
        on_progress=getattr(ctx, "on_progress", None),
        root_dir=eff_root,
    )

    raw_steps = res.get("steps") if isinstance(res.get("steps"), list) else res.get("records")
    records = raw_steps if isinstance(raw_steps, list) else []
    last_actual: dict[str, Any] = {}
    last_agent_actual: dict[str, Any] = {}
    for rec in records:
        if not isinstance(rec, dict):
            continue
        meta = rec.get("meta") if isinstance(rec.get("meta"), dict) else {}
        if meta.get("parent_node"):
            continue
        act = rec.get("actual")
        if isinstance(act, dict):
            last_actual = act
            if isinstance(act.get("harness"), str) or isinstance(act.get("text"), str) or isinstance(act.get("trace"), list):
                last_agent_actual = act

    summary = res.get("summary") if isinstance(res.get("summary"), dict) else {}
    ok = bool(summary.get("ok", res.get("ok", False)))
    err_msg = str(res.get("error") or "")
    if not ok and not err_msg:
        for rec in reversed(records):
            if isinstance(rec, dict) and not rec.get("ok") and rec.get("error"):
                err_msg = str(rec["error"])
                break

    return {
        "ok": ok,
        "error": err_msg,
        "summary": summary,
        "records": records,
        "last_actual": last_actual,
        "last_agent_actual": last_agent_actual,
    }
