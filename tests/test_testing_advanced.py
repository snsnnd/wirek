# -*- coding: utf-8 -*-
"""单元测试：testing 插件升级后的 9 个节点、View Registry 视图与端到端基线/评测闭环。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from wirek.core.context import RunContext
from wirek.core.engine import GenericEngine
from wirek.core.registry import PluginRegistry, get_default_registry
from wirek.workspace import save_project
from wirek.workspace.flow_store import save_flow
from wirek.plugins.testing import (
    AggregateStep,
    AllEqualStep,
    AssertManyStep,
    AssertStep,
    BaselineStep,
    CompareLedgersStep,
    DiffCheckStep,
    EvalSuiteStep,
    SchemaCheckStep,
    register as register_testing,
)


class _DummyResource:
    def __init__(self, snap: dict):
        self._snap = snap

    def snapshot(self) -> dict:
        return dict(self._snap)


class TestTestingAdvanced(unittest.TestCase):
    def test_register_all_nine_steps(self) -> None:
        reg = PluginRegistry()
        register_testing(reg)
        expected_actions = {
            "testing.assert",
            "testing.assert_many",
            "testing.schema_check",
            "testing.diff_check",
            "testing.all_equal",
            "testing.aggregate",
            "testing.compare_ledgers",
            "testing.baseline",
            "testing.eval_suite",
        }
        registered = {s["action"] for s in reg.list_steps()}
        self.assertTrue(expected_actions.issubset(registered))

    def test_assert_approx_and_kv_view(self) -> None:
        step = AssertStep()
        ctx = RunContext("test_run")

        r_ok = step.execute(ctx, {"actual": 12.04, "op": "approx", "expected": 12.0, "tolerance": 0.05})
        self.assertTrue(r_ok.ok)
        self.assertEqual(r_ok.next_port, "pass")
        self.assertEqual(r_ok.views[0]["kind"], "kv")

        r_rel = step.execute(ctx, {"actual": 101.5, "op": "approx", "expected": 100.0, "rel_tol": 0.02})
        self.assertTrue(r_rel.ok)

        r_fail = step.execute(ctx, {"actual": 12.2, "op": "approx", "expected": 12.0, "tolerance": 0.05})
        self.assertFalse(r_fail.ok)
        self.assertEqual(r_fail.next_port, "fail")
        self.assertIn("超出容差", r_fail.error)

    def test_assert_many_soft_assertions_and_table_view(self) -> None:
        step = AssertManyStep()
        ctx = RunContext("test_run")
        payload = {"status": 200, "data": {"voltage": 12.03, "mode": "AUTO"}, "latency_ms": 180}

        res = step.execute(
            ctx,
            {
                "target": payload,
                "rules": [
                    {"name": "HTTP 状态", "path": "status", "op": "eq", "expected": 200},
                    {"name": "电压容差", "path": "data.voltage", "op": "approx", "expected": 12.0, "tolerance": 0.05},
                    {"name": "耗时上限", "path": "latency_ms", "op": "lte", "expected": 100},
                    {"name": "缺失字段", "path": "data.missing", "op": "not_empty"},
                ],
            },
        )
        self.assertFalse(res.ok)
        self.assertEqual(res.next_port, "fail")
        self.assertEqual(res.metrics["rules_total"], 4)
        self.assertEqual(res.metrics["rules_passed"], 2)
        self.assertEqual(res.metrics["rules_failed"], 2)
        self.assertEqual(len(res.sub_steps), 4)
        self.assertEqual(res.views[0]["kind"], "table")
        self.assertEqual(len(res.views[0]["data"]["rows"]), 4)

    def test_schema_check_valid_and_multi_violations(self) -> None:
        step = SchemaCheckStep()
        ctx = RunContext("test_run")
        schema = {
            "type": "object",
            "required": ["id", "score", "tags"],
            "properties": {
                "id": {"type": "string", "minLength": 3, "pattern": "^item_"},
                "score": {"type": "number", "minimum": 0, "maximum": 100},
                "status": {"type": "string", "enum": ["ok", "warn"]},
                "tags": {
                    "type": "array",
                    "minItems": 1,
                    "items": {"type": "string"},
                },
            },
        }

        ok_res = step.execute(
            ctx,
            {
                "data": {"id": "item_01", "score": 95.5, "status": "ok", "tags": ["fast"]},
                "schema": schema,
            },
        )
        self.assertTrue(ok_res.ok)
        self.assertEqual(ok_res.next_port, "pass")
        self.assertEqual(ok_res.views[0]["kind"], "kv")

        bad_res = step.execute(
            ctx,
            {
                "data": {"id": "x", "score": 150, "status": "bad", "tags": [123]},
                "schema": schema,
            },
        )
        self.assertFalse(bad_res.ok)
        self.assertEqual(bad_res.next_port, "fail")
        self.assertGreaterEqual(bad_res.metrics["schema_errors"], 4)
        self.assertEqual(bad_res.views[0]["kind"], "table")

    def test_compare_ledgers_ops_tolerance_and_views(self) -> None:
        step = CompareLedgersStep()
        ctx = RunContext("test_run")

        res_ok = step.execute(
            ctx,
            {
                "ledgers": {
                    "trigger_count": {"actual": 100, "expected": 100},
                    "avg_voltage": {"actual": 5.02, "expected": 5.0, "op": "approx", "tolerance": 0.05},
                    "drop_rate": {"actual": 0.5, "expected": 1.0, "op": "lte"},
                }
            },
        )
        self.assertTrue(res_ok.ok)
        self.assertEqual(res_ok.next_port, "pass")
        self.assertEqual(res_ok.views[0]["kind"], "table")

        res_fail = step.execute(
            ctx,
            {
                "ledgers": {
                    "avg_voltage": {"actual": 5.3, "expected": 5.0, "op": "approx", "tolerance": 0.05},
                }
            },
        )
        self.assertFalse(res_fail.ok)
        self.assertEqual(res_fail.next_port, "fail")

    def test_existing_steps_views_and_aggregate_std(self) -> None:
        ctx = RunContext("test_run", initial_vars={"latencies": [10, 20, 30, 40]})
        agg = AggregateStep().execute(ctx, {"name": "latencies", "max_p95": 50})
        self.assertTrue(agg.ok)
        self.assertIn("std", agg.metrics)
        self.assertGreater(agg.metrics["std"], 0)
        self.assertEqual(agg.views[0]["kind"], "kv")

        eq = AllEqualStep().execute(ctx, {"values": ["A", "A", "A"]})
        self.assertTrue(eq.ok)
        self.assertEqual(eq.views[0]["kind"], "kv")

        ctx.snapshots["s1"] = {"a": 1, "b": 2}
        ctx.resources["default"] = _DummyResource({"a": 1, "b": 99})
        diff = DiffCheckStep().execute(ctx, {"name": "s1", "expect_changes": 1})
        self.assertTrue(diff.ok)
        self.assertEqual(diff.views[0]["kind"], "table")

    def test_baseline_record_and_regression_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctx = RunContext("test_run", initial_vars={"root_dir": str(root), "project_id": "demo"})
            step = BaselineStep()

            # 1. record_if_missing writes golden baseline
            r1 = step.execute(
                ctx,
                {
                    "mode": "record_if_missing",
                    "name": "agent_eval_v1",
                    "metrics": {"pass_rate": 95.0, "avg_ms": 200.0},
                },
            )
            self.assertTrue(r1.ok)
            self.assertEqual(r1.output_var["mode"], "recorded")
            self.assertTrue((root / "projects" / "demo" / ".wirek_baselines" / "agent_eval_v1.json").is_file())

            # 2. compare within tolerance (faster latency & higher pass_rate should pass)
            r2 = step.execute(
                ctx,
                {
                    "mode": "compare",
                    "name": "agent_eval_v1",
                    "metrics": {"pass_rate": 96.0, "avg_ms": 180.0},
                    "rules": {
                        "pass_rate": {"direction": "higher_is_better", "max_delta": 2.0},
                        "avg_ms": {"direction": "lower_is_better", "max_pct": 15.0},
                    },
                },
            )
            self.assertTrue(r2.ok)
            self.assertEqual(r2.next_port, "pass")
            self.assertEqual(r2.views[0]["kind"], "table")

            # 3. regression: pass_rate drops by 10, avg_ms increases by 50%
            r3 = step.execute(
                ctx,
                {
                    "mode": "compare",
                    "name": "agent_eval_v1",
                    "metrics": {"pass_rate": 85.0, "avg_ms": 300.0},
                    "rules": {
                        "pass_rate": {"direction": "higher_is_better", "max_delta": 2.0},
                        "avg_ms": {"direction": "lower_is_better", "max_pct": 15.0},
                    },
                },
            )
            self.assertFalse(r3.ok)
            self.assertEqual(r3.next_port, "fail")
            self.assertEqual(r3.metrics["baseline_regressions"], 2)

    def test_eval_suite_csv_and_pipe_into_baseline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_project(root, {"id": "demo", "name": "Demo"})
            proj_dir = root / "projects" / "demo"
            ds_dir = proj_dir / "datasets"
            ds_dir.mkdir(parents=True, exist_ok=True)
            (ds_dir / "cases.csv").write_text(
                "id,query,expected\nc1,hello,HELLO_OK\nc2,world,WORLD_OK\n",
                encoding="utf-8",
            )

            # Sub-flow under test: uppercases query + _OK via control.output
            save_flow(
                {
                    "id": "echo_under_test",
                    "name": "Echo Under Test",
                    "steps": [
                        {
                            "id": "out",
                            "action": "control.output",
                            "params": {"value": "{{query}}_OK"},
                        }
                    ],
                },
                project_id="demo",
                root_dir=root,
            )

            reg = get_default_registry(auto_discover=True, root_dir=root)
            engine = GenericEngine(reg)
            plan = {
                "name": "Eval + Baseline",
                "vars": {"root_dir": str(root), "project_id": "demo"},
                "steps": [
                    {
                        "id": "eval",
                        "action": "testing.eval_suite",
                        "save_as": "eval_res",
                        "params": {
                            "flow_id": "echo_under_test",
                            "dataset": "datasets/cases.csv",
                            "op": "regex",
                            "expected_field": "expected",
                            "min_pass_rate": 50.0,
                        },
                    },
                    {
                        "id": "base",
                        "action": "testing.baseline",
                        "params": {
                            "mode": "record_if_missing",
                            "name": "echo_eval",
                            "metrics": {
                                "pass_rate": "{{eval_res.pass_rate}}",
                                "avg_ms": "{{eval_res.avg_ms}}",
                            },
                        },
                    },
                ],
            }
            # Use case-insensitive expected in inline cases for exact match test
            eval_step = EvalSuiteStep()
            ctx = RunContext("test_run", initial_vars={"root_dir": str(root), "project_id": "demo"})
            ctx.registry = reg
            r_inline = eval_step.execute(
                ctx,
                {
                    "flow_id": "echo_under_test",
                    "dataset": [
                        {"id": "c1", "query": "hello", "expected": "hello_OK"},
                        {"id": "c2", "query": "world", "expected": "world_OK"},
                    ],
                    "op": "eq",
                    "min_pass_rate": 100.0,
                },
            )
            self.assertTrue(r_inline.ok)
            self.assertEqual(r_inline.metrics["pass_rate"], 100.0)
            self.assertEqual(len(r_inline.views), 2)
            self.assertEqual(r_inline.views[0]["kind"], "kv")
            self.assertEqual(r_inline.views[1]["kind"], "table")

            # Also verify CSV dataset loading + baseline pipeline via engine
            plan["steps"][0]["params"]["op"] = "not_empty"
            run_res = engine.run(plan, root_dir=root)
            self.assertTrue(run_res["summary"]["ok"])
            self.assertTrue((proj_dir / ".wirek_baselines" / "echo_eval.json").is_file())

    def test_eval_suite_drives_harness_agent_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_project(root, {"id": "demo", "name": "Demo"})
            save_flow(
                {
                    "id": "agent_qa",
                    "name": "Agent QA",
                    "steps": [
                        {
                            "id": "a1",
                            "action": "harness.agent",
                            "params": {
                                "provider": "openai",
                                "model": "gpt-4o-mini",
                                "api_key": "sk-test",
                                "prompt": "{{question}}",
                                "max_turns": 2,
                            },
                        }
                    ],
                },
                project_id="demo",
                root_dir=root,
            )

            from wirek.plugins.harness.providers.base import ModelTurnResult

            def _fake_call_provider(*args, **kwargs):
                hctx = kwargs.get("hctx") or {}
                messages = hctx.get("messages") or []
                q = str((messages[-1] if messages else {}).get("content") or "")
                ans = "Beijing" if "China" in q else "Tokyo"
                return ModelTurnResult(text=ans, usage={"input_tokens": 5, "output_tokens": 2})

            reg = get_default_registry(auto_discover=True, root_dir=root)
            ctx = RunContext("test_run", initial_vars={"root_dir": str(root), "project_id": "demo"})
            ctx.registry = reg

            with patch("wirek.plugins.harness.runtime.call_provider", side_effect=_fake_call_provider):
                res = EvalSuiteStep().execute(
                    ctx,
                    {
                        "flow_id": "agent_qa",
                        "dataset": [
                            {"id": "q1", "question": "Capital of China?", "expected": "Beijing"},
                            {"id": "q2", "question": "Capital of Japan?", "expected": "Tokyo"},
                        ],
                        "actual_path": "text",
                        "op": "contains",
                        "min_pass_rate": 100.0,
                    },
                )
            self.assertTrue(res.ok, res.error)
            self.assertEqual(res.metrics["pass_rate"], 100.0)
            self.assertEqual(res.metrics["eval_passed"], 2)


if __name__ == "__main__":
    unittest.main()
