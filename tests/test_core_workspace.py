# -*- coding: utf-8 -*-
"""内核工作区隔离域契约测试（不依赖 git，验证"并行是内核能力"）。

用一个假 provider 证明：隔离域与具体技术解耦，任何插件都能注册实现并被内核复用。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from wirek.core.context import RunContext
from wirek.core.contracts import StepPlugin, StepResult
from wirek.core.engine import GenericEngine
from wirek.core.registry import PluginRegistry
from wirek.core.workspace import (
    WorkspaceHandle,
    WorkspaceProvider,
    get_workspace_provider,
    register_workspace_provider,
    resolve_isolation,
)


class _StubProvider(WorkspaceProvider):
    name = "stub_fs"
    label = "假隔离（目录副本）"

    def __init__(self, usable: bool = True) -> None:
        self.usable = usable
        self.created = 0
        self.released = 0

    def available(self, repo_dir: Path) -> tuple[bool, str]:
        return (True, "ok") if self.usable else (False, "unusable")

    def create(self, repo_dir: Path, params: dict[str, Any] | None = None):
        self.created += 1
        return WorkspaceHandle(provider=self.name, path=repo_dir / "copy", base_tree="t1"), ""

    def collect_diff(self, handle: WorkspaceHandle) -> dict[str, Any]:
        return {"path": str(handle.path), "base_tree": handle.base_tree, "diff": "", "changed_files": []}

    def release(self, handle: WorkspaceHandle, *, keep: bool = False) -> None:
        if not keep:
            self.released += 1


class TestWorkspaceIsolationDomain(unittest.TestCase):
    def setUp(self) -> None:
        self.provider = _StubProvider()
        register_workspace_provider(self.provider)

    def _ctx(self, *, branch: str = "", parallel: bool = False) -> RunContext:
        ctx = RunContext(run_id="ws")
        ctx.current_branch = branch
        ctx.graph = {"nodes": {"n1": {"id": "n1", "action": "noop", "parallel": parallel}}}
        return ctx

    def test_provider_registry_roundtrip(self) -> None:
        self.assertIs(get_workspace_provider("stub_fs"), self.provider)
        handle, err = get_workspace_provider("stub_fs").create(Path("/tmp"))
        self.assertEqual(err, "")
        self.assertEqual(handle.base_tree, "t1")
        self.assertEqual(self.provider.created, 1)

    def test_auto_only_enables_in_parallel_context(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            self.assertEqual(
                resolve_isolation({"workspace_provider": "stub_fs"}, self._ctx(), base),
                (False, "auto:serial"),
            )
            enabled, mode = resolve_isolation({"workspace_provider": "stub_fs"}, self._ctx(branch="p2"), base)
            self.assertTrue(enabled)
            self.assertEqual(mode, "auto:branch(p2)")
            self.assertEqual(
                resolve_isolation({"workspace_provider": "stub_fs"}, self._ctx(parallel=True), base),
                (True, "auto:parallel_graph"),
            )

    def test_explicit_mode_overrides_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            ctx = self._ctx()
            self.assertEqual(resolve_isolation({"workspace_isolation": "always"}, ctx, base), (True, "always"))
            self.assertEqual(resolve_isolation({"workspace_isolation": "never"}, ctx, base), (False, "never"))
            self.assertEqual(resolve_isolation({"workspace_isolation": True}, ctx, base), (True, "always"))
            self.assertEqual(resolve_isolation({"workspace_isolation": False}, ctx, base), (False, "never"))

    def test_missing_or_unusable_provider_degrades_safely(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            self.assertEqual(
                resolve_isolation({"workspace_provider": "does_not_exist"}, self._ctx(branch="p1"), base),
                (False, "auto:no_provider"),
            )
            register_workspace_provider(_StubProvider(usable=False))
            broken = _StubProvider(usable=False)
            broken.name = "stub_broken"
            register_workspace_provider(broken)
            self.assertEqual(
                resolve_isolation({"workspace_provider": "stub_broken"}, self._ctx(branch="p1"), base),
                (False, "auto:unusable"),
            )


class _ProbeStep(StepPlugin):
    """记录执行期间看到的 _workspace_root，用于验证内核在正确时机注入隔离目录。"""

    action = "probe.ws_seen"
    label = "观察工作区"

    def __init__(self) -> None:
        self.seen: list[str] = []

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        self.seen.append(str(ctx.vars.get("_workspace_root") or ""))
        return StepResult(ok=True, actual={"seen": self.seen[-1]})


class TestKernelNodeIsolation(unittest.TestCase):
    """隔离域的执行时机由内核节点入口决定，而不是某个插件内部。"""

    def test_node_level_isolation_injects_and_restores_root(self) -> None:
        provider = _StubProvider()
        register_workspace_provider(provider)
        probe = _ProbeStep()
        reg = PluginRegistry()
        reg.register_step(probe)
        engine = GenericEngine(reg)

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            plan = {
                "id": "iso_node",
                "vars": {"_workspace_root": str(base), "workspace_provider": "stub_fs"},
                "nodes": [
                    {
                        "id": "n1",
                        "action": "probe.ws_seen",
                        "workspace_isolation": "always",
                        "params": {"workspace_provider": "stub_fs"},
                    }
                ],
                "edges": [],
            }
            res = engine.run(plan)
            self.assertTrue(res["summary"]["ok"], res["summary"])

            step = res["steps"][0]
            # 节点执行期间看到的是隔离目录
            self.assertEqual(Path(step["actual"]["seen"]), base / "copy")
            self.assertEqual(provider.created, 1)
            self.assertEqual(provider.released, 1)

            iso = step["meta"]["workspace_isolation"]
            self.assertTrue(iso["opened"])
            self.assertEqual(iso["provider"], "stub_fs")
            self.assertEqual(iso["base_tree"], "t1")
            self.assertIn("changed_files", iso)

    def test_serial_node_without_declaration_is_untouched(self) -> None:
        provider = _StubProvider()
        register_workspace_provider(provider)
        probe = _ProbeStep()
        reg = PluginRegistry()
        reg.register_step(probe)
        engine = GenericEngine(reg)

        with tempfile.TemporaryDirectory() as td:
            plan = {
                "id": "iso_none",
                "vars": {"_workspace_root": td},
                "nodes": [{"id": "n1", "action": "probe.ws_seen", "params": {}}],
                "edges": [],
            }
            res = engine.run(plan)
            self.assertTrue(res["summary"]["ok"], res["summary"])
            self.assertEqual(provider.created, 0)
            self.assertEqual(res["steps"][0]["actual"]["seen"], td)


if __name__ == "__main__":
    unittest.main()