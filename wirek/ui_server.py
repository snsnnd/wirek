# -*- coding: utf-8 -*-
"""
wirek Web 后端（项目 / 流程 / 插件化工作台）：
  - 项目管理：/api/projects/*（含 plugin 开关 enabled_plugins）
  - 环境管理：/api/projects/{pid}/environments/*（完整 CRUD + 密钥掩码保护）
  - 接口库：  /api/projects/{pid}/interfaces/*（基于 ImporterPlugin 统一管理）
  - 流程编排：/api/flow/*（按 project_id 隔离）
  - 执行与报告：/api/plans/validate、/api/jobs*、/api/runs*（按 project_id 隔离）
"""
from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import flow_store
from .core import (
    GenericEngine,
    JobManager,
    LocalFileStorage,
    annotate_plugins_meta,
    build_project_registry,
    default_root_dir,
    delete_env,
    delete_project,
    delete_project_interface,
    delete_project_script,
    find_plan_template_vars,
    get_default_registry,
    load_plugin_dirs,
    reload_default_registry,
    save_plugin_dirs,
    list_envs,
    list_project_interfaces,
    create_project_script_folder,
    delete_project_script_folder,
    list_project_script_folders,
    list_project_scripts,
    list_projects,
    load_env,
    load_project,
    load_project_interface,
    load_project_script,
    normalize_enabled_plugins,
    plan_used_packs,
    project_subdir,
    save_env,
    save_project,
    save_project_interface,
    save_project_script,
)
from .core.storage import _safe_child

DIST_DIR = Path(__file__).resolve().parent / "web" / "dist"

app = FastAPI(title="wirek Studio · 通用插件化工作台")
if (DIST_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(DIST_DIR / "assets")), name="assets")
JOB_MANAGER = JobManager()


class RunPlanReq(BaseModel):
    plan: dict[str, Any]
    project_id: str = "hub"
    resources_config: dict[str, dict[str, Any]] | None = None
    env: str = ""
    strict_vars: bool = False


class RunFlowReq(BaseModel):
    flow_id: str
    project_id: str = "hub"
    env: str = ""
    resources_config: dict[str, dict[str, Any]] | None = None


class SaveScriptReq(BaseModel):
    content: str = ""
    validate_syntax: bool = True


def _root() -> Path:
    return default_root_dir()


def _project_registry(project_id: str = ""):
    base = get_default_registry()
    pid = str(project_id or "").strip()
    return build_project_registry(_root(), pid, base_registry=base) if pid else base


def _make_listeners(project_id: str) -> list[Any]:
    st = LocalFileStorage(_root())
    reg = get_default_registry()
    enabled = _safe_project_enabled(project_id)
    return reg.create_listeners_for_packs(enabled, storage=st, project_id=project_id)


def _safe_project_enabled(project_id: str) -> list[str] | None:
    try:
        return load_project(_root(), project_id)["enabled_plugins"]
    except FileNotFoundError:
        return None


get_default_registry().mount_routers(
    app,
    {
        "registry": get_default_registry(),
        "root_dir": _root,
        "jobs": JOB_MANAGER,
        "safe_project_enabled": _safe_project_enabled,
    },
)


@app.get("/", response_class=HTMLResponse)
def index():
    dist_idx = DIST_DIR / "index.html"
    if dist_idx.is_file():
        return HTMLResponse(dist_idx.read_text(encoding="utf-8"))
    return HTMLResponse(
        "前端产物缺失，请先在 frontend/ 目录执行 npm ci && npm run build",
        status_code=503,
    )


# ---- 0. 健康检查 & 插件元数据 ----
@app.get("/api/health")
def api_health():
    reg = get_default_registry()
    errs = reg.list_load_errors()
    return {"ok": len(errs) == 0, "kernel_version": "v3", "load_errors": errs}


@app.get("/api/plugins")
def api_list_plugins(project_id: str = ""):
    desc = _project_registry(project_id).describe_all()
    enabled = _safe_project_enabled(project_id) if project_id else None
    return annotate_plugins_meta(desc, enabled_plugins=enabled)


# ---- 1. 多项目管理 ----
@app.get("/api/projects")
def api_list_projects():
    return list_projects(_root())


@app.get("/api/projects/{project_id}")
def api_get_project(project_id: str):
    try:
        return load_project(_root(), project_id)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/projects")
def api_save_project(data: dict[str, Any]):
    try:
        return save_project(_root(), data)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/projects/{project_id}")
def api_delete_project(project_id: str):
    try:
        if not delete_project(_root(), project_id):
            raise HTTPException(404, "项目不存在")
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/projects/{project_id}/plugins")
def api_project_plugins(project_id: str):
    try:
        proj = load_project(_root(), project_id)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    desc = _project_registry(project_id).describe_all()
    return annotate_plugins_meta(desc, enabled_plugins=proj["enabled_plugins"])


# ---- 2. 项目级环境管理（完整 CRUD） ----
@app.get("/api/projects/{project_id}/environments")
def api_project_envs(project_id: str):
    try:
        return list_envs(_root(), project_id)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/projects/{project_id}/environments/{env_name}")
