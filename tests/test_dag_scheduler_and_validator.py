# -*- coding: utf-8 -*-
"""第三课测试：显式 DAG 队列调度器（解除 40 层深度限制）+ 静态参数/资源预检。"""
from __future__ import annotations

import unittest
from typing import Any

from wirek.core.contracts import StepPlugin, StepResult
from wirek.core.engine import GenericEngine, validate_plan_graph
from wirek.core.registry import PluginRegistry
from wirek.plugins import control


class _DummyCheckedPlugin(StepPlugin):
    action = "demo.checked"
    label = "带严格 Schema 和资源声明的测试插件"
    required_resource = "dummy_conn"
    params_schema = {
        "type": "object",
        "required": ["target"],
        "properties": {
            "target": {"type": "string"},
            "retries": {"type": "integer", "minimum": 1, "maximum": 10},
            "mode": {"type": "string", "enum": ["fast", "safe"]},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        return StepResult(ok=True, actual=params.get("target"))


class TestDAGSchedulerAndValidator(unittest.TestCase):
    def _make_registry(self) -> PluginRegistry:
        reg = PluginRegistry()
        control.register(reg)
        reg.register_step(_DummyCheckedPlugin())
        return reg

    def test_deep_60_node_chain_exceeds_old_40_depth_limit(self) -> None:
        """60 层线性 DAG 不再受旧 MAX_GRAPH_DEPTH=40 限制，且使用显式队列 O(1) 调用栈完成。"""
        reg = self._make_registry()
        eng = GenericEngine(reg)
        nodes = [
            {
                "id": f"n{i}",
                "action": "control.set_var",
                "params": {"name": "counter", "value": i},
            }
            for i in range(1, 61)
        ]
        edges = [{"from": f"n{i}", "to": f"n{i + 1}", "port": "out"} for i in range(1, 60)]
        plan = {"id": "deep_60", "nodes": nodes, "edges": edges, "max_steps": 200}

        res = eng.run(plan)
        self.assertTrue(res["summary"]["ok"], res["summary"])
        self.assertEqual(res["summary"]["total"], 60)
        self.assertEqual(res["steps"][-1]["node_id"], "n60")
        self.assertEqual(res["steps"][-1]["actual"], 60)

    def test_static_params_schema_validation_template_aware(self) -> None:
        """静态预检应拦截缺失必填项、类型错误、越界和非法枚举，但放行 {{模板}} 动态值。"""
        reg = self._make_registry()

        # 1. 缺失必填参数 target -> error
        bad_missing = {
            "id": "p_missing",
            "nodes": [{"id": "s1", "action": "demo.checked", "params": {}}],
            "edges": [],
        }
        r1 = validate_plan_graph(reg, bad_missing)
        self.assertFalse(r1["ok"])
        self.assertTrue(any("缺少必填参数: target" in e for e in r1["errors"]), r1)

        # 2. 静态类型/范围/枚举错误 -> error
        bad_range = {
            "id": "p_range",
            "nodes": [
                {
                    "id": "s1",
                    "action": "demo.checked",
                    "params": {"target": "ok", "retries": 99, "mode": "fast"},
                }
            ],
            "edges": [],
        }
        r2 = validate_plan_graph(reg, bad_range)
        self.assertFalse(r2["ok"])
        self.assertTrue(any("retries" in e for e in r2["errors"]), r2)

        # 3. 含 {{...}} 模板的参数应跳过静态类型检查，放行到运行期
        templated = {
            "id": "p_tpl",
            "nodes": [
                {
                    "id": "s1",
                    "action": "demo.checked",
                    "params": {"target": "{{t}}", "retries": "{{r}}", "mode": "{{m}}"},
                }
            ],
            "edges": [],
        }
        r3 = validate_plan_graph(reg, templated)
        self.assertTrue(r3["ok"], r3)

        # 4. 通过 cap 能力端口挂载的工具节点，允许省略由宿主运行时动态注入的必填参数
        cap_plan = {
            "id": "p_cap",
            "nodes": [
                {"id": "root", "action": "control.set_var", "params": {"name": "x", "value": 1}},
                {"id": "tool_node", "action": "demo.checked", "params": {}},
            ],
            "edges": [{"from": "root", "to": "tool_node", "port": "cap"}],
        }
        r4 = validate_plan_graph(reg, cap_plan)
        self.assertTrue(r4["ok"], r4)

    def test_resource_and_lifecycle_validation(self) -> None:
        """校验资源引用缺失预警、未注册资源类型预警，以及 setup/teardown/subflows 与 start_node 对齐。"""
        reg = self._make_registry()
        plan = {
            "id": "p_res",
            "resources": {
                "bad_r": {"type": "nonexistent_driver"},
            },
            "setup": [
                {"id": "init1", "action": "demo.checked", "params": {}},
            ],
            "nodes": [
                {
                    "id": "n1",
                    "action": "demo.checked",
                    "start_node": True,
                    "resource": "missing_conn",
                    "params": {"target": "a"},
                },
                {
                    "id": "n2",
                    "action": "control.set_var",
                    "params": {"name": "k", "value": 1},
                },
            ],
            "edges": [],
            "subflows": {
                "sf1": {
                    "nodes": [{"id": "sub_bad", "action": "demo.checked", "params": {}}],
                    "edges": [],
                }
            },
        }
        res = validate_plan_graph(reg, plan, resources_config={})
        self.assertFalse(res["ok"])
        # setup 和 subflow 中的参数错误都被捕获
        self.assertTrue(any("[setup]" in e and "target" in e for e in res["errors"]), res)
        self.assertTrue(any("[subflow:sf1]" in e and "target" in e for e in res["errors"]), res)
        # 资源预警与 start_node 导致的 n2 不可达预警都被捕获
        self.assertTrue(any("nonexistent_driver" in w for w in res["warnings"]), res)
        self.assertTrue(any("missing_conn" in w for w in res["warnings"]), res)
        self.assertTrue(any("'n2' 不可达" in w for w in res["warnings"]), res)


if __name__ == "__main__":
    unittest.main()
