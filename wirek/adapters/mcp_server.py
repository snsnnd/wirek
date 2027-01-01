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
import re
from datetime import datetime
import sys
from pathlib import Path
from typing import Any

from ..core.engine import GenericEngine
from ..workspace.projects import (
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
from ..core.registry import PluginRegistry, get_default_registry
from .studio_catalog import StudioCatalog
from ..core.storage import LocalFileStorage, _safe_child
from ..core.utils import default_root_dir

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
                "compact": {"type": "boolean", "description": "精简摘要模式（节省 Token）", "default": False},
            },
            "required": ["project_id"],
        },
    },
    {
        "name": "list_plugins",
        "description": "列出所有已注册积木、资源、导入器与监听器插件及其 params_schema；传入 project_id 时一并包含该项目 scripts/*.py 导出的 @action 积木。支持 compact/group/action_prefix/actions 过滤以节省 Token。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "可选项目 ID", "default": ""},
                "compact": {"type": "boolean", "description": "仅返回 action/label/group/ports/required 摘要，不展开完整 params_schema", "default": False},
                "group": {"type": "string", "description": "按分组名过滤（子串匹配）", "default": ""},
                "action_prefix": {"type": "string", "description": "按 action 前缀过滤（如 harness. / control.）", "default": ""},
                "actions": {"type": "array", "items": {"type": "string"}, "description": "仅返回指定 action 的完整定义（含 params_schema）", "default": []},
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
        "description": (
            "创建或更新项目流程文件（flows/<flow_id>.yaml），写入时自动备份旧版本供 rollback_flow 回滚。"
            "契约要点：(1) 使用 nodes + edges（禁止混用 steps）；(2) 边字段统一用 port（勿用 source_port/target_port），"
            "testing.* 出口为 pass/fail，顶部挂载用 port='cap'/'hook'；(3) 子流程返回值用末尾 control.output 指定；"
            "(4) harness.memory 的 mode 仅限 recall/store/list/delete。编排前先用 list_plugins 查摘要，需要某积木 schema 再传 actions=[...]。"
        ),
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
                "readonly": {"type": "boolean", "description": "强制只读模式（拦截写文件/执行命令/外发等副作用节点；父级已只读时无法提权）", "default": False},
                "compact": {"type": "boolean", "description": "返回精炼摘要而非全量步骤输出，避免子 Flow 噪音污染主上下文", "default": True},
                "max_depth": {"type": "integer", "description": "最大嵌套执行深度上限（默认 2）", "default": 2},
            },
            "required": ["project_id", "flow_id"],
        },
    },
    {
        "name": "read_script",
        "description": "读取项目 scripts/<name>（支持 .py 及 .sh/.ps1/.js/.bat/.cmd）的源码、语法状态与导出的 @action 积木列表。",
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
        "description": "创建或更新项目 scripts/<name>（支持嵌套目录及 .py / .sh / .ps1 / .js / .bat / .cmd；.py 校验 AST 与 @action，多语言脚本校验头部注释 @action JSON 元数据并通过 stdin/stdout JSON 协议运行）。脚本仅用于封装现有节点无法完成的细粒度原子逻辑，避免编写端到端黑盒脚本。",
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
                "readonly": {"type": "boolean", "description": "强制只读模式（拦截写文件/执行命令/外发等副作用节点；父级已只读时无法提权）", "default": False},
                "compact": {"type": "boolean", "description": "返回精炼摘要而非全量步骤输出，避免子 Flow 噪音污染主上下文", "default": True},
                "max_depth": {"type": "integer", "description": "最大嵌套执行深度上限（默认 2）", "default": 2},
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
    {
        "name": "list_skills",
        "description": "列出核心仓库与已启用插件动态附带的全部 Agent Skills（name / description / source / pack_id）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "可选项目 ID（用于过滤项目已启用插件附带的 Skills）", "default": ""},
                "compact": {"type": "boolean", "description": "精简摘要模式（省略本地绝对路径）", "default": False},
            },
        },
    },
    {
        "name": "read_skill",
        "description": "读取指定名称的 Agent Skill 完整 Markdown 内容（支持核心 .agents/skills 与插件动态注册的 Skill）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Skill 名称"},
                "project_id": {"type": "string", "description": "可选项目 ID", "default": ""},
            },
            "required": ["name"],
        },
    },
    {
        "name": "write_skill",
        "description": "在项目 skills/<name>/SKILL.md 中创建或更新项目级 Agent Skill，供所有 Agent 按需学习复用。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "项目 ID"},
                "name": {"type": "string", "description": "Skill 名称（字母、数字、下划线或连字符，如 api-smoke-guide）"},
                "description": {"type": "string", "description": "一句话说明该 Skill 的适用场景", "default": ""},
                "content": {"type": "string", "description": "Skill Markdown 正文（可带或不带 YAML frontmatter，未带时自动补全）"},
            },
            "required": ["project_id", "name", "content"],
        },
    },
    {
        "name": "rollback_flow",
        "description": "将指定 Flow 回滚到 write_flow 自动保存的历史快照（留空 backup_id 默认回滚到最近一次备份）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "项目 ID"},
                "flow_id": {"type": "string", "description": "流程 ID"},
                "backup_id": {"type": "string", "description": "可选备份文件名（留空则使用最新备份）", "default": ""},
            },
            "required": ["project_id", "flow_id"],
        },
    },
    {
        "name": "list_interfaces",
        "description": "列出项目接口库（如 OpenAPI / 寄存器表 / 接口文档）中的所有条目。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "项目 ID"},
            },
            "required": ["project_id"],
        },
    },
    {
        "name": "read_interface",
        "description": "读取项目接口库中指定接口文件的完整内容。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "项目 ID"},
                "name": {"type": "string", "description": "接口名称/文件名"},
                "source": {"type": "string", "description": "来源目录（默认 root）", "default": "root"},
            },
            "required": ["project_id", "name"],
        },
    },
    {
        "name": "list_datasets",
        "description": "列出项目 datasets/ 或 data/ 目录下的可用数据集文件（CSV / JSON / YAML / XLSX 等）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "项目 ID"},
            },
            "required": ["project_id"],
        },
    },
    {
        "name": "read_dataset",
        "description": "读取项目数据集文件内容（返回总行数、字段列及前 limit 行预览）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "项目 ID"},
                "path": {"type": "string", "description": "数据集相对路径（如 datasets/cases.csv）"},
                "limit": {"type": "integer", "description": "最多返回行数（默认 50，最大 200）", "default": 50},
            },
            "required": ["project_id", "path"],
        },
    },
    {
        "name": "schedule_flow",
        "description": "预约后台自动执行指定 Flow（支持延迟单次唤醒、周期心跳调度与 stop_on_success 目标达成自动停机），让 Agent 具备自主驱动能力。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "项目 ID"},
                "flow_id": {"type": "string", "description": "目标流程 ID"},
                "env": {"type": "string", "description": "可选环境名", "default": ""},
                "vars": {"type": "object", "description": "可选变量覆盖（如传入 session_id 续跑）"},
                "delay_s": {"type": "number", "description": "首次延迟执行秒数（默认 0）", "default": 0},
                "interval_s": {"type": "number", "description": "周期执行间隔秒数（>0 为循环调度，0 为单次延迟）", "default": 0},
                "max_runs": {"type": "integer", "description": "最大执行次数（单次默认 1，周期默认 0 表示不限）"},
                "stop_on_success": {"type": "boolean", "description": "目标达成（summary.ok=true）后是否自动停止后续调度", "default": False},
                "note": {"type": "string", "description": "调度说明/目标备注", "default": ""},
            },
            "required": ["project_id", "flow_id"],
        },
    },
    {
        "name": "list_triggers",
        "description": "列出当前项目或全局的后台 Trigger 调度任务及其最近运行状态。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project_id": {"type": "string", "description": "可选项目 ID 过滤", "default": ""},
                "status": {"type": "string", "description": "可选状态过滤：active / completed / cancelled", "default": ""},
                "limit": {"type": "integer", "description": "最多返回条数（默认 50）", "default": 50},
            },
        },
    },
    {
        "name": "cancel_trigger",
        "description": "取消指定 ID 的后台 Trigger 调度任务。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "trigger_id": {"type": "string", "description": "Trigger ID（如 trg_xxxxxxxxxxxx）"},
            },
            "required": ["trigger_id"],
        },
    },
]



