# -*- coding: utf-8 -*-
"""多入口节点并行执行测试。"""
from __future__ import annotations

import threading
import time
import unittest

from wirek.core import GenericEngine, PluginRegistry, StepPlugin, StepResult


class _TimedStep(StepPlugin):
    action = "parallel.timed"

    def __init__(self, log, lock) -> None:
        self.log = log
        self.lock = lock

    def execute(self, ctx, params):
        tag = str(params.get("tag") or "")
        with self.lock:
            self.log.append(("start", tag, time.perf_counter()))
        time.sleep(0.18)
        with self.lock:
            self.log.append(("end", tag, time.perf_counter()))
        return StepResult(ok=True, actual=tag)


class RootParallelTests(unittest.TestCase):
    def _run_two_roots(self, *, mark_start: bool):
        log = []
        lock = threading.Lock()
        reg = PluginRegistry()
        reg.register_step(_TimedStep(log, lock))
        engine = GenericEngine(reg)
        plan = {
            "id": "root_parallel_test",
            "nodes": [
                {"id": "a", "action": "parallel.timed", "params": {"tag": "a"}, "start_node": mark_start},
                {"id": "b", "action": "parallel.timed", "params": {"tag": "b"}, "start_node": mark_start},
            ],
            "edges": [],
            "mode": "once",
            "max_workers": 2,
        }
        res = engine.run(plan)
        self.assertTrue(res["summary"]["ok"], res)
        return log

    def test_multiple_roots_default_sequential(self) -> None:
        log = self._run_two_roots(mark_start=False)
        self.assertEqual([x[1] for x in log], ["a", "a", "b", "b"])
        self.assertLessEqual(log[1][2], log[2][2])

    def test_multiple_start_nodes_parallel_overlap(self) -> None:
        log = self._run_two_roots(mark_start=True)
        starts = {tag: t for (kind, tag, t) in log if kind == "start"}
        ends = {tag: t for (kind, tag, t) in log if kind == "end"}
        self.assertEqual(set(starts), {"a", "b"})
        self.assertLess(max(starts.values()), min(ends.values()))

    def test_marked_start_node_overrides_default_roots(self) -> None:
        log = []
        lock = threading.Lock()
        reg = PluginRegistry()
        reg.register_step(_TimedStep(log, lock))
        engine = GenericEngine(reg)
        plan = {
            "id": "start_override_test",
            "nodes": [
                {"id": "a", "action": "parallel.timed", "params": {"tag": "a"}},
                {"id": "b", "action": "parallel.timed", "params": {"tag": "b"}, "start_node": True},
            ],
            "edges": [],
            "mode": "once",
        }
        res = engine.run(plan)
        self.assertTrue(res["summary"]["ok"], res)
        self.assertEqual([x[1] for x in log], ["b", "b"])


if __name__ == "__main__":
    unittest.main()
