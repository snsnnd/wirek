# -*- coding: utf-8 -*-
"""插件重名的检测：注册冲突（action）与运行期键争用（变量）。"""
from __future__ import annotations

import unittest

from wirek.core.contracts import StepPlugin, StepResult
from wirek.core.registry import PluginRegistry
from wirek.core.writes_audit import detect_var_contention


class _StepA(StepPlugin):
    action = "demo.same"

    def execute(self, ctx, params):  # pragma: no cover - 不执行
        return StepResult(ok=True)


class _StepB(StepPlugin):
    action = "demo.same"

    def execute(self, ctx, params):  # pragma: no cover - 不执行
        return StepResult(ok=True)


class TestStepConflict(unittest.TestCase):
    def test_same_action_from_different_impl_is_reported(self) -> None:
        reg = PluginRegistry()
        reg.register_step(_StepA())
        reg.register_step(_StepB())
        conflicts = reg.step_conflicts()
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["action"], "demo.same")
        self.assertIn("_StepA", conflicts[0]["existing"])
        self.assertIn("_StepB", conflicts[0]["incoming"])
        # 只报告不阻断：后者生效
        self.assertIsInstance(reg.get_step("demo.same"), _StepB)

    def test_same_impl_reregistered_is_not_conflict(self) -> None:
        reg = PluginRegistry()
        reg.register_step(_StepA())
        reg.register_step(_StepA())
        self.assertEqual(reg.step_conflicts(), [])

    def test_override_silences_conflict(self) -> None:
        reg = PluginRegistry()
        reg.register_step(_StepA())
        reg.register_step(_StepB(), override=True)
        self.assertEqual(reg.step_conflicts(), [])
        self.assertIsInstance(reg.get_step("demo.same"), _StepB)


def _rec(action: str, keys: list[str]) -> dict:
    return {"action": action, "meta": {"var_writes": keys}}


class TestVarContention(unittest.TestCase):
    def test_two_actions_writing_same_key(self) -> None:
        res = detect_var_contention(
            [
                _rec("harness.agent", ["_agent_budget", "answer"]),
                _rec("agent_control.run", ["_agent_budget", "answer"]),
            ]
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["contended_keys"], ["_agent_budget", "answer"])
        self.assertEqual(res["contended"]["_agent_budget"], ["agent_control.run", "harness.agent"])

    def test_same_action_multiple_writes_is_not_contention(self) -> None:
        res = detect_var_contention(
            [_rec("logic.script", ["x"]), _rec("logic.script", ["x"]), _rec("logic.script", ["x"])]
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["contended"], {})

    def test_missing_meta_is_tolerated(self) -> None:
        res = detect_var_contention([{"action": "a"}, {}, {"action": "b", "meta": {}}])
        self.assertTrue(res["ok"])

    def test_summary_mentions_key(self) -> None:
        res = detect_var_contention([_rec("a", ["k"]), _rec("b", ["k"])])
        self.assertIn("k", res["summary"])


if __name__ == "__main__":
    unittest.main()
