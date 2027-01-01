# -*- coding: utf-8 -*-
"""项目级环境配置与密钥脱敏存储（wirek.workspace.projects.envs）。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from .meta import _NON_SECRET_TOKEN_COUNT_RE, _SECRET_KEY_RE, _safe_child, _normalize_env_name, project_subdir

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


