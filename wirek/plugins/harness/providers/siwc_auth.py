# -*- coding: utf-8 -*-
"""OpenAI Sign in with ChatGPT (SIWC) 本地 OAuth 2.0 PKCE 认证与 Token 自动刷新模块。

遵循 OpenAI 官方 SIWC 开源/本地客户端协议：
- 授权端点: https://auth.openai.com/api/accounts/authorize
- 令牌端点: https://auth.openai.com/api/accounts/oauth/token
- 资源标识: https://api.openai.com/v1
- Scope:    openid profile email offline_access resource.invoke chatgpt.tokens.use.direct
- 凭据严格保存在本机用户目录（默认 ~/.wirek/auth/openai_siwc.json，0600 权限）。
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
from pathlib import Path
from typing import Any

SIWC_AUTHORIZE_URL = "https://auth.openai.com/api/accounts/authorize"
SIWC_TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
SIWC_MODELS_URL = "https://api.openai.com/v1/models"
SIWC_WHAM_USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
SIWC_RESOURCE = "https://api.openai.com/v1"
SIWC_DYNAMIC_CLIENT_ID = "dynamic_agent_client"
SIWC_SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
SIWC_DEFAULT_AGENT_NAME = "Wirek"
SIWC_DEFAULT_CALLBACK_PORT = 1455
SIWC_CALLBACK_PATH = "/auth/callback"

_REFRESH_LOCK = threading.RLock()


def default_siwc_store_path() -> Path:
    env_p = str(os.environ.get("WIREK_SIWC_STORE_PATH") or "").strip()
    if env_p:
        return Path(env_p).expanduser()
    return Path.home() / ".wirek" / "auth" / "openai_siwc.json"


def generate_pkce_pair() -> tuple[str, str]:
    """生成 OAuth 2.0 PKCE (code_verifier, S256 code_challenge)。"""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def decode_jwt_payload(token: str) -> dict[str, Any]:
    """无依赖解析 JWT Payload（仅用于读取 nonce/sub/email/exp 等声明）。"""
    parts = str(token or "").split(".")
    if len(parts) < 2:
        return {}
    raw = parts[1]
    pad = "=" * (-len(raw) % 4)
    try:
        decoded = base64.urlsafe_b64decode((raw + pad).encode("ascii"))
        obj = json.loads(decoded.decode("utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


class SiwcTokenStore:
    """本机 SIWC OAuth 凭据存储（文件权限 0600，绝不上传或写入项目仓库）。"""

    def __init__(self, path: Path | str | None = None) -> None:
        self.path = Path(path).expanduser() if path else default_siwc_store_path()

    def load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def ensure_host_id(self) -> str:
        data = self.load()
        hid = str(data.get("ext_agent_host_id") or "").strip()
        if not hid:
            hid = str(uuid.uuid4())
            data["ext_agent_host_id"] = hid
            self.save(data)
        return hid

    def clear_tokens(self) -> bool:
        """清除已登录 Token，保留本机 ext_agent_host_id 以便下次复用主机标识。"""
        data = self.load()
        if not data:
            return False
        had_token = bool(data.get("access_token") or data.get("refresh_token"))
        hid = data.get("ext_agent_host_id")
        if hid:
            self.save({"ext_agent_host_id": hid})
        elif self.path.is_file():
            self.path.unlink()
        return had_token

    def status(self) -> dict[str, Any]:
        data = self.load()
        has_access = bool(data.get("access_token"))
        has_refresh = bool(data.get("refresh_token"))
        exp = float(data.get("expires_at") or 0.0)
        now = time.time()
        return {
            "authenticated": has_access or has_refresh,
            "access_token_valid": has_access and (exp == 0.0 or exp > now + 30.0),
            "has_refresh_token": has_refresh,
            "expires_at": exp,
            "expires_in_s": max(0, int(exp - now)) if exp > 0 else 0,
            "client_id": str(data.get("client_id") or ""),
            "account": data.get("account") or {},
            "scope": str(data.get("scope") or ""),
            "store_path": str(self.path),
        }


def build_authorize_url(
    redirect_uri: str,
    *,
    store: SiwcTokenStore | None = None,
    state: str,
    nonce: str,
    code_challenge: str,
    agent_name_hint: str = SIWC_DEFAULT_AGENT_NAME,
    authorize_url: str = SIWC_AUTHORIZE_URL,
) -> tuple[str, dict[str, str]]:
    """构造 SIWC 授权链接。首次注册走 dynamic_agent_client，复登复用已签发 client_id。"""
    st = store or SiwcTokenStore()
    saved = st.load()
    host_id = st.ensure_host_id()
    issued_client_id = str(saved.get("client_id") or "").strip()

    params: dict[str, str] = {
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": SIWC_SCOPES,
        "resource": SIWC_RESOURCE,
        "state": state,
        "nonce": nonce,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "ext_agent_host_id": host_id,
    }
    if issued_client_id:
        params["client_id"] = issued_client_id
        if saved.get("id_token"):
            params["id_token_hint"] = str(saved["id_token"])
        email = str((saved.get("account") or {}).get("email") or "").strip()
        if email:
            params["login_hint"] = email
    else:
        params["client_id"] = SIWC_DYNAMIC_CLIENT_ID
        params["agent_name_hint"] = agent_name_hint or SIWC_DEFAULT_AGENT_NAME

    url = f"{authorize_url}?{urllib.parse.urlencode(params)}"
    return url, params


def parse_callback_url(callback_url: str) -> dict[str, str]:
    """解析完整回调 URL（如 http://127.0.0.1:1455/auth/callback?code=...&state=...&client_id=...）。"""
    parsed = urllib.parse.urlparse(str(callback_url or "").strip())
    qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
    return {
        "code": (qs.get("code") or [""])[0],
        "state": (qs.get("state") or [""])[0],
        "client_id": (qs.get("client_id") or [""])[0],
        "error": (qs.get("error") or [""])[0],
        "error_description": (qs.get("error_description") or [""])[0],
    }


