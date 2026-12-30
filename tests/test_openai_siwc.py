# -*- coding: utf-8 -*-
"""单元测试：OpenAI SIWC (Sign in with ChatGPT) 本地 OAuth PKCE、自动续期与 Responses API 流式 Provider。"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import tempfile
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from wirek.plugins.harness.extensions import build_harness_router
from wirek.plugins.harness.providers import call_provider
from wirek.plugins.harness.providers.openai_siwc import (
    build_responses_payload,
    invoke_openai_siwc,
    parse_responses_sse_events,
)
from wirek.plugins.harness.providers.siwc_auth import (
    SIWC_DYNAMIC_CLIENT_ID,
    SIWC_SCOPES,
    SiwcTokenStore,
    build_authorize_url,
    exchange_code_for_tokens,
    fetch_siwc_quota,
    generate_pkce_pair,
    get_valid_access_token,
    parse_callback_url,
)
from wirek.plugins.harness.state import append_system_block, empty_context


def _fake_jwt(claims: dict) -> str:
    hdr = base64.urlsafe_b64encode(json.dumps({"alg": "RS256"}).encode()).decode().rstrip("=")
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"{hdr}.{body}.sig"


class TestOpenAISiwc(unittest.TestCase):
    def test_pkce_and_authorize_url_first_vs_returning(self) -> None:
        verifier, challenge = generate_pkce_pair()
        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
        self.assertEqual(challenge, expected)

        with tempfile.TemporaryDirectory() as tmp:
            store = SiwcTokenStore(Path(tmp) / "siwc.json")
            url1, p1 = build_authorize_url(
                "http://127.0.0.1:1455/auth/callback",
                store=store,
                state="st1",
                nonce="n1",
                code_challenge=challenge,
            )
            self.assertEqual(p1["client_id"], SIWC_DYNAMIC_CLIENT_ID)
            self.assertEqual(p1["agent_name_hint"], "Wirek")
            self.assertEqual(p1["scope"], SIWC_SCOPES)
            self.assertIn("ext_agent_host_id=", url1)

            # Simulate saved issued client_id + id_token -> returning sign-in omits agent_name_hint
            saved = store.load()
            saved["client_id"] = "client_issued_123"
            saved["id_token"] = _fake_jwt({"sub": "u1", "email": "dev@example.com"})
            saved["account"] = {"sub": "u1", "email": "dev@example.com"}
            store.save(saved)

            _, p2 = build_authorize_url(
                "http://127.0.0.1:1455/auth/callback",
                store=store,
                state="st2",
                nonce="n2",
                code_challenge=challenge,
            )
            self.assertEqual(p2["client_id"], "client_issued_123")
            self.assertNotIn("agent_name_hint", p2)
            self.assertEqual(p2["login_hint"], "dev@example.com")
            self.assertEqual(p2["ext_agent_host_id"], p1["ext_agent_host_id"])

    def test_exchange_and_auto_refresh_rotation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SiwcTokenStore(Path(tmp) / "siwc.json")
            cb = parse_callback_url(
                "http://127.0.0.1:1455/auth/callback?code=auth_code_1&state=st_abc&client_id=cid_999"
            )
            self.assertEqual(cb["code"], "auth_code_1")
            self.assertEqual(cb["client_id"], "cid_999")

            id_tok = _fake_jwt({"sub": "user_1", "email": "a@b.com", "name": "Alice", "nonce": "nonce_ok"})
            with patch(
                "wirek.plugins.harness.providers.siwc_auth._post_form",
                return_value={
                    "access_token": "tok_v1",
                    "refresh_token": "ref_v1",
                    "id_token": id_tok,
                    "expires_in": 3600,
                },
            ):
                status = exchange_code_for_tokens(
                    code=cb["code"],
                    code_verifier="verif",
                    redirect_uri="http://127.0.0.1:1455/auth/callback",
                    client_id=cb["client_id"],
                    store=store,
                    expected_nonce="nonce_ok",
                )
            self.assertTrue(status["authenticated"])
            self.assertEqual(status["account"]["email"], "a@b.com")
            self.assertEqual(get_valid_access_token(store), "tok_v1")

            # Force expiry -> should auto-refresh and rotate refresh_token
            data = store.load()
            data["expires_at"] = time.time() - 10
            store.save(data)

            with patch(
                "wirek.plugins.harness.providers.siwc_auth._post_form",
                return_value={
                    "access_token": "tok_v2",
                    "refresh_token": "ref_v2",
                    "expires_in": 3600,
                },
            ) as mock_post:
                refreshed = get_valid_access_token(store)
            self.assertEqual(refreshed, "tok_v2")
            self.assertEqual(mock_post.call_count, 1)
            self.assertEqual(store.load()["refresh_token"], "ref_v2")

    def test_build_responses_payload_and_parse_sse_stream(self) -> None:
        hctx = empty_context()
        append_system_block(hctx, "You are concise.", cache=True)
        hctx["messages"] = [
            {"role": "user", "content": "Check status"},
            {
                "role": "assistant",
                "content": "Let me check.",
                "tool_calls": [{"id": "call_1", "name": "ping_host", "arguments": {"host": "1.1.1.1"}}],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "ok 12ms"},
        ]
        tools = [
            {
                "name": "ping_host",
                "description": "Ping a host",
                "parameters": {"type": "object", "properties": {"host": {"type": "string"}}},
            }
        ]
        payload = build_responses_payload(hctx, model="gpt-5.4", tools=tools, max_tokens=256)
        self.assertFalse(payload["store"])
        self.assertTrue(payload["stream"])
        self.assertEqual(payload["instructions"], "You are concise.")
        self.assertEqual(payload["max_output_tokens"], 256)
        self.assertEqual(payload["tools"][0]["type"], "function")
        self.assertEqual(payload["tools"][0]["name"], "ping_host")
        item_types = [it.get("type") or it.get("role") for it in payload["input"]]
        self.assertEqual(item_types, ["user", "assistant", "function_call", "function_call_output"])

        # Stream parsing: reasoning + text + function_call + usage
        events = [
            ("response.reasoning_summary_text.delta", json.dumps({"type": "response.reasoning_summary_text.delta", "delta": "thinking..."})),
            ("response.output_text.delta", json.dumps({"type": "response.output_text.delta", "delta": "Hello "})),
            ("response.output_text.delta", json.dumps({"type": "response.output_text.delta", "delta": "SIWC!"})),
            ("response.output_item.added", json.dumps({"type": "response.output_item.added", "item": {"id": "fc_1", "type": "function_call", "call_id": "c_42", "name": "ping_host", "arguments": ""}})),
            ("response.function_call_arguments.delta", json.dumps({"type": "response.function_call_arguments.delta", "item_id": "fc_1", "delta": '{"host":'})),
            ("response.function_call_arguments.delta", json.dumps({"type": "response.function_call_arguments.delta", "item_id": "fc_1", "delta": '"8.8.8.8"}'})),
            ("response.output_item.done", json.dumps({"type": "response.output_item.done", "item": {"id": "fc_1", "type": "function_call", "call_id": "c_42", "name": "ping_host", "arguments": '{"host":"8.8.8.8"}'}})),
            ("response.completed", json.dumps({"type": "response.completed", "response": {"status": "completed", "usage": {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150, "input_tokens_details": {"cached_tokens": 80}}}})),
        ]
        chunks = []
        res = parse_responses_sse_events(events, on_chunk=chunks.append)
        self.assertEqual(res.thinking, "thinking...")
        self.assertEqual(res.text, "Hello SIWC!")
        self.assertEqual(len(res.tool_calls), 1)
        self.assertEqual(res.tool_calls[0], {"id": "c_42", "name": "ping_host", "arguments": {"host": "8.8.8.8"}})
        self.assertEqual(res.usage["cached_tokens"], 80)
        self.assertEqual(res.stop_reason, "tool_calls")
        self.assertTrue(any(c.kind == "text" for c in chunks))
        self.assertTrue(any(c.kind == "tool_call" for c in chunks))

    def test_invoke_openai_siwc_401_auto_refresh_and_call_provider_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "siwc.json"
            store = SiwcTokenStore(store_path)
            store.save({
                "ext_agent_host_id": "host-1",
                "client_id": "cid-1",
                "access_token": "stale_tok",
                "refresh_token": "ref_1",
                "expires_at": time.time() + 3600,
            })

            hctx = empty_context()
            hctx["messages"] = [{"role": "user", "content": "hi"}]
            seen_auth = []

            def _fake_sse(url, headers, payload, timeout_s, cancel_token=None):
                seen_auth.append(headers["Authorization"])
                if headers["Authorization"] == "Bearer stale_tok":
                    raise RuntimeError("HTTP 401 流式调用模型接口失败: invalid_token")
                yield ("response.output_text.delta", json.dumps({"type": "response.output_text.delta", "delta": "Recovered!"}))
                yield ("response.completed", json.dumps({"type": "response.completed", "response": {"status": "completed", "usage": {"input_tokens": 5, "output_tokens": 2}}}))

            with patch.dict(os.environ, {"WIREK_SIWC_STORE_PATH": str(store_path)}), \
                 patch("wirek.plugins.harness.providers.openai_siwc.iter_sse_events", side_effect=_fake_sse), \
                 patch("wirek.plugins.harness.providers.siwc_auth._post_form", return_value={"access_token": "fresh_tok", "expires_in": 3600}):
                res = call_provider(provider="openai_siwc", model="gpt-5.4", hctx=hctx)

            self.assertEqual(res.text, "Recovered!")
            self.assertEqual(seen_auth, ["Bearer stale_tok", "Bearer fresh_tok"])

    def test_siwc_rest_endpoints_start_callback_status_logout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "siwc.json"
            app = FastAPI()
            app.include_router(build_harness_router({"root_dir": lambda: Path(tmp), "flow_store": None}))
            client = TestClient(app)

            with patch.dict(os.environ, {"WIREK_SIWC_STORE_PATH": str(store_path)}):
                r_init = client.get("/api/harness/auth/siwc/status")
                self.assertEqual(r_init.status_code, 200)
                self.assertFalse(r_init.json()["authenticated"])

                r_start = client.post("/api/harness/auth/siwc/start", json={})
                self.assertEqual(r_start.status_code, 200)
                state = r_start.json()["state"]
                self.assertIn("https://auth.openai.com/api/accounts/authorize", r_start.json()["authorize_url"])

                # Extract nonce from authorize_url so mock id_token passes nonce check
                qs = urllib.parse.parse_qs(urllib.parse.urlparse(r_start.json()["authorize_url"]).query)
                nonce = qs["nonce"][0]
                id_tok = _fake_jwt({"sub": "u42", "email": "wirek@example.com", "nonce": nonce})

                with patch(
                    "wirek.plugins.harness.providers.siwc_auth._post_form",
                    return_value={"access_token": "at_ok", "refresh_token": "rt_ok", "id_token": id_tok, "expires_in": 3600},
                ):
                    r_cb = client.post(
                        "/api/harness/auth/siwc/callback",
                        json={"callback_url": f"http://127.0.0.1:1455/auth/callback?code=c1&state={state}&client_id=dyn_1"},
                    )
                self.assertEqual(r_cb.status_code, 200, r_cb.text)
                self.assertTrue(r_cb.json()["authenticated"])
                self.assertEqual(r_cb.json()["account"]["email"], "wirek@example.com")

                r_out = client.post("/api/harness/auth/siwc/logout")
                self.assertEqual(r_out.status_code, 200)
                self.assertTrue(r_out.json()["cleared"])
                self.assertFalse(client.get("/api/harness/auth/siwc/status").json()["authenticated"])



    def test_fetch_siwc_quota_wham_and_graceful_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "siwc.json"
            store = SiwcTokenStore(store_path)
            id_tok = _fake_jwt({
                "sub": "u1",
                "email": "plus@example.com",
                "https://api.openai.com/auth": {"chatgpt_account_id": "acct_123", "chatgpt_plan_type": "plus"},
            })
            store.save({
                "ext_agent_host_id": "h1",
                "client_id": "c1",
                "access_token": "tok_ok",
                "refresh_token": "ref_ok",
                "id_token": id_tok,
                "expires_at": time.time() + 3600,
                "account": {"sub": "u1", "email": "plus@example.com"},
            })

            class _FakeResp:
                def __init__(self, body: dict):
                    self._body = json.dumps(body).encode("utf-8")
                def read(self) -> bytes:
                    return self._body
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    return False

            wham_body = {
                "plan_type": "plus",
                "rate_limit": {
                    "primary_window": {"used_percent": 32.5, "reset_after_seconds": 7200},
                    "secondary_window": {"used_percent": 14.0, "reset_after_seconds": 259200},
                },
            }
            with patch("urllib.request.urlopen", return_value=_FakeResp(wham_body)):
                q = fetch_siwc_quota(store=store)
            self.assertTrue(q["ok"])
            self.assertEqual(q["source"], "wham")
            self.assertEqual(q["plan_type"], "plus")
            self.assertEqual(len(q["windows"]), 2)
            self.assertEqual(q["windows"][0]["id"], "5h")
            self.assertEqual(q["windows"][0]["remaining_percent"], 67.5)
            self.assertEqual(q["windows"][1]["id"], "7d")
            self.assertEqual(q["windows"][1]["remaining_percent"], 86.0)

            # Graceful fallback when WHAM endpoint is unreachable
            with patch("urllib.request.urlopen", side_effect=OSError("network down")):
                qf = fetch_siwc_quota(store=store)
            self.assertTrue(qf["ok"])
            self.assertEqual(qf["source"], "local_fallback")
            self.assertTrue(qf["authenticated"])
            self.assertEqual(qf["windows"], [])

            # REST endpoint /api/harness/auth/siwc/quota
            app = FastAPI()
            app.include_router(build_harness_router({"root_dir": lambda: Path(tmp), "flow_store": None}))
            client = TestClient(app)
            with patch.dict(os.environ, {"WIREK_SIWC_STORE_PATH": str(store_path)}),                  patch("urllib.request.urlopen", return_value=_FakeResp(wham_body)):
                r = client.get("/api/harness/auth/siwc/quota")
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["source"], "wham")
            self.assertEqual(r.json()["windows"][0]["remaining_percent"], 67.5)


if __name__ == "__main__":
    unittest.main()
