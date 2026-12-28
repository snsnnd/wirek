# -*- coding: utf-8 -*-
"""
Flow → C11 代码生成插件包（scptest.plugins.codegen_c）

提供：
  1. 画布积木：
       - codegen_c.export      : 将指定流程文件（或内联 YAML）转化为标准 C11 源码并输出
       - codegen_c.compile_run : 一键将流程转为 C11 代码、调用 gcc 编译并执行验证
  2. CLI 命令：
       - scptest codegen-c <flow.yaml> [-o out.c] [--target standalone|embedded] [--compile]
  3. HTTP API：
       - POST /api/codegen/c
       - GET  /api/projects/{project_id}/flows/{flow_id}/export.c
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import yaml

from scptest.core.contracts import Attachment, StepPlugin, StepResult
from scptest.core.registry import PluginRegistry
from scptest.sdk import err, ok
from .compiler import CompileOptions, compile_flow_file_to_c, compile_flow_to_c


def _load_plan_from_params(params: dict[str, Any]) -> tuple[dict[str, Any], str]:
    flow_path = str(params.get("flow_path") or "").strip()
    flow_yaml = str(params.get("flow_yaml") or "").strip()
    if flow_path:
        p = Path(flow_path)
        if not p.is_file():
            raise FileNotFoundError(f"找不到流程文件: {flow_path}")
        plan = yaml.safe_load(p.read_text(encoding="utf-8"))
        if not isinstance(plan, dict):
            raise ValueError(f"流程文件格式无效: {flow_path}")
        if not plan.get("name"):
            plan["name"] = p.stem
        return plan, p.stem
    if flow_yaml:
        plan = yaml.safe_load(flow_yaml)
        if not isinstance(plan, dict):
            raise ValueError("flow_yaml 根节点必须为 YAML/JSON 对象")
        return plan, str(plan.get("name") or "inline_flow")
    raise ValueError("必须提供 flow_path 或 flow_yaml 参数之一")


class CodegenCExportStep(StepPlugin):
    action = "codegen_c.export"
    group = "C 代码生成"
    label = "导出 Flow 为 C 代码"
    description = "将指定流程 YAML/JSON 编译为可独立编译运行的标准 C11 源码（支持 standalone / embedded 目标）"
    color = "#0f766e"
    ports = ["out"]
    params_schema = {
        "type": "object",
        "properties": {
            "flow_path": {"type": "string", "title": "流程文件路径 (.yaml/.json)", "default": ""},
            "flow_yaml": {"type": "string", "title": "或直接粘贴 Flow YAML", "default": ""},
            "output_path": {"type": "string", "title": "输出 .c 文件路径（可选）", "default": ""},
            "target": {
                "type": "string",
                "title": "目标平台",
                "enum": ["standalone", "embedded"],
                "default": "standalone",
            },
            "include_main": {"type": "boolean", "title": "生成 main() 入口", "default": True},
            "verify_compile": {"type": "boolean", "title": "调用 gcc 校验编译", "default": False},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        try:
            plan, stem = _load_plan_from_params(params)
            opts = CompileOptions(
                target=str(params.get("target") or "standalone"),
                include_main=bool(params.get("include_main", True)),
            )
            res = compile_flow_to_c(plan, options=opts)
        except Exception as e:
            return err(f"C 代码生成失败: {e}")

        out_path_str = str(params.get("output_path") or "").strip()
        if out_path_str:
            out_p = Path(out_path_str)
            out_p.parent.mkdir(parents=True, exist_ok=True)
            out_p.write_text(res.c_code, encoding="utf-8")

        compile_ok: bool | None = None
        compile_msg = ""
        if bool(params.get("verify_compile", False)):
            from .extensions import _verify_gcc_compile

            if not opts.include_main:
                compile_ok, compile_msg = False, "未生成 main()，跳过可执行文件链接校验"
            else:
                compile_ok, compile_msg = _verify_gcc_compile(res.c_code)
                if not compile_ok:
                    return err(
                        f"生成的 C 代码编译失败: {compile_msg}",
                        actual={"c_code": res.c_code, "compile_error": compile_msg},
                    )

        lines_cnt = res.c_code.count("\n") + 1
        summary = {
            "flow_name": res.flow_name,
            "entry_func": res.entry_func,
            "target": opts.target,
            "node_count": res.node_count,
            "edge_count": res.edge_count,
            "lines": lines_cnt,
            "stub_actions": res.stub_actions,
            "output_path": out_path_str,
            "compile_ok": compile_ok,
            "c_code": res.c_code,
        }
        r = ok(
            actual=summary,
            output_var=res.c_code,
            metrics={"node_count": res.node_count, "lines": lines_cnt},
        )
        r.attachments.append(
            Attachment(name=f"{stem}.c", content_type="text/x-c", content=res.c_code)
        )
        return r


class CodegenCCompileRunStep(StepPlugin):
    action = "codegen_c.compile_run"
    group = "C 代码生成"
    label = "编译并运行 C 代码"
    description = "将流程转化为 C11 源码、调用 gcc 编译为原生二进制并直接运行验证"
    color = "#0d9488"
    ports = ["out"]
    params_schema = {
        "type": "object",
        "properties": {
            "flow_path": {"type": "string", "title": "流程文件路径 (.yaml/.json)", "default": ""},
            "flow_yaml": {"type": "string", "title": "或直接粘贴 Flow YAML", "default": ""},
            "timeout_s": {"type": "integer", "title": "运行超时 (秒)", "default": 15},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        gcc = shutil.which("gcc") or shutil.which("cc") or shutil.which("clang")
        if not gcc:
            return err("未在系统 PATH 中找到 gcc/cc/clang 编译器")
        try:
            plan, stem = _load_plan_from_params(params)
            res = compile_flow_to_c(plan, options=CompileOptions(target="standalone", include_main=True))
        except Exception as e:
            return err(f"C 代码生成失败: {e}")

        timeout_s = max(1, int(params.get("timeout_s") or 15))
        with tempfile.TemporaryDirectory(prefix="scptest_crun_") as td:
            src = Path(td) / f"{stem}.c"
            exe = Path(td) / f"{stem}_bin"
            src.write_text(res.c_code, encoding="utf-8")
            comp = subprocess.run(
                [gcc, "-std=c11", "-O2", "-Wall", "-Wextra", str(src), "-o", str(exe), "-lm"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            if comp.returncode != 0:
                return err(f"gcc 编译失败:\n{comp.stderr or comp.stdout}")

            run = subprocess.run(
                [str(exe)],
                capture_output=True,
                text=True,
                timeout=timeout_s,
            )
            payload = {
                "flow_name": res.flow_name,
                "exit_code": run.returncode,
                "stdout": run.stdout.strip(),
                "stderr": run.stderr.strip(),
                "compiler": Path(gcc).name,
                "lines": res.c_code.count("\n") + 1,
            }
            if run.returncode != 0:
                return err(
                    f"C 程序退出码 {run.returncode}: {run.stderr.strip() or run.stdout.strip()}",
                    actual=payload,
                )
            return ok(
                actual=payload,
                output_var=run.stdout.strip(),
                metrics={"exit_code": run.returncode, "lines": payload["lines"]},
            )


PACK_META = {
    "id": "codegen_c",
    "name": "C 代码生成 (Flow → C11)",
    "description": "将可视化流程编译为零依赖标准 C11 代码（支持桌面 standalone 与嵌入式 embedded HAL 模式、CLI 与 API 导出）",
    "prefixes": ["codegen_c."],
    "locked": False,
    "order": 65,
}


def register(registry: PluginRegistry) -> None:
    from .extensions import build_codegen_c_router, register_codegen_c_cli

    registry.register_pack(PACK_META)
    registry.register_step(CodegenCExportStep())
    registry.register_step(CodegenCCompileRunStep())
    registry.register_cli_hook("codegen_c_cli", register_codegen_c_cli)
    registry.register_router_hook("codegen_c_api", build_codegen_c_router)


__all__ = [
    "PACK_META",
    "CodegenCExportStep",
    "CodegenCCompileRunStep",
    "CompileOptions",
    "compile_flow_to_c",
    "compile_flow_file_to_c",
    "register",
]