def _post_form(url: str, form_data: dict[str, str], timeout_s: float = 30.0) -> dict[str, Any]:
    encoded = urllib.parse.urlencode(form_data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=encoded,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return json.loads(body) if body.strip() else {}
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        raise RuntimeError(f"SIWC OAuth 令牌请求失败 (HTTP {exc.code}): {detail[:400]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"SIWC OAuth 网络请求失败: {exc.reason}") from exc


def exchange_code_for_tokens(
    *,
    code: str,
    code_verifier: str,
    redirect_uri: str,
    client_id: str,
    store: SiwcTokenStore | None = None,
    expected_nonce: str = "",
    token_url: str = SIWC_TOKEN_URL,
    timeout_s: float = 30.0,
) -> dict[str, Any]:
    """用授权码 + PKCE verifier 向 OpenAI 兑换 access_token / refresh_token 并落盘。"""
    if not code:
        raise ValueError("缺少授权码 code")
    if not client_id:
        raise ValueError("缺少已签发 client_id（请粘贴完整回调 URL）")

    payload = _post_form(
        token_url,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "code_verifier": code_verifier,
            "resource": SIWC_RESOURCE,
        },
        timeout_s=timeout_s,
    )
    access_token = str(payload.get("access_token") or "").strip()
    if not access_token:
        raise RuntimeError("SIWC 令牌响应缺少 access_token")

    id_token = str(payload.get("id_token") or "")
    claims = decode_jwt_payload(id_token) if id_token else {}
    if expected_nonce and claims.get("nonce") and str(claims.get("nonce")) != expected_nonce:
        raise RuntimeError("SIWC OIDC nonce 校验失败，已拒绝保存凭据")

    st = store or SiwcTokenStore()
    existing = st.load()
    host_id = st.ensure_host_id()
    expires_in = float(payload.get("expires_in") or 3600)
    now = time.time()

    account = {
        "sub": str(claims.get("sub") or (existing.get("account") or {}).get("sub") or ""),
        "email": str(claims.get("email") or (existing.get("account") or {}).get("email") or ""),
        "name": str(claims.get("name") or (existing.get("account") or {}).get("name") or ""),
    }
    record = {
        "auth_mode": "siwc",
        "ext_agent_host_id": host_id,
        "client_id": client_id,
        "access_token": access_token,
        "refresh_token": str(payload.get("refresh_token") or existing.get("refresh_token") or ""),
        "id_token": id_token or str(existing.get("id_token") or ""),
        "scope": str(payload.get("scope") or SIWC_SCOPES),
        "expires_at": now + expires_in,
        "updated_at": now,
        "account": account,
    }
    st.save(record)
    return st.status()


def refresh_access_token(
    store: SiwcTokenStore | None = None,
    *,
    token_url: str = SIWC_TOKEN_URL,
    timeout_s: float = 30.0,
) -> str:
    """使用 refresh_token 自动续期 SIWC access_token（线程安全）。"""
    st = store or SiwcTokenStore()
    with _REFRESH_LOCK:
        saved = st.load()
        refresh_tok = str(saved.get("refresh_token") or "").strip()
        client_id = str(saved.get("client_id") or "").strip()
        if not refresh_tok or not client_id:
            raise RuntimeError("尚未完成 Sign in with ChatGPT 登录或缺少 refresh_token，请先执行登录授权")

        payload = _post_form(
            token_url,
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_tok,
                "client_id": client_id,
                "resource": SIWC_RESOURCE,
            },
            timeout_s=timeout_s,
        )
        new_access = str(payload.get("access_token") or "").strip()
        if not new_access:
            raise RuntimeError("SIWC 刷新令牌响应缺少 access_token")

        expires_in = float(payload.get("expires_in") or 3600)
        now = time.time()
        saved["access_token"] = new_access
        if payload.get("refresh_token"):
            saved["refresh_token"] = str(payload["refresh_token"])
        if payload.get("id_token"):
            saved["id_token"] = str(payload["id_token"])
        if payload.get("scope"):
            saved["scope"] = str(payload["scope"])
        saved["expires_at"] = now + expires_in
        saved["updated_at"] = now
        st.save(saved)
        return new_access


