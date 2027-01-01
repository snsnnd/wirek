# -*- coding: utf-8 -*-
"""项目文件系统变更监听与 SSE 事件流路由。"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

from ..workspace import flow_store
from ..core import get_default_registry
from ..workspace import load_project, project_subdir
from .deps import get_root

router = APIRouter()


def _project_fs_snapshot(root_dir: Path, project_id: str) -> dict[str, tuple[int, int]]:
    """采集项目目录（flows/scripts/environments/project.yaml）的轻量文件指纹。"""
    pdir = project_subdir(root_dir, project_id, "flows").parent
    snap: dict[str, tuple[int, int]] = {}
    if not pdir.is_dir():
        return snap
    meta = pdir / "project.yaml"
    if meta.is_file():
        st = meta.stat()
        snap["project.yaml"] = (st.st_mtime_ns, st.st_size)
    for sub, exts in (("flows", (".yaml", ".yml")), ("scripts", None), ("environments", (".yaml", ".yml", ".json"))):
        sdir = pdir / sub
        if not sdir.is_dir():
            continue
        for f in sdir.rglob("*"):
            if not f.is_file() or f.name.startswith("."):
                continue
            if exts is not None and f.suffix.lower() not in exts:
                continue
            if sub == "flows" and flow_store._is_layout_file(f):
                continue
            if any(part.startswith(".") or part == "__pycache__" for part in f.relative_to(sdir).parts):
                continue
            try:
                st = f.stat()
                snap[f.relative_to(pdir).as_posix()] = (st.st_mtime_ns, st.st_size)
            except OSError:
                continue
    # 由插件注册的附加监听目录（如 .harness/sessions 等）
    enabled_set = None
    try:
        enabled_set = set(load_project(root_dir, project_id).get("enabled_plugins") or [])
    except Exception:
        enabled_set = None
    for wd in get_default_registry().catalog.list_watch_dirs(enabled_plugins=enabled_set):
        rel = str(wd.get("rel_path") or "").strip()
        pattern = str(wd.get("glob") or "*").strip() or "*"
        if not rel:
            continue
        wdir = (pdir / rel).resolve()
        if not wdir.is_relative_to(pdir.resolve()) or not wdir.is_dir():
            continue
        for f in wdir.glob(pattern):
            if f.is_file():
                try:
                    st = f.stat()
                    snap[f.relative_to(pdir).as_posix()] = (st.st_mtime_ns, st.st_size)
                except OSError:
                    continue
    return snap



@router.get("/api/projects/{project_id}/events")
async def api_project_events(project_id: str):
    """SSE 实时文件变更流：当外部 Agent/CLI/MCP 修改项目磁盘文件时，即时推送给 Web 工作台刷新。"""
    async def event_stream():
        prev = _project_fs_snapshot(get_root(), project_id)
        yield f"data: {json.dumps({'type': 'connected', 'project_id': project_id})}\n\n"
        ticks = 0
        while True:
            await asyncio.sleep(0.8)
            ticks += 1
            cur = _project_fs_snapshot(get_root(), project_id)
            if cur != prev:
                changed = sorted(
                    {k for k in set(cur) | set(prev) if cur.get(k) != prev.get(k)}
                )
                prev = cur
                payload = {"type": "fs_changed", "changed": changed}
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            elif ticks % 20 == 0:
                yield ": ping\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

