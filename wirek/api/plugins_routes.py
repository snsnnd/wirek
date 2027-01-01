# -*- coding: utf-8 -*-
"""健康检查、插件包、示例、Skills 与外部插件目录路由。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException

from ..workspace import flow_store
from ..core import get_default_registry, load_plugin_dirs, reload_default_registry, save_plugin_dirs
from ..workspace import list_projects, annotate_plugins_meta
from .deps import (
    PluginDirsReq,
    get_project_registry,
    get_root,
    safe_project_enabled,
)

router = APIRouter()


@router.get("/api/health")
def api_health():
    reg = get_default_registry()
    errs = reg.catalog.list_load_errors()
    conflicts = reg.step_conflicts()
    return {
        "ok": len(errs) == 0,
        "kernel_version": "v3",
        "load_errors": errs,
        "step_conflicts": conflicts,
    }



@router.get("/api/plugins")
def api_list_plugins(project_id: str = ""):
    desc = get_project_registry(project_id).describe_all()
    enabled = safe_project_enabled(project_id) if project_id else None
    return annotate_plugins_meta(desc, enabled_plugins=enabled)



@router.get("/api/plugins/examples")
def api_plugin_examples(action: str, project_id: str = "hub", limit: int = 3):
    target_action = str(action or "").strip()
    if not target_action:
        return []

    def _scan_project(pid: str) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        try:
            items = flow_store.list_flows(project_id=pid)
        except Exception:
            return found
        for item in items:
            fid = str(item.get("id") or "")
            if not fid:
                continue
            try:
                fl = flow_store.load_flow(fid, project_id=pid)
            except Exception:
                continue
            nodes = fl.get("nodes") or []
            edges = fl.get("edges") or []
            node_map = {str(n.get("id")): n for n in nodes if isinstance(n, dict)}
            for n in nodes:
                if not isinstance(n, dict) or str(n.get("action") or "") != target_action:
                    continue
                nid = str(n.get("id") or "")
                prev_e = next((e for e in edges if str(e.get("to")) == nid), None)
                next_e = next((e for e in edges if str(e.get("from")) == nid), None)
                prev_n = node_map.get(str(prev_e.get("from"))) if prev_e else None
                next_n = node_map.get(str(next_e.get("to"))) if next_e else None
                found.append({
                    "project_id": pid,
                    "flow_id": fid,
                    "flow_name": fl.get("name") or fid,
                    "category": item.get("category") or "",
                    "node_id": nid,
                    "label": n.get("label") or target_action,
                    "params": n.get("params") or {},
                    "prev_label": (prev_n.get("label") or prev_n.get("action")) if prev_n else "",
                    "next_label": (next_n.get("label") or next_n.get("action")) if next_n else "",
                })
                if len(found) >= max(1, int(limit)):
                    return found
        return found

    examples = _scan_project(project_id)
    if not examples:
        try:
            for proj in list_projects(get_root()):
                other = str(proj.get("id") or "")
                if other and other != project_id:
                    examples.extend(_scan_project(other))
                    if len(examples) >= max(1, int(limit)):
                        break
        except Exception:
            pass
    return examples[: max(1, int(limit))]



@router.get("/api/plugins/skills")
def api_list_plugin_skills(project_id: str = "", include_core: bool = False):
    reg = get_project_registry(project_id) if project_id else get_default_registry(root_dir=get_root())
    skills = list(reg.catalog.list_skills())
    if include_core:
        seen = {str(s.get("name", "")) for s in skills}
        core_dir = get_root() / ".agents" / "skills"
        if core_dir.is_dir():
            for skill_md in sorted(core_dir.glob("*/SKILL.md")):
                sname = skill_md.parent.name
                if sname in seen:
                    continue
                seen.add(sname)
                desc = ""
                try:
                    raw = skill_md.read_text(encoding="utf-8", errors="replace")
                    if raw.startswith("---"):
                        parts = raw.split("---", 2)
                        if len(parts) >= 3:
                            for line in parts[1].splitlines():
                                stripped = line.strip()
                                if stripped.startswith("description:"):
                                    desc = stripped.split(":", 1)[1].strip().strip('"\'')
                                    break
                except Exception:
                    pass
                skills.append({
                    "name": sname,
                    "description": desc,
                    "pack_id": "core",
                    "path": str(skill_md),
                })
    return {
        "skills": skills,
        "mcp_tools": reg.catalog.list_mcp_tools(),
    }



@router.get("/api/plugins/skills/{skill_name}")
def api_get_plugin_skill(skill_name: str, project_id: str = ""):
    reg = get_project_registry(project_id) if project_id else get_default_registry(root_dir=get_root())
    found = reg.catalog.get_skill(skill_name)
    if found is None:
        raise HTTPException(404, f"未找到插件 Skill: {skill_name}")
    return found



@router.get("/api/plugins/dirs")
def api_get_plugin_dirs():
    reg = get_default_registry(root_dir=get_root())
    return {
        "dirs": load_plugin_dirs(get_root()),
        "load_errors": list(getattr(reg, "_load_errors", [])),
    }



@router.put("/api/plugins/dirs")
def api_save_plugin_dirs(req: PluginDirsReq):
    saved = save_plugin_dirs(req.dirs, get_root())
    reg = reload_default_registry(get_root())
    return {
        "ok": True,
        "dirs": saved,
        "packs_count": len(reg.catalog.list_packs()),
        "steps_count": len(reg._steps),
        "load_errors": list(getattr(reg, "_load_errors", [])),
    }



@router.post("/api/plugins/reload")
def api_reload_plugins():
    reg = reload_default_registry(get_root())
    return {
        "ok": True,
        "dirs": load_plugin_dirs(get_root()),
        "packs_count": len(reg.catalog.list_packs()),
        "steps_count": len(reg._steps),
        "load_errors": list(getattr(reg, "_load_errors", [])),
    }