def api_project_env_get(project_id: str, env_name: str, reveal: bool = False):
    try:
        return load_env(_root(), project_id, env_name, reveal_secrets=reveal)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/projects/{project_id}/environments/{env_name}")
def api_project_env_save(project_id: str, env_name: str, payload: dict[str, Any]):
    try:
        return save_env(_root(), project_id, env_name, payload)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/projects/{project_id}/environments/{env_name}")
def api_project_env_delete(project_id: str, env_name: str):
    try:
        if not delete_env(_root(), project_id, env_name):
            raise HTTPException(404, "环境不存在")
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(400, str(e))


# ---- 3. 项目级接口库（基于 ImporterPlugin 统一管理） ----
@app.get("/api/projects/{project_id}/interfaces")
def api_project_interfaces(project_id: str):
    try:
        return list_project_interfaces(_root(), project_id)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/projects/{project_id}/interfaces/{name}")
def api_project_interface_detail(project_id: str, name: str, source: str = "root"):
    try:
        return load_project_interface(_root(), project_id, name, source=source)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/projects/{project_id}/interfaces/{name}")
def api_project_interface_save(project_id: str, name: str, data: dict[str, Any], source: str = "root"):
    try:
        return save_project_interface(_root(), project_id, name, data, source=source)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/projects/{project_id}/interfaces/{name}")
def api_project_interface_delete(project_id: str, name: str, source: str = "root"):
    try:
        ok = delete_project_interface(_root(), project_id, name, source=source)
        if not ok:
            raise HTTPException(404, f"接口定义不存在: {name}")
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/projects/{project_id}/interfaces/import")
async def api_project_interface_import(project_id: str, file: UploadFile = File(...), name: str = "", env: str = ""):
    raw = await file.read()
    fname = file.filename or "spec.json"
    if_dir = project_subdir(_root(), project_id, "interfaces")
    if_dir.mkdir(parents=True, exist_ok=True)
    stem = (name or Path(fname).stem).strip() or "spec"
    ext = Path(fname).suffix.lower()
    if ext not in (".json", ".yaml", ".yml"):
        raise HTTPException(400, f"暂仅支持 .json / .yaml / .yml 上传: {fname}")
    try:
        target = _safe_child(if_dir, f"{stem}{ext}")
    except ValueError as e:
        raise HTTPException(400, str(e))
    env_tag = str(env or "").strip()
    if env_tag:
        try:
            import yaml as _yaml
            obj = json.loads(raw.decode("utf-8-sig")) if ext == ".json" else (_yaml.safe_load(raw.decode("utf-8-sig")) or {})
            if isinstance(obj, dict):
                obj["env"] = env_tag
                out_text = json.dumps(obj, ensure_ascii=False, indent=2) if ext == ".json" else _yaml.safe_dump(obj, allow_unicode=True, sort_keys=False)
                target.write_text(out_text, encoding="utf-8")
            else:
                target.write_bytes(raw)
        except Exception:
            target.write_bytes(raw)
    else:
        target.write_bytes(raw)
    return {"ok": True, "name": stem, "filename": target.name, "env": env_tag}


@app.post("/api/openapi/draft")
async def api_openapi_draft(
    file: UploadFile = File(...),
    base_url: str = "",
    tag: str = "",
    path_prefix: str = "",
    project_id: str = "hub",
):
    from .plugins.http.openapi_gen import generate_plan_draft

    raw = await file.read()
    try:
        draft = generate_plan_draft(
            file.filename or "openapi.json",
            raw,
            base_url=base_url,
            tag=tag,
            path_prefix=path_prefix,
        )
        draft["project_id"] = project_id
        return draft
    except Exception as e:
        raise HTTPException(400, str(e))



# ---- 3b. 项目级自定义脚本管理（scripts/*.py） ----
@app.get("/api/projects/{project_id}/scripts")
def api_project_scripts_list(project_id: str):
    try:
        return list_project_scripts(_root(), project_id)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/projects/{project_id}/scripts/{name:path}")
def api_project_script_get(project_id: str, name: str):
    try:
        return load_project_script(_root(), project_id, name)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.put("/api/projects/{project_id}/scripts/{name:path}")
