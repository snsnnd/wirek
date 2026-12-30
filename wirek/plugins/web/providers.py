# -*- coding: utf-8 -*-
"""
内置零依赖联网搜索提供方与安全网页抓取工具（web.providers）。
"""
from __future__ import annotations

import html
import ipaddress
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any

from .protocol import SearchResponse, SearchResult, WebSearchProvider

DEFAULT_USER_AGENT = "Mozilla/5.0 (compatible; wirek-web/1.0)"
_CAPTCHA_MARKERS = ("anomaly-modal", "g-recaptcha", "hcaptcha", "cf-turnstile", "verify you are human")


def is_cancelled(cancel_token: Any) -> bool:
    return cancel_token is not None and bool(getattr(cancel_token, "cancelled", False))


def sanitize_error(exc: Exception, secrets: list[str] | None = None) -> str:
    msg = f"{type(exc).__name__}: {exc}"
    for s in secrets or []:
        if s and len(s) >= 2:
            msg = msg.replace(s, "***")
    return msg


def validate_public_url(url: str, *, allow_private_ips: bool = False) -> tuple[bool, str]:
    """校验 URL 协议与目标地址，默认拦截内网/回环/元数据 IP 以防 SSRF。"""
    raw = str(url or "").strip()
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        return False, f"仅支持 http/https URL，收到: {parsed.scheme or '空'}"
    host = parsed.hostname
    if not host:
        return False, f"URL 缺少合法主机名: {raw}"
    if allow_private_ips:
        return True, ""

    lower_host = host.lower().strip("[]")
    if lower_host in ("localhost", "localhost.localdomain") or lower_host.endswith(".local"):
        return False, f"SSRF 防护已拦截本地主机: {host}（如需访问本地服务请显式开启 allow_private_ips）"

    try:
        ip_obj = ipaddress.ip_address(lower_host)
        if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast:
            return False, f"SSRF 防护已拦截非公网 IP: {host}"
        return True, ""
    except ValueError:
        pass

    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except Exception:
        return True, ""

    for info in infos:
        addr = info[4][0]
        try:
            ip_obj = ipaddress.ip_address(addr)
        except ValueError:
            continue
        if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast:
            return False, f"SSRF 防护已拦截解析到非公网 IP ({addr}) 的主机: {host}"
    return True, ""


