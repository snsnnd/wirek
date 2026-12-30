# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from wirek.core.context import CancelToken
from wirek.plugins.agent_control.acp_client import (
    _normalize_acp_usage,
    resolve_acp_argv,
    run_acp_agent,
    to_wsl_path,
)

_MOCK_ACP_SERVER = textwrap.dedent("""
    import json, sys

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        mid = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {}

        def send(obj):
            sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\\n")
            sys.stdout.flush()

        if method == "initialize":
            send({
                "jsonrpc": "2.0",
                "id": mid,
                "result": {
                    "protocolVersion": 1,
                    "agentCapabilities": {"loadSession": True, "sessionCapabilities": {"resume": {}}},
                    "agentInfo": {"name": "MockACP", "version": "1.0.0"},
                },
            })
        elif method == "session/new":
            send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": "ses_new_1"}})
        elif method == "session/resume":
            send({"jsonrpc": "2.0", "id": mid, "result": {"sessionId": params.get("sessionId")}})
        elif method == "session/set_config_option":
            send({"jsonrpc": "2.0", "id": mid, "result": {"ok": True}})
        elif method == "session/prompt":
            sid = params.get("sessionId")
            text = (params.get("prompt") or [{}])[0].get("text", "")
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "Think "}}}})
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "step."}}}})
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {"sessionUpdate": "tool_call", "toolCallId": "tc1", "title": "Read file", "kind": "read", "status": "in_progress", "rawInput": {"path": "a.txt"}}}})
            if "NEED_PERM" in text:
                send({"jsonrpc": "2.0", "id": 999, "method": "session/request_permission", "params": {"sessionId": sid, "options": [{"optionId": "opt_allow", "kind": "allow_once"}, {"optionId": "opt_deny", "kind": "reject_once"}]}})
                perm_line = sys.stdin.readline().strip()
                perm_msg = json.loads(perm_line)
                outcome = ((perm_msg.get("result") or {}).get("outcome") or {})
                reply = f"PERM:{outcome.get('outcome')}:{outcome.get('optionId', '')}"
            elif "SLOW_CANCEL" in text:
                c_line = sys.stdin.readline().strip()
                c_msg = json.loads(c_line)
                reply = f"CANCELLED:{c_msg.get('method')}"
            else:
                reply = f"ECHO:{sid}:{text}"
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {"sessionUpdate": "tool_call_update", "toolCallId": "tc1", "status": "completed", "content": [{"type": "content", "content": {"type": "text", "text": "file ok"}}]}}})
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": reply}}}})
            send({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": sid, "update": {"sessionUpdate": "usage_update", "cost": {"amount": 0.002, "currency": "USD"}}}})
            send({"jsonrpc": "2.0", "id": mid, "result": {"stopReason": "end_turn", "usage": {"inputTokens": 100, "outputTokens": 25, "totalTokens": 125, "cachedReadTokens": 60, "thoughtTokens": 10}}})
""")


class AcpAdapterTests(unittest.TestCase):
    def _write_mock(self, td: str) -> list[str]:
        p = Path(td) / "mock_acp.py"
        p.write_text(_MOCK_ACP_SERVER, encoding="utf-8")
        return [sys.executable, str(p)]

    def test_to_wsl_path(self) -> None:
        self.assertEqual(to_wsl_path(r"D:\wirek\projects\default"), "/mnt/d/wirek/projects/default")
        self.assertEqual(to_wsl_path("C:/Users/demo"), "/mnt/c/Users/demo")
        self.assertEqual(to_wsl_path("/home/aaa/repo"), "/home/aaa/repo")

    def test_resolve_custom_command(self) -> None:
        argv, via_wsl = resolve_acp_argv("acp", command="wsl /home/aaa/.opencode/bin/opencode acp")
        self.assertEqual(argv, ["wsl", "/home/aaa/.opencode/bin/opencode", "acp"])
        self.assertTrue(via_wsl)
        with self.assertRaises(ValueError):
            resolve_acp_argv("acp", command="")

    def test_full_streaming_session_and_resume(self) -> None:
        events: list[dict] = []
        with tempfile.TemporaryDirectory() as td:
            argv = self._write_mock(td)
            res = run_acp_agent(
                argv=argv,
                prompt="hello",
                cwd=td,
                model="deepseek/deepseek-flash",
                on_progress=events.append,
            )
            self.assertTrue(res.ok, res.error)
            self.assertEqual(res.session_id, "ses_new_1")
            self.assertEqual(res.text, "ECHO:ses_new_1:hello")
            self.assertEqual(res.thinking, ["Think step."])
            self.assertEqual(len(res.actions), 1)
            self.assertEqual(res.actions[0]["tool"], "Read file")
            self.assertEqual(res.actions[0]["output"], "file ok")
            self.assertEqual(res.usage["input_tokens"], 100)
            self.assertEqual(res.usage["cached_tokens"], 60)
            self.assertEqual(res.usage["cost"]["amount"], 0.002)
            self.assertTrue(any(e.get("event") == "action_start" for e in events))
            self.assertTrue(any(e.get("event") == "action_end" for e in events))

            res2 = run_acp_agent(argv=argv, prompt="again", cwd=td, resume_session_id="ses_prev_9")
            self.assertTrue(res2.ok, res2.error)
            self.assertEqual(res2.session_id, "ses_prev_9")
            self.assertEqual(res2.text, "ECHO:ses_prev_9:again")

    def test_permission_allow_vs_reject(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            argv = self._write_mock(td)
            r_allow = run_acp_agent(argv=argv, prompt="NEED_PERM", cwd=td, permission_mode="acceptEdits")
            self.assertTrue(r_allow.ok)
            self.assertEqual(r_allow.text, "PERM:selected:opt_allow")

            r_deny = run_acp_agent(argv=argv, prompt="NEED_PERM", cwd=td, permission_mode="")
            self.assertTrue(r_deny.ok)
            self.assertEqual(r_deny.text, "PERM:selected:opt_deny")

    def test_cancel_sends_session_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            argv = self._write_mock(td)
            tok = CancelToken()

            def _trigger() -> None:
                time.sleep(0.35)
                tok.cancel()

            t = threading.Thread(target=_trigger, daemon=True)
            t.start()
            res = run_acp_agent(argv=argv, prompt="SLOW_CANCEL", cwd=td, cancel_token=tok, timeout_s=10)
            t.join(timeout=2)
            self.assertFalse(res.ok)
            self.assertTrue(res.cancelled)


if __name__ == "__main__":
    unittest.main()
