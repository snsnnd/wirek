# -*- coding: utf-8 -*-
"""
联网搜索统一协议与提供方注册表（web.protocol）。

定位边界：
  - 仅定义搜索结果结构、SearchProvider 抽象与注册桥接函数；
  - 内置零依赖实现：duckduckgo（免 Key HTML）、tavily、serper、memory；
  - 外部插件可通过 register_search_provider("<name>", provider) 零修改接入其他搜索引擎或企业内网检索。
"""
from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any

WEB_SCHEMA_VERSION = "1.0"


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""
    score: float | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "title": self.title,
            "url": self.url,
            "snippet": self.snippet,
        }
        if self.score is not None:
            out["score"] = self.score
        return out


@dataclass
class SearchResponse:
    ok: bool
    provider: str = ""
    query: str = ""
    results: list[SearchResult] = field(default_factory=list)
    error: str = ""
    duration_ms: float = 0.0
    schema_version: str = WEB_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "provider": self.provider,
            "query": self.query,
            "count": len(self.results),
            "results": [r.to_dict() for r in self.results],
            "error": self.error,
            "duration_ms": self.duration_ms,
            "schema_version": self.schema_version,
        }


class WebSearchProvider(ABC):
    """联网搜索提供方协议基类。"""

    name: str = ""
    display_name: str = ""
    description: str = ""
    requires_api_key: bool = False

    @abstractmethod
    def search(
        self,
        query: str,
        *,
        max_results: int = 5,
        config: dict[str, Any] | None = None,
        cancel_token: Any = None,
    ) -> SearchResponse:
        """执行检索并返回标准化 SearchResponse（失败返回 ok=False + error，绝不泄露密钥）。"""


_LOCK = threading.RLock()
_PROVIDERS: dict[str, WebSearchProvider] = {}


def register_search_provider(name: str, provider: WebSearchProvider) -> None:
    key = str(name or getattr(provider, "name", "") or "").strip().lower()
    if not key:
        raise ValueError("search provider name 不能为空")
    with _LOCK:
        _PROVIDERS[key] = provider


def unregister_search_provider(name: str) -> None:
    key = str(name or "").strip().lower()
    with _LOCK:
        _PROVIDERS.pop(key, None)


def get_search_provider(name: str) -> WebSearchProvider | None:
    key = str(name or "").strip().lower()
    with _LOCK:
        return _PROVIDERS.get(key)


def list_search_providers() -> list[dict[str, Any]]:
    with _LOCK:
        items = sorted(_PROVIDERS.items(), key=lambda kv: kv[0])
    return [
        {
            "name": name,
            "display_name": str(getattr(p, "display_name", "") or name),
            "description": str(getattr(p, "description", "") or ""),
            "requires_api_key": bool(getattr(p, "requires_api_key", False)),
        }
        for name, p in items
    ]
