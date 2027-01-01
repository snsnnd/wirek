# -*- coding: utf-8 -*-
"""
通用联网搜索与网页抓取插件（web）。

零新增第三方依赖（纯 Python 标准库）：
  - web.search    — 统一联网搜索（自动选择显式 provider / WebResource / tavily / serper / duckduckgo）
  - web.fetch     — 安全网页抓取与 HTML 正文提取（默认内置 SSRF 私网拦截、大小/超时上限、反爬 fail-closed）
  - web.providers — 查询当前已注册搜索提供方与 Key 配置状态（不返回密钥）
"""
from __future__ import annotations

import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ...core.contracts import ResourcePlugin, StepPlugin, StepResult
from ...core.registry import PluginRegistry
from .protocol import (
    WEB_SCHEMA_VERSION,
    SearchResponse,
    SearchResult,
    WebSearchProvider,
    get_search_provider,
    list_search_providers,
    register_search_provider,
    unregister_search_provider,
)
from .providers import (
    DEFAULT_USER_AGENT,
    DuckDuckGoProvider,
    MemorySearchProvider,
    SerperProvider,
    TavilyProvider,
    _CAPTCHA_MARKERS,
    extract_html_text,
    is_cancelled,
    parse_duckduckgo_html,
    sanitize_error,
    validate_public_url,
)

PACK_META = {
    "id": "web",
    "name": "联网搜索与抓取",
    "description": "零依赖联网搜索（DuckDuckGo / Tavily / Serper / 可扩展）与带 SSRF 防护的网页正文抓取",
    "locked": False,
    "order": 34,
}

_BUILTIN_MEMORY_PROVIDER = MemorySearchProvider()


def _ensure_builtin_providers() -> None:
    if get_search_provider("duckduckgo") is None:
        register_search_provider("duckduckgo", DuckDuckGoProvider())
    if get_search_provider("tavily") is None:
        register_search_provider("tavily", TavilyProvider())
    if get_search_provider("serper") is None:
        register_search_provider("serper", SerperProvider())
    if get_search_provider("memory") is None:
        register_search_provider("memory", _BUILTIN_MEMORY_PROVIDER)


class WebResource(ResourcePlugin):
    resource_type = "web"
    display_name = "联网搜索与抓取配置"
    description = "集中配置默认搜索提供方、API Key、超时与 SSRF 策略"
    config_schema = {
        "type": "object",
        "properties": {
            "provider": {"type": "string", "title": "默认搜索引擎（duckduckgo / tavily / serper）"},
            "api_key": {"type": "string", "title": "搜索 API Key（可选，留空读环境变量）"},
            "base_url": {"type": "string", "title": "自定义搜索 Endpoint（可选）"},
            "timeout": {"type": "number", "title": "默认超时(秒)", "default": 12.0},
            "max_bytes": {"type": "integer", "title": "单页最大读取字节数", "default": 524288},
            "user_agent": {"type": "string", "title": "User-Agent（可选）"},
            "allow_private_ips": {"type": "boolean", "title": "允许访问内网/回环 IP（默认拒绝）", "default": False},
        },
    }

    def __init__(self) -> None:
        self.config: dict[str, Any] = {}

    def connect(self, config: dict[str, Any]) -> None:
        self.config = dict(config or {})

    def disconnect(self) -> None:
        pass

    def identity(self) -> dict[str, Any]:
        return {
            "resource_type": "web",
            "provider": str(self.config.get("provider") or ""),
            "has_api_key": bool(self.config.get("api_key")),
        }


def _find_web_resource(ctx: Any) -> WebResource | None:
    resources = getattr(ctx, "resources", None)
    if not isinstance(resources, dict):
        return None
    for v in resources.values():
        if isinstance(v, WebResource) or getattr(v, "resource_type", "") == "web":
            return v
    return None


def _env_or_var(ctx: Any, var_key: str, env_key: str) -> str:
    vars_map = getattr(ctx, "vars", None)
    if isinstance(vars_map, dict) and vars_map.get(var_key):
        return str(vars_map[var_key]).strip()
    return str(os.environ.get(env_key) or "").strip()


