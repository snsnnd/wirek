# -*- coding: utf-8 -*-
"""Tests for notify.read consumer cursors and TriggerStore kind='event' (flow_done:* & mailbox:* + max_depth)."""

from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from wirek.core.context import RunContext
from wirek.core.engine import GenericEngine
from wirek.core.registry import get_default_registry
from wirek.runtime.triggers import TriggerScheduler, TriggerStore
from wirek.plugins.notify import NotifyReadStep, NotifySendStep


class TestEventTriggersAndConsumer(unittest.TestCase):
    def test_mailbox_consumer_independent_cursors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store_dir = str(Path(tmp) / "mailbox")
            ctx = RunContext(run_id="r_mb", initial_vars={"project_dir": tmp})
            send_step = NotifySendStep()
            read_step = NotifyReadStep()

            res_send = send_step.execute(
                ctx,
                {
                    "channel": "mailbox",
                    "to": "#dev",
                    "subject": "API ready",
                    "body": "v1 deployed",
                    "transport_config": {"store_dir": store_dir},
                },
            )
            self.assertTrue(res_send.ok)

            r_coder_1 = read_step.execute(
                ctx,
                {"recipient": "#dev", "consumer": "coder", "unread_only": True, "mark_read": True, "store_dir": store_dir},
            )
            self.assertEqual(r_coder_1.actual["count"], 1)
            self.assertEqual(r_coder_1.actual["consumer"], "coder")

            r_coder_2 = read_step.execute(
                ctx,
                {"recipient": "#dev", "consumer": "coder", "unread_only": True, "mark_read": True, "store_dir": store_dir},
            )
            self.assertEqual(r_coder_2.actual["count"], 0)

            r_rev_1 = read_step.execute(
                ctx,
                {"recipient": "#dev", "consumer": "reviewer", "unread_only": True, "mark_read": True, "store_dir": store_dir},
            )
            self.assertEqual(r_rev_1.actual["count"], 1)
            self.assertEqual(r_rev_1.actual["consumer"], "reviewer")

            r_rev_2 = read_step.execute(
                ctx,
                {"recipient": "#dev", "consumer": "reviewer", "unread_only": True, "mark_read": True, "store_dir": store_dir},
            )
            self.assertEqual(r_rev_2.actual["count"], 0)

    def test_trigger_store_event_migration_matching_and_max_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "triggers.sqlite3"
            # Simulate legacy table without event_topic / max_depth
            conn = sqlite3.connect(str(db))
            conn.execute(
                """
                CREATE TABLE triggers (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    flow_id TEXT NOT NULL,
                    env TEXT NOT NULL DEFAULT '',
                    vars_json TEXT NOT NULL DEFAULT '{}',
                    kind TEXT NOT NULL DEFAULT 'once',
                    delay_s REAL NOT NULL DEFAULT 0.0,
                    interval_s REAL NOT NULL DEFAULT 0.0,
                    max_runs INTEGER NOT NULL DEFAULT 1,
                    stop_on_success INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'active',
                    run_count INTEGER NOT NULL DEFAULT 0,
                    next_run_at REAL NOT NULL,
                    last_run_at REAL,
                    last_run_id TEXT NOT NULL DEFAULT '',
                    last_ok INTEGER,
                    last_error TEXT NOT NULL DEFAULT '',
                    note TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                )
                """
            )
            conn.commit()
            conn.close()

            store = TriggerStore(db)
            with self.assertRaises(ValueError):
                store.create(project_id="default", flow_id="f1", kind="event", event_topic="")

            t_ev = store.create(
                project_id="default",
                flow_id="listener",
                kind="event",
                event_topic="flow_done:*",
                max_depth=3,
                max_runs=2,
            )
            self.assertEqual(t_ev["kind"], "event")
            self.assertEqual(t_ev["max_depth"], 3)
            self.assertEqual(store.list_due(), [])
            self.assertIsNone(store.next_due_at())

            matches = store.list_event_matches("flow_done:demo/a", project_id="default")
            self.assertEqual([m["id"] for m in matches], [t_ev["id"]])
            self.assertEqual(store.list_event_matches("mailbox:#dev", project_id="default"), [])

            after1 = store.record_execution(t_ev["id"], run_id="r1", ok=True)
            self.assertEqual(after1["status"], "active")
            after2 = store.record_execution(t_ev["id"], run_id="r2", ok=True)
            self.assertEqual(after2["status"], "completed")

    def test_mailbox_send_emits_event_and_respects_max_depth(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fired: list[dict] = []
            ev = threading.Event()

            def runner(trig: dict) -> dict:
                fired.append(trig)
                ev.set()
                return {"run_id": "sub_1", "summary": {"ok": True}}

            sched = TriggerScheduler(root, runner=runner, poll_interval_s=0.1)
            sched.start()
            try:
                trig = sched.schedule(
                    project_id="default",
                    flow_id="on_mail",
                    kind="event",
                    event_topic="mailbox:#room",
                    max_depth=2,
                )
                ctx = RunContext(
                    run_id="r_emit",
                    initial_vars={"root_dir": str(root), "project_id": "default", "project_dir": str(root)},
                )
                NotifySendStep().execute(
                    ctx,
                    {
                        "channel": "mailbox",
                        "to": "#room",
                        "subject": "hello room",
                        "body": "ping",
                    },
                )
                self.assertTrue(ev.wait(timeout=3.0))
                self.assertEqual(fired[0]["vars"]["_event_topic"], "mailbox:#room")
                self.assertEqual(fired[0]["vars"]["_event_payload"]["subject"], "hello room")
                self.assertEqual(fired[0]["vars"]["_event_depth"], 1)

                # Depth >= max_depth must be blocked
                blocked_res = sched.emit_event("mailbox:#room", {"subject": "loop"}, project_id="default", depth=2)
                self.assertEqual(blocked_res["dispatched"], [])
                self.assertEqual(blocked_res["blocked"], [trig["id"]])
                t_after = sched.store.get(trig["id"])
                self.assertIn("上限", t_after["last_error"])
            finally:
                sched.stop()

    def test_flow_completion_emits_flow_done_and_flow_ok(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seen_topics: list[str] = []
            done_ev = threading.Event()
            lock = threading.Lock()

            def runner(trig: dict) -> dict:
                with lock:
                    seen_topics.append(trig["vars"]["_event_topic"])
                    if len(seen_topics) >= 2:
                        done_ev.set()
                return {"run_id": f"trig_{len(seen_topics)}", "summary": {"ok": True}}

            sched = TriggerScheduler(root, runner=runner, poll_interval_s=0.1)
            sched.start()
            try:
                sched.schedule(project_id="default", flow_id="after_done", kind="event", event_topic="flow_done:producer")
                sched.schedule(project_id="default", flow_id="after_ok", kind="event", event_topic="flow_ok:producer")

                reg = get_default_registry(auto_discover=True)
                engine = GenericEngine(reg)
                plan = {
                    "id": "producer",
                    "project_id": "default",
                    "mode": "once",
                    "nodes": [{"id": "n1", "action": "control.set_var", "params": {"name": "x", "value": 1}}],
                    "edges": [],
                }
                res = engine.run(plan, root_dir=root)
                self.assertTrue(res["summary"]["ok"])
                self.assertTrue(done_ev.wait(timeout=3.0))
                self.assertEqual(set(seen_topics), {"flow_done:producer", "flow_ok:producer"})
            finally:
                sched.stop()


if __name__ == "__main__":
    unittest.main()
