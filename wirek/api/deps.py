# -*- coding: utf-8 -*-
"""API 路由共享依赖与请求模型（wirek.api.deps）。"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel

from ..core import LocalFileStorage, default_root_dir, get_default_registry
from ..runtime import JobManager
from ..workspace import build_project_registry, load_project

_root_fn: Callable[[], Path] = default_root_dir
_job_manager_fn: Callable[[], JobManager] | None = None


def configure_api_deps(
    *,
    root_fn: Callable[[], Path],
    job_manager_fn: Callable[[], JobManager],
) -> None:
    """由 ui_server.py 注入动态依赖，确保测试 monkeypatch ui_server._root / JOB_MANAGER 持续生效。"""
    global _root_fn, _job_manager_fn
    _root_fn = root_fn
    _job_manager_fn = job_manager_fn


def get_root() -> Path:
    return _root_fn()


def get_job_manager() -> JobManager:
    if _job_manager_fn is None:
        raise RuntimeError("API JobManager 尚未初始化")
    return _job_manager_fn()


def safe_project_enabled(project_id: str) -> list[str] | None:
    try:
        return load_project(get_root(), project_id)["enabled_plugins"]
    except FileNotFoundError:
        return None


def get_project_registry(project_id: str = ""):
    base = get_default_registry()
    pid = str(project_id or "").strip()
    return build_project_registry(get_root(), pid, base_registry=base) if pid else base


def make_listeners(project_id: str) -> list[Any]:
    st = LocalFileStorage(get_root())
    reg = get_default_registry()
    enabled = safe_project_enabled(project_id)
    return reg.catalog.create_listeners_for_packs(enabled, storage=st, project_id=project_id)


class RunPlanReq(BaseModel):
    plan: dict[str, Any]
    project_id: str = "hub"
    resources_config: dict[str, dict[str, Any]] | None = None
    env: str = ""
    strict_vars: bool = False



class RunFlowReq(BaseModel):
    flow_id: str
    project_id: str = "hub"
    env: str = ""
    resources_config: dict[str, dict[str, Any]] | None = None



class SaveScriptReq(BaseModel):
    content: str = ""
    validate_syntax: bool = True



class JobInputReq(BaseModel):
    prompt_id: str = ""
    action: str = "confirm"  # confirm | reject
    choice: Any = ""
    comment: str = ""



class CreateFolderReq(BaseModel):
    path: str



class PluginDirsReq(BaseModel):
    dirs: list[str] = []



class RenameItemReq(BaseModel):
    kind: str  # "flow" | "script" | "env"
    old_id: str
    new_id: str

