# -*- coding: utf-8 -*-
"""异步任务（Jobs）、断点续跑、人工输入提交、SSE 事件流与运行报告（Runs）路由。"""
from __future__ import annotations

import json
import shutil
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse

from ..workspace import flow_store
from ..core import GenericEngine, LocalFileStorage
from ..workspace import load_env
from ..core.storage import _safe_child
from .deps import (
    JobInputReq,
    RunPlanReq,
    get_job_manager,
    get_project_registry,
    get_root,
    make_listeners,
)

router = APIRouter()


@router.post("/api/jobs")
def api_start_job(req: RunPlanReq):
    pid = req.project_id or str(req.plan.get("project_id") or "hub")
    plan = dict(req.plan)
    plan["project_id"] = pid
    engine = GenericEngine(
        get_project_registry(pid),
        flow_loader=lambda fid: flow_store.load_flow(fid, project_id=pid),
    )
    return get_job_manager().start(
        engine,
        plan,
        resources_config=req.resources_config,
        listeners=make_listeners(pid),
        env=req.env,
        root_dir=get_root(),
        strict_vars=req.strict_vars,
        command_line=f"api:/api/jobs?project={pid}",
    )



@router.get("/api/jobs")
def api_list_jobs(limit: int = 30, project_id: str = ""):
    jobs = get_job_manager().list_jobs(limit=max(1, int(limit)) if limit else 30)
    if project_id:
        jobs = [j for j in jobs if str(j.get("project_id") or "") == project_id]
    return jobs



@router.get("/api/jobs/recoverable")
def api_list_recoverable_jobs(project_id: str = ""):
    return {"jobs": get_job_manager().list_recoverable(project_id=project_id.strip() or None)}



@router.post("/api/jobs/{job_id}/resume")
def api_resume_job(job_id: str):
    if get_job_manager().store is None:
        raise HTTPException(503, "未启用运行时持久化存储")
    saved = get_job_manager().store.get_job(job_id)
    if saved is None:
        raise HTTPException(404, f"找不到任务: {job_id}")
    pid = str(saved.get("project_id") or "hub")
    reg = get_project_registry(pid)
    eng = GenericEngine(reg, flow_loader=lambda fid: flow_store.load_flow(fid, project_id=pid))
    return get_job_manager().resume(
        job_id,
        eng,
        listeners=make_listeners(pid),
        root_dir=get_root(),
    )



@router.get("/api/jobs/{job_id}")
def api_get_job(job_id: str, include_result: bool = True, events_from: int = -1):
    st = get_job_manager().get(job_id, include_result=include_result, events_from=events_from)
    if st is None:
        raise HTTPException(404, "任务不存在")
    return st



@router.post("/api/jobs/{job_id}/cancel")
def api_cancel_job(job_id: str, reason: str = "用户停止"):
    if not get_job_manager().cancel(job_id, reason=reason):
        raise HTTPException(404, "任务不存在")
    return {"ok": True, "job_id": job_id}



@router.post("/api/jobs/{job_id}/input")
def api_submit_job_input(job_id: str, req: JobInputReq):
    ok = get_job_manager().submit_input(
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



@router.get("/api/jobs/{job_id}/events")
def api_job_events(
    job_id: str,
    from_index: int = 0,
    last_event_id: str | None = Header(default=None),
):
    if get_job_manager().get(job_id, include_result=False) is None:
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
        for event_name, payload, event_id in get_job_manager().iter_events(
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



@router.get("/api/runs")
def api_list_runs(project_id: str = "hub"):
    st = LocalFileStorage(get_root())
    runs = st.list_runs(project_id=project_id)
    flows = flow_store.list_flows(project_id=project_id)
    _, cat_rules = flow_store.load_project_category_config(project_id)
    by_id = {str(f.get("id") or ""): f for f in flows}
    by_name = {str(f.get("name") or ""): f for f in flows}
    from ..core import classify_run_status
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



@router.get("/api/runs/{run_id}")
def api_get_run(run_id: str, project_id: str = "hub"):
    st = LocalFileStorage(get_root())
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
    from ..core import classify_run_status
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



@router.delete("/api/runs/{run_id}")
def api_delete_run(run_id: str, project_id: str = "hub"):
    st = LocalFileStorage(get_root())
    try:
        rdir = _safe_child(st._kind_dir("runs", project_id), run_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not rdir.is_dir():
        raise HTTPException(404, "运行记录不存在")
    shutil.rmtree(rdir, ignore_errors=True)
    return {"ok": True}



@router.get("/api/runs/{run_id}/report.html")
def api_run_report_html(run_id: str, project_id: str = "hub"):
    st = LocalFileStorage(get_root())
    try:
        hp = _safe_child(st._kind_dir("runs", project_id), run_id) / "report.html"
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not hp.is_file():
        raise HTTPException(404, "HTML 报告不存在")
    return FileResponse(hp, media_type="text/html; charset=utf-8")



@router.get("/api/runs/{run_id}/files/{filename:path}")
def api_run_file(run_id: str, filename: str, project_id: str = "hub"):
    st = LocalFileStorage(get_root())
    try:
        rdir = _safe_child(st._kind_dir("runs", project_id), run_id).resolve()
    except ValueError as e:
        raise HTTPException(400, str(e))
    fp = (rdir / filename).resolve()
    if fp == rdir or not fp.is_relative_to(rdir) or not fp.is_file():
        raise HTTPException(404, "附件不存在")
    return FileResponse(fp)

