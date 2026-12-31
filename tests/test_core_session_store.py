# -*- coding: utf-8 -*-
"""会话持久化地基测试：原子写、版本迁移、寻址安全、配额清理、后端可替换。"""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from wirek.core.session_store import (
    SESSION_SCHEMA_VERSION,
    FileSessionStore,
    SessionRecord,
    SessionStore,
    SessionStoreError,
    get_session_store,
    migrate_payload,
    register_session_migration,
    register_session_store,
)


class TestFileSessionStore(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = FileSessionStore(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_roundtrip_preserves_plugin_payload(self) -> None:
        rec = SessionRecord(
            session_id="s1",
            project_id="demo",
            flow_id="flows/main",
            run_id="r1",
            payload={"messages": [{"role": "user", "content": "hi"}], "usage": {"tokens": 10}},
        )
        key = self.store.save(rec)
        self.assertEqual(key, "demo/s1")

        loaded = self.store.load("s1", "demo")
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded.payload["messages"][0]["content"], "hi")
        self.assertEqual(loaded.flow_id, "flows/main")
        self.assertTrue(loaded.updated_at)

    def test_no_temp_files_left_behind(self) -> None:
        self.store.save(SessionRecord(session_id="s1", project_id="demo", payload={"a": 1}))
        session_dir = Path(self._tmp.name) / "projects" / "demo" / "sessions"
        leftovers = [p.name for p in session_dir.iterdir() if p.name.startswith(".tmp_")]
        self.assertEqual(leftovers, [])

    def test_overwrite_is_atomic_and_complete(self) -> None:
        for i in range(5):
            self.store.save(SessionRecord(session_id="s1", project_id="demo", payload={"i": i}))
        loaded = self.store.load("s1", "demo")
        self.assertEqual(loaded.payload["i"], 4)

    def test_missing_session_returns_none(self) -> None:
        self.assertIsNone(self.store.load("nope", "demo"))

    def test_path_traversal_is_rejected(self) -> None:
        for bad in ("../evil", "a/b", "", "x" * 200):
            with self.assertRaises(SessionStoreError):
                self.store.load(bad, "demo")

    def test_list_and_delete(self) -> None:
        self.store.save(SessionRecord(session_id="s1", project_id="demo", payload={}))
        self.store.save(SessionRecord(session_id="s2", project_id="demo", payload={}))
        ids = {s["session_id"] for s in self.store.list_sessions("demo")}
        self.assertEqual(ids, {"s1", "s2"})
        self.assertTrue(self.store.delete("s1", "demo"))
        self.assertFalse(self.store.delete("s1", "demo"))
        self.assertEqual({s["session_id"] for s in self.store.list_sessions("demo")}, {"s2"})

    def test_prune_by_count_keeps_newest(self) -> None:
        for i in range(4):
            self.store.save(SessionRecord(session_id=f"s{i}", project_id="demo", payload={}))
            time.sleep(0.01)
        removed = self.store.prune("demo", max_count=2)
        self.assertEqual(removed, 2)
        kept = {s["session_id"] for s in self.store.list_sessions("demo")}
        self.assertEqual(kept, {"s2", "s3"})

    def test_prune_by_age(self) -> None:
        self.store.save(SessionRecord(session_id="old", project_id="demo", payload={}))
        path = Path(self._tmp.name) / "projects" / "demo" / "sessions" / "old.json"
        old = time.time() - 10 * 86400
        import os

        os.utime(path, (old, old))
        self.assertEqual(self.store.prune("demo", older_than_days=1), 1)


class TestSchemaVersioning(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.store = FileSessionStore(Path(self._tmp.name))
        self.dir = Path(self._tmp.name) / "projects" / "demo" / "sessions"
        self.dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_raw(self, data: dict[str, Any]) -> None:
        (self.dir / "s1.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    def test_future_schema_is_rejected_with_readable_error(self) -> None:
        self._write_raw({"session_id": "s1", "project_id": "demo", "schema_version": SESSION_SCHEMA_VERSION + 5})
        with self.assertRaises(SessionStoreError) as cm:
            self.store.load("s1", "demo")
        self.assertIn("schema", str(cm.exception))

    def test_missing_migration_raises(self) -> None:
        with self.assertRaises(SessionStoreError):
            migrate_payload({}, 0, session_id="s1")

    def test_registered_migration_is_applied(self) -> None:
        if SESSION_SCHEMA_VERSION > 1:
            self.skipTest("当前版本无需迁移演示")
        self._write_raw({"session_id": "s1", "project_id": "demo", "schema_version": 0, "payload": {"old": True}})
        register_session_migration(0, lambda p: {**p, "migrated": True})
        loaded = self.store.load("s1", "demo")
        self.assertTrue(loaded.payload["migrated"])
        self.assertEqual(loaded.schema_version, SESSION_SCHEMA_VERSION)

    def test_corrupted_file_reports_clearly(self) -> None:
        (self.dir / "s1.json").write_text("{not json", encoding="utf-8")
        with self.assertRaises(SessionStoreError) as cm:
            self.store.load("s1", "demo")
        self.assertIn("损坏", str(cm.exception))


class _MemoryStore(SessionStore):
    name = "memory_test"

    def __init__(self) -> None:
        self.data: dict[str, SessionRecord] = {}

    def save(self, record: SessionRecord) -> str:
        self.data[record.session_id] = record
        return record.session_id

    def load(self, session_id: str, project_id: str) -> SessionRecord | None:
        return self.data.get(session_id)

    def list_sessions(self, project_id: str) -> list[dict[str, Any]]:
        return [{"session_id": k} for k in self.data]

    def delete(self, session_id: str, project_id: str) -> bool:
        return self.data.pop(session_id, None) is not None


class TestStoreRegistry(unittest.TestCase):
    def test_custom_backend_can_be_registered_and_used(self) -> None:
        store = _MemoryStore()
        register_session_store(store)
        self.assertIs(get_session_store("memory_test"), store)

    def test_unknown_backend_reports_available_ones(self) -> None:
        with self.assertRaises(SessionStoreError) as cm:
            get_session_store("nope")
        self.assertIn("file", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
