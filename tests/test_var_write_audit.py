# -*- coding: utf-8 -*-
"""运行时变量写入观测与输出契约对账测试。"""
from __future__ import annotations

import unittest
from typing import Any

from wirek.core.context import RunContext
from wirek.core.contracts import StepPlugin, StepResult
from wirek.core.engine import GenericEngine
from wirek.core.registry import PluginRegistry
from wirek.core.writes_audit import audit_writes


class _Writer(StepPlugin):
    action = "demo.writer"
    label = "写变量"
    writes = {"declared_key": "string"}

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        ctx.vars["declared_key"] = "v"
        ctx.vars["surprise_key"] = 1
        ctx.vars["_internal"] = "hidden"
        return StepResult(ok=True)


class _StaleWriter(StepPlugin):
    action = "demo.stale"
    label = "声明但没写"
    writes = {"never_written": "string", "real_key": "any"}

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        ctx.vars["real_key"] = 2
        return StepResult(ok=True)


class _WildcardWriter(StepPlugin):
    action = "demo.wild"
    label = "通配声明"
    writes = {"row.*": "any"}

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        ctx.vars["row.id"] = 7
        return StepResult(ok=True)


class TestVarWriteObservation(unittest.TestCase):
    def test_records_writes_per_node(self) -> None:
        reg = PluginRegistry()
        reg.register_step(_Writer())
        res = GenericEngine(reg).run(
            {"id": "wf", "vars": {}, "nodes": [{"id": "n1", "action": "demo.writer", "params": {}}], "edges": []}
        )
        self.assertTrue(res["summary"]["ok"], res["summary"])
        self.assertEqual(res["steps"][0]["meta"]["var_writes"], ["_internal", "declared_key", "surprise_key"])

    def test_initial_vars_are_not_attributed_to_a_node(self) -> None:
        ctx = RunContext(run_id="r", initial_vars={"pre": 1})
        self.assertEqual(dict(ctx.var_writes), {})

    def test_update_setdefault_are_recorded(self) -> None:
        ctx = RunContext(run_id="r", initial_vars={})
        ctx.current_node_id = "n1"
        ctx.vars.update({"a": 1})
        ctx.vars.setdefault("b", 2)
        self.assertEqual(ctx.node_writes("n1"), ["a", "b"])

    def test_branches_share_write_registry(self) -> None:
        ctx = RunContext(run_id="r", initial_vars={})
        child = ctx.spawn_branch()
        child.current_node_id = "n2"
        child.vars["x"] = 1
        self.assertEqual(ctx.node_writes("n2"), ["x"])


class TestWritesAudit(unittest.TestCase):
    def setUp(self) -> None:
        self.reg = PluginRegistry()
        for p in (_Writer(), _StaleWriter(), _WildcardWriter()):
            self.reg.register_step(p)

    def _run(self) -> dict[str, Any]:
        return GenericEngine(self.reg).run(
            {
                "id": "wf",
                "vars": {},
                "nodes": [
                    {"id": "n1", "action": "demo.writer", "params": {}},
                    {"id": "n2", "action": "demo.stale", "params": {}},
                    {"id": "n3", "action": "demo.wild", "params": {}},
                ],
                "edges": [],
            }
        )

    def test_audit_finds_undeclared_and_stale(self) -> None:
        res = self._run()
        report = audit_writes(res["steps"], self.reg.declared_writes)
        self.assertEqual(report["undeclared"], {"demo.writer": ["surprise_key"]})
        self.assertEqual(report["stale"], {"demo.stale": ["never_written"]})
        self.assertFalse(report["ok"])
        self.assertIn("未声明输出", report["summary"])

    def test_wildcard_declaration_covers_prefixed_keys(self) -> None:
        res = self._run()
        report = audit_writes(res["steps"], self.reg.declared_writes)
        self.assertNotIn("demo.wild", report["undeclared"])

    def test_fully_consistent_plugins_report_ok(self) -> None:
        reg = PluginRegistry()
        reg.register_step(_WildcardWriter())
        res = GenericEngine(reg).run(
            {"id": "wf", "vars": {}, "nodes": [{"id": "n1", "action": "demo.wild", "params": {}}], "edges": []}
        )
        report = audit_writes(res["steps"], reg.declared_writes)
        self.assertTrue(report["ok"], report)


if __name__ == "__main__":
    unittest.main()
