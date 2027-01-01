# -*- coding: utf-8 -*-
"""
Agent Harness 插件的宿主扩展：
  - Web API Router Hook：
      * /api/projects/{project_id}/harness/sessions* CRUD
      * /api/harness/auth/siwc/{status,start,callback,logout,models} (OpenAI SIWC OAuth PKCE)
  - Project Tree Hook：向 /api/projects/{project_id}/tree 注入 harness_sessions
  - CLI Hook：wirek harness auth {status,login,logout,models}
"""
from __future__ import annotations

import secrets
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from .providers.siwc_auth import (
    SIWC_CALLBACK_PATH,
    SIWC_DEFAULT_AGENT_NAME,
    SIWC_DEFAULT_CALLBACK_PORT,
    SIWC_DYNAMIC_CLIENT_ID,
    SiwcTokenStore,
    build_authorize_url,
    exchange_code_for_tokens,
    fetch_siwc_quota,
    generate_pkce_pair,
    list_siwc_models,
    login_siwc_interactive,
    parse_callback_url,
)
from .state import (
    _UNSET,
    delete_session,
    list_session_summaries,
    load_session_detail,
    rename_session,
    update_session_overrides,
)


class PatchHarnessSessionReq(BaseModel):
    env_override: str | None = None
    vars_override: dict[str, Any] | None = None
    flow_override: dict[str, Any] | None = None

_SIWC_PENDING_LOCK = threading.Lock()
_SIWC_PENDING_SESSIONS: dict[str, dict[str, Any]] = {}


class RenameHarnessSessionReq(BaseModel):
    new_id: str


class FetchProviderModelsReq(BaseModel):
    provider: str = ""
    base_url: str = ""
    api_key: str = ""
    project_id: str = ""
    env_name: str = ""


class SiwcStartReq(BaseModel):
    redirect_uri: str = f"http://127.0.0.1:{SIWC_DEFAULT_CALLBACK_PORT}{SIWC_CALLBACK_PATH}"
    agent_name_hint: str = SIWC_DEFAULT_AGENT_NAME


class SiwcCallbackReq(BaseModel):
    callback_url: str = ""
    code: str = ""
    state: str = ""
    client_id: str = ""


def _prune_pending_siwc(now: float) -> None:
    expired = [k for k, v in _SIWC_PENDING_SESSIONS.items() if now - float(v.get("created_at") or 0) > 600]
    for k in expired:
        _SIWC_PENDING_SESSIONS.pop(k, None)


def enrich_harness_sessions(
    project_id: str,
    sessions: list[dict[str, Any]],
    flow_store: Any,
) -> list[dict[str, Any]]:
    """为缺少 flow_id 的会话通过项目 Flow 节点 session_id 参数反查关联流程。"""
    if flow_store is None:
        return sessions
    try:
        if all(s.get("flow_id") for s in sessions):
            return sessions
        flow_map: dict[str, str] = {}
        for item in flow_store.list_flows(project_id=project_id):
            fid = str(item.get("id") or "")
            if not fid:
                continue
            try:
                fl = flow_store.load_flow(fid, project_id=project_id)
            except Exception:
                continue
            for n in fl.get("nodes") or []:
                if not isinstance(n, dict):
                    continue
                pm = n.get("params") if isinstance(n.get("params"), dict) else {}
                sid = str(pm.get("session_id") or "").strip()
                if sid and sid not in flow_map:
                    flow_map[sid] = fid
        for s in sessions:
            if not s.get("flow_id"):
                s["flow_id"] = flow_map.get(str(s.get("session_id") or ""), "")
        return sessions
    except Exception:
        return sessions


def _update_flow_session_refs(project_id: str, old_id: str, new_id: str, flow_store: Any) -> None:
    if flow_store is None:
        return
    try:
        for item in flow_store.list_flows(project_id=project_id):
            fid = str(item.get("id") or "")
            if not fid:
                continue
            try:
                fl = flow_store.load_flow(fid, project_id=project_id)
            except Exception:
                continue
            changed = False
            for n in fl.get("nodes") or []:
                if not isinstance(n, dict):
                    continue
                pm = n.get("params") if isinstance(n.get("params"), dict) else None
                if pm and str(pm.get("session_id") or "") == old_id:
                    pm["session_id"] = new_id
                    changed = True
            if changed:
                try:
                    flow_store.save_flow(fl, project_id=project_id)
                except Exception:
                    pass
    except Exception:
        pass


