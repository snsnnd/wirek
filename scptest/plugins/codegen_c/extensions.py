# -*- coding: utf-8 -*-
"""
codegen_c 插件的宿主扩展（CLI 子命令 + FastAPI 路由）：
  - CLI:    scptest codegen-c <flow.yaml> [-o out.c] [--target standalone|embedded] [--no-main] [--compile]
  - Router:
      * POST /api/codegen/c
      * GET  /api/projects/{project_id}/flows/{flow_id:path}/export.c
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml
from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from scptest import flow_store
from .compiler import CompileOptions, compile_flow_file_to_c, compile_flow_to_c


def _verify_gcc_compile(c_code: str, bin_out: Path | None = None) -> tuple[bool, str]:
    gcc = shutil.which("gcc") or shutil.which("cc") or shutil.which("clang")
    if not gcc:
        return False, "未在 PATH 中找到 gcc/cc/clang 编译器"
    with tempfile.TemporaryDirectory(prefix="scptest_cgen_") as td:
        src = Path(td) / "flow.c"
        out = bin_out if bin_out else (Path(td) / "flow_bin")
        src.write_text(c_code, encoding="utf-8")
        proc = subprocess.run(
            [gcc, "-std=c11", "-O2", "-Wall", "-Wextra", str(src), "-o", str(out), "-lm"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if proc.returncode != 0:
            return False, (proc.stderr or proc.stdout).strip()
        return True, (proc.stderr or "").strip()


def register_codegen_c_cli(subparsers: Any, cli_ctx: dict[str, Any]) -> None:
    """挂载 codegen-c CLI 子命令。"""
    emit = cli_ctx["emit"]

    p = subparsers.add_parser("codegen-c", help="将 TestHub Flow (YAML/JSON) 转化为标准 C11 代码")
    p.add_argument("flow_path", help="流程 YAML/JSON 文件路径")
    p.add_argument("-o", "--out", default="", help="输出 .c 文件路径（不填则打印到 stdout）")
    p.add_argument(
        "--target",
        choices=["standalone", "embedded"],
        default="standalone",
        help="目标平台：standalone（桌面/Linux 直接运行）或 embedded（嵌入式 HAL 桩）",
    )
    p.add_argument("--no-main", action="store_true", help="不生成 main() 入口，仅生成库函数")
    p.add_argument("--compile", action="store_true", help="调用本机 gcc 校验编译（如指定 -o 则同目录输出可执行文件）")
    p.add_argument("--json", action="store_true", dest="as_json", help="以 JSON 格式输出结果")

    def _handle(args: Any) -> int:
        as_json = bool(getattr(args, "as_json", False))
        opts = CompileOptions(
            target=args.target,
            include_main=not bool(args.no_main),
        )
        out_path = Path(args.out) if args.out else None
        res = compile_flow_file_to_c(args.flow_path, output_path=out_path, options=opts)

        compile_ok: bool | None = None
        compile_msg = ""
        bin_path = ""
        if args.compile:
            if not opts.include_main:
                compile_ok, compile_msg = False, "--no-main 模式下无 main() 入口，无法直接链接可执行文件"
            else:
                target_bin = out_path.with_suffix("") if out_path else None
                compile_ok, compile_msg = _verify_gcc_compile(res.c_code, bin_out=target_bin)
                if compile_ok and target_bin:
                    bin_path = str(target_bin.resolve())

        if as_json:
            emit(
                {
                    "command_name": "codegen-c",
                    "exit_code": 0 if compile_ok is not False else 1,
                    "flow_name": res.flow_name,
                    "entry_func": res.entry_func,
                    "node_count": res.node_count,
                    "edge_count": res.edge_count,
                    "stub_actions": res.stub_actions,
                    "output_file": str(out_path.resolve()) if out_path else "",
                    "binary_file": bin_path,
                    "compile_ok": compile_ok,
                    "compile_msg": compile_msg,
                    "lines": res.c_code.count("\n") + 1,
                },
                True,
            )
            return 0 if compile_ok is not False else 1

        if out_path:
            print(f"已生成 C11 代码: {out_path.resolve()} ({res.node_count} 节点, {res.c_code.count(chr(10)) + 1} 行)")
            if res.stub_actions:
                print(f"生成桩函数: {', '.join(res.stub_actions)}")
            if args.compile:
                if compile_ok:
                    print(f"gcc 编译通过: {bin_path}")
                else:
                    print(f"gcc 编译失败:\n{compile_msg}")
                    return 1
        else:
            print(res.c_code)
        return 0

    p.set_defaults(_handler=_handle)


class CodegenCReq(BaseModel):
    plan: dict[str, Any] | None = None
    yaml_text: str = ""
    target: str = "standalone"
    include_main: bool = True
    emit_comments: bool = True
    verify_compile: bool = False


def build_codegen_c_router(router_ctx: dict[str, Any]) -> APIRouter:
    """挂载 Flow → C11 导出 API 路由。"""
    router = APIRouter(tags=["codegen_c"])

    @router.post("/api/codegen/c")
    def api_codegen_c(req: CodegenCReq):
        plan = req.plan
        if plan is None and req.yaml_text.strip():
            parsed = yaml.safe_load(req.yaml_text)
            if not isinstance(parsed, dict):
                raise HTTPException(400, "yaml_text 根节点必须为对象")
            plan = parsed
        if not isinstance(plan, dict):
            raise HTTPException(400, "请提供 plan 对象或 yaml_text")

        opts = CompileOptions(
            target=req.target,
            include_main=req.include_main,
            emit_comments=req.emit_comments,
        )
        try:
            res = compile_flow_to_c(plan, options=opts)
        except ValueError as e:
            raise HTTPException(400, str(e))

        compile_ok: bool | None = None
        compile_msg = ""
        if req.verify_compile and req.include_main:
            compile_ok, compile_msg = _verify_gcc_compile(res.c_code)

        return {
            "ok": True,
            "flow_name": res.flow_name,
            "entry_func": res.entry_func,
            "node_count": res.node_count,
            "edge_count": res.edge_count,
            "stub_actions": res.stub_actions,
            "lines": res.c_code.count("\n") + 1,
            "compile_ok": compile_ok,
            "compile_msg": compile_msg,
            "c_code": res.c_code,
        }

    @router.get("/api/projects/{project_id}/flows/{flow_id:path}/export.c")
    def api_export_project_flow_c(
        project_id: str,
        flow_id: str,
        target: str = "standalone",
        include_main: bool = True,
        download: int = 0,
    ):
        try:
            plan = flow_store.load_flow(flow_id, project_id=project_id)
        except FileNotFoundError:
            raise HTTPException(404, f"找不到流程: {flow_id}")
        except Exception as e:
            raise HTTPException(400, str(e))

        opts = CompileOptions(target=target, include_main=include_main)
        res = compile_flow_to_c(plan, options=opts)
        fname = f"{Path(flow_id).stem}.c"
        headers: dict[str, str] = {}
        if download:
            headers["Content-Disposition"] = (
                f'attachment; filename="{fname}"; filename*=UTF-8\'\'{quote(fname)}'
            )
        return Response(
            content=res.c_code.encode("utf-8"),
            media_type="text/x-c; charset=utf-8",
            headers=headers,
        )

    return router
