# -*- coding: utf-8 -*-
"""testing 测试与断言插件包独立抽离单元测试。"""
from __future__ import annotations

import unittest

from wirek.core import GenericEngine, PluginRegistry
from wirek.workspace import annotate_plugins_meta


class TestTestingPluginExtraction(unittest.TestCase):
    def test_testing_pack_discovered_and_separated_from_control(self) -> None:
        reg = PluginRegistry()
        reg.discover_package("wirek.plugins")
        self.assertEqual(reg.catalog.list_load_errors(), [])

        packs = {p["id"]: p for p in reg.catalog.list_packs()}
        self.assertIn("testing", packs)
        self.assertIn("control", packs)
        self.assertFalse(packs["testing"]["locked"])
        self.assertTrue(packs["control"]["locked"])
        self.assertIn("testing.", packs["testing"]["step_prefixes"])

        listed_actions = {s["action"] for s in reg.list_steps()}
        for act in (
            "testing.assert",
            "testing.diff_check",
            "testing.all_equal",
            "testing.aggregate",
            "testing.compare_ledgers",
        ):
            self.assertIn(act, listed_actions)

        # 不保留旧 control.* 兼容别名，确保 control 与 testing 边界完全干净
        for old_act in (
            "control.assert",
            "control.diff_check",
            "control.all_equal",
            "control.aggregate",
            "control.compare_ledgers",
        ):
            self.assertNotIn(old_act, listed_actions)
            self.assertFalse(reg.has_step(old_act))

    def test_testing_steps_execute_via_engine_and_ctx_ops(self) -> None:
        reg = PluginRegistry()
        reg.discover_package("wirek.plugins")
        eng = GenericEngine(reg)

        plan = {
            "id": "p_testing_native",
            "steps": [
                {"id": "c1", "action": "control.collect", "params": {"name": "lat", "value": 10}},
                {"id": "c2", "action": "control.collect", "params": {"name": "lat", "value": 20}},
                {"id": "a1", "action": "testing.assert", "params": {"actual": 20, "op": "gte", "expected": 15}},
                {"id": "eq", "action": "testing.all_equal", "params": {"values": ["ok", "ok"]}},
                {"id": "ag", "action": "testing.aggregate", "params": {"name": "lat", "max_p95": 30, "min_count": 2}},
                {
                    "id": "ld",
                    "action": "testing.compare_ledgers",
                    "params": {"ledgers": {"tx": {"actual": 2, "expected": 2}}},
                },
                {
                    "id": "py",
                    "action": "logic.script",
                    "params": {
                        "code": (
                            "r1 = ctx.call('testing.assert', actual='hello', op='contains', expected='ell')\n"
                            "r2 = ctx.ops.testing.all_equal(values=['x', 'x'])\n"
                            "return {'r1': r1.is_ok, 'r2': r2.is_ok}\n"
                        )
                    },
                },
            ],
        }
        res = eng.run(plan)
        self.assertTrue(res["summary"]["ok"])
        py_step = next(s for s in res["steps"] if s["node_id"] == "py")
        self.assertEqual(py_step["actual"], {"r1": True, "r2": True})

    def test_testing_pack_can_be_toggled_off_per_project(self) -> None:
        reg = PluginRegistry()
        reg.discover_package("wirek.plugins")
        meta = annotate_plugins_meta(reg.describe_all(), enabled_plugins=["control", "logic"])

        step_map = {s["action"]: s for s in meta["steps"]}
        self.assertTrue(step_map["control.set_var"]["enabled"])
        self.assertTrue(step_map["control.branch"]["enabled"])
        self.assertEqual(step_map["testing.assert"]["pack_id"], "testing")
        self.assertFalse(step_map["testing.assert"]["enabled"])
        self.assertFalse(step_map["testing.aggregate"]["enabled"])


if __name__ == "__main__":
    unittest.main()
