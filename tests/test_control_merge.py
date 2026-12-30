# -*- coding: utf-8 -*-
"""通用 control.merge 节点单元测试（零配置并行汇合、字典浅/深合并、按分支键保留与列表聚合）。"""
from __future__ import annotations

import time
import unittest
from typing import Any

from wirek.core.contracts import StepPlugin, StepResult
from wirek.core.engine import GenericEngine
from wirek.core.registry import PluginRegistry
from wirek.plugins import control as control_plugin


class EmitPayloadStep(StepPlugin):
    action = "test.emit_payload"
    label = "测试输出"
    group = "测试"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        delay_ms = int(params.get("delay_ms") or 0)
        if delay_ms > 0:
            time.sleep(delay_ms / 1000.0)
        payload = params.get("payload")
        return StepResult(ok=True, actual=payload, output_var=payload, next_port="out")


class TestControlMerge(unittest.TestCase):
    def _make_engine(self) -> GenericEngine:
        reg = PluginRegistry()
        control_plugin.register(reg)
        reg.register_step(EmitPayloadStep())
        return GenericEngine(reg)

    def test_auto_merge_parallel_branches_dict_and_keyed(self):
        """并行 fan-out 汇入 control.merge 时，不填 sources 也能自动收集所有上游分支输出。"""
        engine = self._make_engine()

        def _build_plan(mode: str, conflict: str = "overwrite") -> dict[str, Any]:
            return {
                "id": f"p_merge_{mode}",
                "nodes": [
                    {
                        "id": "start",
                        "action": "test.emit_payload",
                        "parallel": True,
                        "params": {"payload": "go"},
                    },
                    {
                        "id": "b1",
                        "action": "test.emit_payload",
                        "save_as": "dev_a",
                        "params": {
                            "delay_ms": 20,
                            "payload": {"temp": 36.5, "meta": {"ok": True, "a": 1}, "shared": "from_a"},
                        },
                    },
                    {
                        "id": "b2",
                        "action": "test.emit_payload",
                        "params": {
                            "delay_ms": 5,
                            "payload": {"voltage": 5.01, "meta": {"b": 2}, "shared": "from_b"},
                        },
                    },
                    {
                        "id": "m",
                        "action": "control.merge",
                        "join_mode": "all",
                        "save_as": "merged",
                        "params": {"mode": mode, "conflict": conflict},
                    },
                ],
                "edges": [
                    {"from": "start", "to": "b1"},
                    {"from": "start", "to": "b2"},
                    {"from": "b1", "to": "m"},
                    {"from": "b2", "to": "m"},
                ],
            }

        # 1. dict 浅合并（按边顺序 b1 -> b2，overwrite 覆盖）
        res = engine.run(_build_plan("dict", "overwrite"))
        self.assertTrue(res["summary"]["ok"])
        m_step = next(s for s in res["steps"] if s["node_id"] == "m")
        self.assertEqual(
            m_step["actual"],
            {"temp": 36.5, "voltage": 5.01, "meta": {"b": 2}, "shared": "from_b"},
        )
        self.assertEqual(m_step["meta"]["source_count"], 2)

        # 2. deep_dict 递归深合并 + conflict=keep_first
        res_deep = engine.run(_build_plan("deep_dict", "keep_first"))
        self.assertTrue(res_deep["summary"]["ok"])
        m_deep = next(s for s in res_deep["steps"] if s["node_id"] == "m")
        self.assertEqual(
            m_deep["actual"],
            {"temp": 36.5, "voltage": 5.01, "meta": {"ok": True, "a": 1, "b": 2}, "shared": "from_a"},
        )

        # 3. keyed 按分支键名保留（b1 用 save_as="dev_a"，b2 回退用节点 ID "b2"）
        res_keyed = engine.run(_build_plan("keyed"))
        self.assertTrue(res_keyed["summary"]["ok"])
        m_keyed = next(s for s in res_keyed["steps"] if s["node_id"] == "m")
        self.assertIn("dev_a", m_keyed["actual"])
        self.assertIn("b2", m_keyed["actual"])
        self.assertEqual(m_keyed["actual"]["dev_a"]["temp"], 36.5)
        self.assertEqual(m_keyed["actual"]["b2"]["voltage"], 5.01)

    def test_list_mode_flatten_and_explicit_sources(self):
        """验证 list 聚合（含 flatten 展开）、逗号字符串 / dict 显式 sources 与 conflict=list。"""
        engine = self._make_engine()
        plan = {
            "id": "p_merge_list",
            "nodes": [
                {
                    "id": "s1",
                    "action": "test.emit_payload",
                    "save_as": "art_a",
                    "params": {"payload": [{"file": "a.png"}, {"file": "b.png"}]},
                },
                {
                    "id": "s2",
                    "action": "test.emit_payload",
                    "save_as": "art_b",
                    "params": {"payload": [{"file": "c.png"}]},
                },
                {
                    "id": "m_flat",
                    "action": "control.merge",
                    "save_as": "all_arts",
                    "params": {
                        "mode": "list",
                        "flatten": True,
                        "sources": "art_a, art_b",
                    },
                },
                {
                    "id": "m_conflict_list",
                    "action": "control.merge",
                    "params": {
                        "mode": "dict",
                        "conflict": "list",
                        "sources": [
                            {"score": 90, "tag": "a"},
                            {"score": 95, "tag": "b"},
                        ],
                    },
                },
                {
                    "id": "m_dict_map",
                    "action": "control.merge",
                    "params": {
                        "mode": "keyed",
                        "sources": {
                            "first": "{{art_a}}",
                            "second": "{{art_b}}",
                        },
                    },
                },
            ],
            "edges": [
                {"from": "s1", "to": "s2"},
                {"from": "s2", "to": "m_flat"},
                {"from": "m_flat", "to": "m_conflict_list"},
                {"from": "m_conflict_list", "to": "m_dict_map"},
            ],
        }
        res = engine.run(plan)
        self.assertTrue(res["summary"]["ok"])

        flat_step = next(s for s in res["steps"] if s["node_id"] == "m_flat")
        self.assertEqual(
            flat_step["actual"],
            [{"file": "a.png"}, {"file": "b.png"}, {"file": "c.png"}],
        )

        conflict_step = next(s for s in res["steps"] if s["node_id"] == "m_conflict_list")
        self.assertEqual(
            conflict_step["actual"],
            {"score": [90, 95], "tag": ["a", "b"]},
        )

        map_step = next(s for s in res["steps"] if s["node_id"] == "m_dict_map")
        self.assertEqual(len(map_step["actual"]["first"]), 2)
        self.assertEqual(len(map_step["actual"]["second"]), 1)


if __name__ == "__main__":
    unittest.main()
