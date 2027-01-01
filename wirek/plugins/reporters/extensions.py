# -*- coding: utf-8 -*-
"""
reporters 插件的宿主扩展（CLI 子命令 + FastAPI 路由）：
  - CLI:    report (list / open / delete / summary / export)、replay
  - Router: /api/projects/{project_id}/{offline_report.zip, summary_cases.csv, summary_cases.json, summary_report.html}
"""
import json
import webbrowser
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ...workspace import flow_store
from ...core import LocalFileStorage, classify_run_status
from ...workspace import load_project


def register_reporters_cli(subparsers: Any, cli_ctx: dict[str, Any]) -> None:
    """挂载 report 与 replay CLI 子命令。"""
    root_dir: Path = cli_ctx["root_dir"]
    emit = cli_ctx["emit"]

    p_rep = subparsers.add_parser("report", help="查看历史运行记录与综合测试报告")
    rep_sub = p_rep.add_subparsers(dest="action", required=True)

    p_rep_list = rep_sub.add_parser("list")
    p_rep_list.add_argument("--project", default="hub", help="项目 ID")
    p_rep_list.add_argument("--env", default="", help="按环境名筛选")
    p_rep_list.add_argument("--json", action="store_true", dest="as_json")

    p_rep_open = rep_sub.add_parser("open")
    p_rep_open.add_argument("run_id")
    p_rep_open.add_argument("--project", default="hub", help="项目 ID")
    p_rep_open.add_argument("--json", action="store_true", dest="as_json")

    p_rep_del = rep_sub.add_parser("delete", help="删除指定运行记录")
    p_rep_del.add_argument("run_id")
    p_rep_del.add_argument("--project", default="hub", help="项目 ID")
    p_rep_del.add_argument("--json", action="store_true", dest="as_json")

    p_rep_sum = rep_sub.add_parser("summary", help="生成项目级综合测试报告 HTML")
    p_rep_sum.add_argument("--project", default="hub", help="项目 ID")
    p_rep_sum.add_argument("--env", default="", help="按环境名筛选")
    p_rep_sum.add_argument("--out", default="", help="输出文件路径（默认 <project>_summary_report.html）")
    p_rep_sum.add_argument("--json", action="store_true", dest="as_json")

    p_rep_exp = rep_sub.add_parser("export", help="导出包含全部流程报告的离线 ZIP 包")
    p_rep_exp.add_argument("--project", default="hub", help="项目 ID")
    p_rep_exp.add_argument("--env", default="", help="按环境名筛选")
    p_rep_exp.add_argument("--out", default="", help="输出 ZIP 路径（默认 <project>_offline_report.zip）")
    p_rep_exp.add_argument("--json", action="store_true", dest="as_json")

    def _handle_report(args: Any) -> int:
        as_json = bool(getattr(args, "as_json", False))
        rdir = flow_store.runs_dir(args.project)
        st = LocalFileStorage(root_dir)

        if args.action == "list":
            raw_runs = st.list_runs(project_id=args.project)
            flows = flow_store.list_flows(project_id=args.project)
            _, cat_rules = flow_store.load_project_category_config(args.project)
            by_id = {str(f.get("id") or ""): f for f in flows}
            by_name = {str(f.get("name") or ""): f for f in flows}
            out_runs: list[dict[str, Any]] = []
            for r in raw_runs:
                m = r.get("manifest") if isinstance(r.get("manifest"), dict) else {}
                s = r.get("summary") if isinstance(r.get("summary"), dict) else {}
                env_name = str(m.get("env") or "").strip()
                if args.env and args.env not in env_name:
                    continue
                fid = str(m.get("plan_id") or "")
                fname = str(m.get("plan_name") or "")
                matched = by_id.get(fid) or by_name.get(fname)
                cat = (
                    str(matched["category"])
                    if matched and matched.get("category")
                    else flow_store.infer_category(
                        m,
                        fid=fid or str(r.get("run_id") or ""),
                        name=fname,
                        tags=m.get("tags") or [],
                        rules=cat_rules,
                    )
                )
                out_runs.append({
                    "run_id": r.get("run_id", ""),
                    "flow_id": fid,
                    "flow_name": fname or fid,
                    "category": cat,
                    "env": env_name,
                    "status_class": classify_run_status(s),
                    "started_at": str(m.get("started_at") or ""),
                    "ok_count": s.get("ok_count", 0),
                    "error_count": s.get("error_count", 0),
                    "total": s.get("total", 0),
                    "pass_rate": s.get("pass_rate", 0),
                })
            emit({"command_name": "report list", "exit_code": 0, "project_id": args.project, "count": len(out_runs), "runs": out_runs}, as_json)
            return 0

        if args.action == "delete":
            ok = flow_store.delete_flow_report(args.run_id, project_id=args.project)
            if not ok:
                raise FileNotFoundError(f"找不到运行记录: {args.run_id}")
            emit({"command_name": "report delete", "exit_code": 0, "project_id": args.project, "deleted": args.run_id}, as_json)
            return 0

        if args.action in ("summary", "export"):
            from .project_summary import build_project_offline_zip, build_project_summary_html

            proj = load_project(root_dir, args.project)
            flows = flow_store.list_flows(project_id=args.project)
            runs = st.list_runs(project_id=args.project)
            if args.action == "summary":
                doc = build_project_summary_html(proj, flows, runs, rdir, env_filter=args.env)
                out_path = Path(args.out) if args.out else Path(f"{args.project}_summary_report.html")
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(doc, encoding="utf-8")
                emit({"command_name": "report summary", "exit_code": 0, "project_id": args.project, "report_html": str(out_path.resolve()), "bytes": len(doc.encode("utf-8"))}, as_json)
            else:
                blob = build_project_offline_zip(proj, flows, runs, rdir, env_filter=args.env)
                out_path = Path(args.out) if args.out else Path(f"{args.project}_offline_report.zip")
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(blob)
                emit({"command_name": "report export", "exit_code": 0, "project_id": args.project, "zip_path": str(out_path.resolve()), "bytes": len(blob)}, as_json)
            return 0

        hp = rdir / args.run_id / "report.html"
        if not hp.is_file():
            raise FileNotFoundError(f"找不到报告: {hp}")
        webbrowser.open(hp.as_uri())
        emit({"command_name": "report open", "exit_code": 0, "report_html": str(hp)}, as_json)
        return 0

    for sub_p in (p_rep_list, p_rep_open, p_rep_del, p_rep_sum, p_rep_exp):
        sub_p.set_defaults(_handler=_handle_report)

    p_rpl = subparsers.add_parser("replay", help="查询某次运行的一键复现命令")
    p_rpl.add_argument("run_id")
    p_rpl.add_argument("--project", default="hub", help="项目 ID")
    p_rpl.add_argument("--json", action="store_true", dest="as_json")

    def _handle_replay(args: Any) -> int:
        as_json = bool(getattr(args, "as_json", False))
        mp = flow_store.runs_dir(args.project) / args.run_id / "manifest.json"
        if not mp.is_file():
            raise FileNotFoundError(f"找不到运行记录: {mp}")
        m = json.loads(mp.read_text(encoding="utf-8"))
        emit({"command_name": "replay", "exit_code": 0, "replay_cmd": m.get("command", ""), "repro_dir": str(mp.parent)}, as_json)
        return 0

    p_rpl.set_defaults(_handler=_handle_replay)


