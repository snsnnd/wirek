# -*- coding: utf-8 -*-
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import socketserver
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from wirek.core.context import CancelToken, RunContext
from wirek.core.contracts import StepPlugin, StepResult
from wirek.core.engine import GenericEngine
from wirek.core.registry import PluginRegistry
from wirek.plugins.notify import (
    NOTIFY_SCHEMA_VERSION,
    NotificationMessage,
    NotificationReceipt,
    NotifyResource,
    NotifyTransport,
    get_transport,
    register_transport,
    send_notification,
    unregister_transport,
)


class _MockSmtpState:
    def __init__(self) -> None:
        self.messages: list[str] = []
        self.mail_from: str = ""
        self.rcpt_to: list[str] = []
        self.auth_ok: bool = True
        self.reject_rcpt: set[str] = set()
        self.auth_seen: list[str] = []


def _start_mock_smtp(state: _MockSmtpState) -> tuple[socketserver.TCPServer, threading.Thread, int]:
    class Handler(socketserver.StreamRequestHandler):
        def _send(self, line: str) -> None:
            self.wfile.write((line + "\r\n").encode("utf-8"))
            self.wfile.flush()

        def handle(self) -> None:
            self._send("220 mock-smtp ESMTP ready")
            while True:
                raw = self.rfile.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                upper = line.upper()
                if upper.startswith("EHLO") or upper.startswith("HELO"):
                    self._send("250-mock-smtp")
                    self._send("250 AUTH PLAIN LOGIN")
                elif upper.startswith("AUTH PLAIN"):
                    parts = line.split()
                    token = parts[2] if len(parts) >= 3 else self.rfile.readline().decode("utf-8").strip()
                    state.auth_seen.append(token)
                    if state.auth_ok:
                        self._send("235 2.7.0 Authentication successful")
                    else:
                        self._send("535 5.7.8 Authentication failed")
                elif upper.startswith("AUTH LOGIN"):
                    self._send("334 VXNlcm5hbWU6")
                    u = self.rfile.readline().decode("utf-8").strip()
                    self._send("334 UGFzc3dvcmQ6")
                    p = self.rfile.readline().decode("utf-8").strip()
                    state.auth_seen.append(f"{u}:{p}")
                    if state.auth_ok:
                        self._send("235 2.7.0 Authentication successful")
                    else:
                        self._send("535 5.7.8 Authentication failed")
                elif upper.startswith("MAIL FROM:"):
                    state.mail_from = line[10:].strip()
                    state.rcpt_to = []
                    self._send("250 OK")
                elif upper.startswith("RCPT TO:"):
                    rcpt = line[8:].strip().strip("<>")
                    if rcpt in state.reject_rcpt:
                        self._send("550 User unknown")
                    else:
                        state.rcpt_to.append(rcpt)
                        self._send("250 OK")
                elif upper == "DATA":
                    self._send("354 End data with <CR><LF>.<CR><LF>")
                    chunks: list[str] = []
                    while True:
                        dline = self.rfile.readline()
                        if not dline:
                            break
                        s = dline.decode("utf-8", errors="replace").rstrip("\r\n")
                        if s == ".":
                            break
                        chunks.append(s)
                    state.messages.append("\n".join(chunks))
                    self._send("250 OK queued")
                elif upper == "QUIT":
                    self._send("221 Bye")
                    break
                else:
                    self._send("250 OK")

    class ReusableServer(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    srv = ReusableServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, t, port


class _DummyProducerStep(StepPlugin):
    action = "dummy.emit_alert"
    label = "模拟业务节点发送通知"
    group = "测试"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res = ctx.call("notify.send", {
            "channel": params.get("channel", "custom_im"),
            "to": ["group-ops"],
            "subject": "跨插件调用测试",
            "body": "来自 dummy.emit_alert 的标准信封",
            "level": "warn",
            "source": "dummy",
            "payload": {"code": 42},
        })
        return StepResult(ok=res.ok, actual=res.actual, error=res.error, next_port="out" if res.ok else "fail")


class TestNotifyPlugin(unittest.TestCase):
    def test_discovery_metadata_mcp_and_skill(self) -> None:
        reg = PluginRegistry()
        reg.discover_package("wirek.plugins")
        self.assertEqual(reg.catalog.list_load_errors(), [])
        pack_ids = {p["id"] for p in reg.catalog.list_packs()}
        self.assertIn("notify", pack_ids)
        self.assertIsNotNone(reg.get_step("notify.send"))
        self.assertIsNotNone(reg.get_step("notify.channels"))
        self.assertIn("notify", reg._resources)
        mcp_tools = {t["name"] for t in reg.catalog.list_mcp_tools()}
        self.assertIn("notify_list_channels", mcp_tools)
        skills = {s["name"] for s in reg.catalog.list_skills()}
        self.assertIn("notify-bridge", skills)

    def test_smtp_transport_success_refused_auth_fail_and_cancel(self) -> None:
        state = _MockSmtpState()
        srv, _t, port = _start_mock_smtp(state)
        try:
            reg = PluginRegistry()
            reg.discover_package("wirek.plugins")

            # 1. Success with HTML + attachment + cc/bcc + AUTH
            nres = NotifyResource()
            nres.connect({
                "channels": {
                    "ops_mail": {
                        "protocol": "smtp",
                        "host": "127.0.0.1",
                        "port": port,
                        "username": "bot@example.local",
                        "password": "super-secret-password-99",
                        "from_addr": "bot@example.local",
                        "use_tls": False,
                        "use_ssl": False,
                        "timeout": 5.0,
                    }
                }
            })
            ctx = RunContext(run_id="r_smtp_1", resources={"mail": nres})
            ctx.registry = reg
            sres = ctx.call("notify.send", {
                "channel": "ops_mail",
                "to": ["alice@example.local"],
                "cc": "bob@example.local",
                "bcc": ["audit@example.local"],
                "reply_to": "noreply@example.local",
                "subject": "Build Done",
                "body": "<b>All Green</b>",
                "content_type": "text/html",
                "headers": {"X-Custom": "yes"},
                "attachments": [{
                    "filename": "note.txt",
                    "content_type": "text/plain",
                    "content": "hello attach",
                }],
            })
            self.assertTrue(sres.ok, sres.error)
            self.assertEqual(sres.next_port, "out")
            self.assertEqual(set(sres.actual["delivered_to"]), {
                "alice@example.local",
                "bob@example.local",
                "audit@example.local",
            })
            self.assertEqual(len(state.messages), 1)
            raw_msg = state.messages[0]
            self.assertIn("Subject: Build Done", raw_msg)
            self.assertIn("X-Custom: yes", raw_msg)
            self.assertIn("note.txt", raw_msg)
            self.assertIn("All Green", raw_msg)

            # 2. Refused recipient -> fail-closed
            state.reject_rcpt = {"bad@example.local"}
            r_refused = send_notification(
                ctx,
                {"to": ["bad@example.local"], "subject": "Fail", "body": "x"},
                channel="ops_mail",
            )
            self.assertFalse(r_refused.ok)
            self.assertIn("拒收", r_refused.error)
            state.reject_rcpt.clear()

            # 3. Auth failure -> password MUST be redacted
            state.auth_ok = False
            r_auth = send_notification(
                ctx,
                {"to": ["alice@example.local"], "subject": "AuthFail", "body": "x"},
                channel="ops_mail",
            )
            self.assertFalse(r_auth.ok)
            self.assertNotIn("super-secret-password-99", r_auth.error)
            state.auth_ok = True

            # 4. Cancelled token -> no send
            before = len(state.messages)
            tok = CancelToken()
            tok.cancel("stop")
            ctx_cancel = RunContext(run_id="r_smtp_c", resources={"mail": nres}, cancel_token=tok)
            r_cancel = send_notification(
                ctx_cancel,
                {"to": ["alice@example.local"], "subject": "Skip", "body": "x"},
                channel="ops_mail",
            )
            self.assertFalse(r_cancel.ok)
            self.assertEqual(len(state.messages), before)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_webhook_transport_signature_non2xx_and_cancel(self) -> None:
        captured: list[tuple[dict[str, str], bytes]] = []
        resp_status = {"code": 200}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length)
                captured.append((dict(self.headers), body))
                self.send_response(resp_status["code"])
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"received":true}')

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            reg = PluginRegistry()
            reg.discover_package("wirek.plugins")
            secret = "wh-secret-xyz"
            nres = NotifyResource()
            nres.connect({
                "channels": {
                    "hook_ops": {
                        "protocol": "webhook",
                        "url": f"http://127.0.0.1:{port}/notify",
                        "headers": {"X-Bridge": "wirek"},
                        "signing_secret": secret,
                    }
                }
            })
            ctx = RunContext(run_id="r_wh_1", resources={"n": nres})
            ctx.registry = reg

            sres = ctx.call("notify.send", {
                "channel": "hook_ops",
                "to": ["room-1"],
                "subject": "Alert",
                "body": "disk high",
                "level": "critical",
                "source": "monitor",
                "payload": {"usage_pct": 92},
            })
            self.assertTrue(sres.ok, sres.error)
            self.assertEqual(sres.actual["status_code"], 200)
            hdrs, raw = captured[0]
            self.assertEqual(hdrs.get("X-Bridge"), "wirek")
            expected_sig = "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
            self.assertEqual(hdrs.get("X-Wirek-Signature-256"), expected_sig)
            env = json.loads(raw.decode("utf-8"))
            self.assertEqual(env["schema_version"], NOTIFY_SCHEMA_VERSION)
            self.assertEqual(env["level"], "critical")
            self.assertEqual(env["source"], "monitor")
            self.assertEqual(env["payload"], {"usage_pct": 92})
            self.assertEqual(env["meta"]["run_id"], "r_wh_1")

            # Non-2xx -> fail-closed
            resp_status["code"] = 502
            r_fail = send_notification(ctx, {"subject": "E", "body": "e"}, channel="hook_ops")
            self.assertFalse(r_fail.ok)
            self.assertEqual(r_fail.status_code, 502)

            # Cancelled -> no request sent
            before = len(captured)
            tok = CancelToken()
            tok.cancel("abort")
            ctx_c = RunContext(run_id="r_wh_c", resources={"n": nres}, cancel_token=tok)
            r_c = send_notification(ctx_c, {"subject": "Skip", "body": "x"}, channel="hook_ops")
            self.assertFalse(r_c.ok)
            self.assertEqual(len(captured), before)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_custom_transport_bridge_channels_redaction_and_validation(self) -> None:
        received: list[NotificationMessage] = []

        class CustomImTransport(NotifyTransport):
            protocol = "custom_im"
            display_name = "自定义 IM"

            def send(
                self,
                message: NotificationMessage,
                *,
                config: dict[str, Any],
                cancel_token: Any = None,
            ) -> NotificationReceipt:
                received.append(message)
                return NotificationReceipt(
                    ok=True,
                    channel=message.channel,
                    protocol=self.protocol,
                    message_id=message.message_id,
                    delivered_to=list(message.to),
                    status_code=200,
                    response=f"bot={config.get('bot_id', '')}",
                )

        register_transport("custom_im", CustomImTransport())
        try:
            reg = PluginRegistry()
            reg.discover_package("wirek.plugins")
            reg.register_step(_DummyProducerStep())

            nres = NotifyResource()
            nres.connect({
                "channels": {
                    "custom_im": {"protocol": "custom_im", "bot_id": "b1", "token": "tok-secret"},
                    "mail": {"protocol": "smtp", "host": "smtp.example.local", "password": "pw-secret"},
                }
            })
            ctx = RunContext(run_id="r_bridge", resources={"n": nres})
            ctx.registry = reg

            # Cross-plugin node -> ctx.call("notify.send") -> custom bridge transport
            r_emit = ctx.call("dummy.emit_alert", {"channel": "custom_im"})
            self.assertTrue(r_emit.ok, r_emit.error)
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0].source, "dummy")
            self.assertEqual(received[0].payload, {"code": 42})
            self.assertEqual(r_emit.actual["response"], "bot=b1")

            # notify.channels redacts secrets
            r_ch = ctx.call("notify.channels", {})
            self.assertTrue(r_ch.ok)
            ch_map = {c["name"]: c["config"] for c in r_ch.actual["configured_channels"]}
            self.assertEqual(ch_map["custom_im"]["token"], "***")
            self.assertEqual(ch_map["mail"]["password"], "***")

            # dry_run does not invoke transport
            r_dry = ctx.call("notify.send", {"channel": "custom_im", "to": ["u1"], "subject": "Dry", "dry_run": True})
            self.assertTrue(r_dry.ok)
            self.assertTrue(r_dry.actual["dry_run"])
            self.assertEqual(len(received), 1)

            # memory transport works inside a Flow
            mem = get_transport("memory")
            mem.clear()
            eng = GenericEngine(reg)
            flow_res = eng.run({
                "id": "notify_mem_flow",
                "nodes": [
                    {
                        "id": "n1",
                        "action": "notify.send",
                        "params": {
                            "channel": "memory",
                            "to": "ops@local",
                            "subject": "Flow Done",
                            "body": "ok",
                            "level": "info",
                        },
                    }
                ],
                "edges": [],
            })
            self.assertTrue(flow_res["summary"]["ok"], flow_res)
            self.assertEqual(len(mem.messages), 1)
            self.assertEqual(mem.messages[0]["subject"], "Flow Done")

            # Fail-closed on unknown protocol & invalid content_type / level
            r_unk = send_notification(ctx, {"subject": "x"}, protocol="no_such_proto")
            self.assertFalse(r_unk.ok)
            self.assertIn("未注册", r_unk.error)

            r_bad_lvl = send_notification(ctx, {"level": "bogus"}, protocol="memory")
            self.assertFalse(r_bad_lvl.ok)
        finally:
            unregister_transport("custom_im")


if __name__ == "__main__":
    unittest.main()
