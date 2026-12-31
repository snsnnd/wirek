# -*- coding: utf-8 -*-
"""默认视图推导与 writes 类型/结构声明测试。"""
from __future__ import annotations

import unittest
from typing import Any

from wirek.core.contracts import StepPlugin, StepResult, normalize_write_spec
from wirek.core.engine import GenericEngine
from wirek.core.registry import PluginRegistry
from wirek.core.views import derive_views
from wirek.sdk.views import validate_view


class TestDeriveViews(unittest.TestCase):
    def test_dict_becomes_kv(self) -> None:
        views = derive_views({"a": 1, "b": "x"})
        self.assertEqual(len(views), 1)
        self.assertEqual(views[0]["kind"], "kv")
        self.assertEqual(validate_view(views[0]), [])
        self.assertEqual([i["label"] for i in views[0]["data"]["items"]], ["a", "b"])

    def test_list_of_dicts_becomes_table(self) -> None:
        views = derive_views([{"id": 1, "name": "a"}, {"id": 2, "name": "b"}])
        self.assertEqual(views[0]["kind"], "table")
        self.assertEqual(views[0]["data"]["columns"], ["id", "name"])
        self.assertEqual(views[0]["data"]["total"], 2)
        self.assertEqual(validate_view(views[0]), [])

    def test_scalar_list_becomes_single_column(self) -> None:
        views = derive_views([1, 2, 3])
        self.assertEqual(views[0]["kind"], "table")
        self.assertEqual(views[0]["data"]["columns"], ["value"])

    def test_long_or_multiline_text_becomes_code(self) -> None:
        self.assertEqual(derive_views("line1\nline2")[0]["kind"], "code")
        self.assertEqual(derive_views("x" * 300)[0]["kind"], "code")

    def test_short_text_and_scalars_have_no_views(self) -> None:
        for value in ("ok", 42, 3.5, True, None, {}, []):
            self.assertEqual(derive_views(value), [], f"value={value!r}")

    def test_large_structures_are_truncated(self) -> None:
        big = {f"k{i}": i for i in range(50)}
        data = derive_views(big)[0]["data"]
        self.assertTrue(data.get("truncated"))
        self.assertEqual(data["total"], 50)
        self.assertLessEqual(len(data["items"]), 24)

    def test_long_values_inside_dict_are_briefed(self) -> None:
        views = derive_views({"blob": "y" * 500})
        shown = views[0]["data"]["items"][0]["value"]
        self.assertLess(len(shown), 200)


class _DictStep(StepPlugin):
    action = "demo.dict"
    label = "返回字典"
    writes = {"detail": {"type": "object", "schema": {"type": "object", "properties": {"n": {"type": "number"}}}}}

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        return StepResult(ok=True, actual={"n": 1, "msg": "ok"})


class _ExplicitViewStep(StepPlugin):
    action = "demo.explicit"
    label = "自带视图"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        return StepResult(
            ok=True,
            actual={"n": 1},
            views=[{"schema_version": 1, "kind": "kv", "title": "自定义", "data": {"items": []}}],
        )


class TestEngineDerivedViews(unittest.TestCase):
    def _run(self, plugin: StepPlugin) -> dict[str, Any]:
        reg = PluginRegistry()
        reg.register_step(plugin)
        return GenericEngine(reg).run(
            {"id": "wf", "vars": {}, "nodes": [{"id": "n1", "action": plugin.action, "params": {}}], "edges": []}
        )

    def test_record_gets_derived_view_when_plugin_gives_none(self) -> None:
        res = self._run(_DictStep())
        views = res["steps"][0].get("views") or []
        self.assertEqual(len(views), 1)
        self.assertEqual(views[0]["kind"], "kv")

    def test_explicit_views_win(self) -> None:
        res = self._run(_ExplicitViewStep())
        self.assertEqual(res["steps"][0]["views"][0]["title"], "自定义")


class TestWriteSpec(unittest.TestCase):
    def test_normalize_type_only(self) -> None:
        self.assertEqual(normalize_write_spec("object"), {"type": "object"})

    def test_normalize_type_and_schema(self) -> None:
        schema = {"type": "object", "properties": {"a": {"type": "string"}}}
        self.assertEqual(normalize_write_spec({"type": "object", "schema": schema}), {"type": "object", "schema": schema})

    def test_plugin_can_declare_structured_writes(self) -> None:
        desc = _DictStep().describe()
        self.assertEqual(desc["writes"]["detail"]["type"], "object")
        self.assertIn("schema", desc["writes"]["detail"])


if __name__ == "__main__":
    unittest.main()
