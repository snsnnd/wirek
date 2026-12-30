# -*- coding: utf-8 -*-
"""后台 Trigger 调度器 REST API 路由（/api/triggers）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from ..core.triggers import TriggerStore
from . import deps

router = APIRouter()


class CreateTriggerReq(BaseModel):
    project_id: str = "default"
    flow_id: str
    env: str = ""
    vars: dict[str, Any] = Field(default_factory=dict)
    delay_s: float = 0.0
    interval_s: float = 0.0
    max_runs: int | None = None
    stop_on_success: bool = False
    note: str = ""


def _store() -> TriggerStore:
    return TriggerStore(deps.get_root() / ".wirek_triggers.sqlite3")


@router.get("/api/triggers")
def api_list_triggers(project_id: str = "", status: str = "", limit: int = 100) -> dict[str, Any]:
    return {"triggers": _store().list_triggers(project_id=project_id, status=status, limit=limit)}


@router.post("/api/triggers")
def api_create_trigger(req: CreateTriggerReq) -> dict[str, Any]:
    try:
        trig = _store().create(
            project_id=req.project_id,
            flow_id=req.flow_id,
            env=req.env,
            vars_override=req.vars,
            delay_s=req.delay_s,
            interval_s=req.interval_s,
            max_runs=req.max_runs,
            stop_on_success=req.stop_on_success,
            note=req.note,
        )
        return {"ok": True, "trigger": trig}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/api/triggers/{trigger_id}/cancel")
def api_cancel_trigger(trigger_id: str) -> dict[str, Any]:
    res = _store().cancel(trigger_id)
    if res is None:
        raise HTTPException(status_code=404, detail=f"未找到 Trigger: {trigger_id}")
    return {"ok": True, "trigger": res}
