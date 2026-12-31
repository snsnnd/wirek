# -*- coding: utf-8 -*-
"""
插件注册中心（PluginRegistry）
负责管理与自动发现四类核心插件以及三类宿主扩展钩子：
  - StepPlugin       （原子步骤/关键字）
  - ResourcePlugin   （被测资源/设备/服务驱动）
  - ImporterPlugin   （接口描述导入器）
  - ResultListener   （运行生命周期事件监听器，支持带参工厂与按项目动态装配）
  - CLI Hooks        （插件自定义 CLI 子命令）
  - Router Hooks     （插件自定义 FastAPI APIRouter）
支持两种自动发现来源：
  1. 本地包（如 wirek.plugins，单模块故障隔离）
  2. Python entry_points（group="wirek.plugins"，支持第三方 pip 包扩展）
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sys
from pathlib import Path
import importlib.metadata
import inspect
import pkgutil
import threading
from typing import Any, Callable, Type

from .contracts import (
    ImporterPlugin,
    ResourcePlugin,
    ResultListener,
    StepPlugin,
)


def _call_with_filtered_kwargs(fn: Callable[..., Any], kwargs: dict[str, Any]) -> Any:
    """仅传递目标可调用对象声明接受的关键字参数，兼容无参工厂与 **kwargs 工厂。"""
    if not kwargs:
        return fn()
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return fn(**kwargs)
    params = sig.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(**kwargs)
    accepted = {
        k: v
        for k, v in kwargs.items()
        if k in params and params[k].kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    }
    return fn(**accepted)


class PluginRegistry:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._steps: dict[str, StepPlugin] = {}
        self._resources: dict[str, Type[ResourcePlugin]] = {}
        self._importers: dict[str, ImporterPlugin] = {}
        self._listeners: dict[str, Callable[..., ResultListener]] = {}
        self._listener_meta: dict[str, dict[str, Any]] = {}
        self._cli_hooks: dict[str, Callable[[Any, dict[str, Any]], None]] = {}
        self._router_hooks: dict[str, Callable[[dict[str, Any]], Any]] = {}
        self._skills: dict[str, dict[str, Any]] = {}
        self._mcp_tools: dict[str, dict[str, Any]] = {}
        self._packs: dict[str, dict[str, Any]] = {}
        self._port_labels: dict[str, str] = {}
        self._port_specs: dict[str, dict[str, Any]] = {
            "in": {"port": "in", "label": "输入", "position": "left", "tone": "default", "dashed": False},
            "out": {"port": "out", "label": "输出", "position": "right", "tone": "default", "dashed": False},
            "pass": {"port": "pass", "label": "通过", "position": "right", "tone": "emerald", "dashed": False},
            "fail": {"port": "fail", "label": "失败", "position": "right", "tone": "rose", "dashed": False},
            "true": {"port": "true", "label": "是", "position": "right", "tone": "emerald", "dashed": False},
            "false": {"port": "false", "label": "否", "position": "right", "tone": "rose", "dashed": False},
            "error": {"port": "error", "label": "异常", "position": "right", "tone": "rose", "dashed": True},
            "body": {"port": "body", "label": "循环体", "position": "right", "tone": "indigo", "dashed": False},
            "done": {"port": "done", "label": "结束", "position": "right", "tone": "amber", "dashed": False},
            "confirm": {"port": "confirm", "label": "确认", "position": "right", "tone": "emerald", "dashed": False},
            "reject": {"port": "reject", "label": "拒绝", "position": "right", "tone": "rose", "dashed": False},
        }
        self._prompt_types: dict[str, dict[str, Any]] = {
            "decision": {"kind": "decision", "label": "人工决策", "description": "单选/确认/备注人工审批弹窗", "schema": {}},
        }
        self._project_tree_hooks: dict[str, dict[str, Any]] = {}
        self._watch_dir_hooks: dict[str, dict[str, Any]] = {}
        self._loaded_packages: set[str] = set()
        self._loaded_ep_groups: set[str] = set()
        self._ep_module_roots: set[str] = set()
        self._step_conflicts: list[dict[str, str]] = []
        self._load_errors: list[dict[str, str]] = []

    def register_step(self, step: StepPlugin, *, override: bool = False) -> None:
        """注册积木；同名 action 来自不同实现时记录冲突（只报告，不阻断）。

        默认保留后注册者（插件覆盖语义不变），但把冲突留在 `step_conflicts()`
        里，避免「谁悄悄顶掉了谁」无从查证。热重载导致的同名同类不算冲突。
        """
        if not step.action:
            raise ValueError(f"StepPlugin 缺少 action: {step}")
        with self._lock:
            prev = self._steps.get(step.action)
            if prev is not None and not override:
                prev_src = f"{type(prev).__module__}.{type(prev).__qualname__}"
                new_src = f"{type(step).__module__}.{type(step).__qualname__}"
                if prev_src != new_src:
                    self._step_conflicts.append(
                        {
                            "action": step.action,
                            "existing": prev_src,
                            "incoming": new_src,
                        }
                    )
            self._steps[step.action] = step

    def step_conflicts(self) -> list[dict[str, str]]:
        """返回同 action 被不同实现重复注册的冲突记录。"""
        return list(self._step_conflicts)



    def register_resource(self, resource_cls: Type[ResourcePlugin]) -> None:
        if not resource_cls.resource_type:
            raise ValueError(f"ResourcePlugin 缺少 resource_type: {resource_cls}")
        with self._lock:
            self._resources[resource_cls.resource_type] = resource_cls

    def register_importer(self, importer: ImporterPlugin) -> None:
        if not importer.importer_id:
            raise ValueError(f"ImporterPlugin 缺少 importer_id: {importer}")
        with self._lock:
            self._importers[importer.importer_id] = importer

    def register_listener_factory(
        self,
        listener_id: str,
        factory: Callable[..., ResultListener],
        *,
        auto_attach: bool = True,
        order: int = 100,
    ) -> None:
        if not listener_id:
            raise ValueError("register_listener_factory 缺少 listener_id")
        with self._lock:
            self._listeners[listener_id] = factory
            self._listener_meta[listener_id] = {
                "auto_attach": bool(auto_attach),
                "order": int(order),
            }

    def register_cli_hook(
        self,
        hook_id: str,
        registrar: Callable[[Any, dict[str, Any]], None],
    ) -> None:
        """注册插件 CLI 子命令挂载钩子：registrar(subparsers, cli_ctx)。"""
        if not hook_id:
            raise ValueError("register_cli_hook 缺少 hook_id")
        with self._lock:
            self._cli_hooks[hook_id] = registrar

    def register_port_spec(
        self,
        port: str,
        *,
        label: str = "",
        position: str = "right",
        tone: str = "default",
        dashed: bool = False,
        description: str = "",
    ) -> dict[str, Any]:
        """注册端口规格（语义文案、位置 left/right/top/bottom、色系与线型），供画布零硬编码渲染。"""
        key = str(port or "").strip()
        if not key:
            raise ValueError("port 不能为空")
        spec = {
            "port": key,
            "label": str(label or key),
            "position": str(position or "right"),
            "tone": str(tone or "default"),
            "dashed": bool(dashed),
            "description": str(description or ""),
        }
        with self._lock:
            self._port_specs[key] = spec
            self._port_labels[key] = spec["label"]
        return spec

    def get_port_specs(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {k: dict(v) for k, v in self._port_specs.items()}

    def register_port_labels(self, labels: dict[str, str]) -> None:
        """注册插件自定义端口文案（同步合并到 port_specs 与 port_labels）。"""
        if not isinstance(labels, dict):
            return
        with self._lock:
            for k, v in labels.items():
                key = str(k or "").strip()
                if key:
                    lbl = str(v or "")
                    self._port_labels[key] = lbl
                    cur = self._port_specs.get(key) or {
                        "port": key,
                        "position": "right",
                        "tone": "default",
                        "dashed": False,
                        "description": "",
                    }
                    cur["label"] = lbl or cur.get("label") or key
                    self._port_specs[key] = cur

    def get_port_labels(self) -> dict[str, str]:
        with self._lock:
            out = {k: str(v.get("label") or k) for k, v in self._port_specs.items()}
            out.update(self._port_labels)
            return out

    def register_view_type(
        self,
        kind: str,
        *,
        label: str = "",
        description: str = "",
        validator: Any = None,
        html_renderer: Any = None,
    ) -> Any:
        """注册自定义输出视图类型（StepResult.views 的 kind），供插件扩展前端/报告渲染。"""
        from ..sdk.views import register_view_type as _reg_vt
        return _reg_vt(kind, label=label, description=description, validator=validator, html_renderer=html_renderer)

    def list_view_types(self) -> list[dict[str, Any]]:
        from ..sdk.views import list_view_types as _list_vt
        return _list_vt()

    def register_prompt_type(
        self,
        kind: str,
        *,
        label: str = "",
        description: str = "",
        schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """注册人工交互弹窗类型（ctx.request_input 的 kind），供插件扩展自定义交互卡片。"""
        k = str(kind or "").strip()
        if not k:
            raise ValueError("prompt kind 不能为空")
        spec = {
            "kind": k,
            "label": str(label or k),
            "description": str(description or ""),
            "schema": dict(schema or {}),
        }
        with self._lock:
            self._prompt_types[k] = spec
        return spec

    def list_prompt_types(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(v) for v in self._prompt_types.values()]

    def register_project_tree_hook(
        self,
        hook_id: str,
        provider: Callable[[Path, str, dict[str, Any]], dict[str, Any]],
        *,
        pack_id: str = "",
    ) -> None:
        """注册项目树扩展钩子：provider(root_dir, project_id, extra_ctx) -> dict 合并进 /api/projects/{id}/tree。"""
        hid = str(hook_id or "").strip()
        if not hid:
            raise ValueError("register_project_tree_hook 缺少 hook_id")
        if not callable(provider):
            raise ValueError(f"register_project_tree_hook({hid}) provider 必须可调用")
        with self._lock:
            self._project_tree_hooks[hid] = {
                "hook_id": hid,
                "provider": provider,
                "pack_id": str(pack_id or "").strip(),
            }

    def collect_project_tree_extras(
        self,
        root_dir: Path,
        project_id: str,
        *,
        enabled_plugins: set[str] | None = None,
        extra_ctx: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            hooks = list(self._project_tree_hooks.values())
        merged: dict[str, Any] = {}
        ctx = dict(extra_ctx or {})
        for hk in hooks:
            pid = hk.get("pack_id") or ""
            if enabled_plugins is not None and pid and pid not in enabled_plugins:
                continue
            try:
                res = hk["provider"](root_dir, project_id, ctx)
                if isinstance(res, dict):
                    merged.update(res)
            except Exception as exc:
                self.record_load_error(f"project_tree_hook:{hk['hook_id']}", str(exc))
        return merged

    def register_watch_dir_hook(
        self,
        hook_id: str,
        rel_path: str,
        glob_pattern: str = "*",
        *,
        pack_id: str = "",
    ) -> None:
        """注册项目 SSE 文件变更监听目录（相对于项目根目录）。"""
        hid = str(hook_id or "").strip()
        if not hid:
            raise ValueError("register_watch_dir_hook 缺少 hook_id")
        with self._lock:
            self._watch_dir_hooks[hid] = {
                "hook_id": hid,
                "rel_path": str(rel_path or "").strip(),
                "glob": str(glob_pattern or "*").strip() or "*",
                "pack_id": str(pack_id or "").strip(),
            }

    def list_watch_dirs(self, enabled_plugins: set[str] | None = None) -> list[dict[str, str]]:
        with self._lock:
            hooks = list(self._watch_dir_hooks.values())
        out: list[dict[str, str]] = []
        for hk in hooks:
            pid = hk.get("pack_id") or ""
            if enabled_plugins is not None and pid and pid not in enabled_plugins:
                continue
            out.append({"rel_path": hk["rel_path"], "glob": hk["glob"], "pack_id": pid})
        return out

    def register_router_hook(
        self,
        router_id: str,
        factory: Callable[[dict[str, Any]], Any],
    ) -> None:
        """注册插件 Web API Router 延迟工厂：factory(api_ctx) -> FastAPI APIRouter。"""
        if not router_id:
            raise ValueError("register_router_hook 缺少 router_id")
        with self._lock:
            self._router_hooks[router_id] = factory

    @staticmethod
    def _parse_skill_frontmatter(raw: str) -> tuple[str, str]:
        """轻量解析 SKILL.md YAML frontmatter 中的 name 与 description。"""
        content = (raw or "").lstrip("\ufeff")
        if not content.startswith("---"):
            return "", ""
        parts = content.split("---", 2)
        if len(parts) < 3:
            return "", ""
        name = ""
        desc_lines: list[str] = []
        in_desc = False
        for line in parts[1].splitlines():
            stripped = line.strip()
            if stripped.startswith("name:"):
                in_desc = False
                name = stripped.split(":", 1)[1].strip().strip("\"'")
            elif stripped.startswith("description:"):
                val = stripped.split(":", 1)[1].strip()
                if val in (">-", ">", "|", "|-"):
                    in_desc = True
                else:
                    in_desc = False
                    desc_lines.append(val.strip("\"'"))
            elif in_desc and (line.startswith("  ") or line.startswith("\t")):
                desc_lines.append(stripped)
            else:
                in_desc = False
        return name, " ".join(desc_lines).strip()

    def register_skill(
        self,
        name: str,
        *,
        path: str | Path | None = None,
        content: str | None = None,
        description: str = "",
        pack_id: str = "",
    ) -> None:
        """注册插件附带的 Agent Skill（支持 SKILL.md 文件路径或内联 Markdown 文本）。"""
        sid = str(name or "").strip()
        if not sid:
            raise ValueError("register_skill 缺少 name")
        if path is None and content is None:
            raise ValueError(f"register_skill({sid}) 必须提供 path 或 content")
        p_str = str(Path(path).resolve()) if path is not None else ""
        desc = str(description or "").strip()
        if not desc and path is not None and Path(path).is_file():
            try:
                _, desc = self._parse_skill_frontmatter(Path(path).read_text(encoding="utf-8-sig"))
            except Exception:
                pass
        elif not desc and content:
            _, desc = self._parse_skill_frontmatter(content)
        with self._lock:
            self._skills[sid] = {
                "name": sid,
                "description": desc,
                "path": p_str,
                "content": content,
                "pack_id": str(pack_id or "").strip(),
            }

    def register_mcp_tool(
        self,
        name: str,
        description: str,
        input_schema: dict[str, Any],
        handler: Callable[[dict[str, Any], dict[str, Any]], Any],
        *,
        pack_id: str = "",
    ) -> None:
        """注册插件自定义的 MCP 工具，由 WirekMCPServer 动态暴露并分发调用。"""
        tname = str(name or "").strip()
        if not tname:
            raise ValueError("register_mcp_tool 缺少 name")
        if not callable(handler):
            raise ValueError(f"register_mcp_tool({tname}) handler 必须可调用")
        schema = dict(input_schema) if isinstance(input_schema, dict) else {"type": "object", "properties": {}}
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        with self._lock:
            self._mcp_tools[tname] = {
                "name": tname,
                "description": str(description or "").strip(),
                "inputSchema": schema,
                "handler": handler,
                "pack_id": str(pack_id or "").strip(),
            }

    def _discover_module_skills(self, register_fn: Callable[..., Any], pack_id: str) -> list[str]:
        """自动扫描插件包目录下的 skills/*/SKILL.md 并注册到当前 registry。"""
        mod_name = getattr(register_fn, "__module__", "")
        if not mod_name:
            return []
        mod = sys.modules.get(mod_name)
        mod_file = getattr(mod, "__file__", None) if mod is not None else None
        if not mod_file:
            return []
        skills_dir = Path(mod_file).resolve().parent / "skills"
        if not skills_dir.is_dir():
            return []
        found: list[str] = []
        for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
            if not skill_md.is_file():
                continue
            try:
                raw = skill_md.read_text(encoding="utf-8-sig")
            except Exception:
                continue
            parsed_name, parsed_desc = self._parse_skill_frontmatter(raw)
            sid = parsed_name or skill_md.parent.name
            with self._lock:
                if sid in self._skills:
                    found.append(sid)
                    continue
                self._skills[sid] = {
                    "name": sid,
                    "description": parsed_desc,
                    "path": str(skill_md.resolve()),
                    "content": None,
                    "pack_id": pack_id,
                }
            found.append(sid)
        return found

    def list_skills(self, pack_ids: set[str] | list[str] | None = None) -> list[dict[str, Any]]:
        allowed = set(pack_ids) if pack_ids is not None else None
        with self._lock:
            out: list[dict[str, Any]] = []
            for sk in self._skills.values():
                pid = sk.get("pack_id") or ""
                if allowed is not None and pid and pid not in allowed:
                    continue
                out.append({
                    "name": sk["name"],
                    "description": sk.get("description") or "",
                    "pack_id": pid,
                    "source": "plugin",
                    "path": sk.get("path") or "",
                })
            return sorted(out, key=lambda x: x["name"])

    def get_skill(self, name: str, pack_ids: set[str] | list[str] | None = None) -> dict[str, Any] | None:
        allowed = set(pack_ids) if pack_ids is not None else None
        with self._lock:
            sk = self._skills.get(str(name or "").strip())
            if not sk:
                return None
            pid = sk.get("pack_id") or ""
            if allowed is not None and pid and pid not in allowed:
                return None
            content = sk.get("content")
            if content is None and sk.get("path"):
                content = Path(sk["path"]).read_text(encoding="utf-8-sig")
            return {
                "name": sk["name"],
                "description": sk.get("description") or "",
                "pack_id": pid,
                "source": "plugin",
                "path": sk.get("path") or "",
                "content": content or "",
            }

    def list_mcp_tools(self, pack_ids: set[str] | list[str] | None = None) -> list[dict[str, Any]]:
        allowed = set(pack_ids) if pack_ids is not None else None
        with self._lock:
            out: list[dict[str, Any]] = []
            for tool in self._mcp_tools.values():
                pid = tool.get("pack_id") or ""
                if allowed is not None and pid and pid not in allowed:
                    continue
                out.append({
                    "name": tool["name"],
                    "description": tool.get("description") or "",
                    "inputSchema": dict(tool.get("inputSchema") or {"type": "object", "properties": {}}),
                    "pack_id": pid,
                })
            return sorted(out, key=lambda x: x["name"])

    def get_mcp_tool(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            t = self._mcp_tools.get(str(name or "").strip())
            return dict(t) if t else None

    def mount_cli(self, subparsers: Any, cli_ctx: dict[str, Any]) -> None:
        """依次调用所有已注册的 CLI 扩展钩子；单个钩子失败记入 load_errors 而不中断主流程。"""
        with self._lock:
            hooks = list(self._cli_hooks.items())
        for hook_id, registrar in hooks:
            try:
                registrar(subparsers, cli_ctx)
            except Exception as exc:
                with self._lock:
                    self._load_errors.append({"source": f"cli_hook:{hook_id}", "error": str(exc)})

    def mount_routers(self, app: Any, api_ctx: dict[str, Any]) -> None:
        """依次调用所有已注册的 Router 工厂并挂载到 FastAPI 应用；单个失败隔离记录。"""
        with self._lock:
            hooks = list(self._router_hooks.items())
        for router_id, factory in hooks:
            try:
                router = factory(api_ctx)
                if router is not None:
                    app.include_router(router)
            except Exception as exc:
                with self._lock:
                    self._load_errors.append({"source": f"router_hook:{router_id}", "error": str(exc)})

    def register_pack(self, meta: dict[str, Any]) -> None:
        """注册或合并插件包元数据（供项目级插件开关与分类筛选动态使用）。"""
        pid = str(meta.get("id") or "").strip()
        if not pid:
            raise ValueError("register_pack 缺少 id")
        with self._lock:
            cur = self._packs.get(pid)
            if cur is None:
                self._packs[pid] = {
                    "id": pid,
                    "name": str(meta.get("name") or pid),
                    "description": str(meta.get("description") or ""),
                    "locked": bool(meta.get("locked", False)),
                    "order": int(meta.get("order", 100)),
                    "step_prefixes": list(dict.fromkeys(str(x) for x in (meta.get("step_prefixes") or []) if x)),
                    "resource_types": list(dict.fromkeys(str(x) for x in (meta.get("resource_types") or []) if x)),
                    "importer_ids": list(dict.fromkeys(str(x) for x in (meta.get("importer_ids") or []) if x)),
                    "listener_ids": list(dict.fromkeys(str(x) for x in (meta.get("listener_ids") or []) if x)),
                    "cli_hook_ids": list(dict.fromkeys(str(x) for x in (meta.get("cli_hook_ids") or []) if x)),
                    "router_hook_ids": list(dict.fromkeys(str(x) for x in (meta.get("router_hook_ids") or []) if x)),
                    "skill_ids": list(dict.fromkeys(str(x) for x in (meta.get("skill_ids") or []) if x)),
                    "mcp_tool_ids": list(dict.fromkeys(str(x) for x in (meta.get("mcp_tool_ids") or []) if x)),
                }
            else:
                if meta.get("name") and cur["name"] == pid:
                    cur["name"] = str(meta["name"])
                if meta.get("description") and not cur["description"]:
                    cur["description"] = str(meta["description"])
                if meta.get("locked"):
                    cur["locked"] = True
                if "order" in meta and cur["order"] == 100:
                    cur["order"] = int(meta["order"])
                for k in ("step_prefixes", "resource_types", "importer_ids", "listener_ids", "cli_hook_ids", "router_hook_ids", "skill_ids", "mcp_tool_ids"):
                    merged = list(dict.fromkeys(list(cur.get(k) or []) + [str(x) for x in (meta.get(k) or []) if x]))
                    cur[k] = merged

    def list_packs(self) -> list[dict[str, Any]]:
        with self._lock:
            items = [
                {
                    **p,
                    "step_prefixes": list(p["step_prefixes"]),
                    "resource_types": list(p["resource_types"]),
                    "importer_ids": list(p["importer_ids"]),
                    "listener_ids": list(p["listener_ids"]),
                    "cli_hook_ids": list(p.get("cli_hook_ids") or []),
                    "router_hook_ids": list(p.get("router_hook_ids") or []),
                }
                for p in self._packs.values()
            ]
        items.sort(key=lambda x: (int(x.get("order", 100)), str(x.get("id", ""))))
        return items

    # ---- 查询接口 ----
    def get_step(self, action: str) -> StepPlugin:
        with self._lock:
            if action not in self._steps:
                raise KeyError(f"未注册的步骤插件: {action}")
            return self._steps[action]

    def has_step(self, action: str) -> bool:
        with self._lock:
            return action in self._steps

    def declared_writes(self, action: str, params: dict[str, Any] | None = None) -> dict[str, str]:
        """返回某个积木声明会写入的变量（未注册或未声明则返回空字典）。"""
        with self._lock:
            plugin = self._steps.get(str(action or ""))
        if plugin is None:
            return {}
        try:
            return dict(plugin.declared_writes(params or {}))
        except Exception:
            return {}

    def list_steps(self) -> list[dict[str, Any]]:
        with self._lock:
            return [s.describe() for s in self._steps.values()]

    def create_resource(self, resource_type: str) -> ResourcePlugin:
        with self._lock:
            if resource_type not in self._resources:
                raise KeyError(f"未注册的资源插件: {resource_type}")
            cls = self._resources[resource_type]
        return cls()

    def has_resource(self, resource_type: str) -> bool:
        with self._lock:
            return resource_type in self._resources

    def list_resources(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "resource_type": rtype,
                    "display_name": cls.display_name or rtype,
                    "description": cls.description,
                    "exclusive": bool(getattr(cls, "exclusive", False)),
                    "config_schema": cls.config_schema,
                }
                for rtype, cls in self._resources.items()
            ]

    def get_importer(self, importer_id: str) -> ImporterPlugin:
        with self._lock:
            if importer_id not in self._importers:
                raise KeyError(f"未注册的导入器插件: {importer_id}")
            return self._importers[importer_id]

    def detect_importer(self, filename: str, raw: bytes) -> ImporterPlugin | None:
        lower = filename.lower()
        with self._lock:
            importers = list(self._importers.values())
        # 优先匹配扩展名最具体的导入器
        ext_matched: list[tuple[int, ImporterPlugin]] = []
        for imp in importers:
            best_ext_len = max(
                (len(ext) for ext in imp.extensions if lower.endswith(ext.lower())),
                default=0,
            )
            if best_ext_len > 0:
                ext_matched.append((best_ext_len, imp))
        ext_matched.sort(key=lambda x: x[0], reverse=True)
        for _, imp in ext_matched:
            if imp.can_import(filename, raw):
                return imp
        return None

    def list_importers(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "importer_id": imp.importer_id,
                    "display_name": imp.display_name or imp.importer_id,
                    "extensions": list(imp.extensions),
                }
                for imp in self._importers.values()
            ]

    def has_listener(self, listener_id: str) -> bool:
        with self._lock:
            return listener_id in self._listeners

    def create_listener(self, listener_id: str, **kwargs: Any) -> ResultListener:
        with self._lock:
            if listener_id not in self._listeners:
                raise KeyError(f"未注册的监听器插件: {listener_id}")
            factory = self._listeners[listener_id]
        return _call_with_filtered_kwargs(factory, kwargs)

    def create_listeners_for_packs(
        self,
        enabled_packs: list[str] | None = None,
        **kwargs: Any,
    ) -> list[ResultListener]:
        """按项目启用的插件包筛选 auto_attach=True 的监听器并按 order 排序实例化。"""
        with self._lock:
            if enabled_packs is None:
                candidate_ids = list(self._listeners.keys())
            else:
                allowed = set(enabled_packs)
                candidate_ids = []
                for pack in self._packs.values():
                    if pack["id"] in allowed or pack.get("locked"):
                        for lid in pack.get("listener_ids") or []:
                            if lid in self._listeners and lid not in candidate_ids:
                                candidate_ids.append(lid)
            ordered: list[tuple[int, str, Callable[..., ResultListener]]] = []
            for lid in candidate_ids:
                meta = self._listener_meta.get(lid) or {}
                if not meta.get("auto_attach", True):
                    continue
                ordered.append((int(meta.get("order", 100)), lid, self._listeners[lid]))
        ordered.sort(key=lambda x: (x[0], x[1]))
        out: list[ResultListener] = []
        for _, lid, factory in ordered:
            try:
                out.append(_call_with_filtered_kwargs(factory, kwargs))
            except Exception as exc:
                with self._lock:
                    self._load_errors.append({"source": f"listener:{lid}", "error": str(exc)})
        return out

    def list_cli_hooks(self) -> list[str]:
        with self._lock:
            return list(self._cli_hooks.keys())

    def list_router_hooks(self) -> list[str]:
        with self._lock:
            return list(self._router_hooks.keys())

    def record_load_error(self, source: str, error: str) -> None:
        with self._lock:
            self._load_errors.append({"source": str(source), "error": str(error)})

    def list_load_errors(self) -> list[dict[str, str]]:
        with self._lock:
            return list(self._load_errors)

    def fork(self) -> PluginRegistry:
        """浅克隆当前注册表，用于按项目隔离加载 scripts/*.py 而不污染全局注册表。"""
        cloned = PluginRegistry()
        with self._lock:
            cloned._steps = dict(self._steps)
            cloned._resources = dict(self._resources)
            cloned._importers = dict(self._importers)
            cloned._listeners = dict(self._listeners)
            cloned._listener_meta = {k: dict(v) for k, v in self._listener_meta.items()}
            cloned._cli_hooks = dict(self._cli_hooks)
            cloned._router_hooks = dict(self._router_hooks)
            cloned._port_labels = dict(self._port_labels)
            cloned._port_specs = {k: dict(v) for k, v in self._port_specs.items()}
            cloned._prompt_types = {k: dict(v) for k, v in self._prompt_types.items()}
            cloned._project_tree_hooks = {k: dict(v) for k, v in self._project_tree_hooks.items()}
            cloned._watch_dir_hooks = {k: dict(v) for k, v in self._watch_dir_hooks.items()}
            cloned._skills = {k: dict(v) for k, v in self._skills.items()}
            cloned._mcp_tools = {k: dict(v) for k, v in self._mcp_tools.items()}
            cloned._packs = {
                pid: {
                    **meta,
                    "step_prefixes": list(meta.get("step_prefixes") or []),
                    "resource_types": list(meta.get("resource_types") or []),
                    "importer_ids": list(meta.get("importer_ids") or []),
                    "listener_ids": list(meta.get("listener_ids") or []),
                    "cli_hook_ids": list(meta.get("cli_hook_ids") or []),
                    "router_hook_ids": list(meta.get("router_hook_ids") or []),
                    "skill_ids": list(meta.get("skill_ids") or []),
                    "mcp_tool_ids": list(meta.get("mcp_tool_ids") or []),
                }
                for pid, meta in self._packs.items()
            }
            cloned._loaded_packages = set(self._loaded_packages)
            cloned._loaded_ep_groups = set(self._loaded_ep_groups)
            cloned._load_errors = [dict(e) for e in self._load_errors]
        return cloned

    def describe_all(self) -> dict[str, Any]:
        """返回全部插件元数据（供 Web UI 动态渲染积木栏与 MCP Server 发现）。"""
        with self._lock:
            return {
                "steps": [s.describe() for s in self._steps.values()],
                "resources": [
                    {
                        "resource_type": rtype,
                        "display_name": cls.display_name or rtype,
                        "description": cls.description,
                        "exclusive": bool(getattr(cls, "exclusive", False)),
                        "config_schema": cls.config_schema,
                    }
                    for rtype, cls in self._resources.items()
                ],
                "importers": [
                    {
                        "importer_id": imp.importer_id,
                        "display_name": imp.display_name or imp.importer_id,
                        "extensions": list(imp.extensions),
                    }
                    for imp in self._importers.values()
                ],
                "listeners": list(self._listeners.keys()),
                "cli_hooks": list(self._cli_hooks.keys()),
                "router_hooks": list(self._router_hooks.keys()),
                "skills": self.list_skills(),
                "mcp_tools": self.list_mcp_tools(),
                "packs": self.list_packs(),
                "load_errors": list(self._load_errors),
            }

    def _invoke_register(
        self,
        source_id: str,
        register_fn: Callable[[PluginRegistry], None],
        pack_meta: dict[str, Any] | None = None,
    ) -> None:
        prev_steps = set(self._steps.keys())
        prev_res = set(self._resources.keys())
        prev_imp = set(self._importers.keys())
        prev_lis = set(self._listeners.keys())
        prev_cli = set(self._cli_hooks.keys())
        prev_rtr = set(self._router_hooks.keys())
        prev_sk = set(self._skills.keys())
        prev_mcp = set(self._mcp_tools.keys())
        prev_packs = set(self._packs.keys())
        register_fn(self)
        eff_pack_id = str((pack_meta or {}).get("id") or source_id).strip() or source_id
        auto_sk = self._discover_module_skills(register_fn, eff_pack_id)
        new_steps = [a for a in self._steps.keys() if a not in prev_steps]
        new_res = [r for r in self._resources.keys() if r not in prev_res]
        new_imp = [i for i in self._importers.keys() if i not in prev_imp]
        new_lis = [l for l in self._listeners.keys() if l not in prev_lis]
        new_cli = [c for c in self._cli_hooks.keys() if c not in prev_cli]
        new_rtr = [rt for rt in self._router_hooks.keys() if rt not in prev_rtr]
        new_sk = list(dict.fromkeys([k for k in self._skills.keys() if k not in prev_sk] + auto_sk))
        new_mcp = [k for k in self._mcp_tools.keys() if k not in prev_mcp]
        with self._lock:
            for sk_id in new_sk:
                if sk_id in self._skills and not self._skills[sk_id].get("pack_id"):
                    self._skills[sk_id]["pack_id"] = eff_pack_id
            for mt_id in new_mcp:
                if mt_id in self._mcp_tools and not self._mcp_tools[mt_id].get("pack_id"):
                    self._mcp_tools[mt_id]["pack_id"] = eff_pack_id
        if not (new_steps or new_res or new_imp or new_lis or new_cli or new_rtr or new_sk or new_mcp or pack_meta):
            return
        prefixes = sorted({f"{a.split('.', 1)[0]}." for a in new_steps if "." in a})
        # 若 register_fn 已显式调用 register_pack，仅补齐自动探测出的增量前缀/资源等
        if set(self._packs.keys()) != prev_packs and not pack_meta:
            return
        base_meta: dict[str, Any] = dict(pack_meta or {})
        pid = str(base_meta.get("id") or source_id).strip() or source_id
        if not base_meta.get("name"):
            first_group = ""
            if new_steps:
                first_group = str(getattr(self._steps[new_steps[0]], "group", "") or "").strip()
            base_meta["name"] = first_group or pid
        base_meta["id"] = pid
        base_meta["step_prefixes"] = list(dict.fromkeys(list(base_meta.get("step_prefixes") or []) + prefixes))
        base_meta["resource_types"] = list(dict.fromkeys(list(base_meta.get("resource_types") or []) + new_res))
        base_meta["importer_ids"] = list(dict.fromkeys(list(base_meta.get("importer_ids") or []) + new_imp))
        base_meta["listener_ids"] = list(dict.fromkeys(list(base_meta.get("listener_ids") or []) + new_lis))
        base_meta["cli_hook_ids"] = list(dict.fromkeys(list(base_meta.get("cli_hook_ids") or []) + new_cli))
        base_meta["router_hook_ids"] = list(dict.fromkeys(list(base_meta.get("router_hook_ids") or []) + new_rtr))
        base_meta["skill_ids"] = list(dict.fromkeys(list(base_meta.get("skill_ids") or []) + new_sk))
        base_meta["mcp_tool_ids"] = list(dict.fromkeys(list(base_meta.get("mcp_tool_ids") or []) + new_mcp))
        self.register_pack(base_meta)

    # ---- 自动发现 ----
    def discover_package(self, package_name: str = "wirek.plugins") -> None:
        with self._lock:
            if package_name in self._loaded_packages:
                return
            try:
                pkg = importlib.import_module(package_name)
            except Exception as exc:
                self._load_errors.append({"source": package_name, "error": str(exc)})
                return
            pkg_path = getattr(pkg, "__path__", None)
            if pkg_path:
                for mod_info in sorted(pkgutil.iter_modules(pkg_path), key=lambda m: m.name):
                    sub_name = f"{package_name}.{mod_info.name}"
                    try:
                        sub = importlib.import_module(sub_name)
                        register_fn = getattr(sub, "register", None)
                        if callable(register_fn):
                            self._invoke_register(mod_info.name, register_fn, getattr(sub, "PACK_META", None))
                    except Exception as exc:
                        self._load_errors.append({"source": sub_name, "error": str(exc)})
            self._loaded_packages.add(package_name)

    def discover_entry_points(self, group: str = "wirek.plugins") -> None:
        with self._lock:
            if group in self._loaded_ep_groups:
                return
            try:
                eps = importlib.metadata.entry_points(group=group)
            except Exception as exc:
                self._load_errors.append({"source": f"entry_points:{group}", "error": str(exc)})
                return
            for ep in eps:
                try:
                    ep_root = str(getattr(ep, "value", "") or "").split(":", 1)[0].split(".", 1)[0].strip()
                    if ep_root and ep_root != "wirek":
                        self._ep_module_roots.add(ep_root)
                    register_fn = ep.load()
                    if callable(register_fn):
                        fn_root = str(getattr(register_fn, "__module__", "") or "").split(".", 1)[0].strip()
                        if fn_root and fn_root != "wirek":
                            self._ep_module_roots.add(fn_root)
                        mod = importlib.import_module(register_fn.__module__)
                        pack_meta = getattr(mod, "PACK_META", None)
                        if pack_meta is None and "." in register_fn.__module__:
                            top_mod = importlib.import_module(register_fn.__module__.rsplit(".", 1)[0])
                            pack_meta = getattr(top_mod, "PACK_META", None)
                        self._invoke_register(ep.name, register_fn, pack_meta)
                except Exception as exc:
                    self._load_errors.append({"source": f"ep:{ep.name}", "error": str(exc)})
            self._loaded_ep_groups.add(group)


    def discover_directory(self, directory: str | Path) -> None:
        """从任意本地外部目录动态加载插件包（含 __init__.py 的子目录、单文件 .py，或目录本身即为插件包）。"""
        p = Path(directory).expanduser()
        if not p.is_dir():
            self._load_errors.append({"source": str(p), "error": f"外部插件目录不存在: {p}"})
            return

        def _load_file(mod_key: str, py_file: Path, pack_id_hint: str) -> None:
            try:
                spec = importlib.util.spec_from_file_location(mod_key, str(py_file))
                if spec is None or spec.loader is None:
                    raise ImportError(f"无法加载插件模块: {py_file}")
                mod = importlib.util.module_from_spec(spec)
                sys.modules[mod_key] = mod
                spec.loader.exec_module(mod)
                register_fn = getattr(mod, "register", None)
                if callable(register_fn):
                    self._invoke_register(
                        pack_id_hint,
                        register_fn,
                        getattr(mod, "PACK_META", None) or getattr(mod, "PLUGIN_PACK", None),
                    )
            except Exception as exc:
                self._load_errors.append({"source": str(py_file), "error": str(exc)})

        with self._lock:
            resolved = str(p.resolve())
            if resolved in self._loaded_packages:
                return
            self._loaded_packages.add(resolved)

            # 情况 1：该目录本身就是一个插件包
            if (p / "__init__.py").is_file():
                mod_key = f"_wirek_ext_plugin_{abs(hash(resolved)) & 0xFFFFFF:x}_{p.name}"
                _load_file(mod_key, p / "__init__.py", p.name)
                return

            # 情况 2：该目录包含多个插件包目录或单文件 .py 插件
            for child in sorted(p.iterdir(), key=lambda x: x.name):
                if child.name.startswith("_") or child.name.startswith("."):
                    continue
                if child.is_dir() and (child / "__init__.py").is_file():
                    mod_key = f"_wirek_ext_plugin_{abs(hash(str(child.resolve()))) & 0xFFFFFF:x}_{child.name}"
                    _load_file(mod_key, child / "__init__.py", child.name)
                elif child.is_file() and child.suffix == ".py":
                    mod_key = f"_wirek_ext_plugin_{abs(hash(str(child.resolve()))) & 0xFFFFFF:x}_{child.stem}"
                    _load_file(mod_key, child, child.stem)


_DEFAULT_REGISTRY: PluginRegistry | None = None
_DEFAULT_LOCK = threading.RLock()


def _studio_config_path(root_dir: Path | None = None) -> Path:
    from .utils import default_root_dir
    base = Path(root_dir) if root_dir is not None else default_root_dir()
    return base / "studio_config.json"


def load_plugin_dirs(root_dir: Path | None = None) -> list[str]:
    """读取用户配置的外部插件目录列表（studio_config.json + 环境变量 SCPTEST_PLUGIN_DIRS）。"""
    dirs: list[str] = []
    cfg_path = _studio_config_path(root_dir)
    if cfg_path.is_file():
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("plugin_dirs"), list):
                for item in data["plugin_dirs"]:
                    s = str(item or "").strip()
                    if s and s not in dirs:
                        dirs.append(s)
        except Exception:
            pass
    env_raw = os.environ.get("SCPTEST_PLUGIN_DIRS", "").strip()
    if env_raw:
        for seg in env_raw.split(os.pathsep):
            s = seg.strip()
            if s and s not in dirs:
                dirs.append(s)
    return dirs


def save_plugin_dirs(dirs: list[str], root_dir: Path | None = None) -> list[str]:
    """持久化外部插件目录列表到 studio_config.json。"""
    cleaned: list[str] = []
    for item in dirs:
        s = str(item or "").strip()
        if s and s not in cleaned:
            cleaned.append(s)
    cfg_path = _studio_config_path(root_dir)
    data: dict[str, Any] = {}
    if cfg_path.is_file():
        try:
            loaded = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    data["plugin_dirs"] = cleaned
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return cleaned


def _discover_all(reg: PluginRegistry, root_dir: Path | None = None) -> None:
    reg.discover_package("wirek.plugins")
    reg.discover_entry_points("wirek.plugins")
    for d in load_plugin_dirs(root_dir):
        reg.discover_directory(d)


def get_default_registry(auto_discover: bool = True, root_dir: Path | None = None) -> PluginRegistry:
    global _DEFAULT_REGISTRY
    with _DEFAULT_LOCK:
        if _DEFAULT_REGISTRY is None:
            _DEFAULT_REGISTRY = PluginRegistry()
        if auto_discover:
            _discover_all(_DEFAULT_REGISTRY, root_dir=root_dir)
        return _DEFAULT_REGISTRY


def reload_default_registry(root_dir: Path | None = None) -> PluginRegistry:
    """热重载全部内置插件、entry_points 与外部目录插件（立即生效，无需重启服务）。"""
    global _DEFAULT_REGISTRY
    with _DEFAULT_LOCK:
        # 收集所有外部 entry_points 插件的顶层包名（如 wirek_plugin_scp）
        ep_roots: set[str] = set()
        if _DEFAULT_REGISTRY is not None:
            ep_roots.update(getattr(_DEFAULT_REGISTRY, "_ep_module_roots", set()))
        try:
            for ep in importlib.metadata.entry_points(group="wirek.plugins"):
                root_pkg = str(getattr(ep, "value", "") or "").split(":", 1)[0].split(".", 1)[0].strip()
                if root_pkg and root_pkg != "wirek":
                    ep_roots.add(root_pkg)
        except Exception:
            pass

        # 清理外部目录插件与外部 entry_points 插件的模块缓存，确保重新从磁盘导入最新版本
        for mod_name in list(sys.modules.keys()):
            if mod_name.startswith("_wirek_ext_plugin_"):
                sys.modules.pop(mod_name, None)
                continue
            for root_pkg in ep_roots:
                if mod_name == root_pkg or mod_name.startswith(f"{root_pkg}."):
                    sys.modules.pop(mod_name, None)
                    break

        # 重新加载已导入的内置插件子模块（跳过 core 与 reporters/ui 等有状态模块时容错）
        for mod_name in sorted(list(sys.modules.keys())):
            if mod_name.startswith("wirek.plugins.") and sys.modules.get(mod_name) is not None:
                try:
                    importlib.reload(sys.modules[mod_name])
                except Exception:
                    pass
        importlib.invalidate_caches()
        _DEFAULT_REGISTRY = PluginRegistry()
        _discover_all(_DEFAULT_REGISTRY, root_dir=root_dir)
        return _DEFAULT_REGISTRY
