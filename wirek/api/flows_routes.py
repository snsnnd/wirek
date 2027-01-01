# -*- coding: utf-8 -*-
"""流程编排（Flow CRUD）、静态校验与同步执行路由。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import Response

from ..workspace import flow_store
from ..core import GenericEngine, get_default_registry
from ..workspace import annotate_plugins_meta, find_plan_template_vars, load_env, normalize_enabled_plugins, plan_used_packs
from .deps import (
    RunFlowReq,
    RunPlanReq,
    get_job_manager,
    get_project_registry,
    get_root,
    make_listeners,
    safe_project_enabled,
)

router = APIRouter()


@router.post("/api/plans/validate")
def api_validate_plan(req: RunPlanReq):
    pid = req.project_id or str(req.plan.get("project_id") or "hub")
    proj_reg = get_project_registry(pid)
    engine = GenericEngine(
        proj_reg,
        flow_loader=lambda fid: flow_store.load_flow(fid, project_id=pid),
    )
    chk = engine.validate_plan(req.plan, resources_config=req.resources_config)
    warnings = list(chk.get("warnings") or [])

    # 检查项目插件开关
    proj_packs = proj_reg.catalog.list_packs()
    used_packs = plan_used_packs(req.plan, packs=proj_packs)
    raw_enabled = safe_project_enabled(pid)
    enabled = normalize_enabled_plugins(raw_enabled, packs=proj_packs) if raw_enabled is not None else None
    disabled_used = [p for p in used_packs if enabled is not None and p not in enabled]
    if disabled_used:
        warnings.append(f"当前项目未启用插件包: {', '.join(disabled_used)}（可在插件中心开启）")

    # 检查环境缺失变量（积木自带输出契约的键算作已定义，避免误报）
    needed_vars = find_plan_template_vars(req.plan, proj_reg.declared_writes)
    env_vars: set[str] = set()
    if req.env:
        try:
            env_data = load_env(get_root(), pid, req.env, reveal_secrets=False)
            env_vars = set((env_data.get("vars") or {}).keys())
        except Exception:
            pass
    missing_vars = [v for v in needed_vars if v not in env_vars]
    if missing_vars:
        warnings.append(f"当前环境缺少变量: {', '.join(missing_vars)}")

    chk["warnings"] = warnings
    chk["used_packs"] = used_packs
    chk["disabled_packs"] = disabled_used
    chk["needed_vars"] = needed_vars
    chk["missing_vars"] = missing_vars
    return chk



@router.post("/api/plans/run")
def api_run_plan(req: RunPlanReq):
    pid = req.project_id or str(req.plan.get("project_id") or "hub")
    plan = dict(req.plan)
    plan["project_id"] = pid
    engine = GenericEngine(
        get_project_registry(pid),
        flow_loader=lambda fid: flow_store.load_flow(fid, project_id=pid),
        env_loader=lambda ename: load_env(get_root(), pid, ename, reveal=True),
    )
    try:
        return engine.run(
            plan,
            resources_config=req.resources_config,
            listeners=make_listeners(pid),
            env=req.env,
            root_dir=get_root(),
            strict_vars=req.strict_vars,
            command_line=f"api:/api/plans/run?project={pid}",
        )
    except Exception as e:
        raise HTTPException(500, str(e))



@router.get("/api/flow/meta")
def api_flow_meta(project_id: str = ""):
    reg = get_project_registry(project_id)
    desc = reg.describe_all()
    enabled = safe_project_enabled(project_id) if project_id else None
    meta = annotate_plugins_meta(desc, enabled_plugins=enabled)
    atoms = [*meta["steps"], *[{**b, "pack_id": "control", "enabled": True} for b in flow_store.BUILTIN_NODE_SPECS]]
    merged_port_labels = {**flow_store.PORT_LABELS, **reg.catalog.get_port_labels()}
    from ..core.env_data import list_dataset_extensions
    from ..sdk.charts import list_chart_types
    return {
        "atoms": atoms,
        "port_labels": merged_port_labels,
        "port_specs": reg.catalog.get_port_specs(),
        "view_types": reg.catalog.list_view_types(),
        "prompt_types": reg.catalog.list_prompt_types(),
        "chart_types": list_chart_types(),
        "dataset_extensions": list_dataset_extensions(),
        "packs": meta["packs"],
    }



@router.get("/api/flow/list")
def api_flow_list(q: str = "", project_id: str = "hub"):
    return flow_store.list_flows(q=q, project_id=project_id)



@router.get("/api/flow/items/{fid:path}")
def api_flow_get(fid: str, project_id: str = "hub"):
    try:
        return flow_store.load_flow(fid, project_id=project_id)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))



@router.put("/api/flow/items")
def api_flow_save(data: dict[str, Any], project_id: str = ""):
    pid = project_id or str(data.get("project_id") or "hub")
    return flow_store.save_flow(data, project_id=pid)



@router.delete("/api/flow/items/{fid:path}")
def api_flow_delete(fid: str, project_id: str = "hub"):
    flow_store.delete_flow(fid, project_id=project_id)
    return {"ok": True}



@router.post("/api/flow/run")
def api_flow_run(req: RunFlowReq):
    try:
        pid = req.project_id or "hub"
        plan = flow_store.load_flow(req.flow_id, project_id=pid)
        engine = GenericEngine(
            get_project_registry(pid),
            flow_loader=lambda fid: flow_store.load_flow(fid, project_id=pid),
        )
        res = engine.run(
            plan,
            resources_config=req.resources_config,
            listeners=make_listeners(pid),
            env=req.env,
            root_dir=get_root(),
            command_line=f"api:/api/flow/run/{req.flow_id}?project={pid}",
        )
        res["flow_id"] = req.flow_id
        res["flow_name"] = plan.get("name", req.flow_id)
        return res
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))


@router.get("/api/flow/export/{fid:path}")
def api_flow_export_bundle(fid: str, project_id: str = "hub"):
    from ..workspace.bundle import export_flow_bundle

    try:
        raw_bytes, manifest = export_flow_bundle(fid, project_id=project_id, root_dir=get_root())
        safe_name = str(manifest.get("root_flow_id") or fid).replace("/", "_")
        return Response(
            content=raw_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{safe_name}.wirek.zip"'},
        )
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(400, str(e))


@router.post("/api/flow/import")
async def api_flow_import_bundle(
    file: UploadFile = File(...),
    project_id: str = "hub",
    env: str = "",
    overwrite: bool = True,
):
    from ..workspace.bundle import import_flow_bundle

    try:
        raw_bytes = await file.read()
        if not raw_bytes:
            raise ValueError("上传的压缩包为空")
        return import_flow_bundle(
            raw_bytes,
            project_id=project_id,
            root_dir=get_root(),
            env=env,
            overwrite=overwrite,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))

