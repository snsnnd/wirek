# -*- coding: utf-8 -*-
"""项目级接口库 CRUD（wirek.workspace.projects.interfaces）。"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from .meta import _safe_child, project_subdir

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


