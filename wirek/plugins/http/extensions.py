# -*- coding: utf-8 -*-
"""
HTTP 插件的宿主扩展（Router Hook）：
  - POST /api/openapi/draft — 上传 OpenAPI 规范生成测试计划草稿
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, File, HTTPException, UploadFile

from .openapi_gen import generate_plan_draft


def build_http_openapi_router(api_ctx: dict[str, Any]) -> APIRouter:
    router = APIRouter()

    @router.post("/api/openapi/draft")
    async def api_openapi_draft(
        file: UploadFile = File(...),
        base_url: str = "",
        tag: str = "",
        path_prefix: str = "",
        project_id: str = "hub",
    ):
        raw = await file.read()
        try:
            draft = generate_plan_draft(
                file.filename or "openapi.json",
                raw,
                base_url=base_url,
                tag=tag,
                path_prefix=path_prefix,
            )
            draft["project_id"] = project_id
            return draft
        except Exception as e:
            raise HTTPException(400, str(e))

    return router
