# -*- coding: utf-8 -*-
"""后台 Trigger 调度器与 MCP 自预约工具单元测试。"""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from wirek.adapters.mcp_server import WirekMCPServer
from wirek.workspace.projects import save_project
from wirek.core.registry import PluginRegistry
from wirek.runtime.triggers import TriggerScheduler, TriggerStore
from wirek.workspace.flow_store import save_flow
from wirek.plugins import control as control_plugin


class TestTriggerSchedulerAndMcp(unittest.TestCase):
    def test_delayed_once_and_interval_max_runs_background_execution(self):
        """验证后台守护线程能按延迟单次与周期最大次数自动执行 Flow。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            calls: list[dict[str, Any]] = []
            lock = threading.Lock()

            def _runner(trig: dict[str, Any]) -> dict[str, Any]:
                with lock:
                    calls.append(dict(trig))
                return {"run_id": f"run_{len(calls)}", "summary": {"ok": True}}

            sched = TriggerScheduler(root, runner=_runner, poll_interval_s=0.03)
            sched.start()
            try:
                t_once = sched.schedule(
                    project_id="demo",
                    flow_id="f_once",
                    delay_s=0.05,
                    note="一次性延迟唤醒",
                )
                t_int = sched.schedule(
                    project_id="demo",
                    flow_id="f_heartbeat",
                    delay_s=0.02,
                    interval_s=0.05,
                    max_runs=3,
                    note="周期心跳 3 次",
                )

                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    s1 = sched.store.get(t_once["id"])
                    s2 = sched.store.get(t_int["id"])
                    if s1 and s2 and s1["status"] == "completed" and s2["status"] == "completed":
                        break
                    time.sleep(0.03)

                s1 = sched.store.get(t_once["id"])
                s2 = sched.store.get(t_int["id"])
                assert s1 is not None and s2 is not None
                self.assertEqual(s1["status"], "completed")
                self.assertEqual(s1["run_count"], 1)
                self.assertEqual(s2["status"], "completed")
                self.assertEqual(s2["run_count"], 3)
            finally:
                sched.stop()

    def test_stop_on_success_goal_driven_auto_stop(self):
        """验证 stop_on_success=True：前 2 次目标未达成继续按周期重试，第 3 次达标后自动停机。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            attempt = {"n": 0}

            def _goal_runner(trig: dict[str, Any]) -> dict[str, Any]:
                attempt["n"] += 1
                reached = attempt["n"] >= 3
                return {
                    "run_id": f"goal_{attempt['n']}",
                    "summary": {"ok": reached, "error": "" if reached else "goal_not_met"},
                }

            sched = TriggerScheduler(root, runner=_goal_runner, poll_interval_s=0.02)
            sched.start()
            try:
                trig = sched.schedule(
                    project_id="demo",
                    flow_id="f_goal",
                    delay_s=0.01,
                    interval_s=0.04,
                    max_runs=10,
                    stop_on_success=True,
                    note="直到目标达标为止",
                )
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    cur = sched.store.get(trig["id"])
                    if cur and cur["status"] == "completed":
                        break
                    time.sleep(0.02)
                cur = sched.store.get(trig["id"])
                assert cur is not None
                self.assertEqual(cur["status"], "completed")
                self.assertEqual(cur["run_count"], 3)
                self.assertTrue(cur["last_ok"])
            finally:
                sched.stop()

    def test_mcp_schedule_list_cancel_and_default_flow_runner(self):
        """验证 MCP schedule_flow / list_triggers / cancel_trigger 及默认真实 Flow 执行器。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            save_project(root, {"id": "demo", "name": "Demo"})
            save_flow(
                {
                    "id": "ping_flow",
                    "name": "心跳测试",
                    "nodes": [
                        {"id": "s1", "action": "control.set_var", "params": {"name": "alive", "value": "yes"}}
                    ],
                    "edges": [],
                },
                project_id="demo",
                root_dir=root,
            )

            reg = PluginRegistry()
            control_plugin.register(reg)
            srv = WirekMCPServer(root_dir=root, registry=reg)

            # 1. MCP schedule_flow（未来延迟任务 -> list_triggers -> cancel_trigger）
            s_res = srv.call_tool(
                "schedule_flow",
                {
                    "project_id": "demo",
                    "flow_id": "ping_flow",
                    "delay_s": 60.0,
                    "interval_s": 30.0,
                    "stop_on_success": True,
                    "note": "MCP 预约巡检",
                },
            )
            self.assertTrue(s_res["ok"])
            tid = s_res["trigger"]["id"]

            listed = srv.call_tool("list_triggers", {"project_id": "demo", "status": "active"})["triggers"]
            self.assertTrue(any(t["id"] == tid for t in listed))

            c_res = srv.call_tool("cancel_trigger", {"trigger_id": tid})
            self.assertTrue(c_res["ok"])
            self.assertEqual(c_res["trigger"]["status"], "cancelled")

            # 2. 验证默认 runner 真正跑通持久化 Flow
            sched = TriggerScheduler(root, poll_interval_s=0.05)
            imm = sched.schedule(project_id="demo", flow_id="ping_flow", delay_s=0.0)
            dispatched = sched.tick_once()
            self.assertEqual(dispatched, 1)
            done = sched.store.get(imm["id"])
            assert done is not None
            self.assertEqual(done["status"], "completed")
            self.assertTrue(done["last_ok"])
            self.assertEqual(done["run_count"], 1)

            # 3. 跨实例重启后 SQLite 持久化仍在
            store2 = TriggerStore(root / ".wirek_triggers.sqlite3")
            self.assertIsNotNone(store2.get(imm["id"]))


if __name__ == "__main__":
    unittest.main()