def build_reporters_router(api_ctx: dict[str, Any]) -> Any:
    """延迟构建项目综合测试报告与离线导出 FastAPI Router。"""
    from fastapi import APIRouter, HTTPException, Request
    from fastapi.responses import Response

    from .project_summary import (
        build_project_cases_csv,
        build_project_cases_payload,
        build_project_offline_zip,
        build_project_summary_html,
    )

    root_fn = api_ctx["root_dir"]
    router = APIRouter(tags=["reporters"])

    def _get_root() -> Path:
        return root_fn() if callable(root_fn) else Path(root_fn)

    @router.get("/api/projects/{project_id}/offline_report.zip")
    def api_project_offline_report_zip(project_id: str, env: str = ""):
        root = _get_root()
        proj = load_project(root, project_id)
        if proj is None:
            raise HTTPException(404, "项目不存在")
        st = LocalFileStorage(root)
        flows = flow_store.list_flows(project_id=project_id)
        runs = st.list_runs(project_id=project_id)
        runs_dir = st._kind_dir("runs", project_id)
        zbytes = build_project_offline_zip(proj, flows, runs, runs_dir, env_filter=env)
        suffix = f"_{env.replace(' ', '').replace('·', '-')}" if env and env != "all" else ""
        fname = f"{project_id}{suffix}_完整离线测试报告.zip"
        encoded = quote(fname)
        return Response(
            content=zbytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{project_id}_offline_report.zip"; filename*=UTF-8\'\'{encoded}'},
        )

    @router.get("/api/projects/{project_id}/summary_cases.csv")
    def api_project_summary_cases_csv(project_id: str, request: Request):
        root = _get_root()
        proj = load_project(root, project_id)
        if proj is None:
            raise HTTPException(404, "项目不存在")
        st = LocalFileStorage(root)
        flows = flow_store.list_flows(project_id=project_id)
        runs = st.list_runs(project_id=project_id)
        runs_dir = st._kind_dir("runs", project_id)
        base_url = str(request.base_url).rstrip("/")
        csv_text = build_project_cases_csv(proj, flows, runs, runs_dir, base_url=base_url)
        return Response(
            content=csv_text.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{project_id}_all_cases.csv"'},
        )

    @router.get("/api/projects/{project_id}/summary_cases.json")
    def api_project_summary_cases(project_id: str):
        root = _get_root()
        proj = load_project(root, project_id)
        if proj is None:
            raise HTTPException(404, "项目不存在")
        st = LocalFileStorage(root)
        flows = flow_store.list_flows(project_id=project_id)
        runs = st.list_runs(project_id=project_id)
        runs_dir = st._kind_dir("runs", project_id)
        return build_project_cases_payload(proj, flows, runs, runs_dir)

    @router.get("/api/projects/{project_id}/summary_report.html")
    def api_project_summary_report(project_id: str, download: int = 0, env: str = ""):
        root = _get_root()
        proj = load_project(root, project_id)
        if proj is None:
            raise HTTPException(404, "项目不存在")
        st = LocalFileStorage(root)
        flows = flow_store.list_flows(project_id=project_id)
        runs = st.list_runs(project_id=project_id)
        runs_dir = st._kind_dir("runs", project_id)
        doc = build_project_summary_html(proj, flows, runs, runs_dir, env_filter=env)
        headers: dict[str, str] = {}
        if download:
            headers["Content-Disposition"] = f'attachment; filename="{project_id}_summary_report.html"'
        return Response(content=doc, media_type="text/html; charset=utf-8", headers=headers)

    return router
