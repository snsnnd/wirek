# -*- coding: utf-8 -*-
"""
多项目管理与环境 CRUD（直接以 projects/<project_id>/ 为唯一真源）：
  projects/<project_id>/
  ├── project.yaml        # 名称、描述、default_env、enabled_plugins
  ├── environments/       # 项目专属环境配置（*.local.yaml gitignore）
  ├── flows/              # 项目专属流程
  ├── interfaces/         # 项目专属接口库（OpenAPI / 通用协议配置集）
  └── runs/               # 项目专属运行记录与复现包
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from ...core.context import _VAR_RE
from ...core.storage import _safe_child

_SECRET_KEY_RE = re.compile(r"(password|passwd|secret|token|api[_-]?key|authorization|cookie|private[_-]?key)", re.I)


def get_plugin_packs() -> list[dict[str, Any]]:
    """动态从 PluginRegistry 获取全部已发现插件包元数据（零硬编码表）。"""
    from ...core.registry import get_default_registry
    return get_default_registry().catalog.list_packs()


def _locked_pack_ids(packs: list[dict[str, Any]]) -> frozenset[str]:
    return frozenset(p["id"] for p in packs if p.get("locked"))


def _normalize_id(project_id: str) -> str:
    pid = str(project_id or "").strip()
    if not pid or pid in (".", "..") or "/" in pid or "\\" in pid or "\x00" in pid:
        raise ValueError(f"非法项目 ID: {project_id!r}")
    if not re.fullmatch(r"[0-9A-Za-z._\-]+", pid):
        raise ValueError(f"项目 ID 仅支持字母、数字、点、横线与下划线: {project_id!r}")
    return pid


def _normalize_env_name(env_name: str) -> str:
    name = str(env_name or "").strip()
    if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
        raise ValueError(f"非法环境配置名: {env_name!r}")
    return name


def projects_root(root_dir: Path) -> Path:
    return Path(root_dir) / "projects"


def project_dir(root_dir: Path, project_id: str) -> Path:
    pid = _normalize_id(project_id)
    return _safe_child(projects_root(root_dir), pid)


def project_subdir(root_dir: Path, project_id: str, kind: str) -> Path:
    return _safe_child(project_dir(root_dir, project_id), kind)


def _ensure_subdirs(pdir: Path) -> None:
    for sub in ("environments", "flows", "interfaces", "runs", "scripts"):
        (pdir / sub).mkdir(parents=True, exist_ok=True)


def normalize_enabled_plugins(plugins: list[str] | None, packs: list[dict[str, Any]] | None = None) -> list[str]:
    eff_packs = packs if packs is not None else get_plugin_packs()
    all_ids = [p["id"] for p in eff_packs]
    locked = _locked_pack_ids(eff_packs)
    if plugins is None:
        return list(all_ids)
    chosen = {str(x).strip() for x in plugins if str(x).strip()}
    ordered: list[str] = []
    for pid in all_ids:
        if pid in locked or pid in chosen:
            ordered.append(pid)
    # 保留用户配置中尚未加载的外部插件 ID，避免卸载/临时缺失时被静默抹掉
    for pid in plugins:
        sp = str(pid).strip()
        if sp and sp not in ordered:
            ordered.append(sp)
    return ordered


def _count_files(path: Path, exts: tuple[str, ...], recursive: bool = False) -> int:
    if not path.is_dir():
        return 0
    it = path.rglob("*") if recursive else path.iterdir()
    return sum(1 for p in it if p.is_file() and p.suffix.lower() in exts)


def _count_runs(path: Path) -> int:
    if not path.is_dir():
        return 0
    return sum(1 for p in path.iterdir() if p.is_dir() and (p / "manifest.json").is_file())


def _count_scripts(path: Path) -> int:
    from ...plugins.logic.polyglot import SUPPORTED_SCRIPT_EXTS

    if not path.is_dir():
        return 0
    cnt = 0
    for p in path.rglob("*"):
        if not p.is_file() or p.suffix.lower() not in SUPPORTED_SCRIPT_EXTS:
            continue
        rel_parts = p.relative_to(path).parts
        if any(part.startswith("_") or part.startswith(".") or part == "__pycache__" for part in rel_parts):
            continue
        cnt += 1
    return cnt


def build_project_registry(
    root_dir: Path,
    project_id: str,
    base_registry: Any | None = None,
) -> Any:
    """构建项目隔离的 PluginRegistry：若项目存在 scripts/*.py 则 fork 基础注册表并自动加载 @action。"""
    from ...core.registry import get_default_registry

    base = base_registry if base_registry is not None else get_default_registry()
    pid = str(project_id or "").strip()
    if not pid:
        return base
    try:
        sdir = project_subdir(root_dir, pid, "scripts")
    except ValueError:
        return base
    if _count_scripts(sdir) == 0:
        return base
    reg = base.fork()
    try:
        from ...plugins.logic.decorator import load_project_scripts
    except Exception as exc:
        reg.catalog.record_load_error("project_scripts", f"{type(exc).__name__}: {exc}")
        return reg
    load_project_scripts(sdir, reg)
    return reg


def list_projects(root_dir: Path) -> list[dict[str, Any]]:
    pr = projects_root(root_dir)
    if not pr.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for d in sorted(pr.iterdir()):
        if not d.is_dir():
            continue
        meta_file = d / "project.yaml"
        if not meta_file.is_file():
            continue
        try:
            data = yaml.safe_load(meta_file.read_text(encoding="utf-8-sig")) or {}
        except Exception:
            data = {}
        pid = d.name
        if_dir = d / "interfaces"
        cfg_dir = if_dir / "configs"
        if_count = _count_files(if_dir, (".json", ".yaml", ".yml")) + _count_files(cfg_dir, (".yaml", ".yml"))
        items.append({
            "id": pid,
            "name": str(data.get("name") or pid),
            "description": str(data.get("description") or ""),
            "default_env": str(data.get("default_env") or ""),
            "enabled_plugins": normalize_enabled_plugins(data.get("enabled_plugins")),
            "flow_count": _count_files(d / "flows", (".yaml", ".yml"), recursive=True),
            "env_count": _count_files(d / "environments", (".yaml", ".yml", ".json")),
            "interface_count": if_count,
            "run_count": _count_runs(d / "runs"),
            "script_count": _count_scripts(d / "scripts"),
            "updated_at": str(data.get("updated_at") or ""),
        })
    return items


def load_project(root_dir: Path, project_id: str) -> dict[str, Any]:
    pdir = project_dir(root_dir, project_id)
    meta_file = pdir / "project.yaml"
    if not meta_file.is_file():
        raise FileNotFoundError(f"项目不存在: {project_id}")
    data = yaml.safe_load(meta_file.read_text(encoding="utf-8-sig")) or {}
    return {
        "id": pdir.name,
        "name": str(data.get("name") or pdir.name),
        "description": str(data.get("description") or ""),
        "default_env": str(data.get("default_env") or ""),
        "enabled_plugins": normalize_enabled_plugins(data.get("enabled_plugins")),
        "category_order": [str(x).strip() for x in (data.get("category_order") or []) if str(x).strip()],
        "category_rules": [r for r in (data.get("category_rules") or []) if isinstance(r, dict)],
        "updated_at": str(data.get("updated_at") or ""),
    }


def save_project(root_dir: Path, data: dict[str, Any]) -> dict[str, Any]:
    pid = _normalize_id(str(data.get("id") or ""))
    pdir = project_dir(root_dir, pid)
    _ensure_subdirs(pdir)
    meta_file = pdir / "project.yaml"
    old: dict[str, Any] = {}
    if meta_file.is_file():
        try:
            old = yaml.safe_load(meta_file.read_text(encoding="utf-8-sig")) or {}
        except Exception:
            old = {}
    if "category_order" in data:
        cat_order = [str(x).strip() for x in (data.get("category_order") or []) if str(x).strip()]
    else:
        cat_order = [str(x).strip() for x in (old.get("category_order") or []) if str(x).strip()]
    if "category_rules" in data:
        cat_rules = [r for r in (data.get("category_rules") or []) if isinstance(r, dict)]
    else:
        cat_rules = [r for r in (old.get("category_rules") or []) if isinstance(r, dict)]
    payload: dict[str, Any] = {
        "id": pid,
        "name": str(data.get("name") or pid).strip() or pid,
        "description": str(data.get("description") or "").strip(),
        "default_env": str(data.get("default_env") or "").strip(),
        "enabled_plugins": normalize_enabled_plugins(data.get("enabled_plugins")),
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    if cat_order:
        payload["category_order"] = cat_order
    if cat_rules:
        payload["category_rules"] = cat_rules
    meta_file.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return payload


def delete_project(root_dir: Path, project_id: str) -> bool:
    existing = list_projects(root_dir)
    if len(existing) <= 1:
        raise ValueError("至少需要保留一个项目")
    pdir = project_dir(root_dir, project_id)
    if not pdir.is_dir():
        return False
    shutil.rmtree(pdir)
    return True


_NON_SECRET_TOKEN_COUNT_RE = re.compile(r"(?:_tokens|_token_limit|_token_budget|_token_count)$", re.IGNORECASE)



def pack_for_action(action: str, packs: list[dict[str, Any]] | None = None) -> str:
    act = str(action or "")
    for p in (packs if packs is not None else get_plugin_packs()):
        if any(act.startswith(pref) for pref in p.get("step_prefixes") or ()):
            return p["id"]
    return "control"


def pack_for_resource(resource_type: str, packs: list[dict[str, Any]] | None = None) -> str:
    rt = str(resource_type or "")
    for p in (packs if packs is not None else get_plugin_packs()):
        if rt in (p.get("resource_types") or ()):
            return p["id"]
    return "control"


def pack_for_importer(importer_id: str, packs: list[dict[str, Any]] | None = None) -> str:
    iid = str(importer_id or "")
    for p in (packs if packs is not None else get_plugin_packs()):
        if iid in (p.get("importer_ids") or ()):
            return p["id"]
    return "control"


def pack_for_listener(listener_id: str, packs: list[dict[str, Any]] | None = None) -> str:
    lid = str(listener_id or "")
    for p in (packs if packs is not None else get_plugin_packs()):
        if lid in (p.get("listener_ids") or ()):
            return p["id"]
    return "reporters"


def annotate_plugins_meta(desc: dict[str, Any], enabled_plugins: list[str] | None = None) -> dict[str, Any]:
    eff_packs = list(desc.get("packs")) if desc.get("packs") is not None else get_plugin_packs()
    en = set(normalize_enabled_plugins(enabled_plugins, packs=eff_packs))
    raw_steps = desc.get("steps") or []
    raw_resources = desc.get("resources") or []
    raw_importers = desc.get("importers") or []
    active_packs = set()
    for s in raw_steps:
        active_packs.add(pack_for_action(s.get("action", ""), eff_packs))
    for r in raw_resources:
        active_packs.add(pack_for_resource(r.get("resource_type", ""), eff_packs))
    for im in raw_importers:
        active_packs.add(pack_for_importer(im.get("importer_id", ""), eff_packs))
    # 无步骤/资源的纯监听器/路由/CLI 插件包（如 reporters）也必须出现在项目插件中心
    for p in eff_packs:
        if p.get("listener_ids") or p.get("cli_hook_ids") or p.get("router_hook_ids"):
            active_packs.add(p["id"])
    packs = [
        {**p, "enabled": p["id"] in en}
        for p in eff_packs
        if p.get("locked") or p["id"] in active_packs
    ]
    steps = [
        {**s, "pack_id": pack_for_action(s.get("action", ""), eff_packs), "enabled": pack_for_action(s.get("action", ""), eff_packs) in en}
        for s in raw_steps
    ]
    resources = [
        {**r, "pack_id": pack_for_resource(r.get("resource_type", ""), eff_packs), "enabled": pack_for_resource(r.get("resource_type", ""), eff_packs) in en}
        for r in raw_resources
    ]
    importers = [
        {**im, "pack_id": pack_for_importer(im.get("importer_id", ""), eff_packs), "enabled": pack_for_importer(im.get("importer_id", ""), eff_packs) in en}
        for im in raw_importers
    ]
    listeners = list(desc.get("listeners") or [])
    return {
        "packs": packs,
        "steps": steps,
        "resources": resources,
        "importers": importers,
        "listeners": listeners,
        "load_errors": list(desc.get("load_errors") or []),
    }


def plan_used_packs(plan: dict[str, Any], packs: list[dict[str, Any]] | None = None) -> list[str]:
    used: set[str] = set()
    for section in ("nodes", "steps", "setup", "teardown"):
        for item in (plan.get(section) or []):
            if isinstance(item, dict) and item.get("action"):
                used.add(pack_for_action(str(item["action"]), packs))
    for rcfg in (plan.get("resources") or {}).values():
        if isinstance(rcfg, dict) and rcfg.get("type"):
            used.add(pack_for_resource(str(rcfg["type"]), packs))
    return sorted(used)


def find_plan_template_vars(
    plan: dict[str, Any],
    declared_writes: Any = None,
) -> list[str]:
    """扫描流程中引用但未在流程自身 vars 或提取规则中定义的 {{var}} 键名。

    declared_writes(action, params) 用于把积木自带的输出契约（StepPlugin.writes）
    一并算作「已定义」，这样插件新增输出时无需再改内核里的硬编码规则表。
    """
    defined: set[str] = set((plan.get("vars") or {}).keys())
    referenced: set[str] = set()

    def _collect_defs(node: dict[str, Any]) -> None:
        if node.get("save_as"):
            defined.add(str(node["save_as"]))
        params = node.get("params") or {}
        if not isinstance(params, dict):
            return
        if node.get("action") == "control.set_var" and params.get("name"):
            defined.add(str(params["name"]))
        if node.get("action") == "control.loop" and params.get("var"):
            defined.add(str(params["var"]))
        if node.get("action") == "control.for_each":
            defined.add(str(params.get("var") or "item"))
            defined.add(str(params.get("index_var") or "index"))
        if node.get("action") == "control.while" and params.get("var"):
            defined.add(str(params["var"]))
        for k in ("extract", "extract_headers"):
            ex = params.get(k)
            if isinstance(ex, dict):
                defined.update(str(v) for v in ex.keys())
        for k in ("extract_status", "extract_sha256"):
            if params.get(k):
                defined.add(str(params[k]))
        if declared_writes is not None and node.get("action"):
            try:
                for key in (declared_writes(str(node["action"]), params) or {}):
                    k = str(key)
                    # 通配声明（如 row.*）只登记前缀，不参与精确匹配
                    if not k.endswith("*"):
                        defined.add(k)
            except Exception:
                pass

    def _scan_refs(obj: Any) -> None:
        if isinstance(obj, str) and "{{" in obj:
            for m in _VAR_RE.finditer(obj):
                expr = m.group(1).strip()
                if not expr or expr.startswith(("=", "expr:")):
                    continue
                root = re.split(r"[\.\[]", expr, maxsplit=1)[0]
                if root:
                    referenced.add(root)
        elif isinstance(obj, list):
            for x in obj:
                _scan_refs(x)
        elif isinstance(obj, dict):
            for x in obj.values():
                _scan_refs(x)

    for section in ("setup", "nodes", "steps", "teardown"):
        for item in (plan.get(section) or []):
            if isinstance(item, dict):
                _collect_defs(item)
                _scan_refs(item.get("params") or {})

    builtin = {"last", "iteration"}
    return sorted(referenced - defined - builtin)


