# -*- coding: utf-8 -*-
"""harness 会话接入内核存储：信封格式、旧格式兼容、摘要与重命名仍可用。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from wirek.core.session_store import SESSION_SCHEMA_VERSION
from wirek.plugins.harness.state import (
    empty_context,
    list_session_summaries,
    load_session_context,
    rename_session,
    save_session_context,
    update_session_overrides,
)


class TestHarnessSessionStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.project = "demo"
        self.storage = self.root / "projects" / self.project / ".harness"
        self.sessions = self.storage / "sessions"
        self.sessions.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _ctx(self, session_id: str, text: str = "hello") -> dict:
        hctx = empty_context(session_id)
        hctx["messages"] = [{"role": "user", "content": text}]
        hctx.setdefault("meta", {})["flow_id"] = "flows/main"
        return hctx

    def test_save_writes_kernel_envelope(self) -> None:
        hctx = self._ctx("s1")
        path = save_session_context(hctx, self.storage)
        raw = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(raw["schema_version"], SESSION_SCHEMA_VERSION)
        self.assertEqual(raw["project_id"], self.project)
        self.assertEqual(raw["payload"]["messages"][0]["content"], "hello")

    def test_load_roundtrip(self) -> None:
        save_session_context(self._ctx("s1", "hi there"), self.storage)
        loaded = load_session_context("s1", self.storage)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["messages"][0]["content"], "hi there")

    def test_legacy_raw_file_is_skipped(self) -> None:
        """早期裸格式不再兼容：应被当作过期数据跳过，而不是半解析。"""
        legacy = self._ctx("old", "legacy text")
        (self.sessions / "old.json").write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        self.assertIsNone(load_session_context("old", self.storage))
        self.assertEqual(list_session_summaries(self.root, self.project), [])

    def test_list_summaries_reads_envelope(self) -> None:
        save_session_context(self._ctx("s1", "标题行\n正文"), self.storage)
        summaries = list_session_summaries(self.root, self.project)
        self.assertEqual(len(summaries), 1)
        self.assertEqual(summaries[0]["session_id"], "s1")
        self.assertIn("标题行", summaries[0]["title"])

    def test_rename_keeps_payload_readable(self) -> None:
        save_session_context(self._ctx("s1"), self.storage)
        res = rename_session(self.root, self.project, "s1", "s2")
        self.assertEqual(res["new_id"], "s2")
        self.assertFalse((self.sessions / "s1.json").exists())
        loaded = load_session_context("s2", self.storage)
        self.assertEqual(loaded["session_id"], "s2")
        self.assertEqual(loaded["messages"][0]["content"], "hello")

    def test_overrides_survive_in_envelope(self) -> None:
        save_session_context(self._ctx("s1"), self.storage)
        update_session_overrides(self.root, self.project, "s1", env_override="prod")
        loaded = load_session_context("s1", self.storage)
        self.assertEqual((loaded.get("meta") or {}).get("env_override"), "prod")

    def test_non_project_layout_still_writes_readable_envelope(self) -> None:
        """无法识别项目布局时直接落盘，但仍写内核信封，保证自己读得回来。"""
        plain = self.root / "loose" / "sessions"
        plain.mkdir(parents=True, exist_ok=True)
        save_session_context(self._ctx("s9"), self.root / "loose")
        raw = json.loads((plain / "s9.json").read_text(encoding="utf-8"))
        self.assertEqual(raw["schema_version"], SESSION_SCHEMA_VERSION)
        self.assertIn("messages", raw["payload"])
        loaded = load_session_context("s9", self.root / "loose")
        self.assertEqual(loaded["messages"][0]["content"], "hello")


if __name__ == "__main__":
    unittest.main()
