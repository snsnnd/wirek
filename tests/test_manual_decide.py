# -*- coding: utf-8 -*-
from __future__ import annotations

import threading
import time
import unittest

from scptest.core.engine import GenericEngine
from scptest.core.jobs import JobManager
from scptest.core.registry import get_default_registry


class ManualDecideTests(unittest.TestCase):
    def _make_engine(self):
        reg = get_default_registry(auto_discover=True)
        return GenericEngine(reg)

    def test_auto_choice_confirm_and_reject(self):
        engine = self._make_engine()
        plan = {
            "id": "decide_auto",
            "name": "auto decide",
            "nodes": [
                {
                    "id": "d1",
                    "action": "manual.decide",
                    "params": {
                        "title": "选择修复方案",
                        "options": [
                            {"value": "opt_a", "label": "方案 A"},
                            {"value": "opt_b", "label": "方案 B"},
                        ],
                        "auto_choice": "opt_b",
                    },
                    "save_as": "decision",
                },
                {
                    "id": "ok_node",
                    "action": "control.set_var",
                    "params": {"name": "picked", "value": "{{decision.choice}}"},
                },
            ],
            "edges": [{"from": "d1", "to": "ok_node", "port": "confirm"}],
        }
        res = engine.run(plan)
        self.assertTrue(res["summary"]["ok"])
        by_id = {s.get("id") or s.get("node_id"): s for s in res["steps"]}
        self.assertEqual(by_id["d1"]["actual"]["label"], "方案 B")
        self.assertEqual(by_id["ok_node"]["actual"], "opt_b")

    def test_job_manager_suspend_and_resume_with_dynamic_options(self):
        engine = self._make_engine()
        jm = JobManager()
        plan = {
            "id": "decide_web",
            "name": "web modal decide",
            "vars": {
                "agent_opts": [
                    {"value": "patch_min", "label": "最小改动", "description": "仅修复校验边界"},
                    {"value": "refactor", "label": "彻底重构", "description": "重写解析器"},
                ]
            },
            "nodes": [
                {
                    "id": "d1",
                    "action": "manual.decide",
                    "params": {
                        "title": "请审批 Agent 方案",
                        "message": "请选择要执行的修改策略",
                        "options": "{{agent_opts}}",
                    },
                    "save_as": "dec",
                },
                {
                    "id": "after_confirm",
                    "action": "control.set_var",
                    "params": {"name": "final_msg", "value": "{{dec.choice}}:{{dec.comment}}"},
                },
            ],
            "edges": [{"from": "d1", "to": "after_confirm", "port": "confirm"}],
        }

        started = jm.start(engine, plan)
        job_id = started["job_id"]

        # 等待作业进入 waiting_input 状态
        pending = None
        for _ in range(50):
            snap = jm.get(job_id, include_result=False)
            if snap and snap.get("status") == "waiting_input" and snap.get("pending_input"):
                pending = snap["pending_input"]
                break
            time.sleep(0.05)

        self.assertIsNotNone(pending)
        self.assertEqual(pending["title"], "请审批 Agent 方案")
        self.assertEqual(len(pending["options"]), 2)
        self.assertEqual(pending["options"][0]["value"], "patch_min")

        # 模拟前端用户选择并提交
        ok = jm.submit_input(
            job_id,
            {
                "prompt_id": pending["prompt_id"],
                "action": "confirm",
                "choice": "patch_min",
                "comment": "保留旧接口兼容",
            },
        )
        self.assertTrue(ok)

        final = jm.wait(job_id, timeout_s=5.0)
        self.assertIsNotNone(final)
        self.assertTrue(final["done"])
        self.assertTrue(final["result"]["summary"]["ok"])
        by_id = {s.get("id") or s.get("node_id"): s for s in final["result"]["steps"]}
        self.assertEqual(by_id["after_confirm"]["actual"], "patch_min:保留旧接口兼容")

    def test_job_manager_cancel_while_waiting_input(self):
        engine = self._make_engine()
        jm = JobManager()
        plan = {
            "id": "decide_cancel",
            "name": "cancel while waiting",
            "nodes": [
                {
                    "id": "d1",
                    "action": "manual.decide",
                    "params": {"title": "等待取消", "options": ["A", "B"]},
                }
            ],
            "edges": [],
        }
        job_id = jm.start(engine, plan)["job_id"]
        for _ in range(50):
            snap = jm.get(job_id, include_result=False)
            if snap and snap.get("status") == "waiting_input":
                break
            time.sleep(0.05)

        jm.cancel(job_id, reason="用户点击停止")
        final = jm.wait(job_id, timeout_s=5.0)
        self.assertTrue(final["done"])
        self.assertEqual(final["status"], "cancelled")


if __name__ == "__main__":
    unittest.main()
