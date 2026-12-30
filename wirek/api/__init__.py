# -*- coding: utf-8 -*-
"""wirek FastAPI 路由子包（按领域拆分为 plugins / projects / flows / jobs / events）。"""
from __future__ import annotations

from fastapi import FastAPI

from .deps import (
    CreateFolderReq,
    JobInputReq,
    PluginDirsReq,
    RenameItemReq,
    RunFlowReq,
    RunPlanReq,
    SaveScriptReq,
    configure_api_deps,
)
from .events_routes import _project_fs_snapshot, router as events_router
from .flows_routes import router as flows_router
from .jobs_routes import router as jobs_router
from .plugins_routes import router as plugins_router
from .projects_routes import router as projects_router
from .triggers_routes import router as triggers_router


def mount_core_routers(app: FastAPI) -> None:
    """挂载全部核心 API 路由。"""
    app.include_router(plugins_router)
    app.include_router(projects_router)
    app.include_router(flows_router)
    app.include_router(jobs_router)
    app.include_router(events_router)
    app.include_router(triggers_router)


__all__ = [
    "CreateFolderReq",
    "JobInputReq",
    "PluginDirsReq",
    "RenameItemReq",
    "RunFlowReq",
    "RunPlanReq",
    "SaveScriptReq",
    "_project_fs_snapshot",
    "configure_api_deps",
    "mount_core_routers",
]