def _resolve_search_target(ctx: Any, params: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    wres = _find_web_resource(ctx)
    cfg: dict[str, Any] = dict(wres.config) if wres is not None else {}
    req_proto = str(params.get("provider") or cfg.get("provider") or "").strip().lower()
    if params.get("timeout_s") not in (None, ""):
        cfg["timeout"] = float(params["timeout_s"])
    if params.get("api_key"):
        cfg["api_key"] = str(params["api_key"]).strip()

    if not req_proto:
        if cfg.get("api_key"):
            req_proto = "tavily"
        elif _env_or_var(ctx, "tavily_api_key", "TAVILY_API_KEY"):
            req_proto = "tavily"
        elif _env_or_var(ctx, "serper_api_key", "SERPER_API_KEY"):
            req_proto = "serper"
        else:
            req_proto = "duckduckgo"

    if not cfg.get("api_key"):
        if req_proto == "tavily":
            cfg["api_key"] = _env_or_var(ctx, "tavily_api_key", "TAVILY_API_KEY")
        elif req_proto == "serper":
            cfg["api_key"] = _env_or_var(ctx, "serper_api_key", "SERPER_API_KEY")

    return req_proto, cfg


class WebSearchStep(StepPlugin):
    action = "web.search"
    label = "联网搜索"
    group = "联网与检索"
    lane = "web"
    color = "#2563eb"
    ports = ["out", "fail"]
    description = (
        "执行联网检索并返回标准化结果列表 [{title, url, snippet}]。"
        "支持自动按环境变量选用 tavily / serper，否则默认使用免 Key 的 duckduckgo。"
    )

    params_schema = {
        "type": "object",
        "required": ["query"],
        "properties": {
            "query": {"type": "string", "title": "搜索关键词"},
            "max_results": {"type": "integer", "title": "最大返回条数", "default": 5},
            "provider": {"type": "string", "title": "搜索引擎（可选：duckduckgo / tavily / serper / memory）"},
            "timeout_s": {"type": "number", "title": "超时时间(秒，可选)"},
            "api_key": {"type": "string", "title": "临时覆盖 API Key（可选）"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _ensure_builtin_providers()
        query = str(params.get("query") or "").strip()
        if not query:
            return StepResult(ok=False, error="搜索关键词 query 不能为空", next_port="fail")
        max_results = max(1, min(20, int(params.get("max_results") or 5)))
        prov_name, cfg = _resolve_search_target(ctx, params)
        provider = get_search_provider(prov_name)
        if provider is None:
            available = ", ".join(p["name"] for p in list_search_providers()) or "无"
            return StepResult(
                ok=False,
                error=f"未注册的搜索提供方: '{prov_name}'（可用: {available}）",
                next_port="fail",
            )
        resp = provider.search(
            query,
            max_results=max_results,
            config=cfg,
            cancel_token=getattr(ctx, "cancel_token", None),
        )
        data = resp.to_dict()
        return StepResult(
            ok=resp.ok,
            actual=data,
            output_var=data,
            error=resp.error,
            duration_ms=resp.duration_ms,
            next_port="out" if resp.ok else "fail",
        )


class WebFetchStep(StepPlugin):
    action = "web.fetch"
    label = "抓取网页正文"
    group = "联网与检索"
    lane = "web"
    color = "#1d4ed8"
    ports = ["out", "fail"]
    description = (
        "抓取指定 http/https URL 并提取纯文本正文（默认启用 SSRF 私网拦截、字节数上限与反爬 fail-closed）。"
    )

    params_schema = {
        "type": "object",
        "required": ["url"],
        "properties": {
            "url": {"type": "string", "title": "目标网页 URL"},
            "max_chars": {"type": "integer", "title": "最大返回字符数", "default": 12000},
            "raw": {"type": "boolean", "title": "保留原始响应文本（不剥离 HTML 标签）", "default": False},
            "timeout_s": {"type": "number", "title": "超时时间(秒)", "default": 12.0},
            "allow_private_ips": {"type": "boolean", "title": "允许访问内网/回环 IP（默认拒绝）", "default": False},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        cancel_token = getattr(ctx, "cancel_token", None)
        if is_cancelled(cancel_token):
            return StepResult(ok=False, error="任务已取消", next_port="fail")

        url = str(params.get("url") or "").strip()
        wres = _find_web_resource(ctx)
        wcfg = dict(wres.config) if wres is not None else {}
        allow_private = bool(params.get("allow_private_ips", wcfg.get("allow_private_ips", False)))
        ok_url, url_err = validate_public_url(url, allow_private_ips=allow_private)
        if not ok_url:
            return StepResult(
                ok=False,
                error=url_err,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                next_port="fail",
            )

        timeout = max(0.5, float(params.get("timeout_s") or wcfg.get("timeout", 12.0)))
        max_bytes = max(1024, int(wcfg.get("max_bytes", 524288)))
        max_chars = max(200, int(params.get("max_chars") or 12000))
        keep_raw = bool(params.get("raw", False))
        ua = str(wcfg.get("user_agent") or DEFAULT_USER_AGENT)

        req = urllib.request.Request(url, headers={"User-Agent": ua}, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = int(resp.status)
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                raw_bytes = resp.read(max_bytes)
                charset = resp.headers.get_content_charset() or "utf-8"
                body_str = raw_bytes.decode(charset, errors="replace")
            if status < 200 or status >= 300:
                return StepResult(
                    ok=False,
                    error=f"HTTP 状态异常: {status}",
                    duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                    next_port="fail",
                )
            title = ""
            if not keep_raw and "html" in ctype:
                if any(m in body_str.lower() for m in _CAPTCHA_MARKERS):
                    return StepResult(
                        ok=False,
                        error="目标网页触发反爬/人机验证，已停止抓取。",
                        duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                        next_port="fail",
                    )
                title, content = extract_html_text(body_str)
            else:
                content = body_str
            truncated = len(content) > max_chars
            out = {
                "ok": True,
                "url": url,
                "status_code": status,
                "content_type": ctype,
                "title": title,
                "content": content[:max_chars],
                "truncated": truncated,
                "chars": len(content),
            }
            return StepResult(
                ok=True,
                actual=out,
                output_var=out,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                next_port="out",
            )
        except urllib.error.HTTPError as exc:
            return StepResult(
                ok=False,
                error=f"HTTP 错误 {exc.code}: {exc.reason}",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                next_port="fail",
            )
        except Exception as exc:
            return StepResult(
                ok=False,
                error=sanitize_error(exc),
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                next_port="fail",
            )


class WebProvidersStep(StepPlugin):
    action = "web.providers"
    label = "查询搜索提供方"
    group = "联网与检索"
    lane = "web"
    color = "#3b82f6"
    ports = ["out"]
    description = "列出当前已注册的联网搜索提供方及 API Key 配置状态（不返回密钥原文）"

    params_schema = {"type": "object", "properties": {}}

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _ensure_builtin_providers()
        payload = {
            "schema_version": WEB_SCHEMA_VERSION,
            "providers": list_search_providers(),
            "env_keys_configured": {
                "tavily": bool(_env_or_var(ctx, "tavily_api_key", "TAVILY_API_KEY")),
                "serper": bool(_env_or_var(ctx, "serper_api_key", "SERPER_API_KEY")),
            },
        }
        return StepResult(ok=True, actual=payload, output_var=payload, next_port="out")


def register(registry: PluginRegistry) -> None:
    _ensure_builtin_providers()
    registry.register_resource(WebResource)
    registry.register_step(WebSearchStep())
    registry.register_step(WebFetchStep())
    registry.register_step(WebProvidersStep())
    registry.catalog.register_mcp_tool(
        "web_list_providers",
        "列出已注册的联网搜索提供方及是否已配置 API Key（不返回密钥）",
        {"type": "object", "properties": {}},
        lambda _args, _mcp_ctx: {
            "ok": True,
            "schema_version": WEB_SCHEMA_VERSION,
            "providers": list_search_providers(),
            "env_keys_configured": {
                "tavily": bool(os.environ.get("TAVILY_API_KEY")),
                "serper": bool(os.environ.get("SERPER_API_KEY")),
            },
        },
    )
    skill_path = Path(__file__).parent / "skills" / "web-research" / "SKILL.md"
    if skill_path.is_file():
        registry.catalog.register_skill(
            "web-research",
            path=skill_path,
            content=skill_path.read_text(encoding="utf-8"),
        )


__all__ = [
    "PACK_META",
    "WEB_SCHEMA_VERSION",
    "SearchResult",
    "SearchResponse",
    "WebSearchProvider",
    "WebResource",
    "WebSearchStep",
    "WebFetchStep",
    "WebProvidersStep",
    "DuckDuckGoProvider",
    "TavilyProvider",
    "SerperProvider",
    "MemorySearchProvider",
    "register_search_provider",
    "unregister_search_provider",
    "get_search_provider",
    "list_search_providers",
    "extract_html_text",
    "parse_duckduckgo_html",
    "validate_public_url",
    "register",
]