def api_project_script_save(project_id: str, name: str, req: SaveScriptReq):
    try:
        return save_project_script(
            _root(),
            project_id,
            name,
            req.content,
            validate_syntax=req.validate_syntax,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/projects/{project_id}/scripts/{name:path}")
def api_project_script_delete(project_id: str, name: str):
    try:
        ok = delete_project_script(_root(), project_id, name)
        if not ok:
            raise HTTPException(404, f"脚本不存在: {name}")
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(400, str(e))

# ---- 4. 计划校验 / 异步任务 / 实时进度 SSE / 取消 ----
@app.post("/api/plans/validate")
def api_validate_plan(req: RunPlanReq):
    pid = req.project_id or str(req.plan.get("project_id") or "hub")
    proj_reg = _project_registry(pid)
    engine = GenericEngine(
        proj_reg,
        flow_loader=lambda fid: flow_store.load_flow(fid, project_id=pid),
    )
    chk = engine.validate_plan(req.plan, resources_config=req.resources_config)
    warnings = list(chk.get("warnings") or [])

    # 检查项目插件开关
    proj_packs = proj_reg.list_packs()
    used_packs = plan_used_packs(req.plan, packs=proj_packs)
    raw_enabled = _safe_project_enabled(pid)
    enabled = normalize_enabled_plugins(raw_enabled, packs=proj_packs) if raw_enabled is not None else None
    disabled_used = [p for p in used_packs if enabled is not None and p not in enabled]
    if disabled_used:
        warnings.append(f"当前项目未启用插件包: {', '.join(disabled_used)}（可在插件中心开启）")

    # 检查环境缺失变量
    needed_vars = find_plan_template_vars(req.plan)
    env_vars: set[str] = set()
    if req.env:
        try:
            env_data = load_env(_root(), pid, req.env, reveal_secrets=False)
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


@app.post("/api/plans/run")
def api_run_plan(req: RunPlanReq):
    pid = req.project_id or str(req.plan.get("project_id") or "hub")
    plan = dict(req.plan)
    plan["project_id"] = pid
    engine = GenericEngine(
        _project_registry(pid),
        flow_loader=lambda fid: flow_store.load_flow(fid, project_id=pid),
        env_loader=lambda ename: load_env(_root(), pid, ename, reveal=True),
    )
    try:
        return engine.run(
            plan,
            resources_config=req.resources_config,
            listeners=_make_listeners(pid),
            env=req.env,
            root_dir=_root(),
            strict_vars=req.strict_vars,
            command_line=f"api:/api/plans/run?project={pid}",
        )
    except Exception as e:
        raise HTTPException(500, str(e))


@app.post("/api/jobs")
def api_start_job(req: RunPlanReq):
    pid = req.project_id or str(req.plan.get("project_id") or "hub")
    plan = dict(req.plan)
    plan["project_id"] = pid
    engine = GenericEngine(
        _project_registry(pid),
        flow_loader=lambda fid: flow_store.load_flow(fid, project_id=pid),
    )
    return JOB_MANAGER.start(
        engine,
        plan,
        resources_config=req.resources_config,
        listeners=_make_listeners(pid),
        env=req.env,
        root_dir=_root(),
        strict_vars=req.strict_vars,
        command_line=f"api:/api/jobs?project={pid}",
    )


@app.get("/api/jobs")
def api_list_jobs(limit: int = 30, project_id: str = ""):
    jobs = JOB_MANAGER.list_jobs(limit=max(1, int(limit)) if limit else 30)
    if project_id:
        jobs = [j for j in jobs if str(j.get("project_id") or "") == project_id]
    return jobs


@app.get("/api/jobs/{job_id}")
def api_get_job(job_id: str, include_result: bool = True, events_from: int = -1):
    st = JOB_MANAGER.get(job_id, include_result=include_result, events_from=events_from)
    if st is None:
        raise HTTPException(404, "任务不存在")
    return st


@app.post("/api/jobs/{job_id}/cancel")
def api_cancel_job(job_id: str, reason: str = "用户停止"):
    if not JOB_MANAGER.cancel(job_id, reason=reason):
        raise HTTPException(404, "任务不存在")
    return {"ok": True, "job_id": job_id}


class JobInputReq(BaseModel):
    prompt_id: str = ""
    action: str = "confirm"  # confirm | reject
    choice: Any = ""
    comment: str = ""


@app.post("/api/jobs/{job_id}/input")
def api_submit_job_input(job_id: str, req: JobInputReq):
    ok = JOB_MANAGER.submit_input(
        job_id,
        {
            "prompt_id": req.prompt_id,
            "action": req.action,
            "choice": req.choice,
            "comment": req.comment,
        },
    )
    if not ok:
        raise HTTPException(409, "任务不存在或当前未处于等待人工决策状态")
    return {"ok": True, "job_id": job_id}


@app.get("/api/jobs/{job_id}/events")
def api_job_events(
    job_id: str,
    from_index: int = 0,
    last_event_id: str | None = Header(default=None),
):
    if JOB_MANAGER.get(job_id, include_result=False) is None:
        raise HTTPException(404, "任务不存在")

    # 浏览器 EventSource 自动重连时会携带 Last-Event-ID；它优先于查询参数，
    # 避免重连后重复投递已消费事件。
    start_index = from_index
    if last_event_id is not None and last_event_id.strip() != "":
        try:
            start_index = int(last_event_id.strip())
        except (TypeError, ValueError):
            start_index = from_index

    def _gen():
        for event_name, payload, event_id in JOB_MANAGER.iter_events(
            job_id, from_index=start_index, include_id=True
        ):
            lines: list[str] = []
            if event_id is not None:
                lines.append(f"id: {event_id}")
            lines.append(f"event: {event_name}")
            lines.append(f"data: {json.dumps(payload, ensure_ascii=False, default=str)}")
            yield "\n".join(lines) + "\n\n"

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---- 5. 统一运行记录（按 project_id 隔离；汇总导出路由由 reporters 插件通过 mount_routers 挂载） ----
@app.get("/api/runs")
def api_list_runs(project_id: str = "hub"):
    st = LocalFileStorage(_root())
    runs = st.list_runs(project_id=project_id)
    flows = flow_store.list_flows(project_id=project_id)
    _, cat_rules = flow_store.load_project_category_config(project_id)
    by_id = {str(f.get("id") or ""): f for f in flows}
    by_name = {str(f.get("name") or ""): f for f in flows}
    from .core import classify_run_status
    for r in runs:
        m = r.get("manifest") if isinstance(r.get("manifest"), dict) else {}
        fid = str(m.get("plan_id") or "")
        fname = str(m.get("plan_name") or "")
        matched = by_id.get(fid) or by_name.get(fname)
        if matched and matched.get("category"):
            cat = str(matched["category"])
        else:
            cat = flow_store.infer_category(m, fid=fid or str(r.get("run_id") or ""), name=fname, tags=m.get("tags") or [], rules=cat_rules)
        r["category"] = cat
        r["status_class"] = classify_run_status(r.get("summary"))
    return runs


@app.get("/api/runs/{run_id}")
def api_get_run(run_id: str, project_id: str = "hub"):
    st = LocalFileStorage(_root())
    try:
        rdir = _safe_child(st._kind_dir("runs", project_id), run_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not rdir.is_dir():
        raise HTTPException(404, "运行记录不存在")

    def _rj(fname: str, default: Any) -> Any:
        p = rdir / fname
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default

    def _rjl(fname: str) -> list[dict[str, Any]]:
        p = rdir / fname
        if not p.is_file():
            return []
        rows: list[dict[str, Any]] = []
        for ln in p.read_text(encoding="utf-8").splitlines():
            if ln.strip():
                try:
                    rows.append(json.loads(ln))
                except Exception:
                    continue
        return rows

    from urllib.parse import quote as _q
    from .core import classify_run_status
    manifest = _rj("manifest.json", {})
    summary = _rj("summary.json", {})
    steps = _rjl("steps.jsonl")
    for srow in steps:
        sfiles = srow.get("saved_files") or []
        if sfiles:
            srow["saved_file_urls"] = {
                str(f): f"/api/runs/{_q(run_id, safe='')}/files/{_q(str(f).replace(chr(92), '/'), safe='/')}?project_id={_q(project_id, safe='')}"
                for f in sfiles
            }
    _, cat_rules = flow_store.load_project_category_config(project_id)
    return {
        "run_id": run_id,
        "project_id": project_id,
        "manifest": manifest,
        "summary": summary,
        "status_class": classify_run_status(summary),
        "category": flow_store.infer_category(manifest, fid=str(manifest.get("plan_id") or run_id), name=str(manifest.get("plan_name") or ""), rules=cat_rules),
        "steps": steps,
        "metrics": _rjl("metrics.jsonl"),
        "diff": _rj("config_diff.json", []),
        "extra": _rj("extra_data.json", {}),
        "report_html_url": f"/api/runs/{run_id}/report.html?project_id={project_id}" if (rdir / "report.html").is_file() else "",
    }


@app.delete("/api/runs/{run_id}")
def api_delete_run(run_id: str, project_id: str = "hub"):
    st = LocalFileStorage(_root())
    try:
        rdir = _safe_child(st._kind_dir("runs", project_id), run_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not rdir.is_dir():
        raise HTTPException(404, "运行记录不存在")
    shutil.rmtree(rdir, ignore_errors=True)
    return {"ok": True}


@app.get("/api/runs/{run_id}/report.html")
def api_run_report_html(run_id: str, project_id: str = "hub"):
    st = LocalFileStorage(_root())
    try:
        hp = _safe_child(st._kind_dir("runs", project_id), run_id) / "report.html"
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not hp.is_file():
        raise HTTPException(404, "HTML 报告不存在")
    return FileResponse(hp, media_type="text/html; charset=utf-8")


@app.get("/api/runs/{run_id}/files/{filename:path}")
def api_run_file(run_id: str, filename: str, project_id: str = "hub"):
    st = LocalFileStorage(_root())
    try:
        rdir = _safe_child(st._kind_dir("runs", project_id), run_id).resolve()
    except ValueError as e:
        raise HTTPException(400, str(e))
    fp = (rdir / filename).resolve()
    if fp == rdir or not fp.is_relative_to(rdir) or not fp.is_file():
        raise HTTPException(404, "附件不存在")
    return FileResponse(fp)


# ---- 6. 流程 (Flow，按 project_id 隔离) ----
@app.get("/api/flow/meta")
def api_flow_meta(project_id: str = ""):
    reg = _project_registry(project_id)
    desc = reg.describe_all()
    enabled = _safe_project_enabled(project_id) if project_id else None
    meta = annotate_plugins_meta(desc, enabled_plugins=enabled)
    atoms = [*meta["steps"], *[{**b, "pack_id": "control", "enabled": True} for b in flow_store.BUILTIN_NODE_SPECS]]
    return {"atoms": atoms, "port_labels": flow_store.PORT_LABELS, "packs": meta["packs"]}


@app.get("/api/plugins/examples")
def api_plugin_examples(action: str, project_id: str = "hub", limit: int = 3):
    target_action = str(action or "").strip()
    if not target_action:
        return []

    def _scan_project(pid: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        try:
            items = flow_store.list_flows(project_id=pid)
        except Exception:
            return found
        for item in items:
            fid = str(item.get("id") or "")
            if not fid:
                continue
            try:
                fl = flow_store.load_flow(fid, project_id=pid)
            except Exception:
                continue
            nodes = fl.get("nodes") or []
            edges = fl.get("edges") or []
            node_map = {str(n.get("id")): n for n in nodes if isinstance(n, dict)}
            for n in nodes:
                if not isinstance(n, dict) or str(n.get("action") or "") != target_action:
                    continue
                nid = str(n.get("id") or "")
                prev_e = next((e for e in edges if str(e.get("to")) == nid), None)
                next_e = next((e for e in edges if str(e.get("from")) == nid), None)
                prev_n = node_map.get(str(prev_e.get("from"))) if prev_e else None
                next_n = node_map.get(str(next_e.get("to"))) if next_e else None
                found.append({
                    "project_id": pid,
                    "flow_id": fid,
                    "flow_name": fl.get("name") or fid,
                    "category": item.get("category") or "",
                    "node_id": nid,
                    "label": n.get("label") or target_action,
                    "params": n.get("params") or {},
                    "prev_label": (prev_n.get("label") or prev_n.get("action")) if prev_n else "",
                    "next_label": (next_n.get("label") or next_n.get("action")) if next_n else "",
                })
                if len(found) >= max(1, int(limit)):
                    return found
        return found

    examples = _scan_project(project_id)
    if not examples:
        try:
            for proj in list_projects(_root()):
                other = str(proj.get("id") or "")
                if other and other != project_id:
                    examples.extend(_scan_project(other))
                    if len(examples) >= max(1, int(limit)):
                        break
        except Exception:
            pass
    return examples[: max(1, int(limit))]



class CreateFolderReq(BaseModel):
    path: str


def _enrich_harness_sessions(project_id: str, sessions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """为缺少 flow_id 的会话通过项目 Flow 节点 session_id 参数反查关联流程。"""
    try:
        if all(s.get("flow_id") for s in sessions):
            return sessions
        flow_map: dict[str, str] = {}
        for item in flow_store.list_flows(project_id=project_id):
            fid = str(item.get("id") or "")
            if not fid:
                continue
            try:
                fl = flow_store.load_flow(fid, project_id=project_id)
            except Exception:
                continue
            for n in fl.get("nodes") or []:
                if not isinstance(n, dict):
                    continue
                pm = n.get("params") if isinstance(n.get("params"), dict) else {}
                sid = str(pm.get("session_id") or "").strip()
                if sid and sid not in flow_map:
                    flow_map[sid] = fid
        for s in sessions:
            if not s.get("flow_id"):
                s["flow_id"] = flow_map.get(str(s.get("session_id") or ""), "")
        return sessions
    except Exception:
        return sessions


@app.get("/api/projects/{project_id}/tree")
def api_project_tree(project_id: str):
    """返回项目完整目录树（flows 嵌套目录、scripts、environments），供工作台资源管理器渲染。"""
    try:
        flows = flow_store.list_flows(project_id=project_id)
        folders = flow_store.list_flow_folders(project_id=project_id)
        scripts = list_project_scripts(_root(), project_id)
        envs = list_envs(_root(), project_id)
        raw_ifaces = list_project_interfaces(_root(), project_id)
        interfaces_catalog = []
        for meta in raw_ifaces:
            entry = dict(meta)
            try:
                detail = load_project_interface(_root(), project_id, meta["name"], source=meta.get("source", "root"))
                if detail.get("kind") == "openapi":
                    entry["endpoints"] = detail.get("endpoints") or []
                else:
                    # 通用 items 转成可插入画布的接口列表
                    eps = []
                    for it in (detail.get("items") or []):
                        if not isinstance(it, dict):
                            continue
                        eps.append({
                            "method": str(it.get("method") or "GET").upper(),
                            "path": str(it.get("path") or it.get("url") or it.get("name") or ""),
                            "summary": str(it.get("summary") or it.get("name") or it.get("description") or ""),
                            "tags": list(it.get("tags") or []),
                            "headers": list(it.get("headers") or []) if isinstance(it.get("headers"), list) else [],
                            "has_body": bool(it.get("body") or it.get("json") or it.get("has_body")),
                            "body": it.get("json") if it.get("json") is not None else it.get("body"),
                        })
                    entry["endpoints"] = eps
            except Exception:
                entry["endpoints"] = []
            interfaces_catalog.append(entry)
        script_folders = list_project_script_folders(_root(), project_id)
        harness_sessions: list[dict[str, Any]] = []
        try:
            from .plugins.harness.state import list_session_summaries

            proj = load_project(_root(), project_id)
            enabled_plugins = set(proj.get("enabled_plugins") or [])
            if "harness" in enabled_plugins:
                harness_sessions = _enrich_harness_sessions(project_id, list_session_summaries(_root(), project_id))
        except Exception:
            harness_sessions = []
        return {
            "project_id": project_id,
            "flows": flows,
            "flow_folders": folders,
            "scripts": scripts,
            "script_folders": script_folders,
            "environments": envs,
            "interfaces": interfaces_catalog,
            "harness_sessions": harness_sessions,
        }
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/projects/{project_id}/harness/sessions")
def api_harness_sessions_list(project_id: str):
    """列出项目 Harness 持久化会话记录。"""
    from .plugins.harness.state import list_session_summaries

    try:
        return _enrich_harness_sessions(project_id, list_session_summaries(_root(), project_id))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/projects/{project_id}/harness/sessions/{session_id}")
def api_harness_session_get(project_id: str, session_id: str):
    """读取指定 Harness 会话完整对话记录。"""
    from .plugins.harness.state import load_session_detail

    detail = load_session_detail(_root(), project_id, session_id)
    if detail is None:
        raise HTTPException(404, f"会话不存在: {session_id}")
    if not detail.get("flow_id"):
        _enrich_harness_sessions(project_id, [detail])
    return detail


class RenameHarnessSessionReq(BaseModel):
    new_id: str


def _update_flow_session_refs(project_id: str, old_id: str, new_id: str) -> None:
    try:
        for item in flow_store.list_flows(project_id=project_id):
            fid = str(item.get("id") or "")
            if not fid:
                continue
            try:
                fl = flow_store.load_flow(fid, project_id=project_id)
            except Exception:
                continue
            changed = False
            for n in fl.get("nodes") or []:
                if not isinstance(n, dict):
                    continue
                pm = n.get("params") if isinstance(n.get("params"), dict) else None
                if pm and str(pm.get("session_id") or "") == old_id:
                    pm["session_id"] = new_id
                    changed = True
            if changed:
                try:
                    flow_store.save_flow(fl, project_id=project_id)
                except Exception:
                    pass
    except Exception:
        pass


@app.put("/api/projects/{project_id}/harness/sessions/{session_id}")
def api_harness_session_rename(project_id: str, session_id: str, req: RenameHarnessSessionReq):
    from .plugins.harness.state import rename_session

    try:
        result = rename_session(_root(), project_id, session_id, req.new_id)
        if result is None:
            raise HTTPException(404, f"会话不存在: {session_id}")
        _update_flow_session_refs(project_id, result["old_id"], result["new_id"])
        return {"ok": True, **result}
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/projects/{project_id}/harness/sessions/{session_id}")
def api_harness_session_delete(project_id: str, session_id: str):
    from .plugins.harness.state import delete_session

    try:
        ok = delete_session(_root(), project_id, session_id)
        if not ok:
            raise HTTPException(404, f"会话不存在: {session_id}")
        return {"ok": True, "session_id": session_id}
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(400, str(e))


class PluginDirsReq(BaseModel):
    dirs: list[str] = []


@app.get("/api/plugins/skills")
def api_list_plugin_skills(project_id: str = "", include_core: bool = False):
    reg = _project_registry(project_id) if project_id else get_default_registry(root_dir=_root())
    skills = list(reg.list_skills())
    if include_core:
        seen = {str(s.get("name", "")) for s in skills}
        core_dir = _root() / ".agents" / "skills"
        if core_dir.is_dir():
            for skill_md in sorted(core_dir.glob("*/SKILL.md")):
                sname = skill_md.parent.name
                if sname in seen:
                    continue
                seen.add(sname)
                desc = ""
                try:
                    raw = skill_md.read_text(encoding="utf-8", errors="replace")
                    if raw.startswith("---"):
                        parts = raw.split("---", 2)
                        if len(parts) >= 3:
                            for line in parts[1].splitlines():
                                stripped = line.strip()
                                if stripped.startswith("description:"):
                                    desc = stripped.split(":", 1)[1].strip().strip('"\'')
                                    break
                except Exception:
                    pass
                skills.append({
                    "name": sname,
                    "description": desc,
                    "pack_id": "core",
                    "path": str(skill_md),
                })
    return {
        "skills": skills,
        "mcp_tools": reg.list_mcp_tools(),
    }


@app.get("/api/plugins/skills/{skill_name}")
def api_get_plugin_skill(skill_name: str, project_id: str = ""):
    reg = _project_registry(project_id) if project_id else get_default_registry(root_dir=_root())
    found = reg.get_skill(skill_name)
    if found is None:
        raise HTTPException(404, f"未找到插件 Skill: {skill_name}")
    return found


@app.get("/api/projects/{project_id}/data-files")
def api_list_project_data_files(project_id: str):
    """列出 projects/<project_id>/data/ 下的可用数据表文件。"""
    exts = {".csv", ".tsv", ".json", ".yaml", ".yml", ".xlsx"}
    try:
        ddir = project_subdir(_root(), project_id, "data")
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not ddir.is_dir():
        return []
    out = []
    for p in sorted(ddir.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in exts:
            continue
        rel_parts = p.relative_to(ddir).parts
        if any(part.startswith(".") for part in rel_parts):
            continue
        rel_posix = p.relative_to(ddir).as_posix()
        st = p.stat()
        out.append({
            "name": rel_posix,
            "filename": p.name,
            "dataset_file": f"projects/{project_id}/data/{rel_posix}",
            "ext": p.suffix.lower(),
            "size": st.st_size,
        })
    return out


@app.get("/api/projects/{project_id}/data-files/preview")
def api_preview_project_data_file(project_id: str, path: str):
    """预览项目数据表（CSV/JSON/YAML/XLSX）的列名、总行数与前 3 行样例。"""
    from .core.env_data import load_dataset_file

    raw = str(path or "").strip()
    if not raw:
        raise HTTPException(400, "path 不能为空")
    try:
        rows = load_dataset_file(raw, base_dir=_root(), allow_external=False)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(400, f"解析数据文件失败: {e}")

    cols = list(rows[0].keys()) if rows and isinstance(rows[0], dict) else []
    return {
        "path": raw,
        "total_rows": len(rows),
        "columns": cols,
        "sample": rows[:3],
    }


@app.get("/api/plugins/dirs")
def api_get_plugin_dirs():
    reg = get_default_registry(root_dir=_root())
    return {
        "dirs": load_plugin_dirs(_root()),
        "load_errors": list(getattr(reg, "_load_errors", [])),
    }


@app.put("/api/plugins/dirs")
def api_save_plugin_dirs(req: PluginDirsReq):
    saved = save_plugin_dirs(req.dirs, _root())
    reg = reload_default_registry(_root())
    return {
        "ok": True,
        "dirs": saved,
        "packs_count": len(reg.list_packs()),
        "steps_count": len(reg._steps),
        "load_errors": list(getattr(reg, "_load_errors", [])),
    }


@app.post("/api/plugins/reload")
def api_reload_plugins():
    reg = reload_default_registry(_root())
    return {
        "ok": True,
        "dirs": load_plugin_dirs(_root()),
        "packs_count": len(reg.list_packs()),
        "steps_count": len(reg._steps),
        "load_errors": list(getattr(reg, "_load_errors", [])),
    }


@app.post("/api/projects/{project_id}/folders")
def api_project_create_folder(project_id: str, req: CreateFolderReq):
    try:
        return flow_store.create_flow_folder(req.path, project_id=project_id)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.post("/api/projects/{project_id}/script-folders")
def api_project_create_script_folder(project_id: str, req: CreateFolderReq):
    try:
        return create_project_script_folder(_root(), project_id, req.path)
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/projects/{project_id}/folders")
def api_project_delete_folder(project_id: str, path: str = ""):
    try:
        return flow_store.delete_flow_folder(path, project_id=project_id, root_dir=_root())
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/projects/{project_id}/script-folders")
def api_project_delete_script_folder(project_id: str, path: str = ""):
    try:
        return delete_project_script_folder(_root(), project_id, path)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


class RenameItemReq(BaseModel):
    kind: str  # "flow" | "script" | "env"
    old_id: str
    new_id: str


@app.post("/api/projects/{project_id}/rename")
def api_project_rename_item(project_id: str, req: RenameItemReq):
    """重命名项目内的流程、脚本或环境文件。"""
    kind = req.kind.strip().lower()
    try:
        if kind == "flow":
            old_p = flow_store._flow_path(req.old_id, project_id)
            if not old_p.is_file():
                raise HTTPException(404, f"流程不存在: {req.old_id}")
            old_data = flow_store.load_flow(req.old_id, project_id=project_id)
            old_canonical = str(old_data.get("id") or req.old_id)
            old_name = str(old_data.get("name") or old_canonical)
            new_id = flow_store._safe_id(req.new_id)
            new_p = flow_store._flow_path(new_id, project_id)
            if new_p.exists() and new_p != old_p:
                raise HTTPException(409, f"目标流程已存在: {new_id}")
            new_p.parent.mkdir(parents=True, exist_ok=True)
            data = dict(old_data)
            data["id"] = new_id
            saved = flow_store.save_flow(data, project_id=project_id)
            if old_p != new_p and old_p.is_file():
                old_p.unlink()
            new_name = str(saved.get("name") or old_name)
            if old_canonical != new_id or old_name != new_name:
                flow_store.propagate_flow_references(
                    project_id, old_canonical, new_id, old_name, new_name, root_dir=_root()
                )
            return {"ok": True, "kind": "flow", "old_id": old_canonical, "new_id": new_id}
        if kind == "script":
            import re as _re

            detail = load_project_script(_root(), project_id, req.old_id.strip())
            old_canonical = detail["name"]
            old_ext = detail.get("ext") or ".py"
            raw_new = req.new_id.strip()
            has_ext = bool(_re.search(r"\.[0-9A-Za-z][0-9A-Za-z0-9_-]{0,15}$", raw_new))
            target_input = raw_new if has_ext or old_ext == ".py" else f"{raw_new}{old_ext}"
            saved = save_project_script(_root(), project_id, target_input, detail["content"], validate_syntax=False)
            new_canonical = saved["name"]
            if old_canonical != new_canonical:
                delete_project_script(_root(), project_id, old_canonical)
            return {"ok": True, "kind": "script", "old_id": old_canonical, "new_id": new_canonical}
        if kind == "env":
            old_name = req.old_id.strip().removesuffix(".yaml").removesuffix(".yml")
            new_name = req.new_id.strip().removesuffix(".yaml").removesuffix(".yml")
            detail = load_env(_root(), project_id, old_name, reveal_secrets=True)
            save_env(
                _root(),
                project_id,
                new_name,
                {
                    "description": detail.get("description", ""),
                    "vars": detail.get("vars", {}),
                    "resources": detail.get("resources", {}),
                },
            )
            if old_name != new_name:
                delete_env(_root(), project_id, old_name)
            return {"ok": True, "kind": "env", "old_id": old_name, "new_id": new_name}
        raise HTTPException(400, f"不支持的重命名类型: {kind}")
    except HTTPException:
        raise
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


def _project_fs_snapshot(root_dir: Path, project_id: str) -> dict[str, tuple[int, int]]:
    """采集项目目录（flows/scripts/environments/project.yaml）的轻量文件指纹。"""
    pdir = project_subdir(root_dir, project_id, "flows").parent
    snap: dict[str, tuple[int, int]] = {}
    if not pdir.is_dir():
        return snap
    meta = pdir / "project.yaml"
    if meta.is_file():
        st = meta.stat()
        snap["project.yaml"] = (st.st_mtime_ns, st.st_size)
    for sub, exts in (("flows", (".yaml", ".yml")), ("scripts", None), ("environments", (".yaml", ".yml", ".json"))):
        sdir = pdir / sub
        if not sdir.is_dir():
            continue
        for f in sdir.rglob("*"):
            if not f.is_file() or f.name.startswith("."):
                continue
            if exts is not None and f.suffix.lower() not in exts:
                continue
            if any(part.startswith(".") or part == "__pycache__" for part in f.relative_to(sdir).parts):
                continue
            try:
                st = f.stat()
                snap[f.relative_to(pdir).as_posix()] = (st.st_mtime_ns, st.st_size)
            except OSError:
                continue
    # Harness 持久化会话文件也触发实时刷新
    hdir = pdir / ".harness" / "sessions"
    if hdir.is_dir():
        for f in hdir.glob("*.json"):
            if f.is_file():
                try:
                    st = f.stat()
                    snap[f.relative_to(pdir).as_posix()] = (st.st_mtime_ns, st.st_size)
                except OSError:
                    continue
    return snap


@app.get("/api/projects/{project_id}/events")
async def api_project_events(project_id: str):
    """SSE 实时文件变更流：当外部 Agent/CLI/MCP 修改项目磁盘文件时，即时推送给 Web 工作台刷新。"""
    async def event_stream():
        prev = _project_fs_snapshot(_root(), project_id)
        yield f"data: {json.dumps({'type': 'connected', 'project_id': project_id})}\n\n"
        ticks = 0
        while True:
            await asyncio.sleep(0.8)
            ticks += 1
            cur = _project_fs_snapshot(_root(), project_id)
            if cur != prev:
                changed = sorted(
                    {k for k in set(cur) | set(prev) if cur.get(k) != prev.get(k)}
                )
                prev = cur
                payload = {"type": "fs_changed", "changed": changed}
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            elif ticks % 20 == 0:
                yield ": ping\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/flow/list")
def api_flow_list(q: str = "", project_id: str = "hub"):
    return flow_store.list_flows(q=q, project_id=project_id)


@app.get("/api/flow/items/{fid:path}")
def api_flow_get(fid: str, project_id: str = "hub"):
    try:
        return flow_store.load_flow(fid, project_id=project_id)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))


@app.put("/api/flow/items")
def api_flow_save(data: dict[str, Any], project_id: str = ""):
    pid = project_id or str(data.get("project_id") or "hub")
    return flow_store.save_flow(data, project_id=pid)


@app.delete("/api/flow/items/{fid:path}")
def api_flow_delete(fid: str, project_id: str = "hub"):
    flow_store.delete_flow(fid, project_id=project_id)
    return {"ok": True}


@app.post("/api/flow/run")
def api_flow_run(req: RunFlowReq):
    try:
        pid = req.project_id or "hub"
        plan = flow_store.load_flow(req.flow_id, project_id=pid)
        engine = GenericEngine(
            _project_registry(pid),
            flow_loader=lambda fid: flow_store.load_flow(fid, project_id=pid),
        )
        res = engine.run(
            plan,
            resources_config=req.resources_config,
            listeners=_make_listeners(pid),
            env=req.env,
            root_dir=_root(),
            command_line=f"api:/api/flow/run/{req.flow_id}?project={pid}",
        )
        res["flow_id"] = req.flow_id
        res["flow_name"] = plan.get("name", req.flow_id)
        return res
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(500, str(e))
