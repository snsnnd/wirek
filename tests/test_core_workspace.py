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


if __name__ == "__main__":
    unittest.main()
