# -*- coding: utf-8 -*-
"""
通用模型厂商列表拉取（零新增第三方依赖）。

支持：
  - openai / openai_compatible（兼容 DeepSeek / 硅基流动 / Ollama / vLLM / OpenRouter 等）
  - openai_siwc（复用现有 ChatGPT 订阅 OAuth list_siwc_models）
  - anthropic（GET /v1/models，x-api-key + anthropic-version）
  - gemini（GET /v1beta/models，自动去除 models/ 前缀并优先保留 generateContent 模型）
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Any


def _sanitize(msg: str, secrets: list[str]) -> str:
    out = msg
    for s in secrets:
        if s and len(s) >= 2:
            out = out.replace(s, "***")
    return out


def _normalize_openai_models_url(base_url: str) -> str:
    raw = (base_url or "https://api.openai.com/v1").strip().rstrip("/")
    if raw.endswith("/models"):
        return raw
    if raw.endswith("/v1") or "/v1/" in raw:
        return f"{raw}/models"
    return f"{raw}/v1/models"


def _normalize_anthropic_models_url(base_url: str) -> str:
    raw = (base_url or "https://api.anthropic.com").strip().rstrip("/")
    if raw.endswith("/models"):
        return raw
    if raw.endswith("/v1"):
        return f"{raw}/models"
    return f"{raw}/v1/models"


def _normalize_gemini_models_url(base_url: str, api_key: str) -> str:
    raw = (base_url or "https://generativelanguage.googleapis.com").strip().rstrip("/")
    if raw.endswith("/v1beta") or raw.endswith("/v1"):
        url = f"{raw}/models"
    else:
        url = f"{raw}/v1beta/models"
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}key={api_key}"


def resolve_fallback_api_key(provider: str, base_url: str = "") -> str:
    p = (provider or "").strip().lower()
    bu = (base_url or "").lower()
    candidates: list[str] = []
    if p == "anthropic":
        candidates = ["ANTHROPIC_API_KEY"]
    elif p == "gemini":
        candidates = ["GEMINI_API_KEY", "GOOGLE_API_KEY"]
    elif p == "openai_compatible":
        if "deepseek" in bu:
            candidates = ["DEEPSEEK_API_KEY", "OPENAI_API_KEY"]
        else:
            candidates = ["OPENAI_API_KEY", "DEEPSEEK_API_KEY"]
    else:
        candidates = ["OPENAI_API_KEY"]
    candidates.append("WIREK_LLM_API_KEY")
    for env_k in candidates:
        v = str(os.environ.get(env_k) or "").strip()
        if v:
            return v
    return ""


def _http_get_json(url: str, headers: dict[str, str], timeout_s: float, secrets: list[str]) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"Accept": "application/json", **headers}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=max(2.0, timeout_s)) as resp:
            raw = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
            return json.loads(raw)
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise RuntimeError(_sanitize(f"HTTP {exc.code}: {body or exc.reason}", secrets)) from exc
    except Exception as exc:
        raise RuntimeError(_sanitize(f"请求模型列表失败: {exc}", secrets)) from exc


def fetch_provider_models(
    provider: str,
    *,
    base_url: str = "",
    api_key: str = "",
    timeout_s: float = 12.0,
) -> list[dict[str, str]]:
    """向指定厂商接口拉取可用模型列表，返回去重排序后的 [{id, label}]。"""
    p = (provider or "openai").strip().lower()
    if p == "mock":
        raise ValueError("不支持为已移除的 mock 选项拉取模型")

    if p == "openai_siwc":
        from .siwc_auth import SiwcTokenStore, list_siwc_models

        raw_items = list_siwc_models(store=SiwcTokenStore())
        out: list[dict[str, str]] = []
        for it in raw_items or []:
            if isinstance(it, str):
                out.append({"id": it, "label": it})
            elif isinstance(it, dict) and it.get("id"):
                mid = str(it["id"])
                out.append({"id": mid, "label": str(it.get("label") or mid)})
        return out

    key = str(api_key or "").strip() or resolve_fallback_api_key(p, base_url)
    secrets = [key] if key else []

    if p in ("openai", "openai_compatible"):
        url = _normalize_openai_models_url(base_url)
        headers: dict[str, str] = {}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        elif "localhost" not in url and "127.0.0.1" not in url:
            raise ValueError(f"缺少 API Key（请填写 llm_api_key 或配置环境变量）")
        data = _http_get_json(url, headers, timeout_s, secrets)
        rows = data.get("data") if isinstance(data, dict) else []
        ids = sorted({str(r.get("id") or "").strip() for r in (rows or []) if isinstance(r, dict) and r.get("id")})
        return [{"id": mid, "label": mid} for mid in ids]

    if p == "anthropic":
        if not key:
            raise ValueError("Anthropic 缺少 API Key（请填写 llm_api_key 或 ANTHROPIC_API_KEY）")
        url = _normalize_anthropic_models_url(base_url)
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        data = _http_get_json(url, headers, timeout_s, secrets)
        rows = data.get("data") if isinstance(data, dict) else []
        out = []
        seen: set[str] = set()
        for r in rows or []:
            if not isinstance(r, dict) or not r.get("id"):
                continue
            mid = str(r["id"]).strip()
            if mid in seen:
                continue
            seen.add(mid)
            dname = str(r.get("display_name") or "").strip()
            out.append({"id": mid, "label": f"{mid} ({dname})" if dname and dname != mid else mid})
        return sorted(out, key=lambda x: x["id"])

    if p == "gemini":
        if not key:
            raise ValueError("Gemini 缺少 API Key（请填写 llm_api_key 或 GEMINI_API_KEY）")
        url = _normalize_gemini_models_url(base_url, key)
        data = _http_get_json(url, {}, timeout_s, secrets)
        rows = data.get("models") if isinstance(data, dict) else []
        out = []
        seen = set()
        for r in rows or []:
            if not isinstance(r, dict) or not r.get("name"):
                continue
            methods = r.get("supportedGenerationMethods")
            if isinstance(methods, list) and methods and "generateContent" not in methods:
                continue
            mid = str(r["name"]).strip()
            if mid.startswith("models/"):
                mid = mid[len("models/") :]
            if not mid or mid in seen:
                continue
            seen.add(mid)
            dname = str(r.get("displayName") or "").strip()
            out.append({"id": mid, "label": f"{mid} ({dname})" if dname and dname != mid else mid})
        return sorted(out, key=lambda x: x["id"])

    raise ValueError(f"不支持的模型提供商: {p}")
