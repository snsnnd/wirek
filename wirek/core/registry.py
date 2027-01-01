# -*- coding: utf-8 -*-
"""
插件注册中心（PluginRegistry）
组合两个职责清晰的组件，不保留任何冗余转发胶水：
  1. RuntimeRegistry（继承）：运行期最小注册表（steps / resources / step_middlewares / var_reducers）
  2. StudioCatalog（组合 self.catalog）：Studio / UI / CLI / Router / MCP / Skill / Pack / Importer / Listener 元数据目录

并负责三类插件自动发现（内置包、Python entry_points、外部插件目录）与热重载。
运行期能力直接调 registry.xxx；宿主/UI/文档元数据显式调 registry.catalog.xxx。
"""
from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import json
import os
import pkgutil
import sys
import threading
from pathlib import Path
from typing import Any, Callable

from .runtime_registry import RuntimeRegistry
from ..adapters.studio_catalog import StudioCatalog, _call_with_filtered_kwargs


class PluginRegistry(RuntimeRegistry):
    """完整插件注册中心 = RuntimeRegistry（运行期最小注册表）+ self.catalog（StudioCatalog）+ 自动发现。"""

    def __init__(self) -> None:
        super().__init__()
        self.catalog = StudioCatalog(lock=self._lock)
        self._loaded_packages: set[str] = set()
        self._loaded_ep_groups: set[str] = set()
        self._ep_module_roots: set[str] = set()

    def runtime_view(self) -> RuntimeRegistry:
        """导出仅含运行期 4 张表的轻量 RuntimeRegistry 快照，适合嵌入式/无头执行场景。"""
        return RuntimeRegistry.fork(self)

    def describe_all(self) -> dict[str, Any]:
        """汇总运行期插件与 Studio 目录元数据（供 Web UI 与 MCP Server 发现）。"""
        return self.catalog.describe_all(self)

    def fork(self) -> PluginRegistry:
        """浅克隆当前完整注册表（运行期表 + Studio 目录），用于按项目隔离加载脚本插件。"""
        cloned = PluginRegistry()
        with self._lock:
            cloned._steps = dict(self._steps)
            cloned._step_middlewares = dict(self._step_middlewares)
            cloned._var_reducers = dict(self._var_reducers)
            cloned._resources = dict(self._resources)
            cloned._step_conflicts = [dict(c) for c in self._step_conflicts]
            cloned.catalog = self.catalog.fork(lock=cloned._lock)
            cloned._loaded_packages = set(self._loaded_packages)
            cloned._loaded_ep_groups = set(self._loaded_ep_groups)
            cloned._ep_module_roots = set(self._ep_module_roots)
        return cloned

    # ---- 插件自动发现与增量 Pack 归属 ----
    def _invoke_register(
        self,
        source_id: str,
        register_fn: Callable[[PluginRegistry], None],
        pack_meta: dict[str, Any] | None = None,
    ) -> None:
        cat = self.catalog
        prev_steps = set(self._steps.keys())
        prev_res = set(self._resources.keys())
        prev_imp = set(cat._importers.keys())
        prev_lis = set(cat._listeners.keys())
        prev_cli = set(cat._cli_hooks.keys())
        prev_rtr = set(cat._router_hooks.keys())
        prev_sk = set(cat._skills.keys())
        prev_mcp = set(cat._mcp_tools.keys())
        prev_packs = set(cat._packs.keys())

        register_fn(self)

        eff_pack_id = str((pack_meta or {}).get("id") or source_id).strip() or source_id
        auto_sk = cat.discover_module_skills(register_fn, eff_pack_id)
        new_steps = [a for a in self._steps.keys() if a not in prev_steps]
        new_res = [r for r in self._resources.keys() if r not in prev_res]
        new_imp = [i for i in cat._importers.keys() if i not in prev_imp]
        new_lis = [l for l in cat._listeners.keys() if l not in prev_lis]
        new_cli = [c for c in cat._cli_hooks.keys() if c not in prev_cli]
        new_rtr = [rt for rt in cat._router_hooks.keys() if rt not in prev_rtr]
        new_sk = list(dict.fromkeys([k for k in cat._skills.keys() if k not in prev_sk] + auto_sk))
        new_mcp = [k for k in cat._mcp_tools.keys() if k not in prev_mcp]

        with self._lock:
            for sk_id in new_sk:
                if sk_id in cat._skills and not cat._skills[sk_id].get("pack_id"):
                    cat._skills[sk_id]["pack_id"] = eff_pack_id
            for mt_id in new_mcp:
                if mt_id in cat._mcp_tools and not cat._mcp_tools[mt_id].get("pack_id"):
                    cat._mcp_tools[mt_id]["pack_id"] = eff_pack_id

        if not (new_steps or new_res or new_imp or new_lis or new_cli or new_rtr or new_sk or new_mcp or pack_meta):
            return
        prefixes = sorted({f"{a.split('.', 1)[0]}." for a in new_steps if "." in a})
        if set(cat._packs.keys()) != prev_packs and not pack_meta:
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
        cat.register_pack(base_meta)

    def discover_package(self, package_name: str = "wirek.plugins") -> None:
        with self._lock:
            if package_name in self._loaded_packages:
                return
            try:
                pkg = importlib.import_module(package_name)
            except Exception as exc:
                self.catalog.record_load_error(package_name, str(exc))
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
                        self.catalog.record_load_error(sub_name, str(exc))
            self._loaded_packages.add(package_name)

    def discover_entry_points(self, group: str = "wirek.plugins") -> None:
        with self._lock:
            if group in self._loaded_ep_groups:
                return
            try:
                eps = importlib.metadata.entry_points(group=group)
            except Exception as exc:
                self.catalog.record_load_error(f"entry_points:{group}", str(exc))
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
                    self.catalog.record_load_error(f"ep:{ep.name}", str(exc))
            self._loaded_ep_groups.add(group)

    def discover_directory(self, directory: str | Path) -> None:
        """从任意本地外部目录动态加载插件包（含 __init__.py 的子目录、单文件 .py，或目录本身即为插件包）。"""
        p = Path(directory).expanduser()
        if not p.is_dir():
            self.catalog.record_load_error(str(p), f"外部插件目录不存在: {p}")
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
                self.catalog.record_load_error(str(py_file), str(exc))

        with self._lock:
            resolved = str(p.resolve())
            if resolved in self._loaded_packages:
                return
            self._loaded_packages.add(resolved)

            if (p / "__init__.py").is_file():
                mod_key = f"_wirek_ext_plugin_{abs(hash(resolved)) & 0xFFFFFF:x}_{p.name}"
                _load_file(mod_key, p / "__init__.py", p.name)
                return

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

        for mod_name in list(sys.modules.keys()):
            if mod_name.startswith("_wirek_ext_plugin_"):
                sys.modules.pop(mod_name, None)
                continue
            for root_pkg in ep_roots:
                if mod_name == root_pkg or mod_name.startswith(f"{root_pkg}."):
                    sys.modules.pop(mod_name, None)
                    break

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


__all__ = [
    "PluginRegistry",
    "RuntimeRegistry",
    "StudioCatalog",
    "_call_with_filtered_kwargs",
    "load_plugin_dirs",
    "save_plugin_dirs",
    "get_default_registry",
    "reload_default_registry",
]