def _audit_flow_anti_patterns(nodes: Any, edges: Any) -> list[str]:
    """检测常见的黑盒脚本与缺连线反模式，返回给 Agent 的软警告提示。"""
    warnings: list[str] = []
    if not isinstance(nodes, list) or not nodes:
        return warnings
    edge_list = edges if isinstance(edges, list) else []

    if len(nodes) >= 2 and len(edge_list) == 0:
        warnings.append(
            f"当前流程包含 {len(nodes)} 个节点但 edges 为空，画布上节点之间将没有连线；请补充 edges（默认 port='out'）。"
        )

    if len(nodes) == 1 and isinstance(nodes[0], dict):
        act = str(nodes[0].get("action") or "")
        if act in ("logic.script", "shell.exec", "shell.run"):
            warnings.append(
                f"当前流程仅包含单个 {act} 节点，属于黑盒执行模式；请先调用 list_plugins 检查是否可拆分为现有积木节点，并将多个职责单一的原子计算组织在同一 scripts/<module>.py 中通过多个 @action 导出。"
            )
    return warnings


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
            "ok": st.get("ok", True),
            "actual": st.get("actual"),
            "error": st.get("error", ""),
            "duration_ms": st.get("duration_ms"),
        })
    return out


class WirekMCPServer:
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
        return self.registry.catalog.create_listeners_for_packs(
            enabled,
            storage=self.storage,
            project_id=project_id,
        )

    def _collect_core_skills(self) -> list[dict[str, Any]]:
        skills_dir = self.root_dir / ".agents" / "skills"
        if not skills_dir.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
            if not skill_md.is_file():
                continue
            try:
                raw = skill_md.read_text(encoding="utf-8-sig")
            except Exception:
                continue
            parsed_name, parsed_desc = StudioCatalog._parse_skill_frontmatter(raw)
            out.append({
                "name": parsed_name or skill_md.parent.name,
                "description": parsed_desc,
                "pack_id": "",
                "source": "core",
                "path": str(skill_md.resolve()),
            })
        return out

    def _collect_project_skills(self, project_id: str) -> list[dict[str, Any]]:
        pid = str(project_id or "").strip()
        if not pid:
            return []
        try:
            proj_dir = _safe_child(self.root_dir / "projects", pid)
        except Exception:
            return []
        skills_dir = proj_dir / "skills"
        if not skills_dir.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
            if not skill_md.is_file():
                continue
            try:
                raw = skill_md.read_text(encoding="utf-8-sig")
            except Exception:
                continue
            parsed_name, parsed_desc = StudioCatalog._parse_skill_frontmatter(raw)
            out.append({
                "name": parsed_name or skill_md.parent.name,
                "description": parsed_desc,
                "pack_id": "",
                "source": f"project:{pid}",
                "path": str(skill_md.resolve()),
            })
        return out

    def _flow_backup_dir(self, project_id: str, flow_id: str) -> Path:
        proj_dir = _safe_child(self.root_dir / "projects", project_id)
        safe_fid = re.sub(r"[^A-Za-z0-9._-]+", "__", str(flow_id).strip()).strip("_") or "flow"
        return proj_dir / ".wirek_backups" / "flows" / safe_fid

    def _backup_flow_if_exists(self, project_id: str, flow_id: str) -> dict[str, str] | None:
        from ..workspace.flow_store import load_flow

        try:
            existing = load_flow(flow_id, project_id=project_id, root_dir=self.root_dir)
        except Exception:
            return None
        bdir = self._flow_backup_dir(project_id, flow_id)
        bdir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        bfile = bdir / f"{stamp}.json"
        bfile.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        # 仅保留最近 10 份快照，避免备份目录无限增长
        backups = sorted(bdir.glob("*.json"))
        for old_f in backups[:-10]:
            try:
                old_f.unlink()
            except Exception:
                pass
        return {"backup_id": bfile.name, "backup_path": str(bfile)}

    def _list_all_skills(self, project_id: str = "") -> list[dict[str, Any]]:
        allowed = set(self._safe_project_enabled(project_id) or []) if project_id else None
        if allowed is not None and len(allowed) == 0:
            allowed = None
        proj_skills = self._collect_project_skills(project_id)
        core_skills = self._collect_core_skills()
        plugin_skills = self.registry.catalog.list_skills(pack_ids=allowed)
        seen: set[str] = set()
        merged: list[dict[str, Any]] = []
        for item in proj_skills + core_skills + plugin_skills:
            if item["name"] in seen:
                continue
            seen.add(item["name"])
            merged.append(item)
        return merged

    def list_tools(self, project_id: str = "") -> list[dict[str, Any]]:
        """返回基础 MCP 工具 + 已加载插件动态注册的 MCP 工具。"""
        builtin_names = {t["name"] for t in TOOLS}
        allowed = set(self._safe_project_enabled(project_id) or []) if project_id else None
        if allowed is not None and len(allowed) == 0:
            allowed = None
        extra: list[dict[str, Any]] = []
        for t in self.registry.catalog.list_mcp_tools(pack_ids=allowed):
            if t["name"] in builtin_names:
                continue
            extra.append({
                "name": t["name"],
                "description": t["description"],
                "inputSchema": t["inputSchema"],
            })
        return [*TOOLS, *extra]

    def _run_plan_internal(
        self,
        plan: dict[str, Any],
        project_id: str,
        *,
        env: str = "",
        resources_config: dict[str, Any] | None = None,
        command_line: str = "",
        readonly: bool = False,
        compact: bool = True,
        max_depth: int = 2,
    ) -> dict[str, Any]:
        import contextvars
        from ..workspace.flow_store import load_flow

        # ── 护栏 1：嵌套 depth 熔断（线程/协程安全 ContextVar）──
        global _MCP_FLOW_DEPTH_VAR, _MCP_FLOW_READONLY_VAR
        if "_MCP_FLOW_DEPTH_VAR" not in globals():
            _MCP_FLOW_DEPTH_VAR = contextvars.ContextVar("_mcp_flow_depth", default=0)
        if "_MCP_FLOW_READONLY_VAR" not in globals():
            _MCP_FLOW_READONLY_VAR = contextvars.ContextVar("_mcp_flow_readonly", default=False)

        cur_depth = _MCP_FLOW_DEPTH_VAR.get()
        eff_max_depth = max(1, int(max_depth or 2))
        if cur_depth >= eff_max_depth:
            return {
                "ok": False,
                "depth_exceeded": True,
                "depth": cur_depth,
                "max_depth": eff_max_depth,
                "error": f"Flow 嵌套执行深度已达上限 ({cur_depth}/{eff_max_depth})，已熔断以防递归套娃",
            }

        # ── 护栏 2：权限向下收敛（父级 readonly=True 时子级无法提权）──
        eff_readonly = bool(_MCP_FLOW_READONLY_VAR.get() or readonly or plan.get("readonly"))
        if eff_readonly:
            blocked_actions = frozenset({
                "fs.write", "fs.edit", "fs.patch", "workspace.output",
                "shell.exec", "shell.bg", "logic.script", "notify.send",
                "data.write", "http.request", "desktop.click", "desktop.type",
                "browser.click", "browser.type",
            })
            blocked_hits: list[dict[str, str]] = []
            visited_flows: set[str] = set()

            def _scan_plan_readonly(p: dict[str, Any], label_prefix: str = "") -> None:
                for node in (p.get("nodes") or []):
                    if not isinstance(node, dict):
                        continue
                    act = str(node.get("action") or "").strip()
                    nid = str(node.get("id") or "")
                    if act in blocked_actions:
                        blocked_hits.append({"node_id": f"{label_prefix}{nid}", "action": act})
                    elif act == "control.call_flow":
                        sub_fid = str((node.get("params") or {}).get("flow_id") or "").strip()
                        if sub_fid and sub_fid not in visited_flows:
                            visited_flows.add(sub_fid)
                            try:
                                sub_plan = load_flow(sub_fid, project_id=project_id, root_dir=self.root_dir)
                                _scan_plan_readonly(sub_plan, label_prefix=f"{sub_fid}:")
                            except Exception:
                                pass

            _scan_plan_readonly(plan)
            if blocked_hits:
                return {
                    "ok": False,
                    "permission_denied": True,
                    "readonly": True,
                    "blocked_nodes": blocked_hits,
                    "error": (
                        "只读模式权限收敛拦截：禁止执行含副作用节点 "
                        + ", ".join(f"{h['node_id']}({h['action']})" for h in blocked_hits[:8])
                    ),
                }

        eff_plan = {**plan, "project_id": project_id}
        eff_reg = build_project_registry(self.root_dir, project_id, base_registry=self.registry)
        listeners = self._make_listeners(project_id)

        def _flow_loader(fid: str) -> dict[str, Any]:
            return load_flow(fid, project_id=project_id, root_dir=self.root_dir)

        engine = GenericEngine(eff_reg, flow_loader=_flow_loader)
        tok_depth = _MCP_FLOW_DEPTH_VAR.set(cur_depth + 1)
        tok_ro = _MCP_FLOW_READONLY_VAR.set(eff_readonly)
        try:
            res = engine.run(
                eff_plan,
                resources_config=resources_config,
                listeners=listeners,
                env=env,
                root_dir=self.root_dir,
                command_line=command_line or f"mcp:run({eff_plan.get('id', 'custom')})",
                origin="api",
            )
        finally:
            _MCP_FLOW_DEPTH_VAR.reset(tok_depth)
            _MCP_FLOW_READONLY_VAR.reset(tok_ro)

        summary = res.get("summary") or {}
        raw_steps = res.get("steps") or []
        if not compact:
            return {
                "ok": bool(summary.get("ok", False)),
                "run_id": res.get("run_id", ""),
                "flow_id": eff_plan.get("id", ""),
                "depth": cur_depth + 1,
                "readonly": eff_readonly,
                "summary": summary,
                "steps": _compact_steps(raw_steps),
                "repro_dir": res.get("repro_dir", ""),
                "report_html": res.get("report_html", ""),
            }

        # ── 护栏 3：compact 精炼回传（隔离上下文噪音，全量细节可通过 inspect_run 按需查看）──
        slim_steps: list[dict[str, Any]] = []
        failed_steps: list[dict[str, Any]] = []
        for s in raw_steps:
            if not isinstance(s, dict):
                continue
            item: dict[str, Any] = {
                "node_id": s.get("node_id", ""),
                "action": s.get("action", ""),
                "ok": bool(s.get("ok", True)),
                "duration_ms": s.get("duration_ms", 0),
            }
            if s.get("error"):
                item["error"] = str(s["error"])[:300]
            slim_steps.append(item)
            if not item["ok"]:
                failed_steps.append(item)

        final_output = ""
        if raw_steps and isinstance(raw_steps[-1], dict):
            last_act = raw_steps[-1].get("actual")
            if isinstance(last_act, dict) and isinstance(last_act.get("text"), str):
                final_output = last_act["text"]
            elif isinstance(last_act, str):
                final_output = last_act
            elif last_act is not None:
                final_output = json.dumps(last_act, ensure_ascii=False, default=str)
        if len(final_output) > 3000:
            final_output = final_output[:3000] + f"\n...(已截断，完整结果请调用 inspect_run(run_id='{res.get('run_id', '')}'))"

        return {
            "ok": bool(summary.get("ok", False)),
            "compact": True,
            "run_id": res.get("run_id", ""),
            "flow_id": eff_plan.get("id", ""),
            "depth": cur_depth + 1,
            "readonly": eff_readonly,
            "summary": summary,
            "step_count": len(slim_steps),
            "failed_steps": failed_steps,
            "steps": slim_steps,
            "final_output": final_output,
            "repro_dir": res.get("repro_dir", ""),
            "report_html": res.get("report_html", ""),
        }

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}

        if name == "list_projects":
            return {"projects": list_projects(self.root_dir)}

        if name == "get_project_tree":
            from ..workspace.flow_store import list_flow_folders, list_flows

            pid = str(args.get("project_id") or "").strip()
            if not pid:
                raise ValueError("project_id 不能为空")
            flows = list_flows(project_id=pid, root_dir=self.root_dir)
            scripts = list_project_scripts(self.root_dir, pid)
            envs = list_envs(self.root_dir, pid)
            if bool(args.get("compact")):
                return {
                    "project_id": pid,
                    "flows": [{"id": f.get("id"), "name": f.get("name")} for f in flows],
                    "flow_folders": list_flow_folders(project_id=pid, root_dir=self.root_dir),
                    "scripts": [{"name": s.get("name"), "actions": s.get("actions") or []} for s in scripts],
                    "environments": [e.get("name") for e in envs if isinstance(e, dict)],
                }
            return {
                "project_id": pid,
                "flows": flows,
                "flow_folders": list_flow_folders(project_id=pid, root_dir=self.root_dir),
                "scripts": scripts,
                "environments": envs,
            }

        if name == "list_plugins":
            pid = str(args.get("project_id") or "").strip()
            eff_reg = build_project_registry(self.root_dir, pid, base_registry=self.registry) if pid else self.registry
            full = eff_reg.describe_all()
            steps = list(full.get("steps") or [])
            group_f = str(args.get("group") or "").strip().lower()
            prefix_f = str(args.get("action_prefix") or "").strip()
            actions_f = {str(a).strip() for a in (args.get("actions") or []) if str(a).strip()}
            if group_f:
                steps = [s for s in steps if group_f in str(s.get("group") or "").lower()]
            if prefix_f:
                steps = [s for s in steps if str(s.get("action") or "").startswith(prefix_f)]
            if actions_f:
                steps = [s for s in steps if str(s.get("action") or "") in actions_f]
            if bool(args.get("compact")) and not actions_f:
                summary_steps = []
                for s in steps:
                    ps = s.get("params_schema") if isinstance(s.get("params_schema"), dict) else {}
                    summary_steps.append({
                        "action": s.get("action"),
                        "label": s.get("label"),
                        "group": s.get("group"),
                        "ports": s.get("ports") or ["out"],
                        "required": list(ps.get("required") or []),
                        "params": list((ps.get("properties") or {}).keys()),
                    })
                return {
                    "steps": summary_steps,
                    "total_steps": len(summary_steps),
                    "_hint": "已返回精简摘要；如需某积木完整 params_schema 请传 actions=['action_name'] 或 compact=false。",
                }
            if group_f or prefix_f or actions_f:
                return {"steps": steps, "total_steps": len(steps)}
            return full

        if name == "read_flow":
            from ..workspace.flow_store import load_flow

            pid = str(args.get("project_id") or "").strip()
            fid = str(args.get("flow_id") or "").strip()
            if not pid or not fid:
                raise ValueError("project_id 与 flow_id 均不能为空")
            return load_flow(fid, project_id=pid, root_dir=self.root_dir)

        if name == "write_flow":
            from ..workspace.flow_store import save_flow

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
            backup_info = self._backup_flow_if_exists(pid, fid)
            saved = save_flow(payload, project_id=pid, root_dir=self.root_dir)
            audit_warnings = _audit_flow_anti_patterns(saved.get("nodes"), saved.get("edges"))
            resp: dict[str, Any] = {"ok": True, "flow": saved}
            if backup_info:
                resp["backup_id"] = backup_info["backup_id"]
                resp["backup_path"] = backup_info["backup_path"]
            if audit_warnings:
                resp["warnings"] = audit_warnings
            return resp

        if name == "run_flow":
            from ..workspace.flow_store import load_flow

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
                readonly=bool(args.get("readonly", False)),
                compact=bool(args.get("compact", True)),
                max_depth=int(args.get("max_depth") or 2),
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
            res = GenericEngine(eff_reg).validate_plan(plan)
            audit_warnings = _audit_flow_anti_patterns(plan.get("nodes"), plan.get("edges"))
            if audit_warnings:
                res = dict(res)
                res["warnings"] = [*(res.get("warnings") or []), *audit_warnings]
            return res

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
                readonly=bool(args.get("readonly", False)),
                compact=bool(args.get("compact", True)),
                max_depth=int(args.get("max_depth") or 2),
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
            failed_steps = [s for s in steps if not s.get("ok", True)]
            return {
                "run_id": run_id,
                "manifest": _rj("manifest.json", {}),
                "summary": _rj("summary.json", {}),
                "config_diff": _rj("config_diff.json", []),
                "failed_steps": failed_steps,
                "total_steps": len(steps),
                "repro_dir": str(rdir),
            }

        if name == "list_skills":
            pid = str(args.get("project_id") or "").strip()
            skills = self._list_all_skills(pid)
            if bool(args.get("compact")):
                return {
                    "skills": [
                        {
                            "name": s.get("name"),
                            "source": s.get("source"),
                            "description": str(s.get("description") or "")[:120],
                        }
                        for s in skills
                    ],
                    "total": len(skills),
                }
            return {"skills": skills}

        if name == "read_skill":
            sname = str(args.get("name") or "").strip()
            if not sname:
                raise ValueError("name 不能为空")
            pid = str(args.get("project_id") or "").strip()
            for item in self._collect_project_skills(pid) + self._collect_core_skills():
                if item["name"] == sname:
                    return {
                        **item,
                        "content": Path(item["path"]).read_text(encoding="utf-8-sig"),
                    }
            allowed = set(self._safe_project_enabled(pid) or []) if pid else None
            if allowed is not None and len(allowed) == 0:
                allowed = None
            found = self.registry.catalog.get_skill(sname, pack_ids=allowed)
            if found is not None:
                return found
            raise FileNotFoundError(f"未找到 Skill: {sname}")

        if name == "write_skill":
            pid = str(args.get("project_id") or "").strip()
            sname = str(args.get("name") or "").strip()
            desc = str(args.get("description") or "").strip()
            content = args.get("content")
            if not pid or not sname or not isinstance(content, str) or not content.strip():
                raise ValueError("project_id、name 与非空 content 均为必填")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", sname):
                raise ValueError("Skill 名称仅支持字母、数字、点、下划线与连字符")
            proj_dir = _safe_child(self.root_dir / "projects", pid)
            sdir = _safe_child(proj_dir / "skills", sname)
            sdir.mkdir(parents=True, exist_ok=True)
            sfile = sdir / "SKILL.md"
            raw_text = content.strip()
            if not raw_text.startswith("---"):
                fm_lines = ["---", f"name: {sname}"]
                if desc:
                    fm_lines.append(f"description: {desc}")
                fm_lines.append("---")
                raw_text = "\n".join(fm_lines) + "\n\n" + raw_text
            sfile.write_text(raw_text + "\n", encoding="utf-8")
            return {
                "ok": True,
                "project_id": pid,
                "name": sname,
                "description": desc,
                "path": str(sfile.resolve()),
            }

        if name == "rollback_flow":
            from ..workspace.flow_store import save_flow

            pid = str(args.get("project_id") or "").strip()
            fid = str(args.get("flow_id") or "").strip()
            bid = str(args.get("backup_id") or "").strip()
            if not pid or not fid:
                raise ValueError("project_id 与 flow_id 均不能为空")
            bdir = self._flow_backup_dir(pid, fid)
            if not bdir.is_dir():
                raise FileNotFoundError(f"未找到流程 {fid!r} 的历史备份")
            if bid:
                bfile = _safe_child(bdir, bid)
            else:
                backups = sorted(bdir.glob("*.json"))
                if not backups:
                    raise FileNotFoundError(f"未找到流程 {fid!r} 的历史备份")
                bfile = backups[-1]
            if not bfile.is_file():
                raise FileNotFoundError(f"备份文件不存在: {bfile.name}")
            prev_payload = json.loads(bfile.read_text(encoding="utf-8"))
            saved = save_flow(prev_payload, project_id=pid, root_dir=self.root_dir)
            return {
                "ok": True,
                "flow_id": fid,
                "restored_from": bfile.name,
                "flow": saved,
            }

        if name == "list_interfaces":
            from ..workspace.projects.interfaces import list_project_interfaces

            pid = str(args.get("project_id") or "").strip()
            if not pid:
                raise ValueError("project_id 不能为空")
            return {"project_id": pid, "interfaces": list_project_interfaces(self.root_dir, pid)}

        if name == "read_interface":
            from ..workspace.projects.interfaces import load_project_interface

            pid = str(args.get("project_id") or "").strip()
            iname = str(args.get("name") or "").strip()
            src = str(args.get("source") or "root").strip() or "root"
            if not pid or not iname:
                raise ValueError("project_id 与 name 均不能为空")
            return load_project_interface(self.root_dir, pid, iname, source=src)

        if name == "list_datasets":
            from ..core.env_data import list_dataset_extensions

            pid = str(args.get("project_id") or "").strip()
            if not pid:
                raise ValueError("project_id 不能为空")
            proj_dir = _safe_child(self.root_dir / "projects", pid)
            exts = set(list_dataset_extensions())
            items: list[dict[str, Any]] = []
            seen_rel: set[str] = set()
            for sub in ("datasets", "data"):
                d = proj_dir / sub
                if not d.is_dir():
                    continue
                for f in sorted(d.rglob("*")):
                    if not f.is_file() or f.suffix.lower() not in exts:
                        continue
                    rel = f.relative_to(proj_dir).as_posix()
                    if rel in seen_rel:
                        continue
                    seen_rel.add(rel)
                    items.append({
                        "name": f.name,
                        "path": rel,
                        "size_bytes": f.stat().st_size,
                    })
            return {"project_id": pid, "datasets": items}

        if name == "read_dataset":
            from ..core.env_data import load_dataset_file

            pid = str(args.get("project_id") or "").strip()
            rel_path = str(args.get("path") or "").strip()
            limit = max(1, min(200, int(args.get("limit", 50) or 50)))
            if not pid or not rel_path:
                raise ValueError("project_id 与 path 均不能为空")
            proj_dir = _safe_child(self.root_dir / "projects", pid)
            rows = load_dataset_file(rel_path, base_dir=proj_dir)
            cols = list(rows[0].keys()) if rows and isinstance(rows[0], dict) else []
            return {
                "project_id": pid,
                "path": rel_path,
                "total_rows": len(rows),
                "columns": cols,
                "rows": rows[:limit],
            }

        if name == "schedule_flow":
            from ..runtime.triggers import TriggerStore, get_active_scheduler

            pid = str(args.get("project_id") or "").strip()
            fid = str(args.get("flow_id") or "").strip()
            if not pid or not fid:
                raise ValueError("project_id 与 flow_id 均不能为空")
            # MCP 可能独立进程运行，不在这里拉起调度器（会与宿主重复执行），
            # 只复用宿主已有的调度器；没有则落库等宿主启动后接管。
            sched = getattr(self, "trigger_scheduler", None) or get_active_scheduler(self.root_dir)
            if sched is not None:
                trig = sched.schedule(
                    project_id=pid,
                    flow_id=fid,
                    env=str(args.get("env") or ""),
                    vars_override=args.get("vars") if isinstance(args.get("vars"), dict) else None,
                    delay_s=float(args.get("delay_s") or 0.0),
                    interval_s=float(args.get("interval_s") or 0.0),
                    max_runs=args.get("max_runs"),
                    stop_on_success=bool(args.get("stop_on_success", False)),
                    note=str(args.get("note") or ""),
                )
            else:
                store = TriggerStore(self.root_dir / ".wirek_triggers.sqlite3")
                trig = store.create(
                    project_id=pid,
                    flow_id=fid,
                    env=str(args.get("env") or ""),
                    vars_override=args.get("vars") if isinstance(args.get("vars"), dict) else None,
                    delay_s=float(args.get("delay_s") or 0.0),
                    interval_s=float(args.get("interval_s") or 0.0),
                    max_runs=args.get("max_runs"),
                    stop_on_success=bool(args.get("stop_on_success", False)),
                    note=str(args.get("note") or ""),
                )
            return {"ok": True, "trigger": trig, "host_active": sched is not None}

        if name == "list_triggers":
            from ..runtime.triggers import TriggerStore

            sched = getattr(self, "trigger_scheduler", None)
            store = sched.store if sched is not None else TriggerStore(self.root_dir / ".wirek_triggers.sqlite3")
            items = store.list_triggers(
                project_id=str(args.get("project_id") or "").strip(),
                status=str(args.get("status") or "").strip(),
                limit=int(args.get("limit") or 50),
            )
            return {"triggers": items}

        if name == "cancel_trigger":
            from ..runtime.triggers import TriggerStore

            tid = str(args.get("trigger_id") or "").strip()
            if not tid:
                raise ValueError("trigger_id 不能为空")
            sched = getattr(self, "trigger_scheduler", None)
            res = (
                sched.cancel(tid)
                if sched is not None
                else TriggerStore(self.root_dir / ".wirek_triggers.sqlite3").cancel(tid)
            )
            if res is None:
                raise FileNotFoundError(f"未找到 Trigger: {tid}")
            return {"ok": True, "trigger": res}

        plugin_tool = self.registry.catalog.get_mcp_tool(name)
        if plugin_tool is not None:
            mcp_ctx = {
                "registry": self.registry,
                "root_dir": self.root_dir,
                "storage": self.storage,
                "engine": self.engine,
            }
            return plugin_tool["handler"](args, mcp_ctx)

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
                    "serverInfo": {"name": "wirek-mcp", "version": "0.3.0"},
                }
            elif method == "tools/list":
                result = {"tools": self.list_tools(str(params.get("project_id") or "").strip())}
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


