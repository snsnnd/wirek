# -*- coding: utf-8 -*-
"""第二课验证：内核依赖红线守卫 + Checkpoint 脱敏 + 超时孤儿副作用拦截。"""
from __future__ import annotations

import ast
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any

from wirek.core.context import RunContext
from wirek.core.contracts import StepPlugin, StepResult
from wirek.core.engine.graph import _GuardedCtx
from wirek.core.registry import PluginRegistry
from wirek.runtime.runtime_db import RuntimeStore


_REPO_ROOT = Path(__file__).resolve().parents[1]
_PURE_KERNEL_FILES = [
    _REPO_ROOT / "wirek/core/contracts.py",
    _REPO_ROOT / "wirek/core/context.py",
    _REPO_ROOT / "wirek/core/expr.py",
    _REPO_ROOT / "wirek/core/utils.py",
    *sorted((_REPO_ROOT / "wirek/core/engine").glob("*.py")),
]

# 纯内核绝不允许反向依赖的外层模块
_FORBIDDEN_GLOBAL_TARGETS = ("plugins", "sdk", "api", "ui_server", "cli")
# 执行引擎内部绝不允许反向依赖的外围服务
_FORBIDDEN_ENGINE_TARGETS = ("triggers", "jobs", "runtime_db", "mcp_server", "bundle")


def _extract_imported_modules(py_file: Path) -> list[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8-sig"), filename=str(py_file))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            dots = "." * int(node.level or 0)
            found.append(f"{dots}{mod}")
    return found


class _DummyStep(StepPlugin):
    action = "guard.ping"
    label = "ping"
    ports = ["out"]

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        return StepResult(ok=True, actual="pong")


class KernelArchitectureGuardTests(unittest.TestCase):
    def test_pure_kernel_has_zero_reverse_dependencies(self) -> None:
        """架构守卫：纯内核文件不得反向导入 plugins / sdk / api / ui / cli，引擎不得反向导入 triggers / jobs 等。"""
        violations: list[str] = []
        for fpath in _PURE_KERNEL_FILES:
            rel = fpath.relative_to(_REPO_ROOT).as_posix()
            is_engine = "/core/engine/" in f"/{rel}"
            for imp in _extract_imported_modules(fpath):
                segs = [s for s in imp.lstrip(".").split(".") if s]
                for bad in _FORBIDDEN_GLOBAL_TARGETS:
                    if bad in segs:
                        violations.append(f"{rel} 反向导入了禁止模块: {imp}")
                if is_engine:
                    for bad in _FORBIDDEN_ENGINE_TARGETS:
                        if bad in segs:
                            violations.append(f"{rel} 反向导入了外围服务: {imp}")
        self.assertEqual(violations, [], "\n".join(violations))

    def test_checkpoint_vars_are_redacted_before_sqlite_write(self) -> None:
        """SQLite 断点落盘前必须脱敏，防止 API Key / Password / Bearer Token 明文存储。"""
        with tempfile.TemporaryDirectory() as tmp:
            store = RuntimeStore(Path(tmp) / "rt.sqlite3")
            try:
                store.save_checkpoint(
                    job_id="j1",
                    step_seq=1,
                    node_id="n1",
                    next_port="out",
                    ok=True,
                    vars_map={
                        "user": "alice",
                        "api_key": "sk-secret-12345678",
                        "db_password": "my_super_password",
                        "header": "Bearer eyJhbGciOiJIUzI1NiJ9.abcdef",
                        "_private": "drop_me",
                    },
                    completed_nodes={"n1": {"next_port": "out"}},
                )
                ckpt = store.get_latest_checkpoint("j1")
                self.assertIsNotNone(ckpt)
                saved = ckpt["vars"]
                self.assertEqual(saved["user"], "alice")
                self.assertEqual(saved["api_key"], "***")
                self.assertEqual(saved["db_password"], "***")
                self.assertNotIn("eyJhbGciOiJIUzI1NiJ9", saved["header"])
                self.assertIn("Bearer ***", saved["header"])
                self.assertNotIn("_private", saved)
            finally:
                store.close()

    def test_guarded_ctx_blocks_side_effects_after_timeout(self) -> None:
        """超时后 _GuardedCtx 必须拦截孤儿线程的 ctx.call / emit_event / record_node_output / emit_stream / request_input。"""
        reg = PluginRegistry()
        reg.register_step(_DummyStep())
        stream_events: list[dict[str, Any]] = []
        input_called: list[bool] = []

        ctx = RunContext(
            run_id="r_guard",
            registry=reg,
            on_progress=lambda ev: stream_events.append(ev),
            input_handler=lambda payload, timeout_s: (input_called.append(True) or {"choice": "ok"}),
        )
        expired = threading.Event()
        guarded = _GuardedCtx(ctx, expired)

        # 未超时前正常放行
        self.assertTrue(guarded.call("guard.ping").ok)
        guarded.record_node_output("n1", "ok_before")
        self.assertEqual(ctx.node_outputs.get("n1"), "ok_before")

        # 触发超时后，所有副作用全部被拦截
        expired.set()
        res_after = guarded.call("guard.ping")
        self.assertFalse(res_after.ok)
        self.assertIn("超时", res_after.error)

        self.assertEqual(guarded.emit_event("done", {"x": 1}), 0)
        self.assertNotIn("done", ctx._events)

        guarded.record_node_output("n2", "should_not_write")
        self.assertNotIn("n2", ctx.node_outputs)

        guarded.emit_stream("stdout", "orphan_chunk")
        self.assertEqual(stream_events, [])

        inp = guarded.request_input({"title": "late"})
        self.assertEqual(inp, {"timed_out": True})
        self.assertEqual(input_called, [])


if __name__ == "__main__":
    unittest.main()
