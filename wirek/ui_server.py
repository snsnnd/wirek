# -*- coding: utf-8 -*-
"""
wirek Web 后端启动入口（轻量组装层）：
  - 核心路由拆分在 wirek/api/{plugins,projects,flows,jobs,events}_routes.py
  - 插件扩展路由通过 PluginRegistry.mount_routers() 动态挂载
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from .workspace import flow_store
from .api import configure_api_deps, mount_core_routers
from .api.deps import safe_project_enabled
from .core import default_root_dir, get_default_registry
from .runtime import JobManager
from .runtime.triggers import TriggerStore, ensure_scheduler

DIST_DIR = Path(__file__).resolve().parent / "web" / "dist"


def _root() -> Path:
    return default_root_dir()


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    """服务端充当 Trigger 宿主：启动时若已有活动 Trigger 就拉起常驻调度器。

    运行期新建的 Trigger 由 API / MCP 侧调用 `ensure_scheduler` 按需拉起，
    所以这里只负责「重启后恢复」与「退出时优雅停机」。设 `WIREK_DISABLE_TRIGGERS=1`
    可整体关闭调度。
    """
    scheduler = None
    try:
        store = TriggerStore(_root() / ".wirek_triggers.sqlite3")
        if store.list_triggers(status="active", limit=1):
            scheduler = ensure_scheduler(_root())
    except Exception:
        scheduler = None
    try:
        yield
    finally:
        if scheduler is not None:
            scheduler.stop()


app = FastAPI(title="wirek Studio · 通用插件化工作台", lifespan=_lifespan)
if (DIST_DIR / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(DIST_DIR / "assets")), name="assets")
JOB_MANAGER = JobManager(db_path=default_root_dir() / ".wirek_runtime.db")


configure_api_deps(
    root_fn=lambda: _root(),
    job_manager_fn=lambda: JOB_MANAGER,
)
mount_core_routers(app)

get_default_registry().catalog.mount_routers(
    app,
    {
        "registry": get_default_registry(),
        "root_dir": lambda: _root(),
        "jobs": JOB_MANAGER,
        "safe_project_enabled": safe_project_enabled,
        "flow_store": flow_store,
    },
)


@app.get("/", response_class=HTMLResponse)
def index():
    dist_idx = DIST_DIR / "index.html"
    if dist_idx.is_file():
        return HTMLResponse(dist_idx.read_text(encoding="utf-8"))
    return HTMLResponse(
        "前端产物缺失，请先在 frontend/ 目录执行 npm ci && npm run build",
        status_code=503,
    )