def register_builtin_mcp_tools(registry: PluginRegistry, *, pack_id: str = "wirek_mcp") -> int:
    """将 Wirek 内置 MCP 工具注册进 PluginRegistry，供 `harness.mcp` 等节点开箱即用。

    对于发现类工具（list_plugins / get_project_tree / list_skills），在未显式指定
    compact 或过滤条件时默认返回精简摘要，避免把超大 JSON 刷入上下文触发 Artifact 死循环。
    """
    compact_default_tools = frozenset({"list_plugins", "get_project_tree", "list_skills"})
    registered = 0
    for spec in TOOLS:
        tname = str(spec.get("name") or "").strip()
        if not tname or registry.catalog.get_mcp_tool(tname) is not None:
            continue

        def _make_handler(tool_name: str):
            def _handler(arguments: dict[str, Any], mcp_ctx: dict[str, Any]) -> Any:
                root_raw = (mcp_ctx or {}).get("root_dir")
                root = Path(str(root_raw)) if root_raw else default_root_dir()
                reg = (mcp_ctx or {}).get("registry") or registry
                eff_args = dict(arguments or {})
                if tool_name in compact_default_tools and "compact" not in eff_args:
                    has_filter = bool(eff_args.get("actions") or eff_args.get("action_prefix") or eff_args.get("group"))
                    if not has_filter:
                        eff_args["compact"] = True
                if not eff_args.get("project_id") and (mcp_ctx or {}).get("project_id"):
                    props = (spec.get("inputSchema") or {}).get("properties") or {}
                    if "project_id" in props:
                        eff_args["project_id"] = str(mcp_ctx["project_id"])
                srv = WirekMCPServer(root_dir=root, registry=reg)
                return srv.call_tool(tool_name, eff_args)

            return _handler

        registry.catalog.register_mcp_tool(
            name=tname,
            description=str(spec.get("description") or ""),
            input_schema=spec.get("inputSchema") or {"type": "object", "properties": {}},
            handler=_make_handler(tname),
            pack_id=pack_id,
        )
        registered += 1
    return registered


def main() -> None:
    WirekMCPServer().serve_stdio()


if __name__ == "__main__":
    main()
