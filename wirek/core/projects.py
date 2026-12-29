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

from .context import _VAR_RE
from .storage import _safe_child

_SECRET_KEY_RE = re.compile(r"(password|passwd|secret|token|api[_-]?key|authorization|cookie|private[_-]?key)", re.I)

def get_plugin_packs() -> list[dict[str, Any]]:
    """动态从 PluginRegistry 获取全部已发现插件包元数据（零硬编码表）。"""
    from .registry import get_default_registry
    return get_default_registry().list_packs()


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
    from ..plugins.logic.polyglot import SUPPORTED_SCRIPT_EXTS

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
    from .registry import get_default_registry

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
        from ..plugins.logic.decorator import load_project_scripts
    except Exception as exc:
        reg.record_load_error("project_scripts", f"{type(exc).__name__}: {exc}")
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


def is_secret_key(key: str) -> bool:
    ks = str(key or "")
    if _NON_SECRET_TOKEN_COUNT_RE.search(ks):
        return False
    return bool(_SECRET_KEY_RE.search(ks))


def list_envs(root_dir: Path, project_id: str) -> list[dict[str, Any]]:
    edir = project_subdir(root_dir, project_id, "environments")
    if not edir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for p in sorted(edir.iterdir()):
        if not p.is_file() or p.suffix.lower() not in (".yaml", ".yml", ".json"):
            continue
        stem = p.stem
        if stem in seen:
            continue
        seen.add(stem)
        try:
            raw = p.read_text(encoding="utf-8-sig")
            data = json.loads(raw) if p.suffix.lower() == ".json" else (yaml.safe_load(raw) or {})
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        vars_map = data.get("vars") or {}
        res_map = data.get("resources") or {}
        out.append({
            "name": stem,
            "is_local": stem.endswith(".local"),
            "description": str(data.get("description") or ""),
            "var_keys": sorted(vars_map.keys()) if isinstance(vars_map, dict) else [],
            "secret_keys": sorted(k for k in (vars_map.keys() if isinstance(vars_map, dict) else []) if is_secret_key(k)),
            "resources": res_map if isinstance(res_map, dict) else {},
        })
    return out


def _env_file_path(root_dir: Path, project_id: str, env_name: str) -> tuple[Path, str]:
    name = _normalize_env_name(env_name)
    edir = project_subdir(root_dir, project_id, "environments")
    for ext in (".yaml", ".yml", ".json"):
        p = _safe_child(edir, f"{name}{ext}")
        if p.is_file():
            return p, ext
    return _safe_child(edir, f"{name}.yaml"), ".yaml"


def load_env(root_dir: Path, project_id: str, env_name: str, *, reveal_secrets: bool = False) -> dict[str, Any]:
    p, ext = _env_file_path(root_dir, project_id, env_name)
    if not p.is_file():
        raise FileNotFoundError(f"项目 {project_id} 中未找到环境配置: {env_name}")
    raw = p.read_text(encoding="utf-8-sig")
    data = json.loads(raw) if ext == ".json" else (yaml.safe_load(raw) or {})
    if not isinstance(data, dict):
        data = {}
    vars_in = data.get("vars") or {}
    secret_keys: list[str] = []
    vars_out: dict[str, Any] = {}
    if isinstance(vars_in, dict):
        for k, v in vars_in.items():
            if is_secret_key(str(k)):
                secret_keys.append(str(k))
                vars_out[str(k)] = v if reveal_secrets else ("__KEEP_SECRET__" if v not in ("", None) else "")
            else:
                vars_out[str(k)] = v
    return {
        "name": p.stem,
        "is_local": p.stem.endswith(".local"),
        "description": str(data.get("description") or ""),
        "resources": data.get("resources") if isinstance(data.get("resources"), dict) else {},
        "vars": vars_out,
        "secret_keys": sorted(secret_keys),
    }


