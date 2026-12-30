# -*- coding: utf-8 -*-
"""验证 SQLite Checkpoint 断点续跑、跨 Job 资源互斥锁与进程组超时/取消强杀。"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from wirek.core import (
    CancelToken,
    GenericEngine,
    JobManager,
    PluginRegistry,
    ResourcePlugin,
    RuntimeStore,
    StepPlugin,
    StepResult,
    run_subprocess_managed,
)
from wirek.sdk import ok


class TestRuntimeResilience(unittest.TestCase):
    def test_sqlite_checkpoint_and_resume_across_restart(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "runtime.db"
            call_counts = {"n1": 0, "n2": 0, "n3": 0}
            should_fail_n2 = {"fail": True}

            class StepN1(StepPlugin):
                action = "ckpt.n1"
                ports = ["out"]

                def execute(self, ctx, params):
                    call_counts["n1"] += 1
                    return ok({"token": "secret-42"}, output_var="secret-42")

            class StepN2(StepPlugin):
                action = "ckpt.n2"
                ports = ["out"]

                def execute(self, ctx, params):
                    call_counts["n2"] += 1
                    if should_fail_n2["fail"]:
                        return StepResult(ok=False, error="模拟中途故障")
                    return ok({"seen_val": ctx.vars.get("tok")}, output_var=f"ok:{ctx.vars.get('tok')}")

            class StepN3(StepPlugin):
                action = "ckpt.n3"
                ports = ["out"]

                def execute(self, ctx, params):
                    call_counts["n3"] += 1
                    return ok({"final": ctx.vars.get("mid")})

            reg = PluginRegistry()
            reg.register_step(StepN1())
            reg.register_step(StepN2())
            reg.register_step(StepN3())
            engine = GenericEngine(reg)

            plan = {
                "id": "p_resume",
                "project_id": "proj1",
                "on_error": "stop",
                "nodes": [
                    {"id": "n1", "action": "ckpt.n1", "save_as": "tok", "params": {}},
                    {"id": "n2", "action": "ckpt.n2", "save_as": "mid", "params": {}},
                    {"id": "n3", "action": "ckpt.n3", "params": {}},
                ],
                "edges": [
                    {"from": "n1", "to": "n2", "port": "out"},
                    {"from": "n2", "to": "n3", "port": "out"},
                ],
            }

            # 第一次运行：n1 成功落盘 Checkpoint，n2 失败中止
            jm1 = JobManager(db_path=db_path)
            j1 = jm1.start(engine, plan)
            res1 = jm1.wait(j1["job_id"], timeout_s=5.0)
            self.assertNotEqual(res1["status"], "completed")
            self.assertEqual(call_counts, {"n1": 1, "n2": 1, "n3": 0})
            jm1.store.close()

            # 模拟服务重启：构造全新的 JobManager 读取同一份 SQLite
            should_fail_n2["fail"] = False
            jm2 = JobManager(db_path=db_path)
            rec_list = jm2.list_recoverable(project_id="proj1")
            self.assertEqual(len(rec_list), 1)
            self.assertEqual(rec_list[0]["job_id"], j1["job_id"])
            self.assertEqual(rec_list[0]["completed_count"], 1)

            # 从断点续跑：n1 绝不重复执行，n2 从 Checkpoint 拿到 tok="secret-42" 并流转到 n3
            j2 = jm2.resume(j1["job_id"], engine)
            res2 = jm2.wait(j2["job_id"], timeout_s=5.0)
            self.assertEqual(res2["status"], "completed")
            self.assertEqual(call_counts, {"n1": 1, "n2": 2, "n3": 1})
            steps = res2["result"]["steps"]
            self.assertTrue(steps[0]["meta"].get("resumed"))
            self.assertEqual(steps[1]["actual"]["seen_val"], "secret-42")
            self.assertEqual(steps[2]["actual"]["final"], "ok:secret-42")
            jm2.store.close()

    def test_cross_job_exclusive_resource_lock(self) -> None:
        state_lock = threading.Lock()
        in_flight = {"cur": 0, "max": 0}

        class MockSerialResource(ResourcePlugin):
            resource_type = "mock_serial"
            exclusive = True

            def connect(self, config):
                self.cfg = config

            def disconnect(self):
                pass

        class SerialWriteStep(StepPlugin):
            action = "serial.write"
            ports = ["out"]
            required_resource = "mock_serial"

            def execute(self, ctx, params):
                with state_lock:
                    in_flight["cur"] += 1
                    in_flight["max"] = max(in_flight["max"], in_flight["cur"])
                time.sleep(0.12)
                with state_lock:
                    in_flight["cur"] -= 1
                return ok({"written": True})

        reg = PluginRegistry()
        reg.register_resource(MockSerialResource)
        reg.register_step(SerialWriteStep())
        engine = GenericEngine(reg)
        jm = JobManager()

        plan = {
            "id": "p_serial",
            "resources": {"default": {"type": "mock_serial", "com_port": "COM9"}},
            "nodes": [{"id": "n1", "action": "serial.write", "params": {}}],
            "edges": [],
        }

        # 两个独立 Job 同时访问同一 COM9 串口
        j1 = jm.start(engine, plan)
        j2 = jm.start(engine, plan)
        r1 = jm.wait(j1["job_id"], timeout_s=5.0)
        r2 = jm.wait(j2["job_id"], timeout_s=5.0)
        self.assertEqual(r1["status"], "completed")
        self.assertEqual(r2["status"], "completed")
        # 严格互斥，同一时刻最多 1 个 Job 进入临界区
        self.assertEqual(in_flight["max"], 1)

    def test_managed_subprocess_process_group_timeout_and_cancel(self) -> None:
        # 1. 超时强杀整棵进程树（验证子进程也被杀死而非孤儿残留）
        with tempfile.TemporaryDirectory() as tmp:
            pid_file = Path(tmp) / "child.pid"
            if sys.platform != "win32":
                cmd = f'{sys.executable} -c "import os, time; open({str(pid_file)!r}, \'w\').write(str(os.getpid())); time.sleep(30)" & wait'
                res = run_subprocess_managed(cmd, shell=True, timeout_s=0.3)
                self.assertTrue(res.timed_out)
                if pid_file.is_file():
                    child_pid = int(pid_file.read_text().strip())
                    time.sleep(0.1)
                    stat_p = Path(f"/proc/{child_pid}/stat")
                    if stat_p.exists():
                        self.assertIn(") Z ", stat_p.read_text(encoding="utf-8", errors="ignore"))
                    else:
                        with self.assertRaises(ProcessLookupError):
                            os.kill(child_pid, 0)

        # 2. CancelToken 即时取消外部进程
        tok = CancelToken()
        threading.Timer(0.1, lambda: tok.cancel("用户取消")).start()
        t0 = time.monotonic()
        res2 = run_subprocess_managed(
            [sys.executable, "-c", "import time; time.sleep(20)"],
            timeout_s=10.0,
            cancel_token=tok,
        )
        self.assertTrue(res2.cancelled)
        self.assertLess(time.monotonic() - t0, 1.5)


    def test_step_timeout_cancels_derived_token_without_cancelling_parent(self) -> None:
        reg = PluginRegistry()
        step_cancelled = threading.Event()
        after_ran = {"ok": False, "parent_cancelled": None}

        class SlowWaitStep(StepPlugin):
            action = "test.slow_wait"
            def execute(self, ctx, params):
                if ctx.cancel_token.wait(5.0):
                    step_cancelled.set()
                return StepResult(ok=True, actual="done")

        class AfterStep(StepPlugin):
            action = "test.after_step"
            def execute(self, ctx, params):
                after_ran["ok"] = True
                after_ran["parent_cancelled"] = ctx.cancel_token.cancelled
                return StepResult(ok=True, actual="after_ok")

        reg.register_step(SlowWaitStep())
        reg.register_step(AfterStep())
        engine = GenericEngine(reg)
        parent_tok = CancelToken()

        plan = {
            "id": "p_step_timeout_cancel",
            "on_error": "continue",
            "nodes": [
                {"id": "n1", "action": "test.slow_wait", "timeout_s": 0.15, "params": {}},
                {"id": "n2", "action": "test.after_step", "params": {}},
            ],
            "edges": [{"from": "n1", "to": "n2", "port": "out"}],
        }
        res = engine.run(plan, cancel_token=parent_tok)
        # 步骤超时必须立即透传取消信号给步骤内部的派生 CancelToken
        self.assertTrue(step_cancelled.wait(timeout=1.0))
        # 但不能污染/取消父流程的 CancelToken，后续步骤在 on_error=continue 下正常执行
        self.assertFalse(parent_tok.cancelled)
        self.assertTrue(after_ran["ok"])
        self.assertFalse(after_ran["parent_cancelled"])
        self.assertEqual(res["steps"][0]["meta"].get("timed_out"), True)
        self.assertTrue(res["steps"][1]["ok"])

    def test_plan_timeout_s_aborts_main_and_runs_teardown(self) -> None:
        reg = PluginRegistry()
        teardown_state = {"ran": False, "token_cancelled": None}

        class SleepStep(StepPlugin):
            action = "test.sleep_tok"
            def execute(self, ctx, params):
                ctx.cancel_token.wait(float(params.get("sec", 5.0)))
                return StepResult(ok=not ctx.cancel_token.cancelled, actual="slept")

        class CleanupStep(StepPlugin):
            action = "test.cleanup"
            def execute(self, ctx, params):
                teardown_state["ran"] = True
                teardown_state["token_cancelled"] = ctx.cancel_token.cancelled
                return StepResult(ok=True, actual="cleaned")

        reg.register_step(SleepStep())
        reg.register_step(CleanupStep())
        engine = GenericEngine(reg)

        # 非法 timeout_s 预检拦截
        bad = engine.validate_plan({"id": "bad_to", "timeout_s": -1, "steps": [{"id": "s1", "action": "test.sleep_tok"}]})
        self.assertFalse(bad["ok"])

        plan = {
            "id": "p_total_timeout",
            "timeout_s": 0.2,
            "steps": [
                {"id": "s1", "action": "test.sleep_tok", "params": {"sec": 5.0}},
            ],
            "teardown": [
                {"id": "td1", "action": "test.cleanup", "params": {}},
            ],
        }
        t0 = time.monotonic()
        res = engine.run(plan)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.5)
        self.assertEqual(res["summary"]["exec_status"], "timed_out")
        self.assertTrue(res["summary"].get("timed_out"))
        self.assertFalse(res["summary"]["ok"])
        # teardown 必须照常执行且拿到的令牌未被主流程超时污染
        self.assertTrue(teardown_state["ran"])
        self.assertFalse(teardown_state["token_cancelled"])

    def test_repeat_fixed_rate_avoids_cumulative_drift(self) -> None:
        reg = PluginRegistry()

        class WorkStep(StepPlugin):
            action = "test.work_40ms"
            def execute(self, ctx, params):
                time.sleep(0.04)
                return StepResult(ok=True, actual=ctx.vars.get("iteration"))

        reg.register_step(WorkStep())
        engine = GenericEngine(reg)

        # 4 轮、每轮耗时 40ms、周期 80ms：
        # 固定频率总耗时应接近 3 * 80ms + 40ms ≈ 280ms（远小于非固定频率的 4 * 40ms + 3 * 80ms = 400ms）
        plan_fixed = {
            "id": "p_fixed_rate",
            "mode": "repeat",
            "repeat": {"count": 4, "interval_ms": 80, "fixed_rate": True},
            "steps": [{"id": "w1", "action": "test.work_40ms", "params": {}}],
        }
        t0 = time.perf_counter()
        res_fixed = engine.run(plan_fixed)
        dur_fixed = time.perf_counter() - t0
        self.assertTrue(res_fixed["summary"]["ok"])
        self.assertEqual(res_fixed["summary"]["repeat_stats"]["count"], 4)
        self.assertLess(dur_fixed, 0.36)

    def test_control_poll_until_succeeds_and_times_out(self) -> None:
        from wirek.plugins.control import register as register_control

        reg = PluginRegistry()
        register_control(reg)
        counter = {"n": 0}

        class ProbeStatusStep(StepPlugin):
            action = "test.probe_status"
            def execute(self, ctx, params):
                counter["n"] += 1
                state = "ready" if counter["n"] >= 3 else "booting"
                return StepResult(ok=True, actual=state)

        reg.register_step(ProbeStatusStep())
        engine = GenericEngine(reg)

        # 1. 第 3 次轮询命中条件 -> pass 端口
        plan_ok = {
            "id": "p_poll_ok",
            "nodes": [
                {
                    "id": "p1",
                    "action": "control.poll_until",
                    "params": {
                        "action": "test.probe_status",
                        "op": "eq",
                        "expected": "ready",
                        "interval_ms": 20,
                        "timeout_s": 2.0,
                    },
                },
            ],
            "edges": [],
        }
        res_ok = engine.run(plan_ok)
        self.assertTrue(res_ok["summary"]["ok"])
        self.assertEqual(res_ok["steps"][0]["actual"], "ready")
        self.assertEqual(res_ok["steps"][0]["next_port"], "pass")
        self.assertEqual(res_ok["steps"][0]["meta"]["attempts"], 3)

        # 2. 永远不满足 -> 超时走 fail 端口
        plan_to = {
            "id": "p_poll_timeout",
            "on_error": "continue",
            "nodes": [
                {
                    "id": "p1",
                    "action": "control.poll_until",
                    "params": {
                        "action": "test.probe_status",
                        "until_expr": "actual == 'never_match'",
                        "interval_ms": 20,
                        "timeout_s": 0.1,
                    },
                },
            ],
            "edges": [],
        }
        res_to = engine.run(plan_to)
        self.assertFalse(res_to["steps"][0]["ok"])
        self.assertEqual(res_to["steps"][0]["next_port"], "fail")
        self.assertTrue(res_to["steps"][0]["meta"].get("timed_out"))

    def test_control_emit_and_wait_event_across_parallel_branches(self) -> None:
        from wirek.plugins.control import register as register_control

        reg = PluginRegistry()
        register_control(reg)
        engine = GenericEngine(reg)

        # 两个并行 start_node 分支：
        # 分支 A：延时 60ms 后 emit_event("dut_ready", {"v": 3.3})
        # 分支 B：立即 wait_event("dut_ready") 并收到 payload
        plan = {
            "id": "p_parallel_event_sync",
            "max_workers": 4,
            "nodes": [
                {"id": "a_sleep", "action": "control.sleep", "start_node": True, "params": {"ms": 60}},
                {"id": "a_emit", "action": "control.emit_event", "params": {"name": "dut_ready", "payload": {"v": 3.3}}},
                {"id": "b_wait", "action": "control.wait_event", "start_node": True, "save_as": "evt", "params": {"name": "dut_ready", "timeout_s": 2.0}},
            ],
            "edges": [
                {"from": "a_sleep", "to": "a_emit", "port": "out"},
            ],
        }
        res = engine.run(plan)
        self.assertTrue(res["summary"]["ok"])
        wait_rec = next(r for r in res["steps"] if r["node_id"] == "b_wait")
        self.assertTrue(wait_rec["ok"])
        self.assertEqual(wait_rec["next_port"], "pass")
        self.assertEqual(wait_rec["actual"], {"v": 3.3})

        # 超时场景
        plan_to = {
            "id": "p_wait_timeout",
            "steps": [
                {"id": "w1", "action": "control.wait_event", "params": {"name": "no_such_event", "timeout_s": 0.08}},
            ],
        }
        res_to = engine.run(plan_to)
        self.assertFalse(res_to["summary"]["ok"])
        self.assertEqual(res_to["steps"][0]["next_port"], "fail")
        self.assertTrue(res_to["steps"][0]["meta"].get("timed_out"))

if __name__ == "__main__":
    unittest.main()
