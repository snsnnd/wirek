# -*- coding: utf-8 -*-
"""
Studio / 宿主扩展元数据目录（StudioCatalog）
集中管理与“运行期执行图”无关的宿主装配、UI 展示与文档元数据：
  - ImporterPlugin     （导入器）
  - ResultListener     （监听器工厂）
  - CLI / Router Hooks （CLI 子命令与 FastAPI 路由挂载）
  - Port Specs/Labels  （画布端口样式与文案）
  - View / Prompt Type （自定义输出视图与人工弹窗类型）
  - ProjectTree/Watch  （项目树与文件监听扩展）
  - Skills / MCP Tools （Agent 技能文档与 MCP 工具声明）
  - Packs / LoadErrors （插件包分组与加载错误日志）
"""
from __future__ import annotations

import inspect
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from ..core.contracts import ImporterPlugin, ResultListener
from ..core.runtime_registry import RuntimeRegistry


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


class StudioCatalog:
    """Studio / Web / CLI / MCP 宿主扩展与文档元数据目录。"""

    def __init__(self, lock: threading.RLock | None = None) -> None:
        self._lock = lock if lock is not None else threading.RLock()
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
        self._load_errors: list[dict[str, str]] = []

    # ---- Importers ----
    def register_importer(self, importer: ImporterPlugin) -> None:
        if not importer.importer_id:
            raise ValueError(f"ImporterPlugin 缺少 importer_id: {importer}")
        with self._lock:
            self._importers[importer.importer_id] = importer

    def get_importer(self, importer_id: str) -> ImporterPlugin:
        with self._lock:
            if importer_id not in self._importers:
                raise KeyError(f"未注册的导入器插件: {importer_id}")
            return self._importers[importer_id]

    def detect_importer(self, filename: str, raw: bytes) -> ImporterPlugin | None:
        lower = filename.lower()
        with self._lock:
            importers = list(self._importers.values())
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

    # ---- Listeners ----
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

    # ---- CLI & Web Router Hooks ----
    def register_cli_hook(
        self,
        hook_id: str,
        registrar: Callable[[Any, dict[str, Any]], None],
    ) -> None:
        if not hook_id:
            raise ValueError("register_cli_hook 缺少 hook_id")
        with self._lock:
            self._cli_hooks[hook_id] = registrar

    def list_cli_hooks(self) -> list[str]:
        with self._lock:
            return list(self._cli_hooks.keys())

    def mount_cli(self, subparsers: Any, cli_ctx: dict[str, Any]) -> None:
        with self._lock:
            hooks = list(self._cli_hooks.items())
        for hook_id, registrar in hooks:
            try:
                registrar(subparsers, cli_ctx)
            except Exception as exc:
                with self._lock:
                    self._load_errors.append({"source": f"cli_hook:{hook_id}", "error": str(exc)})

    def register_router_hook(
        self,
        router_id: str,
        factory: Callable[[dict[str, Any]], Any],
    ) -> None:
        if not router_id:
            raise ValueError("register_router_hook 缺少 router_id")
        with self._lock:
            self._router_hooks[router_id] = factory

    def list_router_hooks(self) -> list[str]:
        with self._lock:
            return list(self._router_hooks.keys())

    def mount_routers(self, app: Any, api_ctx: dict[str, Any]) -> None:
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

    # ---- Studio UI Metadata (Ports / Views / Prompts / ProjectTree / Watch) ----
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

    # ---- Skills & MCP Tools ----
    @staticmethod
    def _parse_skill_frontmatter(raw: str) -> tuple[str, str]:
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

    def discover_module_skills(self, register_fn: Callable[..., Any], pack_id: str) -> list[str]:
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

    def register_mcp_tool(
        self,
        name: str,
        description: str,
        input_schema: dict[str, Any],
        handler: Callable[[dict[str, Any], dict[str, Any]], Any],
        *,
        pack_id: str = "",
    ) -> None:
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

    # ---- Packs & Load Errors ----
    def register_pack(self, meta: dict[str, Any]) -> None:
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
                for k in (
                    "step_prefixes",
                    "resource_types",
                    "importer_ids",
                    "listener_ids",
                    "cli_hook_ids",
                    "router_hook_ids",
                    "skill_ids",
                    "mcp_tool_ids",
                ):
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

    def record_load_error(self, source: str, error: str) -> None:
        with self._lock:
            self._load_errors.append({"source": str(source), "error": str(error)})

    def list_load_errors(self) -> list[dict[str, str]]:
        with self._lock:
            return list(self._load_errors)

    def describe_all(self, runtime: RuntimeRegistry) -> dict[str, Any]:
        """汇总运行期插件与 Studio 宿主目录元数据（供 Web UI 动态渲染积木栏与 MCP Server 发现）。"""
        with self._lock:
            return {
                "steps": runtime.list_steps(),
                "resources": runtime.list_resources(),
                "importers": self.list_importers(),
                "listeners": list(self._listeners.keys()),
                "cli_hooks": list(self._cli_hooks.keys()),
                "router_hooks": list(self._router_hooks.keys()),
                "skills": self.list_skills(),
                "mcp_tools": self.list_mcp_tools(),
                "packs": self.list_packs(),
                "load_errors": list(self._load_errors),
            }

    def fork(self, lock: threading.RLock | None = None) -> StudioCatalog:
        cloned = StudioCatalog(lock=lock)
        with self._lock:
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
            cloned._load_errors = [dict(e) for e in self._load_errors]
        return cloned
