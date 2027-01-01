# -*- coding: utf-8 -*-
"""积木输出契约（writes）测试：声明可被描述、注册表与变量扫描消费。"""
from __future__ import annotations

import unittest
from typing import Any

from wirek.core.contracts import StepPlugin, StepResult
from wirek.workspace.projects.meta import find_plan_template_vars
from wirek.core.registry import PluginRegistry
from wirek.plugins.http import HttpRequestStep


class _DeclaredStep(StepPlugin):
    action = "demo.declared"
    label = "声明输出的积木"
    writes = {"summary": "string", "detail": "object"}

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        return StepResult(ok=True)


class _PlainStep(StepPlugin):
    action = "demo.plain"
    label = "未声明输出的积木"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        return StepResult(ok=True)


class _DynamicStep(StepPlugin):
    action = "demo.dynamic"
    label = "按参数声明输出"

    def declared_writes(self, params: dict[str, Any] | None = None) -> dict[str, str]:
        return {str(k): "any" for k in ((params or {}).get("fields") or [])}

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        return StepResult(ok=True)


class TestWritesDeclaration(unittest.TestCase):
    def test_describe_exposes_declared_writes(self) -> None:
        desc = _DeclaredStep().describe()
        self.assertEqual(desc["writes"], {"summary": "string", "detail": "object"})

    def test_undeclared_plugin_has_no_writes_field(self) -> None:
        self.assertNotIn("writes", _PlainStep().describe())
        self.assertEqual(_PlainStep().declared_writes({}), {})

    def test_writes_can_depend_on_params(self) -> None:
        step = _DynamicStep()
        self.assertEqual(step.declared_writes({"fields": ["a", "b"]}), {"a": "any", "b": "any"})
        self.assertEqual(step.declared_writes({}), {})

    def test_http_request_declares_extract_targets(self) -> None:
        declared = HttpRequestStep().declared_writes(
            {
                "extract": {"token": "data.token"},
                "extract_headers": {"rid": "x-request-id"},
                "extract_status": "code",
            }
        )
        self.assertEqual(set(declared), {"token", "rid", "code"})


class TestRegistryAndCatalog(unittest.TestCase):
    def setUp(self) -> None:
        self.reg = PluginRegistry()
        self.reg.register_step(_DeclaredStep())
        self.reg.register_step(_DynamicStep())

    def test_registry_exposes_declared_writes(self) -> None:
        self.assertEqual(self.reg.declared_writes("demo.declared"), {"summary": "string", "detail": "object"})
        self.assertEqual(self.reg.declared_writes("demo.dynamic", {"fields": ["x"]}), {"x": "any"})

    def test_unknown_action_is_safe(self) -> None:
        self.assertEqual(self.reg.declared_writes("not.exists"), {})

    def test_declared_writes_count_as_defined_in_scan(self) -> None:
        plan = {
            "nodes": [
                {"id": "n1", "action": "demo.declared", "params": {"a": "{{summary}}"}},
            ],
            "edges": [],
        }
        # 不传 resolver：{{summary}} 会被判为「引用了未定义的变量」
        self.assertIn("summary", find_plan_template_vars(plan))
        # 传上积木声明后，即使没有 save_as 也算已定义
        self.assertEqual(find_plan_template_vars(plan, self.reg.declared_writes), [])

    def test_wildcard_declaration_does_not_mask_exact_names(self) -> None:
        class _Wild(StepPlugin):
            action = "demo.wild"
            writes = {"row.*": "any"}

            def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
                return StepResult(ok=True)

        reg = PluginRegistry()
        reg.register_step(_Wild())
        plan = {"nodes": [{"id": "n1", "action": "demo.wild", "params": {"x": "{{row.id}}"}}], "edges": []}
        self.assertIn("row", find_plan_template_vars(plan, reg.declared_writes))


if __name__ == "__main__":
    unittest.main()
