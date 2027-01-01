# -*- coding: utf-8 -*-
"""验证核心解耦（零插件硬编码泄漏）与 SDK 通用复用能力。"""
from __future__ import annotations

import threading
import time
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from wirek import ui_server
from wirek.workspace import flow_store
from wirek.core import GenericEngine, PluginRegistry, get_default_registry
from wirek.runtime import JobManager
from wirek.sdk import (
    CancelToken,
    RunContext,
    StepPlugin,
    StepResult,
    action,
    badge,
    card,
    eval_condition,
    fail,
    normalize_graph,
    ok,
    poll_until,
    port,
    request_input,
    resolve_var_path,
    retry,
    validate_json_schema,
    validate_params,
)


class TestCoreDecouplingAndSdk(unittest.TestCase):
    def test_zero_plugin_imports_in_ui_server_and_sdk(self) -> None:
        root = Path(__file__).resolve().parent.parent
        ui_src = (root / "wirek" / "ui_server.py").read_text(encoding="utf-8")
        self.assertNotIn("plugins.", ui_src)
        for py_file in (root / "wirek" / "sdk").glob("*.py"):
            src = py_file.read_text(encoding="utf-8")
            self.assertNotIn("plugins.", src, f"SDK 不应反向依赖插件模块: {py_file.name}")

    def test_sdk_exports_action_primitives_and_core_utilities(self) -> None:
        @action("demo.branch_check", label="分支测试", ports=["high", "low"])
        def check_val(ctx: RunContext, val: int = 10):
            if val < 0:
                fail("不能为负数")
            return port("high", {"v": val}) if val >= 10 else port("low", {"v": val})

        step = getattr(check_val, "_wirek_step")
        self.assertIsInstance(step, StepPlugin)
        ctx = RunContext(run_id="r1", initial_vars={"a": {"b": [42]}})
        self.assertEqual(resolve_var_path(ctx.vars, "a.b[0]"), 42)
        self.assertTrue(eval_condition(10, "ge", 5))
        self.assertEqual(validate_params({"x": 1}, {"type": "object", "required": ["x"], "properties": {"x": {"type": "integer"}}}), "")
        self.assertEqual(validate_json_schema({"k": "v"}, {"type": "object", "required": ["k"]}), "")

        res_hi = step.execute(ctx, {"val": 20})
        self.assertTrue(res_hi.ok)
        self.assertEqual(res_hi.next_port, "high")

        res_err = step.execute(ctx, {"val": -1})
        self.assertFalse(res_err.ok)
        self.assertIn("不能为负数", res_err.error)

        nodes, edges = normalize_graph({"steps": [{"id": "s1", "action": "control.set_var"}]})
        self.assertEqual(len(nodes), 1)
        self.assertEqual(edges, [])

    def test_declarative_card_and_badge_helpers(self) -> None:
        res = ok(
            {"status": "ready"},
            cards=[card("摘要", "一切正常", kind="markdown", tone="success")],
            badges=[badge("电压", "3.31V", tone="info")],
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.meta["cards"][0]["kind"], "markdown")
        self.assertEqual(res.meta["badges"][0]["value"], "3.31V")

    def test_cancel_aware_retry_and_poll_until(self) -> None:
        tok = CancelToken()
        threading.Timer(0.08, lambda: tok.cancel("用户中断")).start()
        t0 = time.monotonic()
        with self.assertRaises(InterruptedError):
            retry(lambda: 1 / 0, attempts=5, delay_s=2.0, cancel_token=tok)
        self.assertLess(time.monotonic() - t0, 1.0)

        tok2 = CancelToken()
        threading.Timer(0.08, lambda: tok2.cancel("停止轮询")).start()
        t1 = time.monotonic()
        with self.assertRaises(InterruptedError):
            poll_until(lambda: False, timeout_s=5.0, interval_s=2.0, cancel_token=tok2)
        self.assertLess(time.monotonic() - t1, 1.0)

    def test_generic_ctx_request_input_and_emit_stream(self) -> None:
        class CustomInteractiveStep(StepPlugin):
            action = "custom.ask"
            ports = ["out"]

            def execute(self, ctx: RunContext, params: dict) -> StepResult:
                ctx.emit_stream("uart", "BOOT OK")
                resp = request_input(ctx, "选择串口", options=["COM3", "COM4"])
                return ok(resp)

        reg = PluginRegistry()
        reg.register_step(CustomInteractiveStep())
        engine = GenericEngine(reg)
        jm = JobManager()

        plan = {
            "id": "p_interactive",
            "nodes": [{"id": "n1", "action": "custom.ask", "params": {}}],
            "edges": [],
        }
        job = jm.start(engine, plan)
        job_id = job["job_id"]

        # Wait until waiting_input
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            snap = jm.get(job_id)
            if snap and snap["status"] == "waiting_input":
                break
            time.sleep(0.02)
        snap = jm.get(job_id)
        self.assertIsNotNone(snap)
        self.assertEqual(snap["status"], "waiting_input")
        self.assertEqual(snap["pending_input"]["node_id"], "n1")
        self.assertEqual(len(snap["pending_input"]["options"]), 2)

        self.assertTrue(jm.submit_input(job_id, {"action": "confirm", "choice": "COM3"}))
        final = jm.wait(job_id, timeout_s=3.0)
        self.assertEqual(final["status"], "completed")
        self.assertEqual(final["result"]["steps"][0]["actual"]["choice"], "COM3")

        # Verify stream event carried node_id
        stream_events = [
            ev for _, ev in jm.iter_events(job_id, from_index=0)
            if isinstance(ev, dict) and ev.get("phase") == "stream"
        ]
        self.assertTrue(any(ev.get("node_id") == "n1" and ev.get("payload") == "BOOT OK" for ev in stream_events))

    def test_plugin_hooks_mount_routes_port_labels_and_watch_dirs(self) -> None:
        # flow_store core PORT_LABELS no longer hardcodes harness cap/hook
        self.assertNotIn("cap", flow_store.PORT_LABELS)
        self.assertNotIn("hook", flow_store.PORT_LABELS)

        # Default registry merges plugin port labels & watch dirs
        reg = get_default_registry()
        self.assertEqual(reg.catalog.get_port_labels().get("cap"), "能力")
        self.assertEqual(reg.catalog.get_port_labels().get("hook"), "钩子")
        watch_dirs = reg.catalog.list_watch_dirs(enabled_plugins={"harness"})
        self.assertTrue(any(w["rel_path"] == ".harness/sessions" for w in watch_dirs))
        self.assertEqual(reg.catalog.list_watch_dirs(enabled_plugins={"control"}), [])

        # Mounted routes via router hooks still serve /api/flow/meta, /api/openapi/draft, and harness sessions
        route_paths = set(ui_server.app.openapi()["paths"].keys())
        self.assertIn("/api/openapi/draft", route_paths)
        self.assertIn("/api/projects/{project_id}/harness/sessions", route_paths)

        client = TestClient(ui_server.app)
        resp = client.get("/api/flow/meta")
        self.assertEqual(resp.status_code, 200)
        port_labels = resp.json()["port_labels"]
        self.assertEqual(port_labels.get("cap"), "能力")
        self.assertEqual(port_labels.get("body"), "循环体")


if __name__ == "__main__":
    unittest.main()
