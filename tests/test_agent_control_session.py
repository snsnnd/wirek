# -*- coding: utf-8 -*-
"""agent_control 会话指针登记测试：只存元数据，不存消息。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from wirek.core.session_store import FileSessionStore
from wirek.plugins.agent_control import (
    _agent_session_key,
    load_agent_session,
    save_agent_session,
)


class TestAgentSessionRegistry(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = FileSessionStore(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_key_is_namespaced_and_safe(self) -> None:
        self.assertEqual(_agent_session_key("claude", "abc-123"), "claude-abc-123")
        self.assertNotIn("/", _agent_session_key("opencode", "a/b"))

    def test_roundtrip_keeps_only_metadata(self) -> None:
        ok = save_agent_session(
            "demo",
            "claude",
            "sess-1",
            {
                "cli_session_id": "sess-1",
                "harness": "claude",
                "first_prompt": "修一下登录",
                "turns": 2,
                "usage": {"tokens": 120},
            },
            store=self.store,
            flow_id="flows/main",
        )
        self.assertTrue(ok)
        loaded = load_agent_session("demo", "claude", "sess-1", store=self.store)
        self.assertEqual(loaded["turns"], 2)
        self.assertEqual(loaded["usage"]["tokens"], 120)
        # 不应存消息内容
        self.assertNotIn("messages", loaded)

    def test_missing_project_or_key_returns_none(self) -> None:
        self.assertIsNone(load_agent_session("", "claude", "s", store=self.store))
        self.assertIsNone(load_agent_session("demo", "claude", "", store=self.store))
        self.assertFalse(save_agent_session("", "claude", "s", {}, store=self.store))

    def test_unknown_session_returns_none(self) -> None:
        self.assertIsNone(load_agent_session("demo", "claude", "not-exist", store=self.store))

    def test_overwrite_updates_turns(self) -> None:
        save_agent_session("demo", "claude", "s1", {"turns": 1}, store=self.store)
        save_agent_session("demo", "claude", "s1", {"turns": 2}, store=self.store)
        self.assertEqual(load_agent_session("demo", "claude", "s1", store=self.store)["turns"], 2)


if __name__ == "__main__":
    unittest.main()
