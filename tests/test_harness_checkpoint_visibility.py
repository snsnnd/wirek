# -*- coding: utf-8 -*-
"""harness 断点保存失败必须可见，不能静默吞掉。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from wirek.plugins.harness import runtime as harness_runtime


class _FakeCtx:
    def __init__(self) -> None:
        self.vars: dict[str, Any] = {}
        self.logs: list[tuple[str, str]] = []

    def log(self, channel: str, message: str) -> None:
        self.logs.append((channel, message))


def _make_runtime(tmp: Path) -> Any:
    rt = harness_runtime.AgentRuntime.__new__(harness_runtime.AgentRuntime)
    rt.hctx = {"session_id": "s1", "meta": {"persisted": True}, "messages": []}
    rt.root_dir = tmp
    rt.project_id = ""
    rt.ctx = _FakeCtx()
    return rt


class TestCheckpointVisibility(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_success_marks_checkpoint_ok(self) -> None:
        rt = _make_runtime(self.tmp)
        rt._checkpoint_session(3)
        self.assertTrue(rt.hctx["meta"]["checkpoint_ok"])
        self.assertEqual(rt.hctx["meta"]["checkpoint_turn"], 3)
        self.assertNotIn("checkpoint_error", rt.hctx["meta"])

    def test_failure_is_recorded_and_logged(self) -> None:
        rt = _make_runtime(self.tmp)
        with mock.patch.object(harness_runtime, "save_session_context", side_effect=OSError("磁盘满")):
            rt._checkpoint_session(2)
        meta = rt.hctx["meta"]
        self.assertFalse(meta["checkpoint_ok"])
        self.assertIn("磁盘满", meta["checkpoint_error"])
        # 失败时不应声称已保存到第 2 轮
        self.assertNotIn("checkpoint_turn", meta)
        self.assertTrue(any("断点保存失败" in msg for _, msg in rt.ctx.logs))

    def test_readonly_session_skips_checkpoint(self) -> None:
        rt = _make_runtime(self.tmp)
        rt.hctx["meta"]["readonly"] = True
        rt._checkpoint_session(1)
        self.assertNotIn("checkpoint_ok", rt.hctx["meta"])


if __name__ == "__main__":
    unittest.main()