def save_env(root_dir: Path, project_id: str, env_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    name = _normalize_env_name(env_name)
    edir = project_subdir(root_dir, project_id, "environments")
    edir.mkdir(parents=True, exist_ok=True)
    target, ext = _env_file_path(root_dir, project_id, name)

    # 若提交 __KEEP_SECRET__，保留原值避免误覆盖
    old_vars: dict[str, Any] = {}
    if target.is_file():
        try:
            raw_old = target.read_text(encoding="utf-8-sig")
            old_obj = json.loads(raw_old) if ext == ".json" else (yaml.safe_load(raw_old) or {})
            if isinstance(old_obj, dict) and isinstance(old_obj.get("vars"), dict):
                old_vars = old_obj["vars"]
        except Exception:
            old_vars = {}

    new_vars_in = payload.get("vars") if isinstance(payload.get("vars"), dict) else {}
    merged_vars: dict[str, Any] = {}
    for k, v in new_vars_in.items():
        ks = str(k).strip()
        if not ks:
            continue
        if v == "__KEEP_SECRET__" and ks in old_vars:
            merged_vars[ks] = old_vars[ks]
        elif v != "__KEEP_SECRET__":
            merged_vars[ks] = v

    doc: dict[str, Any] = {}
    desc = str(payload.get("description") or "").strip()
    if desc:
        doc["description"] = desc
    doc["resources"] = payload.get("resources") if isinstance(payload.get("resources"), dict) else {}
    doc["vars"] = merged_vars

    if ext == ".json":
        target.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        target.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return load_env(root_dir, project_id, name, reveal_secrets=False)


def delete_env(root_dir: Path, project_id: str, env_name: str) -> bool:
    p, _ = _env_file_path(root_dir, project_id, env_name)
    if not p.is_file():
        return False
    p.unlink()
    return True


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


def find_plan_template_vars(plan: dict[str, Any]) -> list[str]:
    """扫描流程中引用但未在流程自身 vars 或提取规则中定义的 {{var}} 键名。"""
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


# ---- 项目级接口库（领域无关：优先尊重显式 kind，无硬编码私有协议回退） ----
def _detect_items_kind(obj: dict[str, Any], source: str = "root") -> str:
    explicit = str(obj.get("kind") or "").strip().lower()
    if explicit:
        return explicit
    src = str(obj.get("source") or "").strip().lower()
    if src.startswith("probe:"):
        return "probe"
    if source == "configs":
        return "config_set"
    return "items"


def list_project_interfaces(root_dir: Path, project_id: str) -> list[dict[str, Any]]:
    if_dir = project_subdir(root_dir, project_id, "interfaces")
    if not if_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    # OpenAPI / 通用 JSON/YAML 接口定义
    for p in sorted(if_dir.iterdir()):
        if not p.is_file() or p.suffix.lower() not in (".json", ".yaml", ".yml"):
            continue
        kind = "items"
        protocol = ""
        env_tag = ""
        count = 0
        title = p.stem
        try:
            raw = p.read_text(encoding="utf-8-sig")
            obj = json.loads(raw) if p.suffix.lower() == ".json" else (yaml.safe_load(raw) or {})
            if isinstance(obj, dict):
                env_tag = str(obj.get("env") or "").strip()
            if isinstance(obj, dict) and ("openapi" in obj or "swagger" in obj) and isinstance(obj.get("paths"), dict):
                kind = "openapi"
                protocol = "http"
                title = str((obj.get("info") or {}).get("title") or p.stem)
                count = sum(
                    len([m for m in v.keys() if m.lower() in ("get", "post", "put", "patch", "delete", "head", "options")])
                    for v in obj["paths"].values() if isinstance(v, dict)
                )
            elif isinstance(obj, dict) and isinstance(obj.get("items"), list):
                kind = _detect_items_kind(obj, source="root")
                protocol = str(obj.get("protocol") or "")
                title = str(obj.get("version") or obj.get("name") or p.stem)
                count = len(obj["items"])
        except Exception:
            pass
        out.append({"name": p.stem, "filename": p.name, "kind": kind, "protocol": protocol, "env": env_tag, "title": title, "count": count, "source": "root"})
    # 分组配置集（interfaces/configs/*.yaml）
    cfg_dir = if_dir / "configs"
    if cfg_dir.is_dir():
        for p in sorted(cfg_dir.iterdir()):
            if not p.is_file() or p.suffix.lower() not in (".yaml", ".yml"):
                continue
            try:
                obj = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
                items = obj.get("items") or []
                kind = _detect_items_kind(obj, source="configs") if isinstance(obj, dict) else "config_set"
                protocol = str((obj or {}).get("protocol") or "") if isinstance(obj, dict) else ""
                env_tag = str((obj or {}).get("env") or "").strip() if isinstance(obj, dict) else ""
            except Exception:
                obj, items, kind, protocol, env_tag = {}, [], "config_set", "", ""
            out.append({
                "name": p.stem,
                "filename": f"configs/{p.name}",
                "kind": kind,
                "protocol": protocol,
                "env": env_tag,
                "title": str(obj.get("name") or p.stem),
                "count": len(items),
                "source": "configs",
            })
    return out


def _find_interface_file(root_dir: Path, project_id: str, name: str, source: str = "root") -> Path | None:
    if_dir = project_subdir(root_dir, project_id, "interfaces")
    base = (if_dir / "configs") if source == "configs" else if_dir
    for ext in (".json", ".yaml", ".yml"):
        p = _safe_child(base, f"{name}{ext}")
        if p.is_file():
            return p
    return None


def load_project_interface(root_dir: Path, project_id: str, name: str, source: str = "root") -> dict[str, Any]:
    p = _find_interface_file(root_dir, project_id, name, source=source)
    if p is None:
        raise FileNotFoundError(f"项目 {project_id} 中未找到接口集: {name}")
    ext = p.suffix.lower()
    raw = p.read_text(encoding="utf-8-sig")
    obj = json.loads(raw) if ext == ".json" else (yaml.safe_load(raw) or {})
    if isinstance(obj, dict) and ("openapi" in obj or "swagger" in obj) and isinstance(obj.get("paths"), dict):
        endpoints = []
        for path, methods in obj["paths"].items():
            if not isinstance(methods, dict):
                continue
            for m, op in methods.items():
                if m.lower() not in ("get", "post", "put", "patch", "delete", "head", "options"):
                    continue
                if not isinstance(op, dict):
                    continue
                hdrs = [
                    pr.get("name", "")
                    for pr in (op.get("parameters") or [])
                    if isinstance(pr, dict) and pr.get("in") == "header"
                ]
                endpoints.append({
                    "method": m.upper(),
                    "path": path,
                    "summary": str(op.get("summary") or op.get("operationId") or ""),
                    "tags": list(op.get("tags") or []),
                    "headers": hdrs,
                    "has_body": bool(op.get("requestBody")),
                })
        return {"name": name, "source": source, "filename": p.name, "kind": "openapi", "protocol": "http", "env": str(obj.get("env") or "").strip(), "title": str((obj.get("info") or {}).get("title") or name), "endpoints": endpoints}
    items = obj.get("items") or [] if isinstance(obj, dict) else []
    kind = _detect_items_kind(obj, source=source) if isinstance(obj, dict) else "items"
    protocol = str((obj or {}).get("protocol") or "") if isinstance(obj, dict) else ""
    env_tag = str((obj or {}).get("env") or "").strip() if isinstance(obj, dict) else ""
    return {
        "name": name,
        "source": source,
        "filename": p.name,
        "kind": kind,
        "protocol": protocol,
        "env": env_tag,
        "title": str((obj or {}).get("name") or name),
        "items": items,
    }


def save_project_interface(
    root_dir: Path,
    project_id: str,
    name: str,
    data: dict[str, Any],
    source: str = "root",
) -> dict[str, Any]:
    """保存或更新项目接口集条目与元数据（保留文件内原有扩展字段）。"""
    if_dir = project_subdir(root_dir, project_id, "interfaces")
    base = (if_dir / "configs") if source == "configs" else if_dir
    base.mkdir(parents=True, exist_ok=True)
    p = _find_interface_file(root_dir, project_id, name, source=source)
    if p is None:
        ext = ".yaml" if source == "configs" else ".json"
        p = _safe_child(base, f"{name}{ext}")
        existing: dict[str, Any] = {}
    else:
        ext = p.suffix.lower()
        raw = p.read_text(encoding="utf-8-sig")
        loaded = json.loads(raw) if ext == ".json" else (yaml.safe_load(raw) or {})
        existing = loaded if isinstance(loaded, dict) else {}
    if "openapi" in existing or "swagger" in existing:
        raise ValueError("OpenAPI 规范文件请通过重新导入更新")
    if "title" in data and str(data["title"]).strip():
        existing["name"] = str(data["title"]).strip()
    elif "name" not in existing:
        existing["name"] = name
    if "kind" in data and str(data["kind"]).strip():
        existing["kind"] = str(data["kind"]).strip()
    if "protocol" in data:
        existing["protocol"] = str(data["protocol"] or "").strip()
    if "env" in data:
        env_v = str(data["env"] or "").strip()
        if env_v:
            existing["env"] = env_v
        else:
            existing.pop("env", None)
    if "items" in data:
        if not isinstance(data["items"], list):
            raise ValueError("items 必须是数组")
        existing["items"] = data["items"]
        existing["count"] = len(data["items"])
    existing["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if ext == ".json":
        p.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        p.write_text(yaml.safe_dump(existing, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return load_project_interface(root_dir, project_id, name, source=source)


def delete_project_interface(root_dir: Path, project_id: str, name: str, source: str = "root") -> bool:
    p = _find_interface_file(root_dir, project_id, name, source=source)
    if p is None:
        return False
    p.unlink()
    return True


def _safe_rel_path(base: Path, rel: str) -> Path:
    base_resolved = base.resolve()
    target = (base_resolved / rel).resolve()
    if target == base_resolved or not target.is_relative_to(base_resolved):
        raise ValueError(f"非法相对路径: {rel!r}")
    return target


def _resolve_script_path_info(name: str) -> tuple[str, str, str]:
    """解析脚本/文件名称为 (canonical_name, rel_path, ext)。

    规则：
      - .py（或无后缀）保持向后兼容：canonical_name 不带 .py（如 'utils/calc'），rel_path='utils/calc.py'
      - 其他后缀保留：canonical_name='utils/check.sh' / 'notes/readme.md'，rel_path 与 canonical 相同
      - 支持自定义后缀（如 .txt/.md/.json/.log 等任意 1~16 位字母数字下划线横线后缀）
    """
    from ..plugins.logic.polyglot import SUPPORTED_SCRIPT_EXTS

    raw = str(name or "").strip().replace("\\", "/").strip("/")
    if not raw or "\x00" in raw:
        raise ValueError(f"非法脚本名: {name!r}")

    ext = ".py"
    stem_raw = raw
    lower = raw.lower()
    matched = False
    for cand in SUPPORTED_SCRIPT_EXTS:
        if lower.endswith(cand):
            ext = cand
            stem_raw = raw[: -len(cand)]
            matched = True
            break

    if not matched:
        last_seg = raw.rsplit("/", 1)[-1]
        dot_idx = last_seg.rfind(".")
        if dot_idx > 0:
            raw_ext = last_seg[dot_idx:]
            ext_lower = raw_ext.lower()
            if not re.fullmatch(r"\.[0-9A-Za-z][0-9A-Za-z0-9_-]{0,15}", ext_lower):
                raise ValueError(
                    f"非法文件后缀: {raw_ext!r}（仅支持字母、数字、下划线、横线，长度 1~16，如 .txt / .log）"
                )
            ext = ext_lower
            stem_raw = raw[: len(raw) - len(raw_ext)]
        elif dot_idx == 0:
            raise ValueError(f"非法文件名: {raw!r}（文件名不能以点开头）")

    parts = [seg for seg in stem_raw.split("/") if seg != ""]
    if not parts:
        raise ValueError(f"非法脚本名: {name!r}")
    for idx, seg in enumerate(parts):
        is_last = idx == len(parts) - 1
        pattern = r"[0-9A-Za-z_][0-9A-Za-z0-9_.\-]*" if is_last else r"[0-9A-Za-z_][0-9A-Za-z0-9_\-]*"
        if seg in (".", "..", "__pycache__") or ".." in seg or not re.fullmatch(pattern, seg):
            raise ValueError(
                f"路径仅支持字母、数字、下划线、横线（文件名可含点号），且不能包含 .. 或非法字符: {name!r}"
            )
    stem_path = "/".join(parts)
    rel_path = f"{stem_path}{ext}"
    canonical = stem_path if ext == ".py" else rel_path
    return canonical, rel_path, ext

def _normalize_script_name(name: str) -> str:
    canonical, _, _ = _resolve_script_path_info(name)
    return canonical


def _normalize_script_folder(folder: str) -> str:
    raw = str(folder or "").strip().replace("\\", "/").strip("/")
    if not raw or "\x00" in raw:
        raise ValueError(f"非法脚本文件夹名: {folder!r}")
    parts = [seg for seg in raw.split("/") if seg != ""]
    if not parts:
        raise ValueError(f"非法脚本文件夹名: {folder!r}")
    for seg in parts:
        if seg in (".", "..", "__pycache__") or seg.startswith(".") or not re.fullmatch(r"[0-9A-Za-z_][0-9A-Za-z0-9_\-]*", seg):
            raise ValueError(f"文件夹名仅支持字母、数字、下划线与横线: {folder!r}")
    return "/".join(parts)


def list_project_script_folders(root_dir: Path, project_id: str) -> list[str]:
    sdir = project_subdir(root_dir, project_id, "scripts")
    if not sdir.is_dir():
        return []
    folders: list[str] = []
    for p in sorted(sdir.rglob("*")):
        if not p.is_dir():
            continue
        rel_parts = p.relative_to(sdir).parts
        if any(part.startswith(".") or part == "__pycache__" for part in rel_parts):
            continue
        folders.append("/".join(rel_parts))
    return folders


def create_project_script_folder(root_dir: Path, project_id: str, folder: str) -> dict[str, Any]:
    rel = _normalize_script_folder(folder)
    sdir = project_subdir(root_dir, project_id, "scripts")
    target = _safe_rel_path(sdir, rel)
    target.mkdir(parents=True, exist_ok=True)
    return {"ok": True, "path": rel}


def delete_project_script_folder(root_dir: Path, project_id: str, folder: str) -> dict[str, Any]:
    """递归删除 scripts/ 下的文件夹及其中的全部文件。"""
    rel = _normalize_script_folder(folder)
    sdir = project_subdir(root_dir, project_id, "scripts").resolve()
    target = _safe_rel_path(sdir, rel)
    if sdir not in target.parents:
        raise ValueError(f"非法文件夹路径: {folder!r}")
    if not target.is_dir():
        raise FileNotFoundError(f"脚本文件夹不存在: {rel}")
    shutil.rmtree(target)
    return {"ok": True, "path": rel}


def _inspect_script_ast(source: str, filename: str) -> tuple[list[str], str]:
    """静态解析 Python 脚本 AST：提取 @action(...) 声明的动作名并检测语法错误（不执行用户代码）。"""
    import ast

    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        line_no = f"第 {exc.lineno} 行" if exc.lineno else ""
        msg = exc.msg or str(exc)
        return [], f"SyntaxError ({line_no}): {msg}" if line_no else f"SyntaxError: {msg}"

    actions: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not isinstance(dec, ast.Call):
                continue
            func = dec.func
            is_action = (isinstance(func, ast.Name) and func.id == "action") or (
                isinstance(func, ast.Attribute) and func.attr == "action"
            )
            if not is_action:
                continue
            act_name: str | None = None
            if dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
                act_name = dec.args[0].value.strip()
            else:
                for kw in dec.keywords:
                    if kw.arg == "name" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        act_name = kw.value.value.strip()
                        break
            if act_name and act_name not in actions:
                actions.append(act_name)
    return actions, ""


def _inspect_script(source: str, filename: str, ext: str) -> tuple[list[str], str]:
    """按脚本语言静态提取 @action 名称并检查声明语法；自定义后缀按普通文本处理。"""
    if ext == ".py":
        return _inspect_script_ast(source, filename)
    from ..plugins.logic.polyglot import SUPPORTED_SCRIPT_EXTS, parse_polyglot_header

    if ext not in SUPPORTED_SCRIPT_EXTS:
        return [], ""
    meta, err = parse_polyglot_header(source, filename)
    if err:
        return [], err
    if meta and meta.get("name"):
        return [str(meta["name"])], ""
    return [], ""


def list_project_scripts(root_dir: Path, project_id: str) -> list[dict[str, Any]]:
    from ..plugins.logic.polyglot import SCRIPT_LANGUAGE_MAP, SUPPORTED_SCRIPT_EXTS

    sdir = project_subdir(root_dir, project_id, "scripts")
    if not sdir.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for p in sorted(sdir.rglob("*")):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if not ext:
            continue
        rel_parts = p.relative_to(sdir).parts
        if any(part.startswith(".") or part == "__pycache__" for part in rel_parts):
            continue
        rel_posix = p.relative_to(sdir).as_posix()
        canonical_name = p.relative_to(sdir).with_suffix("").as_posix() if ext == ".py" else rel_posix
        folder = "/".join(rel_parts[:-1]) if len(rel_parts) > 1 else ""
        try:
            content = p.read_text(encoding="utf-8-sig", errors="replace")
        except Exception:
            content = ""
        actions, syntax_err = _inspect_script(content, p.name, ext)
        st = p.stat()
        is_script = ext in SUPPORTED_SCRIPT_EXTS
        items.append({
            "name": canonical_name,
            "rel_path": rel_posix,
            "filename": p.name,
            "ext": ext,
            "language": SCRIPT_LANGUAGE_MAP.get(ext, "text"),
            "folder": folder,
            "autoload": is_script and not any(part.startswith("_") for part in rel_parts),
            "actions": actions,
            "syntax_error": syntax_err,
            "size": st.st_size,
            "updated_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return items


def load_project_script(root_dir: Path, project_id: str, name: str) -> dict[str, Any]:
    from ..plugins.logic.polyglot import SCRIPT_LANGUAGE_MAP, SUPPORTED_SCRIPT_EXTS

    canonical, rel_path, ext = _resolve_script_path_info(name)
    sdir = project_subdir(root_dir, project_id, "scripts")
    p = _safe_rel_path(sdir, rel_path)
    if not p.is_file():
        raise FileNotFoundError(f"项目 {project_id} 中未找到脚本: {rel_path}")
    content = p.read_text(encoding="utf-8-sig")
    actions, syntax_err = _inspect_script(content, p.name, ext)
    st = p.stat()
    rel_parts = p.relative_to(sdir).parts
    return {
        "name": canonical,
        "rel_path": rel_path,
        "filename": p.name,
        "ext": ext,
        "language": SCRIPT_LANGUAGE_MAP.get(ext, "text"),
        "autoload": ext in SUPPORTED_SCRIPT_EXTS and not any(part.startswith("_") for part in rel_parts),
        "content": content,
        "actions": actions,
        "syntax_error": syntax_err,
        "size": st.st_size,
        "updated_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
    }


def save_project_script(
    root_dir: Path,
    project_id: str,
    name: str,
    content: str,
    *,
    validate_syntax: bool = True,
) -> dict[str, Any]:
    canonical, rel_path, ext = _resolve_script_path_info(name)
    text = str(content if content is not None else "")
    actions, syntax_err = _inspect_script(text, Path(rel_path).name, ext)
    if validate_syntax and syntax_err:
        label = "Python 语法校验未通过" if ext == ".py" else "脚本 @action 元数据校验未通过"
        raise ValueError(f"{label}: {syntax_err}")

    sdir = project_subdir(root_dir, project_id, "scripts")
    p = _safe_rel_path(sdir, rel_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")

    out = load_project_script(root_dir, project_id, canonical)
    # 若为自动加载脚本且无语法错误，尝试加载以返回最新推导出的动作 Schema 与运行时加载错误
    if out["autoload"] and not out["syntax_error"]:
        reg = build_project_registry(root_dir, project_id)
        out["load_errors"] = [
            e for e in reg.list_load_errors()
            if e.get("source") in (f"project_script:{rel_path}", f"project_script:{p.name}")
        ]
        out["actions_meta"] = [reg.get_step(a).describe() for a in actions if reg.has_step(a)]
    else:
        out["load_errors"] = []
        out["actions_meta"] = []
    return out


def delete_project_script(root_dir: Path, project_id: str, name: str) -> bool:
    _, rel_path, _ = _resolve_script_path_info(name)
    sdir = project_subdir(root_dir, project_id, "scripts")
    p = _safe_rel_path(sdir, rel_path)
    if not p.is_file():
        return False
    p.unlink()
    return True