def collect_harness_sessions_tree(
    root_dir: Path,
    project_id: str,
    extra_ctx: dict[str, Any],
) -> dict[str, Any]:
    """Project Tree 扩展钩子：返回项目下的 harness_sessions 列表。"""
    flow_store = extra_ctx.get("flow_store")
    try:
        sessions = enrich_harness_sessions(
            project_id,
            list_session_summaries(root_dir, project_id),
            flow_store,
        )
    except Exception:
        sessions = []
    return {"harness_sessions": sessions}


def build_harness_router(api_ctx: dict[str, Any]) -> APIRouter:
    """挂载 Harness 会话管理与 OpenAI SIWC OAuth 登录 API。"""
    router = APIRouter()
    root_dir_fn = api_ctx["root_dir"]
    flow_store = api_ctx.get("flow_store")

    @router.get("/api/projects/{project_id}/harness/sessions")
    def api_harness_sessions_list(project_id: str):
        try:
            return enrich_harness_sessions(
                project_id,
                list_session_summaries(root_dir_fn(), project_id),
                flow_store,
            )
        except ValueError as e:
            raise HTTPException(400, str(e))

    @router.get("/api/projects/{project_id}/harness/sessions/{session_id}")
    def api_harness_session_get(project_id: str, session_id: str):
        detail = load_session_detail(root_dir_fn(), project_id, session_id)
        if detail is None:
            raise HTTPException(404, f"会话不存在: {session_id}")
        if not detail.get("flow_id"):
            enrich_harness_sessions(project_id, [detail], flow_store)
        return detail

    @router.put("/api/projects/{project_id}/harness/sessions/{session_id}")
    def api_harness_session_rename(project_id: str, session_id: str, req: RenameHarnessSessionReq):
        try:
            result = rename_session(root_dir_fn(), project_id, session_id, req.new_id)
            if result is None:
                raise HTTPException(404, f"会话不存在: {session_id}")
            _update_flow_session_refs(project_id, result["old_id"], result["new_id"], flow_store)
            return {"ok": True, **result}
        except HTTPException:
            raise
        except ValueError as e:
            raise HTTPException(400, str(e))

    @router.patch("/api/projects/{project_id}/harness/sessions/{session_id}")
    def api_harness_session_patch(project_id: str, session_id: str, req: PatchHarnessSessionReq):
        try:
            fields_set = getattr(req, "model_fields_set", set())
            flow_ov = req.flow_override if "flow_override" in fields_set else _UNSET
            result = update_session_overrides(
                root_dir_fn(),
                project_id,
                session_id,
                env_override=req.env_override if "env_override" in fields_set else None,
                vars_override=req.vars_override if "vars_override" in fields_set else None,
                flow_override=flow_ov,
            )
            if result is None:
                raise HTTPException(404, f"会话不存在: {session_id}")
            return {"ok": True, **result}
        except HTTPException:
            raise
        except ValueError as e:
            raise HTTPException(400, str(e))

    @router.delete("/api/projects/{project_id}/harness/sessions/{session_id}")
    def api_harness_session_delete(project_id: str, session_id: str, cascade: bool = False):
        try:
            ok = delete_session(root_dir_fn(), project_id, session_id, cascade_children=cascade)
            if not ok:
                raise HTTPException(404, f"会话不存在: {session_id}")
            return {"ok": True, "session_id": session_id, "cascade": cascade}
        except HTTPException:
            raise
        except ValueError as e:
            raise HTTPException(400, str(e))

    # --- OpenAI Sign in with ChatGPT (SIWC) 本地 OAuth PKCE API ---

    @router.get("/api/harness/auth/siwc/status")
    def api_siwc_status():
        return SiwcTokenStore().status()

    @router.post("/api/harness/auth/siwc/start")
    def api_siwc_start(req: SiwcStartReq | None = None):
        r = req or SiwcStartReq()
        store = SiwcTokenStore()
        verifier, challenge = generate_pkce_pair()
        state = secrets.token_urlsafe(24)
        nonce = secrets.token_urlsafe(24)
        auth_url, req_params = build_authorize_url(
            r.redirect_uri,
            store=store,
            state=state,
            nonce=nonce,
            code_challenge=challenge,
            agent_name_hint=r.agent_name_hint,
        )
        now = time.time()
        with _SIWC_PENDING_LOCK:
            _prune_pending_siwc(now)
            _SIWC_PENDING_SESSIONS[state] = {
                "code_verifier": verifier,
                "nonce": nonce,
                "redirect_uri": r.redirect_uri,
                "initial_client_id": req_params.get("client_id") or "",
                "created_at": now,
            }
        return {
            "ok": True,
            "authorize_url": auth_url,
            "state": state,
            "redirect_uri": r.redirect_uri,
        }

    @router.post("/api/harness/auth/siwc/callback")
    def api_siwc_callback(req: SiwcCallbackReq):
        code = req.code.strip()
        state = req.state.strip()
        client_id = req.client_id.strip()
        err = ""
        if req.callback_url.strip():
            parsed = parse_callback_url(req.callback_url)
            code = code or parsed["code"]
            state = state or parsed["state"]
            client_id = client_id or parsed["client_id"]
            err = parsed["error"]
            if err:
                raise HTTPException(400, f"ChatGPT 授权失败: {err} {parsed['error_description']}".strip())

        if not state:
            raise HTTPException(400, "缺少 OAuth state 参数")

        with _SIWC_PENDING_LOCK:
            pending = _SIWC_PENDING_SESSIONS.pop(state, None)
        if not pending:
            raise HTTPException(400, "OAuth state 无效或已过期，请重新发起授权")

        if not client_id and pending.get("initial_client_id") not in ("", SIWC_DYNAMIC_CLIENT_ID):
            client_id = str(pending["initial_client_id"])

        try:
            status = exchange_code_for_tokens(
                code=code,
                code_verifier=str(pending["code_verifier"]),
                redirect_uri=str(pending["redirect_uri"]),
                client_id=client_id,
                store=SiwcTokenStore(),
                expected_nonce=str(pending["nonce"]),
            )
            return {"ok": True, **status}
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc))

    @router.post("/api/harness/auth/siwc/logout")
    def api_siwc_logout():
        cleared = SiwcTokenStore().clear_tokens()
        return {"ok": True, "cleared": cleared}

    @router.get("/api/harness/auth/siwc/models")
    def api_siwc_models():
        try:
            return {"ok": True, "models": list_siwc_models(store=SiwcTokenStore())}
        except Exception as exc:
            raise HTTPException(400, str(exc))

    @router.get("/api/harness/auth/siwc/quota")
    def api_siwc_quota():
        return fetch_siwc_quota(store=SiwcTokenStore())

    @router.post("/api/harness/providers/models")
    def api_fetch_provider_models(req: FetchProviderModelsReq):
        from .providers.models import fetch_provider_models

        eff_provider = str(req.provider or "").strip().lower()
        eff_base = str(req.base_url or "").strip()
        eff_key = str(req.api_key or "").strip()
        if eff_key in ("***", "••••", "••••••••"):
            eff_key = ""

        # 若前端未传新 Key / base_url，自动回退读取对应环境已保存配置（服务端内部读取，不回传 Key）
        if req.project_id and req.env_name and (not eff_key or not eff_base or not eff_provider):
            try:
                from wirek.workspace.projects.envs import load_env

                env_doc = load_env(root_dir_fn(), req.project_id, req.env_name, reveal_secrets=True)
                evars = env_doc.get("vars") if isinstance(env_doc, dict) else {}
                if isinstance(evars, dict):
                    if not eff_provider:
                        eff_provider = str(evars.get("llm_provider") or "").strip().lower()
                    if not eff_base:
                        eff_base = str(evars.get("llm_base_url") or "").strip()
                    if not eff_key:
                        eff_key = str(evars.get("llm_api_key") or "").strip()
            except Exception as exc:
                if not eff_key:
                    raise HTTPException(400, f"读取环境 '{req.env_name}' 配置失败: {exc}")

        eff_provider = eff_provider or "openai"
        try:
            models = fetch_provider_models(eff_provider, base_url=eff_base, api_key=eff_key)
            return {"ok": True, "provider": eff_provider, "count": len(models), "models": models}
        except Exception as exc:
            raise HTTPException(400, str(exc))

    return router


