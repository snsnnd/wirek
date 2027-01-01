# -*- coding: utf-8 -*-
"""Trigger 宿主接入 / 内部运行不上报 / 完成事件去重。

覆盖三处接入面修复：
1. `ensure_scheduler` 让服务端与 API/MCP 能真正拉起常驻调度器（P0-1）；
2. `engine.run(internal=True)` 不发射 flow_done（P0-2）；
3. 同一次运行结束只派发一次（flow_done + flow_ok 双 topic 去重，P1-3）。
"""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

from wirek.core.engine import GenericEngine
from wirek.core.registry import get_default_registry
from wirek.runtime.triggers import TriggerScheduler, ensure_scheduler, get_active_scheduler


def _plan(flow_id: str = "producer") -> dict:
    return {
        "id": flow_id,
        "project_id": "default",
        "mode": "once",
        "nodes": [{"id": "n1", "action": "control.set_var", "params": {"name": "x", "value": 1}}],
        "edges": [],
    }


def _engine() -> GenericEngine:
    reg = get_default_registry(auto_discover=True)
    return GenericEngine(reg)


def _wait_until(pred, timeout_s: float = 2.0, step_s: float = 0.02) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(step_s)
    return pred()


class TestTriggerHosting(unittest.TestCase):
    def test_ensure_scheduler_is_singleton_and_runs_due_trigger(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fired: list[dict] = []
            ev = threading.Event()

            def runner(trig: dict) -> dict:
                fired.append(trig)
                ev.set()
                return {"run_id": "r1", "summary": {"ok": True}}

            sched = ensure_scheduler(root, runner=runner)
            self.assertIsNotNone(sched)
            try:
                self.assertIs(ensure_scheduler(root, runner=runner), sched)
                self.assertEqual(get_active_scheduler(root), sched)

                sched.schedule(project_id="default", flow_id="do_it", delay_s=0.01)
                self.assertTrue(ev.wait(timeout=3.0))
                self.assertEqual(fired[0]["flow_id"], "do_it")
            finally:
                sched.stop()

            self.assertIsNone(get_active_scheduler(root))
            # 停机后再次 ensure 应拿到新实例
            sched2 = ensure_scheduler(root, runner=runner)
            self.assertIsNotNone(sched2)
            self.assertIsNot(sched2, sched)
            sched2.stop()

    def test_ensure_scheduler_respects_disable_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old = os.environ.get("WIREK_DISABLE_TRIGGERS")
            os.environ["WIREK_DISABLE_TRIGGERS"] = "1"
            try:
                self.assertIsNone(ensure_scheduler(Path(tmp)))
                self.assertIsNone(get_active_scheduler(Path(tmp)))
            finally:
                if old is None:
                    os.environ.pop("WIREK_DISABLE_TRIGGERS", None)
                else:
                    os.environ["WIREK_DISABLE_TRIGGERS"] = old

    def test_internal_run_does_not_emit_flow_done(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fired: list[dict] = []

            sched = TriggerScheduler(root, runner=lambda t: fired.append(t) or {"summary": {"ok": True}})
            sched.start()
            try:
                sched.schedule(project_id="default", flow_id="listener", kind="event", event_topic="flow_done:*")

                # 内部运行（子流程 / eval 用例）不得广播
                _engine().run(_plan("producer"), root_dir=root, origin="flow")
                time.sleep(0.3)
                self.assertEqual(fired, [])

                # 正式运行正常广播
                res = _engine().run(_plan("producer"), root_dir=root, origin="cli")
                self.assertEqual(res["manifest"]["origin"], "cli")
                self.assertTrue(_wait_until(lambda: len(fired) >= 1))
                self.assertEqual(fired[0]["vars"]["_event_topic"], "flow_done:producer")
            finally:
                sched.stop()

    def test_origin_enum_derives_visibility(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fired: list[str] = []

            def runner(trig: dict) -> dict:
                fired.append(str(trig["vars"].get("_event_topic") or ""))
                return {"summary": {"ok": True}}

            sched = TriggerScheduler(root, runner=runner, poll_interval_s=0.05)
            sched.start()
            try:
                sched.schedule(project_id="default", flow_id="any", kind="event", event_topic="flow_done:*")
                # agent 身份属于内部执行，不广播
                res = _engine().run(_plan("p1"), root_dir=root, origin="agent")
                self.assertEqual(res["manifest"]["origin"], "agent")
                self.assertEqual(res["extra"].get("origin"), "agent")
                time.sleep(0.25)
                self.assertEqual(fired, [])

                # 未知身份按外部入口 api 处理，保持既有行为
                res2 = _engine().run(_plan("p2"), root_dir=root, origin="不存在的身份")
                self.assertEqual(res2["manifest"]["origin"], "api")
                self.assertNotIn("origin", res2["extra"])
                self.assertTrue(_wait_until(lambda: len(fired) >= 1))
                self.assertEqual(fired[0], "flow_done:p2")
            finally:
                sched.stop()

    def test_flow_completion_dispatches_once_for_wildcard_subscriber(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fired: list[str] = []
            lock = threading.Lock()

            def runner(trig: dict) -> dict:
                with lock:
                    fired.append(str(trig["vars"].get("_event_topic") or ""))
                return {"summary": {"ok": True}}

            sched = TriggerScheduler(root, runner=runner, poll_interval_s=0.05)
            sched.start()
            try:
                sched.schedule(project_id="default", flow_id="after_any", kind="event", event_topic="*")
                _engine().run(_plan("producer"), root_dir=root)
                time.sleep(0.4)
                # flow_done + flow_ok 同属一次结束，只应派发一次
                self.assertEqual(len(fired), 1, fired)
            finally:
                sched.stop()


if __name__ == "__main__":
    unittest.main()
