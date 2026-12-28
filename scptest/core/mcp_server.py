# -*- coding: utf-8 -*-
"""
通用轻量 MCP Server（Model Context Protocol, JSON-RPC 2.0 over stdio）
零新增第三方依赖、零业务耦合，向外部 AI Agent 暴露完整的项目读写与执行闭环：
  - 项目与发现：list_projects / get_project_tree / list_plugins
  - 流程读写与试跑：read_flow / write_flow / run_flow / validate_plan / run_plan
  - 脚本读写：read_script / write_script（支持 @action 自动导出与语法校验）
  - 环境读写：read_env / write_env
  - 历史记录：list_runs / inspect_run（当启用 reporters 插件时生成落盘记录）
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from .engine import GenericEngine
from .projects import (
    build_project_registry,
    list_envs,
    list_project_scripts,
    list_projects,
    load_env,
    load_project,
    load_project_script,
    save_env,
    save_project_script,
)
from .registry import PluginRegistry, get_default_registry
from .storage import LocalFileStorage, _safe_child
from .utils import default_root_dir

PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_projects",
        "description": "列出工作区中的全部项目（ID、名称、已启用插件、流程/脚本/环境数量）。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_project_tree",
        "description": "获取指定项目的目录树（flows 嵌套目录与流程列表、scripts 脚本及导出积木、environments 环境列表）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "项目 ID"},
            },
            "required": ["project_id"],
        },
    },
    {
        "name": "list_plugins",
        "description": "列出所有已注册积木、资源、导入器与监听器插件及其 params_schema；传入 project_id 时一并包含该项目 scripts/*.py 导出的 @action 积木。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "可选项目 ID", "default": ""},
            },
        },
    },
    {
        "name": "read_flow",
        "description": "读取指定流程的完整定义（nodes / edges / vars / resources），支持嵌套路径如 common/init_env。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "项目 ID"},
                "flow_id": {"type": "string", "description": "流程 ID 或相对路径（如 pipelines/main_tune）"},
            },
            "required": ["project_id", "flow_id"],
        },
    },
    {
        "name": "write_flow",
        "description": "创建或更新项目流程文件（flows/<flow_id>.yaml），支持嵌套目录；写入后 Web 工作台会实时热更新。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "项目 ID"},
                "flow_id": {"type": "string", "description": "流程 ID 或相对路径（如 common/calc_pid）"},
                "name": {"type": "string", "description": "流程显示名称", "default": ""},
                "description": {"type": "string", "description": "流程说明", "default": ""},
                "nodes": {"type": "array", "description": "节点列表（id / action / label / params / save_as / x / y）"},
                "edges": {"type": "array", "description": "连线列表（from / to / port）", "default": []},
                "vars": {"type": "object", "description": "可选初始变量"},
                "resources": {"type": "object", "description": "可选资源配置"},
            },
            "required": ["project_id", "flow_id", "nodes"],
        },
    },
    {
        "name": "run_flow",
        "description": "按 project_id 与 flow_id 试跑项目流程（自动支持跨文件 control.call_flow 与项目 scripts/*.py 积木），直接返回汇总与每步执行输出。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "项目 ID"},
                "flow_id": {"type": "string", "description": "流程 ID 或相对路径（如 pipelines/main_tune）"},
                "env": {"type": "string", "description": "可选运行环境名（如 dev）", "default": ""},
                "resources_config": {"type": "object", "description": "可选资源配置覆盖"},
            },
            "required": ["project_id", "flow_id"],
        },
    },
    {
        "name": "read_script",
        "description": "读取项目 scripts/<name>.py 的 Python 源码、语法状态与导出的 @action 积木列表。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "项目 ID"},
                "name": {"type": "string", "description": "脚本名（不含或含 .py 均可）"},
            },
            "required": ["project_id", "name"],
        },
    },
    {
        "name": "write_script",
        "description": "创建或更新项目 scripts/<name>.py（自动进行 Python 语法校验并解析 @action 积木），写入后 Web 工作台会实时热更新。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "项目 ID"},
                "name": {"type": "string", "description": "脚本名（如 pid_ops）"},
                "content": {"type": "string", "description": "完整 Python 源码"},
                "validate_syntax": {"type": "boolean", "description": "保存前是否强制语法校验", "default": True},
            },
            "required": ["project_id", "name", "content"],
        },
    },
    {
        "name": "read_env",
        "description": "读取项目 environments/<env_name>.yaml 配置（默认对敏感字段脱敏）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "项目 ID"},
                "env_name": {"type": "string", "description": "环境名（如 dev）"},
            },
            "required": ["project_id", "env_name"],
        },
    },
    {
        "name": "write_env",
        "description": "创建或更新项目 environments/<env_name>.yaml 环境配置（description / vars / resources）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "项目 ID"},
                "env_name": {"type": "string", "description": "环境名（如 dev）"},
                "description": {"type": "string", "default": ""},
                "vars": {"type": "object", "default": {}},
                "resources": {"type": "object", "default": {}},
            },
            "required": ["project_id", "env_name"],
        },
    },
    {
        "name": "validate_plan",
        "description": "在不连接外部资源的情况下静态预检流程计划（环路检测、ID 唯一性、积木与参数合法性）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "plan": {"type": "object", "description": "符合 GenericEngine 格式的计划对象"},
                "project_id": {"type": "string", "description": "可选项目 ID（用于加载项目自定义 @action）", "default": ""},
            },
            "required": ["plan"],
        },
    },
    {
        "name": "run_plan",
        "description": "直接运行一个内联计划对象，返回执行汇总与每步输出。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "plan": {"type": "object", "description": "符合 GenericEngine 格式的计划对象"},
                "project_id": {"type": "string", "description": "可选项目 ID（默认取 plan.project_id 或 default）", "default": ""},
                "resources_config": {"type": "object", "description": "可选资源连接配置覆盖"},
                "env": {"type": "string", "description": "可选环境配置名", "default": ""},
            },
            "required": ["plan"],
        },
    },
    {
        "name": "list_runs",
        "description": "列出最近的历史运行记录（需项目启用 reporters 插件落盘）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "default": "default"},
                "limit": {"type": "integer", "default": 20},
            },
        },
    },
    {
        "name": "inspect_run",
        "description": "读取指定 run_id 的历史记录详情（manifest / summary / failed_steps / config_diff）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "project_id": {"type": "string", "default": "default"},
            },
            "required": ["run_id"],
        },
    },
]


def _compact_steps(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """精简每步执行结果，保留 Agent 排障与验证所需的核心字段。"""
    out: list[dict[str, Any]] = []
    for st in steps or []:
        out.append({
            "step_no": st.get("step_no"),
            "node_id": st.get("node_id") or st.get("id"),
            "action": st.get("action"),
            "label": st.get("label"),
            "branch": st.get("branch", ""),
            "ok": st.get("ok", st.get("passed", True)),
            "actual": st.get("actual"),
            "error": st.get("error", ""),
            "duration_ms": st.get("duration_ms"),
        })
    return out


class TestHubMCPServer:
    def __init__(self, registry: PluginRegistry | None = None, root_dir: Path | None = None) -> None:
        self.registry = registry or get_default_registry()
        self.root_dir = Path(root_dir) if root_dir is not None else default_root_dir()
        self.storage = LocalFileStorage(self.root_dir)
        self.engine = GenericEngine(self.registry)

    def _safe_project_enabled(self, project_id: str) -> list[str] | None:
        try:
            return load_project(self.root_dir, project_id).get("enabled_plugins")
        except FileNotFoundError:
            return None

    def _make_listeners(self, project_id: str) -> list[Any]:
        enabled = self._safe_project_enabled(project_id)
        return self.registry.create_listeners_for_packs(
            enabled,
            storage=self.storage,
            project_id=project_id,
        )

    def _run_plan_internal(
        self,
        plan: dict[str, Any],
        project_id: str,
        *,
        env: str = "",
        resources_config: dict[str, Any] | None = None,
        command_line: str = "",
    ) -> dict[str, Any]:
        from ..flow_store import load_flow

        eff_plan = {**plan, "project_id": project_id}
        eff_reg = build_project_registry(self.root_dir, project_id, base_registry=self.registry)
        listeners = self._make_listeners(project_id)

        def _flow_loader(fid: str) -> dict[str, Any]:
            return load_flow(fid, project_id=project_id, root_dir=self.root_dir)

        engine = GenericEngine(eff_reg, flow_loader=_flow_loader)
        res = engine.run(
            eff_plan,
            resources_config=resources_config,
            listeners=listeners,
            env=env,
            root_dir=self.root_dir,
            command_line=command_line or f"mcp:run({eff_plan.get('id', 'custom')})",
        )
        return {
            "run_id": res.get("run_id", ""),
            "flow_id": eff_plan.get("id", ""),
            "summary": res.get("summary", {}),
            "steps": _compact_steps(res.get("steps") or []),
            "repro_dir": res.get("repro_dir", ""),
            "report_html": res.get("report_html", ""),
        }

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}

        if name == "list_projects":
            return {"projects": list_projects(self.root_dir)}

        if name == "get_project_tree":
            from ..flow_store import list_flow_folders, list_flows

            pid = str(args.get("project_id") or "").strip()
            if not pid:
                raise ValueError("project_id 不能为空")
            return {
                "project_id": pid,
                "flows": list_flows(project_id=pid, root_dir=self.root_dir),
                "flow_folders": list_flow_folders(project_id=pid, root_dir=self.root_dir),
                "scripts": list_project_scripts(self.root_dir, pid),
                "environments": list_envs(self.root_dir, pid),
            }

        if name == "list_plugins":
            pid = str(args.get("project_id") or "").strip()
            eff_reg = build_project_registry(self.root_dir, pid, base_registry=self.registry) if pid else self.registry
            return eff_reg.describe_all()

        if name == "read_flow":
            from ..flow_store import load_flow

            pid = str(args.get("project_id") or "").strip()
            fid = str(args.get("flow_id") or "").strip()
            if not pid or not fid:
                raise ValueError("project_id 与 flow_id 均不能为空")
            return load_flow(fid, project_id=pid, root_dir=self.root_dir)

        if name == "write_flow":
            from ..flow_store import save_flow

            pid = str(args.get("project_id") or "").strip()
            fid = str(args.get("flow_id") or "").strip()
            nodes = args.get("nodes")
            if not pid or not fid:
                raise ValueError("project_id 与 flow_id 均不能为空")
            if not isinstance(nodes, list):
                raise ValueError("nodes 必须为数组")
            payload: dict[str, Any] = {
                "id": fid,
                "name": str(args.get("name") or fid.split("/")[-1]),
                "description": str(args.get("description") or ""),
                "nodes": nodes,
                "edges": args.get("edges") if isinstance(args.get("edges"), list) else [],
            }
            if isinstance(args.get("vars"), dict):
                payload["vars"] = args["vars"]
            if isinstance(args.get("resources"), dict):
                payload["resources"] = args["resources"]
            saved = save_flow(payload, project_id=pid, root_dir=self.root_dir)
            return {"ok": True, "flow": saved}

        if name == "run_flow":
            from ..flow_store import load_flow

            pid = str(args.get("project_id") or "").strip()
            fid = str(args.get("flow_id") or "").strip()
            if not pid or not fid:
                raise ValueError("project_id 与 flow_id 均不能为空")
            plan = load_flow(fid, project_id=pid, root_dir=self.root_dir)
            return self._run_plan_internal(
                plan,
                pid,
                env=str(args.get("env") or ""),
                resources_config=args.get("resources_config"),
                command_line=f"mcp:run_flow({pid}/{fid})",
            )

        if name == "read_script":
            pid = str(args.get("project_id") or "").strip()
            sname = str(args.get("name") or "").strip()
            if not pid or not sname:
                raise ValueError("project_id 与 name 均不能为空")
            return load_project_script(self.root_dir, pid, sname)

        if name == "write_script":
            pid = str(args.get("project_id") or "").strip()
            sname = str(args.get("name") or "").strip()
            content = args.get("content")
            if not pid or not sname or not isinstance(content, str):
                raise ValueError("project_id、name 与 content（字符串）均为必填")
            return save_project_script(
                self.root_dir,
                pid,
                sname,
                content,
                validate_syntax=bool(args.get("validate_syntax", True)),
            )

        if name == "read_env":
            pid = str(args.get("project_id") or "").strip()
            ename = str(args.get("env_name") or "").strip()
            if not pid or not ename:
                raise ValueError("project_id 与 env_name 均不能为空")
            return load_env(self.root_dir, pid, ename, reveal_secrets=False)

        if name == "write_env":
            pid = str(args.get("project_id") or "").strip()
            ename = str(args.get("env_name") or "").strip()
            if not pid or not ename:
                raise ValueError("project_id 与 env_name 均不能为空")
            return save_env(
                self.root_dir,
                pid,
                ename,
                {
                    "description": str(args.get("description") or ""),
                    "vars": args.get("vars") if isinstance(args.get("vars"), dict) else {},
                    "resources": args.get("resources") if isinstance(args.get("resources"), dict) else {},
                },
            )

        if name == "validate_plan":
            plan = args.get("plan")
            if not isinstance(plan, dict):
                raise ValueError("plan 必须为 JSON 对象")
            pid = str(args.get("project_id") or plan.get("project_id") or "").strip()
            eff_reg = build_project_registry(self.root_dir, pid, base_registry=self.registry) if pid else self.registry
            return GenericEngine(eff_reg).validate_plan(plan)

        if name == "run_plan":
            plan = args.get("plan")
            if not isinstance(plan, dict):
                raise ValueError("plan 必须为 JSON 对象")
            project_id = str(args.get("project_id") or plan.get("project_id") or "default")
            return self._run_plan_internal(
                plan,
                project_id,
                env=str(args.get("env") or ""),
                resources_config=args.get("resources_config"),
                command_line=f"mcp:run_plan({plan.get('id', 'custom')})",
            )

        if name == "list_runs":
            project_id = str(args.get("project_id") or "default")
            limit = max(1, int(args.get("limit", 20)))
            return {"runs": self.storage.list_runs(project_id)[:limit]}

        if name == "inspect_run":
            run_id = str(args.get("run_id") or "")
            project_id = str(args.get("project_id") or "default")
            runs_dir = self.storage._kind_dir("runs", project_id)
            rdir = _safe_child(runs_dir, run_id)
            if not rdir.is_dir():
                raise FileNotFoundError(f"找不到运行记录: {run_id}")

            def _rj(fname: str, default: Any) -> Any:
                p = rdir / fname
                return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else default

            steps = []
            sp = rdir / "steps.jsonl"
            if sp.is_file():
                for line in sp.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        steps.append(json.loads(line))
            failed_steps = [s for s in steps if not s.get("ok", s.get("passed", True))]
            return {
                "run_id": run_id,
                "manifest": _rj("manifest.json", {}),
                "summary": _rj("summary.json", {}),
                "config_diff": _rj("config_diff.json", []),
                "failed_steps": failed_steps,
                "total_steps": len(steps),
                "repro_dir": str(rdir),
            }

        raise KeyError(f"未知 MCP 工具: {name}")

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        if isinstance(method, str) and method.startswith("notifications/"):
            return None

        try:
            if method == "initialize":
                result: Any = {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "scptest-mcp", "version": "0.3.0"},
                }
            elif method == "tools/list":
                result = {"tools": TOOLS}
            elif method == "tools/call":
                payload = self.call_tool(str(params.get("name") or ""), params.get("arguments"))
                result = {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                    "isError": False,
                }
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}
        except Exception as exc:
            if method == "tools/call":
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": str(exc)}],
                        "isError": True,
                    },
                }
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {"code": -32000, "message": str(exc)},
            }

    def serve_stdio(self) -> None:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
                continue
            if not isinstance(msg, dict):
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32600, "message": "Invalid Request"},
                }
                sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
                continue
            resp = self.handle_message(msg)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()


def main() -> None:
    TestHubMCPServer().serve_stdio()


if __name__ == "__main__":
    main()