def register_harness_cli(subparsers: Any, cli_ctx: dict[str, Any]) -> None:
    """挂载 `wirek harness auth {status,login,logout,models}` CLI 子命令。"""
    emit = cli_ctx["emit"]
    p_h = subparsers.add_parser("harness", help="Agent Harness 认证与工具管理")
    h_sub = p_h.add_subparsers(dest="harness_cmd")

    p_auth = h_sub.add_parser("auth", help="OpenAI Sign in with ChatGPT (SIWC) 本地 OAuth 管理")
    a_sub = p_auth.add_subparsers(dest="auth_cmd")

    a_sub.add_parser("status", help="查看当前 SIWC 登录状态")
    p_login = a_sub.add_parser("login", help="通过浏览器或回调链接完成 Sign in with ChatGPT 授权")
    p_login.add_argument("--port", type=int, default=SIWC_DEFAULT_CALLBACK_PORT, help="本地回调监听端口")
    p_login.add_argument("--no-browser", action="store_true", help="无浏览器模式：打印授权链接并手动粘贴回调 URL")
    p_login.add_argument("--timeout", type=float, default=180.0, help="等待浏览器回调超时秒数")
    a_sub.add_parser("logout", help="清除本地保存的 SIWC Token")
    a_sub.add_parser("models", help="列出当前 ChatGPT 订阅可用模型")
    a_sub.add_parser("quota", help="查询当前 ChatGPT 订阅 5h / 7d 额度窗口")

    def _handle(args: Any) -> int:
        as_json = bool(getattr(args, "json", False))
        cmd = getattr(args, "auth_cmd", "") or "status"
        store = SiwcTokenStore()
        if cmd == "status":
            emit({"command_name": "harness auth status", "exit_code": 0, **store.status()}, as_json)
            return 0
        if cmd == "logout":
            cleared = store.clear_tokens()
            emit({"command_name": "harness auth logout", "exit_code": 0, "cleared": cleared}, as_json)
            return 0
        if cmd == "models":
            models = list_siwc_models(store=store)
            emit({"command_name": "harness auth models", "exit_code": 0, "count": len(models), "models": models}, as_json)
            return 0
        if cmd == "quota":
            q = fetch_siwc_quota(store=store)
            emit({"command_name": "harness auth quota", "exit_code": 0, **q}, as_json)
            return 0
        if cmd == "login":
            if getattr(args, "no_browser", False):
                verifier, challenge = generate_pkce_pair()
                state = secrets.token_urlsafe(24)
                nonce = secrets.token_urlsafe(24)
                redirect_uri = f"http://127.0.0.1:{int(args.port)}{SIWC_CALLBACK_PATH}"
                auth_url, req_params = build_authorize_url(
                    redirect_uri,
                    store=store,
                    state=state,
                    nonce=nonce,
                    code_challenge=challenge,
                )
                print(f"\n请在浏览器打开以下链接完成 Sign in with ChatGPT 授权：\n{auth_url}\n")
                cb_url = input("授权后请粘贴浏览器地址栏的完整回调 URL：").strip()
                parsed = parse_callback_url(cb_url)
                if parsed["error"]:
                    raise RuntimeError(f"授权失败: {parsed['error']} {parsed['error_description']}")
                if parsed["state"] != state:
                    raise RuntimeError("OAuth state 校验失败")
                cid = parsed["client_id"] or (
                    "" if req_params.get("client_id") == SIWC_DYNAMIC_CLIENT_ID else str(req_params.get("client_id") or "")
                )
                status = exchange_code_for_tokens(
                    code=parsed["code"],
                    code_verifier=verifier,
                    redirect_uri=redirect_uri,
                    client_id=cid,
                    store=store,
                    expected_nonce=nonce,
                )
            else:
                status = login_siwc_interactive(
                    store=store,
                    port=int(args.port),
                    timeout_s=float(args.timeout),
                    open_browser=True,
                )
            emit({"command_name": "harness auth login", "exit_code": 0, **status}, as_json)
            return 0
        return 1

    p_auth.set_defaults(_handler=_handle)
    p_h.set_defaults(_handler=_handle)