def get_valid_access_token(
    store: SiwcTokenStore | None = None,
    *,
    leeway_s: float = 60.0,
    force_refresh: bool = False,
    token_url: str = SIWC_TOKEN_URL,
) -> str:
    """获取可用的 SIWC access_token；临近过期或强制刷新时自动续期。"""
    st = store or SiwcTokenStore()
    with _REFRESH_LOCK:
        saved = st.load()
        access_tok = str(saved.get("access_token") or "").strip()
        exp = float(saved.get("expires_at") or 0.0)
        if not force_refresh and access_tok and (exp == 0.0 or exp > time.time() + leeway_s):
            return access_tok
        if saved.get("refresh_token"):
            return refresh_access_token(st, token_url=token_url)
        if access_tok and not force_refresh:
            return access_tok
        raise RuntimeError(
            "未检测到有效的 Sign in with ChatGPT 授权凭据：请先运行 `wirek harness auth login` "
            "或在界面调用 /api/harness/auth/siwc/start 完成 ChatGPT 登录。"
        )


def list_siwc_models(
    *,
    store: SiwcTokenStore | None = None,
    access_token: str = "",
    models_url: str = SIWC_MODELS_URL,
    timeout_s: float = 20.0,
) -> list[dict[str, Any]]:
    """使用 SIWC Token 获取当前 ChatGPT 账号可见的模型列表。"""
    tok = access_token or get_valid_access_token(store)
    req = urllib.request.Request(
        models_url,
        headers={
            "Authorization": f"Bearer {tok}",
            "Accept": "application/json",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    raw_models = data.get("models") or data.get("data") or []
    out: list[dict[str, Any]] = []
    for item in raw_models:
        if not isinstance(item, dict):
            continue
        vis = item.get("visibility")
        if vis is not None and vis != "list":
            continue
        slug = str(item.get("slug") or item.get("id") or "").strip()
        if not slug:
            continue
        out.append({
            "id": slug,
            "display_name": str(item.get("display_name") or item.get("name") or slug),
        })
    return out


def login_siwc_interactive(
    *,
    store: SiwcTokenStore | None = None,
    port: int = SIWC_DEFAULT_CALLBACK_PORT,
    timeout_s: float = 180.0,
    open_browser: bool = True,
    agent_name_hint: str = SIWC_DEFAULT_AGENT_NAME,
) -> dict[str, Any]:
    """启动本地回调监听 + 浏览器授权的完整 SIWC 登录流程。"""
    st = store or SiwcTokenStore()
    verifier, challenge = generate_pkce_pair()
    state = secrets.token_urlsafe(24)
    nonce = secrets.token_urlsafe(24)

    result_box: dict[str, Any] = {}
    done_evt = threading.Event()

    class _CallbackHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != SIWC_CALLBACK_PATH:
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            result_box["code"] = (qs.get("code") or [""])[0]
            result_box["state"] = (qs.get("state") or [""])[0]
            result_box["client_id"] = (qs.get("client_id") or [""])[0]
            result_box["error"] = (qs.get("error") or [""])[0]
            result_box["error_description"] = (qs.get("error_description") or [""])[0]

            body = (
                "<!doctype html><meta charset='utf-8'>"
                "<body style='font-family:system-ui;padding:40px;text-align:center'>"
                "<h2>Wirek · Sign in with ChatGPT 授权已收到</h2>"
                "<p>可以关闭此页面并返回 Wirek。</p></body>"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            done_evt.set()

        def log_message(self, format: str, *args: Any) -> None:
            return

    try:
        server = http.server.HTTPServer(("127.0.0.1", int(port)), _CallbackHandler)
    except OSError:
        server = http.server.HTTPServer(("127.0.0.1", 0), _CallbackHandler)

    actual_port = server.server_address[1]
    redirect_uri = f"http://127.0.0.1:{actual_port}{SIWC_CALLBACK_PATH}"
    auth_url, req_params = build_authorize_url(
        redirect_uri,
        store=st,
        state=state,
        nonce=nonce,
        code_challenge=challenge,
        agent_name_hint=agent_name_hint,
    )

    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    try:
        if open_browser:
            webbrowser.open(auth_url)
        if not done_evt.wait(timeout=timeout_s):
            raise TimeoutError(f"等待浏览器 OAuth 回调超时（{timeout_s}s）")
    finally:
        server.shutdown()
        server.server_close()

    if result_box.get("error"):
        raise RuntimeError(f"ChatGPT 授权被拒绝: {result_box.get('error')} {result_box.get('error_description', '')}".strip())
    if result_box.get("state") != state:
        raise RuntimeError("SIWC OAuth state 校验失败")

    issued_cid = str(result_box.get("client_id") or "").strip()
    if not issued_cid and req_params.get("client_id") != SIWC_DYNAMIC_CLIENT_ID:
        issued_cid = req_params["client_id"]

    return exchange_code_for_tokens(
        code=str(result_box.get("code") or ""),
        code_verifier=verifier,
        redirect_uri=redirect_uri,
        client_id=issued_cid,
        store=st,
        expected_nonce=nonce,
    )




def _parse_wham_window(win: dict[str, Any] | None, *, default_id: str, default_label: str) -> dict[str, Any] | None:
    if not isinstance(win, dict) or not win:
        return None
    used = win.get("used_percent")
    if used is None:
        used = win.get("usedPercent")
    try:
        used_pct = max(0.0, min(100.0, round(float(used), 1)))
    except (TypeError, ValueError):
        return None
    resets_at = win.get("reset_at") or win.get("resets_at") or win.get("resetAt") or ""
    reset_after_s = win.get("reset_after_seconds") or win.get("resetAfterSeconds")
    if not resets_at and reset_after_s is not None:
        try:
            resets_at = time.time() + float(reset_after_s)
        except (TypeError, ValueError):
            resets_at = ""
    return {
        "id": default_id,
        "label": default_label,
        "used_percent": used_pct,
        "remaining_percent": round(max(0.0, 100.0 - used_pct), 1),
        "resets_at": resets_at,
    }


def fetch_siwc_quota(
    *,
    store: SiwcTokenStore | None = None,
    access_token: str = "",
    wham_url: str = SIWC_WHAM_USAGE_URL,
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """查询 ChatGPT SIWC 5h / 7d 套餐额度（优先调用 WHAM 接口，不可用时优雅降级到本地状态）。"""
    st = store or SiwcTokenStore()
    base_status = st.status()
    if not access_token and not base_status.get("authenticated"):
        return {
            "ok": False,
            "source": "unauthenticated",
            "authenticated": False,
            "plan_type": "",
            "account": base_status.get("account") or {},
            "windows": [],
            "warning": "尚未登录 Sign in with ChatGPT",
            "fetched_at": time.time(),
        }

    try:
        tok = access_token or get_valid_access_token(st)
    except Exception as exc:
        return {
            "ok": False,
            "source": "local_fallback",
            "authenticated": bool(base_status.get("authenticated")),
            "plan_type": "",
            "account": base_status.get("account") or {},
            "windows": [],
            "expires_in_s": base_status.get("expires_in_s", 0),
            "warning": str(exc),
            "fetched_at": time.time(),
        }

    headers = {
        "Authorization": f"Bearer {tok}",
        "Accept": "application/json",
        "User-Agent": "Wirek-SIWC/1.0",
    }
    saved = st.load()
    claims = decode_jwt_payload(str(saved.get("id_token") or ""))
    auth_ns = claims.get("https://api.openai.com/auth") if isinstance(claims.get("https://api.openai.com/auth"), dict) else {}
    acct_id = str(auth_ns.get("chatgpt_account_id") or (saved.get("account") or {}).get("account_id") or "").strip()
    if acct_id:
        headers["ChatGPT-Account-Id"] = acct_id

    req = urllib.request.Request(wham_url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception as exc:
        return {
            "ok": True,
            "source": "local_fallback",
            "authenticated": True,
            "plan_type": str(auth_ns.get("chatgpt_plan_type") or ""),
            "account": base_status.get("account") or {},
            "windows": [],
            "expires_in_s": base_status.get("expires_in_s", 0),
            "warning": f"WHAM 额度接口暂不可用，已降级为本地状态: {exc}",
            "fetched_at": time.time(),
        }

    rl = raw.get("rate_limit") if isinstance(raw.get("rate_limit"), dict) else raw
    windows: list[dict[str, Any]] = []
    w5 = _parse_wham_window(
        rl.get("primary_window") or rl.get("primaryWindow"),
        default_id="5h",
        default_label="5 小时窗口",
    )
    if w5:
        windows.append(w5)
    w7 = _parse_wham_window(
        rl.get("secondary_window") or rl.get("secondaryWindow"),
        default_id="7d",
        default_label="7 天窗口",
    )
    if w7:
        windows.append(w7)

    plan_type = str(raw.get("plan_type") or raw.get("planType") or auth_ns.get("chatgpt_plan_type") or "")
    return {
        "ok": True,
        "source": "wham" if windows else "local_fallback",
        "authenticated": True,
        "plan_type": plan_type,
        "account": base_status.get("account") or {},
        "windows": windows,
        "expires_in_s": base_status.get("expires_in_s", 0),
        "fetched_at": time.time(),
    }


__all__ = [
    "SIWC_AUTHORIZE_URL",
    "SIWC_CALLBACK_PATH",
    "SIWC_DEFAULT_AGENT_NAME",
    "SIWC_DEFAULT_CALLBACK_PORT",
    "SIWC_DYNAMIC_CLIENT_ID",
    "SIWC_MODELS_URL",
    "SIWC_WHAM_USAGE_URL",
    "SIWC_RESOURCE",
    "SIWC_SCOPES",
    "SIWC_TOKEN_URL",
    "SiwcTokenStore",
    "build_authorize_url",
    "decode_jwt_payload",
    "default_siwc_store_path",
    "exchange_code_for_tokens",
    "fetch_siwc_quota",
    "generate_pkce_pair",
    "get_valid_access_token",
    "list_siwc_models",
    "login_siwc_interactive",
    "parse_callback_url",
    "refresh_access_token",
]
