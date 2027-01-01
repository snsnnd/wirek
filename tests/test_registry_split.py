# -*- coding: utf-8 -*-
"""第四课测试：RuntimeRegistry（运行期最小注册表）与 StudioCatalog（宿主/文档元数据目录）解耦。"""
from __future__ import annotations

import ast
import unittest
from pathlib import Path
from typing import Any

from wirek.core import GenericEngine, PluginRegistry, ResourcePlugin, RuntimeRegistry, StepPlugin, StepResult
from wirek.adapters import StudioCatalog
from wirek.core.engine import validate_plan_graph


class _MiniRes(ResourcePlugin):
    resource_type = "mini_kv"
    display_name = "Mini KV"

    def connect(self, config: dict[str, Any]) -> None:
        self.prefix = str(config.get("prefix") or "kv")

    def disconnect(self) -> None:
        pass

    def health_check(self) -> bool:
        return True


class _MiniStep(StepPlugin):
    action = "mini.emit"
    label = "Emit"
    required_resource = "mini_kv"
    params_schema = {
        "type": "object",
        "required": ["val"],
        "properties": {"val": {"type": "integer"}},
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        res = ctx.get_resource("r1")
        ctx.vars["total"] = int(ctx.vars.get("total", 0)) + int(params["val"])
        return StepResult(ok=True, actual=f"{res.prefix}:{params['val']}")


class TestRegistrySplit(unittest.TestCase):
    def test_engine_runs_with_pure_runtime_registry_without_studio_catalog(self) -> None:
        """GenericEngine 和 validate_plan_graph 可以只依赖 RuntimeRegistry，完全不创建 StudioCatalog。"""
        rt = RuntimeRegistry()
        rt.register_resource(_MiniRes)
        rt.register_step(_MiniStep())

        seen_mw: list[str] = []

        def _mw(ctx: Any, node: dict[str, Any], params: dict[str, Any], nxt: Any) -> StepResult:
            seen_mw.append(str(node.get('action') or ''))
            return nxt(ctx, params)

        rt.register_step_middleware("audit", _mw, order=10)
        rt.register_var_reducer("total", lambda base, cur, inc: (cur or 0) + (inc or 0) - (base or 0))

        plan = {
            "id": "pure_runtime_plan",
            "vars": {"total": 0},
            "nodes": [
                {"id": "a", "action": "mini.emit", "resource": "r1", "params": {"val": 10}},
                {"id": "b", "action": "mini.emit", "resource": "r1", "params": {"val": 5}},
            ],
            "edges": [{"from": "a", "to": "b", "port": "out"}],
        }
        resources_cfg = {"r1": {"type": "mini_kv", "prefix": "ok"}}

        pre = validate_plan_graph(rt, plan, resources_config=resources_cfg)
        self.assertTrue(pre["ok"], pre)

        eng = GenericEngine(rt)
        res = eng.run(plan, resources_config=resources_cfg)
        self.assertTrue(res["summary"]["ok"], res["summary"])
        self.assertEqual(seen_mw, ["mini.emit", "mini.emit"])
        self.assertEqual([s["actual"] for s in res["steps"]], ["ok:10", "ok:5"])

        # RuntimeRegistry 不包含 StudioCatalog 方法
        self.assertFalse(hasattr(rt, "register_pack"))
        self.assertFalse(hasattr(rt, "register_mcp_tool"))
        self.assertFalse(hasattr(rt, "register_port_spec"))

    def test_plugin_registry_facade_and_fork_isolation(self) -> None:
        """PluginRegistry 继承 RuntimeRegistry 并组合 StudioCatalog，fork 后运行期与目录彼此隔离。"""
        reg = PluginRegistry()
        self.assertIsInstance(reg, RuntimeRegistry)
        self.assertIsInstance(reg.catalog, StudioCatalog)

        reg.register_step(_MiniStep())
        reg.catalog.register_pack({"id": "mini", "name": "Mini Pack"})
        reg.catalog.register_port_spec("custom_out", label="自定义出口", tone="indigo")
        reg.catalog.register_skill("mini-skill", content="---\nname: mini-skill\ndescription: demo\n---\nbody", pack_id="mini")

        forked = reg.fork()
        forked.catalog.register_pack({"id": "only_in_fork", "name": "Fork Pack"})
        forked.catalog.register_port_spec("fork_port", label="分叉口")

        self.assertEqual([p["id"] for p in reg.catalog.list_packs()], ["mini"])
        self.assertIn("only_in_fork", [p["id"] for p in forked.catalog.list_packs()])
        self.assertNotIn("fork_port", reg.catalog.get_port_specs())

        # runtime_view 导出纯 RuntimeRegistry 快照
        rv = reg.runtime_view()
        self.assertIs(type(rv), RuntimeRegistry)
        self.assertTrue(rv.has_step("mini.emit"))

    def test_runtime_registry_and_engine_do_not_import_studio_catalog(self) -> None:
        """AST 守卫：runtime_registry.py 与 engine/{graph,scheduler,validator}.py 不得反向依赖 StudioCatalog/PluginRegistry。"""
        root = Path(__file__).resolve().parent.parent / "wirek" / "core"
        targets = [
            root / "runtime_registry.py",
            root / "engine" / "graph.py",
            root / "engine" / "scheduler.py",
            root / "engine" / "validator.py",
        ]
        forbidden = {"studio_catalog", "registry", "sdk", "api", "plugins", "triggers", "jobs", "mcp_server"}
        violations: list[str] = []
        for fp in targets:
            tree = ast.parse(fp.read_text(encoding="utf-8"), filename=str(fp))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        parts = set(alias.name.split("."))
                        if parts & forbidden:
                            violations.append(f"{fp.name}: import {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    parts = set(mod.split("."))
                    if parts & forbidden:
                        violations.append(f"{fp.name}: from {mod} import ...")
        self.assertEqual(violations, [], f"发现反向依赖: {violations}")


if __name__ == "__main__":
    unittest.main()