class _TextExtractor(HTMLParser):
    """零依赖 HTML 正文提取器，自动跳过 script/style/noscript/svg。"""

    _SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "template"})
    _BLOCK_TAGS = frozenset({"p", "div", "section", "article", "header", "footer", "li", "tr", "br", "h1", "h2", "h3", "h4", "h5", "h6", "pre"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._in_title = False
        self.title_parts: list[str] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if t == "title":
            self._in_title = True
        elif t in self._BLOCK_TAGS and self._skip_depth == 0:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self._SKIP_TAGS and self._skip_depth > 0:
            self._skip_depth -= 1
            return
        if t == "title":
            self._in_title = False
        elif t in self._BLOCK_TAGS and self._skip_depth == 0:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        self.parts.append(data)

    def get_result(self) -> tuple[str, str]:
        title = re.sub(r"\s+", " ", "".join(self.title_parts)).strip()
        raw = "".join(self.parts)
        lines = [re.sub(r"[ \t\r\f\v]+", " ", ln).strip() for ln in raw.splitlines()]
        compact = "\n".join(ln for ln in lines if ln)
        return title, compact


def extract_html_text(raw_html: str) -> tuple[str, str]:
    parser = _TextExtractor()
    parser.feed(raw_html)
    parser.close()
    return parser.get_result()


def parse_duckduckgo_html(raw_html: str, max_results: int = 5) -> list[SearchResult]:
    """解析 DuckDuckGo HTML 搜索结果页（兼容 redirect uddg= 参数）。"""
    results: list[SearchResult] = []
    # 匹配 result__a 链接及随后的 result__snippet
    blocks = re.split(r'class=["\'][^"\']*result__body[^"\']*["\']', raw_html)
    for blk in blocks[1:]:
        link_m = re.search(r'<a[^>]*class=["\'][^"\']*result__a[^"\']*["\'][^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', blk, re.S)
        if not link_m:
            continue
        href = html.unescape(link_m.group(1)).strip()
        # 解包 DuckDuckGo 跳转链接 //duckduckgo.com/l/?uddg=...
        if "uddg=" in href:
            parsed = urllib.parse.urlparse(href if "://" in href else f"https:{href}")
            qs = urllib.parse.parse_qs(parsed.query)
            if qs.get("uddg"):
                href = urllib.parse.unquote(qs["uddg"][0])
        title = re.sub(r"<[^>]+>", "", html.unescape(link_m.group(2)))
        title = re.sub(r"\s+", " ", title).strip()
        snip_m = re.search(r'class=["\'][^"\']*result__snippet[^"\']*["\'][^>]*>(.*?)</(?:a|div|span)>', blk, re.S)
        snippet = ""
        if snip_m:
            snippet = re.sub(r"<[^>]+>", "", html.unescape(snip_m.group(1)))
            snippet = re.sub(r"\s+", " ", snippet).strip()
        if title and href.startswith(("http://", "https://")):
            results.append(SearchResult(title=title, url=href, snippet=snippet))
            if len(results) >= max_results:
                break
    return results


class DuckDuckGoProvider(WebSearchProvider):
    name = "duckduckgo"
    display_name = "DuckDuckGo（免 API Key）"
    description = "通过 DuckDuckGo HTML 接口检索公开网页（免 Key，若目标站触发验证将直接失败返回）"
    requires_api_key = False

    def search(
        self,
        query: str,
        *,
        max_results: int = 5,
        config: dict[str, Any] | None = None,
        cancel_token: Any = None,
    ) -> SearchResponse:
        t0 = time.perf_counter()
        if is_cancelled(cancel_token):
            return SearchResponse(ok=False, provider=self.name, query=query, error="任务已取消")
        cfg = config or {}
        base_url = str(cfg.get("base_url") or "https://html.duckduckgo.com/html/").strip()
        timeout = max(1.0, float(cfg.get("timeout", 12.0)))
        ua = str(cfg.get("user_agent") or DEFAULT_USER_AGENT)
        body = urllib.parse.urlencode({"q": query}).encode("utf-8")
        req = urllib.request.Request(
            base_url,
            data=body,
            headers={
                "User-Agent": ua,
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(512 * 1024).decode("utf-8", errors="replace")
            low = raw.lower()
            if any(m in low for m in _CAPTCHA_MARKERS):
                return SearchResponse(
                    ok=False,
                    provider=self.name,
                    query=query,
                    error="搜索结果页触发反爬/人机验证，已停止请求；建议配置 Tavily 或 Serper API Key。",
                    duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                )
            items = parse_duckduckgo_html(raw, max_results=max(1, min(20, max_results)))
            return SearchResponse(
                ok=True,
                provider=self.name,
                query=query,
                results=items,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )
        except Exception as exc:
            return SearchResponse(
                ok=False,
                provider=self.name,
                query=query,
                error=sanitize_error(exc),
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )


class TavilyProvider(WebSearchProvider):
    name = "tavily"
    display_name = "Tavily Search API"
    description = "面向 Agent 的联网检索 API（需配置 api_key 或环境变量 TAVILY_API_KEY）"
    requires_api_key = True

    def search(
        self,
        query: str,
        *,
        max_results: int = 5,
        config: dict[str, Any] | None = None,
        cancel_token: Any = None,
    ) -> SearchResponse:
        t0 = time.perf_counter()
        if is_cancelled(cancel_token):
            return SearchResponse(ok=False, provider=self.name, query=query, error="任务已取消")
        cfg = config or {}
        api_key = str(cfg.get("api_key") or "").strip()
        if not api_key:
            return SearchResponse(ok=False, provider=self.name, query=query, error="Tavily 缺少 api_key（或 TAVILY_API_KEY）")
        endpoint = str(cfg.get("base_url") or "https://api.tavily.com/search").strip()
        timeout = max(1.0, float(cfg.get("timeout", 15.0)))
        payload = {
            "api_key": api_key,
            "query": query,
            "max_results": max(1, min(20, max_results)),
            "include_answer": False,
        }
        req = urllib.request.Request(
            endpoint,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": DEFAULT_USER_AGENT},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read(512 * 1024).decode("utf-8", errors="replace"))
            items = [
                SearchResult(
                    title=str(r.get("title") or ""),
                    url=str(r.get("url") or ""),
                    snippet=str(r.get("content") or ""),
                    score=float(r["score"]) if r.get("score") is not None else None,
                )
                for r in (data.get("results") or [])
                if isinstance(r, dict) and r.get("url")
            ][:max_results]
            return SearchResponse(
                ok=True,
                provider=self.name,
                query=query,
                results=items,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )
        except Exception as exc:
            return SearchResponse(
                ok=False,
                provider=self.name,
                query=query,
                error=sanitize_error(exc, secrets=[api_key]),
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )


class SerperProvider(WebSearchProvider):
    name = "serper"
    display_name = "Serper (Google Search API)"
    description = "Google 搜索 REST 封装（需配置 api_key 或环境变量 SERPER_API_KEY）"
    requires_api_key = True

    def search(
        self,
        query: str,
        *,
        max_results: int = 5,
        config: dict[str, Any] | None = None,
        cancel_token: Any = None,
    ) -> SearchResponse:
        t0 = time.perf_counter()
        if is_cancelled(cancel_token):
            return SearchResponse(ok=False, provider=self.name, query=query, error="任务已取消")
        cfg = config or {}
        api_key = str(cfg.get("api_key") or "").strip()
        if not api_key:
            return SearchResponse(ok=False, provider=self.name, query=query, error="Serper 缺少 api_key（或 SERPER_API_KEY）")
        endpoint = str(cfg.get("base_url") or "https://google.serper.dev/search").strip()
        timeout = max(1.0, float(cfg.get("timeout", 15.0)))
        req = urllib.request.Request(
            endpoint,
            data=json.dumps({"q": query, "num": max(1, min(20, max_results))}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-API-KEY": api_key, "User-Agent": DEFAULT_USER_AGENT},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read(512 * 1024).decode("utf-8", errors="replace"))
            items = [
                SearchResult(
                    title=str(r.get("title") or ""),
                    url=str(r.get("link") or ""),
                    snippet=str(r.get("snippet") or ""),
                )
                for r in (data.get("organic") or [])
                if isinstance(r, dict) and r.get("link")
            ][:max_results]
            return SearchResponse(
                ok=True,
                provider=self.name,
                query=query,
                results=items,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )
        except Exception as exc:
            return SearchResponse(
                ok=False,
                provider=self.name,
                query=query,
                error=sanitize_error(exc, secrets=[api_key]),
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )


class MemorySearchProvider(WebSearchProvider):
    """内存模拟检索提供方（供单元测试与离线验证使用）。"""

    name = "memory"
    display_name = "内存模拟搜索（测试）"
    description = "返回预置的模拟搜索结果，不发起外网请求"
    requires_api_key = False

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.fixture_results: list[SearchResult] = []
        self.queries: list[str] = []

    def seed(self, items: list[dict[str, Any]]) -> None:
        with self._lock:
            self.fixture_results = [
                SearchResult(title=str(x.get("title") or ""), url=str(x.get("url") or ""), snippet=str(x.get("snippet") or ""))
                for x in items
            ]

    def search(
        self,
        query: str,
        *,
        max_results: int = 5,
        config: dict[str, Any] | None = None,
        cancel_token: Any = None,
    ) -> SearchResponse:
        if is_cancelled(cancel_token):
            return SearchResponse(ok=False, provider=self.name, query=query, error="任务已取消")
        with self._lock:
            self.queries.append(query)
            items = list(self.fixture_results[:max_results])
        return SearchResponse(ok=True, provider=self.name, query=query, results=items)
