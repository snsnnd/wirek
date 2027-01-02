# -*- coding: utf-8 -*-
"""
wirek 统一 CLI — 微内核单引擎底座 + 插件扩展子命令

退出码契约：
  0 = PASS / COMPLETED
  1 = FAIL / 预检未通过
  2 = 环境错误 / 参数错误
"""
from __future__ import annotations

import argparse
import json
import shlex
import sys
from pathlib import Path
from typing import Any

import yaml

from .workspace import flow_store
from .core import GenericEngine, LocalFileStorage, classify_run_status, default_root_dir, get_default_registry
from .workspace import build_project_registry, load_project

ROOT_DIR = default_root_dir()


def _emit(payload: dict[str, Any], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        st = "PASS" if payload.get("exit_code") == 0 else ("FAIL" if payload.get("exit_code") == 1 else "ERROR")
        print(f"[{st}] {payload.get('command_name', '')}")
        if "summary" in payload:
            print("  summary:", json.dumps(payload["summary"], ensure_ascii=False))
        if payload.get("repro_dir"):
            print(f"  repro_dir:   {payload['repro_dir']}")
        if payload.get("report_html"):
            print(f"  report_html: {payload['report_html']}")
        if payload.get("error"):
            print(f"  error:       {payload['error']}")
        for item in payload.get("errors") or []:
            print(f"  error:       {item}")
        for item in payload.get("naming_guidelines") or []:
            print(f"  guideline:   {item}")
        for item in payload.get("warnings") or []:
            print(f"  warning:     {item}")


def _cmdline() -> str:
    return "wirek " + " ".join(shlex.quote(a) for a in sys.argv[1:])


def _command_name(args: Any) -> str:
    cmd = str(getattr(args, "cmd", "") or "cli")
    action = str(getattr(args, "action", "") or "")
    return f"{cmd} {action}".strip()


def _parse_env_value(raw: str) -> Any:
    """把命令行 key=value 的 value 按 YAML 解析（字符串请加引号；空值写成 key=）。"""
    s = str(raw)
    if s == "":
        return ""
    try:
        parsed = yaml.safe_load(s)
    except Exception:
        return s
    if parsed is None:
        return ""
    if isinstance(parsed, (str, int, float, bool)):
        return parsed
    return s


def _exit_code(res: dict[str, Any]) -> int:
    s = res.get("summary", {})
    if "ok" in s or "exec_status" in s:
        return 0 if classify_run_status(s) == "pass" else 1
    return 0 if s.get("error_count", 0) == 0 else 1


def build_parser(registry: Any | None = None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wirek", description="wirek 通用自动化微内核 CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # plugin (通用微内核入口)
    p_plg = sub.add_parser("plugin", help="列出插件或运行通用 YAML/JSON 计划")
    plg_sub = p_plg.add_subparsers(dest="plg_action", required=True)
    p_plg_list = plg_sub.add_parser("list", help="列出全部自动发现插件与 Schema")
    p_plg_list.add_argument("--project", default="", help="可选：项目 ID（一并加载该项目 scripts/*.py）")
    p_plg_list.add_argument("--json", action="store_true", dest="as_json")
    p_plg_packs = plg_sub.add_parser("packs", help="列出全部插件包分类与前缀归属")
    p_plg_packs.add_argument("--json", action="store_true", dest="as_json")
    p_plg_new = plg_sub.add_parser("new", help="基于 Plugin SDK 生成标准插件包脚手架")
    p_plg_new.add_argument("pack_id", help="插件包 ID（小写字母/数字/下划线，如 scope_rig）")
    p_plg_new.add_argument("--title", default="", help="插件显示名称")
    p_plg_new.add_argument("--lang", choices=["python", "polyglot"], default="python", help="模板类型：python（原生）或 polyglot（跨语言 stdio JSON）")
    p_plg_new.add_argument("--dir", default="", help="生成父目录（默认 wirek/plugins/）")
    p_plg_new.add_argument("--json", action="store_true", dest="as_json")
    p_plg_check = plg_sub.add_parser("check", help="校验插件目录是否符合最小契约与 Schema 规范")
    p_plg_check.add_argument("pack_dir", help="插件目录路径")
    p_plg_check.add_argument("--json", action="store_true", dest="as_json")
    p_plg_inst = plg_sub.add_parser("install", help="从本地目录、.zip 或 git URL 安装外部插件（带风险扫描与版本校验）")
    p_plg_inst.add_argument("source", help="插件来源（本地目录 / .zip / git URL）")
    p_plg_inst.add_argument("--dir", default="", help="安装目标父目录（默认 <root>/plugins_installed）")
    p_plg_inst.add_argument("--yes", "-y", action="store_true", help="跳过安全风险确认直接安装")
    p_plg_inst.add_argument("--json", action="store_true", dest="as_json")
    p_plg_uninst = plg_sub.add_parser("uninstall", help="卸载 plugins_installed/ 中的外部插件")
    p_plg_uninst.add_argument("pack_id", help="要卸载的插件包 ID")
    p_plg_uninst.add_argument("--dir", default="", help="插件父目录（默认 <root>/plugins_installed）")
    p_plg_uninst.add_argument("--json", action="store_true", dest="as_json")
    p_plg_run = plg_sub.add_parser("run", help="使用 GenericEngine 执行计划")
    p_plg_run.add_argument("plan_file", help="YAML/JSON 计划文件路径")
    p_plg_run.add_argument("--env", default="", help="环境配置名 (environments/<env>.yaml)")
    p_plg_run.add_argument("--dry-run", action="store_true", help="仅做静态预检，不连接外部资源")
    p_plg_run.add_argument("--strict-vars", action="store_true", help="未定义模板变量直接报错")
    p_plg_run.add_argument("--json", action="store_true", dest="as_json")

    # mcp
    sub.add_parser("mcp", help="启动轻量 MCP Server (stdio)")

    # flow (项目流程管理与执行)
    p_flow = sub.add_parser("flow", help="列出或执行 flows/*.yaml（统一经 GenericEngine）")
    fl_sub = p_flow.add_subparsers(dest="action", required=True)
    p_fl_list = fl_sub.add_parser("list")
    p_fl_list.add_argument("--project", default="hub", help="项目 ID")
    p_fl_list.add_argument("--category", default="", help="按分类筛选")
    p_fl_list.add_argument("--json", action="store_true", dest="as_json")
    p_fl_run = fl_sub.add_parser("run")
    p_fl_run.add_argument("file", help="流程 ID 或 YAML 路径")
    p_fl_run.add_argument("--project", default="hub", help="项目 ID")
    p_fl_run.add_argument("--env", default="", help="环境配置名")
    p_fl_run.add_argument("--resources-json", default="", help="可选：覆盖资源配置的 JSON 对象（如 '{\"default\": {\"host\": \"...\"}}'）")
    p_fl_run.add_argument("--json", action="store_true", dest="as_json")
    p_fl_new = fl_sub.add_parser("new", help="从模板生成 Flow 骨架 YAML")
    p_fl_new.add_argument("flow_id", help="流程 ID（可含目录，如 demo/demo_flow）")
    p_fl_new.add_argument("--project", default="hub", help="项目 ID")
    p_fl_new.add_argument("--template", default="basic", choices=["basic", "gate", "while-fix"], help="模板名")
    p_fl_new.add_argument("--force", action="store_true", help="覆盖已存在的流程")
    p_fl_new.add_argument("--json", action="store_true", dest="as_json")
    p_fl_val = fl_sub.add_parser("validate", help="静态校验 Flow（拓扑/端口/参数/插件开关/模板变量）")
    p_fl_val.add_argument("file", help="流程 ID 或 YAML 路径")
    p_fl_val.add_argument("--project", default="hub", help="项目 ID")
    p_fl_val.add_argument("--env", default="", help="环境配置名（补全变量定义并检查资源）")
    p_fl_val.add_argument("--strict-vars", action="store_true", help="把未定义变量也视为错误")
    p_fl_val.add_argument("--json", action="store_true", dest="as_json")
    p_fl_exp = fl_sub.add_parser("export", help="将 Flow 及其子流程/脚本/数据集/Skill/环境模板导出为 .zip 分享包")
    p_fl_exp.add_argument("file", help="流程 ID")
    p_fl_exp.add_argument("--project", default="hub", help="项目 ID")
    p_fl_exp.add_argument("-o", "--out", default="", help="输出 .zip 路径（默认 <flow_id>.wirek.zip）")
    p_fl_exp.add_argument("--json", action="store_true", dest="as_json")
    p_fl_imp = fl_sub.add_parser("import", help="导入 Flow Bundle (.zip) 并执行依赖插件与环境变量预检")
    p_fl_imp.add_argument("bundle", help=".zip 分享包路径")
    p_fl_imp.add_argument("--project", default="hub", help="目标项目 ID")
    p_fl_imp.add_argument("--env", default="", help="用于检查缺失变量的环境名")
    p_fl_imp.add_argument("--no-overwrite", action="store_true", help="跳过已存在的文件")
    p_fl_imp.add_argument("--json", action="store_true", dest="as_json")

    # env (项目环境配置)
    p_env = sub.add_parser("env", help="管理 environments/<env>.yaml 环境配置")
    ev_sub = p_env.add_subparsers(dest="action", required=True)
    p_ev_init = ev_sub.add_parser("init", help="创建环境配置骨架")
    p_ev_init.add_argument("env_name", help="环境名（如 dev / staging.local）")
    p_ev_init.add_argument("--project", default="hub", help="项目 ID")
    p_ev_init.add_argument("--force", action="store_true", help="覆盖已存在的环境配置")
    p_ev_init.add_argument("--json", action="store_true", dest="as_json")
    p_ev_set = ev_sub.add_parser("set", help="写入/更新环境变量（key=value，值按 YAML 解析）")
    p_ev_set.add_argument("env_name", help="环境名")
    p_ev_set.add_argument("assignments", nargs="+", metavar="key=value", help="要写入的变量，如 host=192.168.1.10 port=8080")
    p_ev_set.add_argument("--project", default="hub", help="项目 ID")
    p_ev_set.add_argument("--json", action="store_true", dest="as_json")

    # ui
    p_ui = sub.add_parser("ui", help="启动 Web 工作台")
    p_ui.add_argument("--host", default="127.0.0.1")
    p_ui.add_argument("--port", type=int, default=8766)

    # 插件扩展 CLI 子命令（如 reporters 的 report/replay、外部硬件插件的专用命令等）
    reg = registry if registry is not None else get_default_registry()
    reg.catalog.mount_cli(
        sub,
        {
            "registry": reg,
            "root_dir": ROOT_DIR,
            "emit": _emit,
            "cmdline": _cmdline,
            "exit_code": _exit_code,
        },
    )
    return parser


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    reg = get_default_registry()
    parser = build_parser(reg)
    args = parser.parse_args()
    as_json = bool(getattr(args, "as_json", False))

    try:
        plugin_handler = getattr(args, "_handler", None)
        if callable(plugin_handler):
            code = int(plugin_handler(args) or 0)
            sys.exit(code)

        if args.cmd == "plugin":
            if args.plg_action == "list":
                eff_reg = build_project_registry(ROOT_DIR, args.project, base_registry=reg) if getattr(args, "project", "") else reg
                _emit({"command_name": "plugin list", "exit_code": 0, **eff_reg.describe_all()}, as_json)
                sys.exit(0)
            if args.plg_action == "packs":
                _emit({"command_name": "plugin packs", "exit_code": 0, "packs": reg.catalog.list_packs()}, as_json)
                sys.exit(0)
            if args.plg_action == "new":
                from .sdk.scaffold import PLUGIN_NAMING_GUIDELINES, create_plugin_scaffold
                target_parent = Path(args.dir) if args.dir else (Path(__file__).resolve().parent / "plugins")
                created = create_plugin_scaffold(args.pack_id, target_parent, title=args.title, lang=args.lang)
                _emit(
                    {
                        "command_name": "plugin new",
                        "exit_code": 0,
                        "pack_dir": str(created),
                        "lang": args.lang,
                        "naming_guidelines": PLUGIN_NAMING_GUIDELINES,
                    },
                    as_json,
                )
                sys.exit(0)
            if args.plg_action == "check":
                from .sdk.scaffold import check_plugin_pack
                chk = check_plugin_pack(Path(args.pack_dir))
                code = 0 if chk.get("ok") else 1
                _emit({"command_name": "plugin check", "exit_code": code, **chk}, as_json)
                sys.exit(code)
            if args.plg_action == "install":
                from .workspace.bundle import install_plugin
                target_parent = Path(args.dir) if args.dir else None
                confirm = bool(args.yes)
                if not confirm and not as_json and sys.stdin.isatty():
                    preview = install_plugin(args.source, root_dir=ROOT_DIR, target_parent=target_parent, confirm=False)
                    insp = preview.get("inspection") or {}
                    print(f"插件: {insp.get('title')} ({insp.get('pack_id')}) v{insp.get('version')}")
                    if insp.get("requires_wirek"):
                        print(f"兼容要求: wirek {insp.get('requires_wirek')}")
                    risks = insp.get("risk_findings") or []
                    if risks:
                        print(f"检测到 {len(risks)} 处潜在安全风险（插件将在宿主 Python 进程全权限运行）:")
                        for rf in risks[:8]:
                            print(f"  - [{rf['rule']}] {rf['file']}:{rf['line']} {rf['description']}")
                    else:
                        print("静态扫描未发现高危关键字（仍将在宿主 Python 进程全权限运行）。")
                    if not preview.get("inspection", {}).get("ok", True):
                        _emit({"command_name": "plugin install", "exit_code": 1, **preview}, False)
                        sys.exit(1)
                    ans = input("确认安装? [y/N]: ").strip().lower()
                    confirm = ans in ("y", "yes")
                    if not confirm:
                        _emit({"command_name": "plugin install", "exit_code": 1, "ok": False, "cancelled": True}, False)
                        sys.exit(1)
                res = install_plugin(args.source, root_dir=ROOT_DIR, target_parent=target_parent, confirm=confirm)
                code = 0 if res.get("ok") else 1
                _emit({"command_name": "plugin install", "exit_code": code, **res}, as_json)
                sys.exit(code)
            if args.plg_action == "uninstall":
                from .workspace.bundle import uninstall_plugin
                target_parent = Path(args.dir) if args.dir else None
                res = uninstall_plugin(args.pack_id, root_dir=ROOT_DIR, target_parent=target_parent)
                code = 0 if res.get("ok") else 1
                _emit({"command_name": "plugin uninstall", "exit_code": code, **res}, as_json)
                sys.exit(code)
            pf = Path(args.plan_file)
            if not pf.is_file():
                pf = ROOT_DIR / args.plan_file
            if not pf.is_file():
                raise FileNotFoundError(f"找不到计划文件: {args.plan_file}")
            raw_text = pf.read_text(encoding="utf-8-sig")
            plan = json.loads(raw_text) if pf.suffix.lower() == ".json" else (yaml.safe_load(raw_text) or {})
            plan_pid = str(plan.get("project_id") or "hub")
            proj_reg = build_project_registry(ROOT_DIR, plan_pid, base_registry=reg)
            engine = GenericEngine(proj_reg)
            if args.dry_run:
                chk = engine.validate_plan(plan)
                code = 0 if chk["ok"] else 1
                _emit({"command_name": "plugin validate", "exit_code": code, **chk}, as_json)
                sys.exit(code)
            st = LocalFileStorage(ROOT_DIR)
            try:
                enabled_packs = load_project(ROOT_DIR, plan_pid).get("enabled_plugins")
            except FileNotFoundError:
                enabled_packs = None
            listeners = proj_reg.catalog.create_listeners_for_packs(enabled_packs, storage=st, project_id=plan_pid)
            res = engine.run(
                plan,
                listeners=listeners,
                env=args.env,
                root_dir=ROOT_DIR,
                strict_vars=bool(args.strict_vars),
                command_line=_cmdline(),
                origin="cli",
            )
            code = _exit_code(res)
            _emit({
                "command_name": "plugin run",
                "exit_code": code,
                "run_id": res["run_id"],
                "repro_dir": res.get("repro_dir", ""),
                "report_html": res.get("report_html", ""),
                "summary": res["summary"],
            }, as_json)
            sys.exit(code)

        if args.cmd == "mcp":
            from .adapters.mcp_server import main as mcp_main
            mcp_main()
            sys.exit(0)

        if args.cmd == "flow":
            pid = args.project
            if args.action == "list":
                flows = flow_store.list_flows(project_id=pid)
                if args.category:
                    flows = [f for f in flows if f.get("category") == args.category]
                _emit({"command_name": "flow list", "exit_code": 0, "project_id": pid, "count": len(flows), "flows": flows}, as_json)
                sys.exit(0)
            if args.action == "new":
                from .workspace.flow_authoring import create_flow_scaffold
                res = create_flow_scaffold(
                    args.flow_id,
                    project_id=pid,
                    template=args.template,
                    root_dir=ROOT_DIR,
                    overwrite=bool(args.force),
                )
                code = 0 if res.get("ok") else 1
                _emit({"command_name": "flow new", "exit_code": code, **res}, as_json)
                sys.exit(code)
            if args.action == "validate":
                from .workspace.flow_authoring import validate_flow_ref
                res = validate_flow_ref(
                    args.file,
                    project_id=pid,
                    env=args.env,
                    root_dir=ROOT_DIR,
                    strict_vars=bool(args.strict_vars),
                    registry=reg,
                )
                code = 0 if res.get("ok") else 1
                _emit({"command_name": "flow validate", "exit_code": code, **res}, as_json)
                sys.exit(code)
            if args.action == "export":
                from .workspace.bundle import export_flow_bundle
                fid = Path(args.file).stem if args.file.endswith(".yaml") else args.file
                out_file = Path(args.out) if args.out else Path(f"{fid.replace('/', '_')}.wirek.zip")
                _, manifest = export_flow_bundle(fid, project_id=pid, root_dir=ROOT_DIR, out_path=out_file)
                _emit({"command_name": "flow export", "exit_code": 0, "ok": True, **manifest}, as_json)
                sys.exit(0)
            if args.action == "import":
                from .workspace.bundle import import_flow_bundle
                bpath = Path(args.bundle)
                if not bpath.is_file():
                    raise FileNotFoundError(f"找不到分享包文件: {args.bundle}")
                res = import_flow_bundle(
                    bpath,
                    project_id=pid,
                    root_dir=ROOT_DIR,
                    env=args.env,
                    overwrite=not bool(args.no_overwrite),
                    registry=reg,
                )
                code = 0 if res.get("ok") else 1
                _emit({"command_name": "flow import", "exit_code": code, **res}, as_json)
                sys.exit(code)
            target_id = Path(args.file).stem if args.file.endswith(".yaml") else args.file
            plan = flow_store.load_flow(target_id, project_id=pid)
            plan["project_id"] = pid
            res_override: dict[str, dict[str, Any]] | None = None
            if args.resources_json:
                parsed_ov = json.loads(args.resources_json)
                if not isinstance(parsed_ov, dict):
                    raise ValueError("--resources-json 必须为 JSON 对象")
                res_override = parsed_ov
            proj_reg = build_project_registry(ROOT_DIR, pid, base_registry=reg)
            engine = GenericEngine(proj_reg, flow_loader=lambda fid: flow_store.load_flow(fid, project_id=pid))
            st = LocalFileStorage(ROOT_DIR)
            try:
                enabled_packs = load_project(ROOT_DIR, pid).get("enabled_plugins")
            except FileNotFoundError:
                enabled_packs = None
            listeners = proj_reg.catalog.create_listeners_for_packs(enabled_packs, storage=st, project_id=pid)
            res_fl = engine.run(
                plan,
                resources_config=res_override,
                listeners=listeners,
                env=args.env,
                root_dir=ROOT_DIR,
                command_line=_cmdline(),
                origin="cli",
            )
            code = _exit_code(res_fl)
            _emit({
                "command_name": "flow run",
                "exit_code": code,
                "run_id": res_fl["run_id"],
                "repro_dir": res_fl.get("repro_dir", ""),
                "report_html": res_fl.get("report_html", ""),
                "summary": res_fl["summary"],
            }, as_json)
            sys.exit(code)

        if args.cmd == "env":
            from .workspace import list_envs, load_env, project_subdir, save_env
            pid = args.project
            if args.action == "init":
                existing = {str(e.get("name") or "") for e in list_envs(ROOT_DIR, pid)}
                if args.env_name in existing and not args.force:
                    _emit(
                        {
                            "command_name": "env init",
                            "exit_code": 1,
                            "ok": False,
                            "error": f"环境配置已存在: {args.env_name}（加 --force 覆盖）",
                        },
                        as_json,
                    )
                    sys.exit(1)
                saved = save_env(ROOT_DIR, pid, args.env_name, {"vars": {}, "resources": {}})
                env_name = str(saved.get("name") or args.env_name)
                env_path = project_subdir(ROOT_DIR, pid, "environments") / f"{env_name}.yaml"
                _emit(
                    {
                        "command_name": "env init",
                        "exit_code": 0,
                        "ok": True,
                        "project_id": pid,
                        "env": env_name,
                        "path": str(env_path),
                    },
                    as_json,
                )
                sys.exit(0)
            # env set
            try:
                existing_data = load_env(ROOT_DIR, pid, args.env_name, reveal_secrets=False)
                created = False
            except FileNotFoundError:
                existing_data = {"vars": {}, "resources": {}, "description": ""}
                created = True
            updates: dict[str, Any] = {}
            for item in args.assignments:
                if "=" not in item:
                    raise ValueError(f"参数必须为 key=value 形式: {item!r}")
                k, v = item.split("=", 1)
                k = k.strip()
                if not k:
                    raise ValueError(f"变量名不能为空: {item!r}")
                updates[k] = _parse_env_value(v)
            vars_map = dict(existing_data.get("vars") or {})
            vars_map.update(updates)
            saved = save_env(
                ROOT_DIR,
                pid,
                args.env_name,
                {
                    "vars": vars_map,
                    "resources": existing_data.get("resources") or {},
                    "description": existing_data.get("description") or "",
                },
            )
            display_vars = {
                k: ("***" if v == "__KEEP_SECRET__" else v) for k, v in (saved.get("vars") or {}).items()
            }
            _emit(
                {
                    "command_name": "env set",
                    "exit_code": 0,
                    "ok": True,
                    "project_id": pid,
                    "env": str(saved.get("name") or args.env_name),
                    "created": created,
                    "updated": sorted(updates.keys()),
                    "vars": display_vars,
                },
                as_json,
            )
            sys.exit(0)

        if args.cmd == "ui":
            import uvicorn
            print(f"启动 wirek 统一工作台: http://{args.host}:{args.port}")
            uvicorn.run("wirek.ui_server:app", host=args.host, port=args.port, reload=False)
            sys.exit(0)

        raise ValueError(f"未知命令: {args.cmd}")

    except Exception as e:
        _emit({"command_name": _command_name(args), "exit_code": 2, "error": str(e)}, as_json)
        sys.exit(2)


if __name__ == "__main__":
    main()
