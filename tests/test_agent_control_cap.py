# -*- coding: utf-8 -*-
"""Tests for agent_control.run top_ports=['cap'] and harness.context/goal/todo compatibility."""

from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import patch

from wirek.core.context import RunContext
from wirek.core.registry import get_default_registry
from wirek.plugins.agent_control import (
    AgentControlRunStep,
    _collect_cap_attachments,
    _collect_worktree_diff,
    _create_git_worktree,
    _extract_harness_context_blocks,
    _remove_git_worktree,
    resolve_worktree_mode,
)
from wirek.plugins.agent_control.adapters import StreamEventAccumulator


class TestAgentControlCapAndHarnessCompat(unittest.TestCase):
    def test_top_ports_includes_cap(self) -> None:
        self.assertEqual(AgentControlRunStep.top_ports, ["cap"])

    def test_extract_harness_context_blocks(self) -> None:
        hctx_out = {
            "session_id": "s1",
            "context": {
                "system": [{"text": "Always reply in Chinese."}],
                "messages": [
                    {"role": "user", "content": "Hello"},
                    {"role": "assistant", "content": "Hi there!"},
                ],
            },
        }
        blocks = _extract_harness_context_blocks(hctx_out, include_messages=True)
        joined = "\n".join(blocks)
        self.assertIn("Always reply in Chinese.", joined)
        self.assertIn("user**: Hello", joined)
        self.assertIn("assistant**: Hi there!", joined)

        blocks_no_msg = _extract_harness_context_blocks(hctx_out, include_messages=False)
        joined_no_msg = "\n".join(blocks_no_msg)
        self.assertIn("Always reply in Chinese.", joined_no_msg)
        self.assertNotIn("Hello", joined_no_msg)

    def test_collect_cap_attachments_and_cycles(self) -> None:
        reg = get_default_registry(auto_discover=True, root_dir=Path.cwd())
        graph = {
            "nodes": {
                "cli": {"id": "cli", "action": "agent_control.run", "label": "CLI"},
                "sk": {
                    "id": "sk",
                    "action": "harness.skill",
                    "label": "编码规范",
                    "params": {"name": "custom_sk", "content": "Do read-only checks."},
                },
                "mcp1": {
                    "id": "mcp1",
                    "action": "harness.mcp",
                    "label": "Docs MCP",
                    "params": {
                        "name": "docs",
                        "command": "npx",
                        "args": ["-y", "docs-mcp"],
                        "env": {"MODE": "ro"},
                    },
                },
                "kit": {
                    "id": "kit",
                    "action": "harness.kit",
                    "label": "FS Kit",
                    "params": {"description": "File tools"},
                },
                "rd": {"id": "rd", "action": "fs.read", "label": "读取文件", "params": {}},
                "tk": {
                    "id": "tk",
                    "action": "control.call_flow",
                    "label": "SubKit",
                    "params": {"flow_id": "toolkits/sample"},
                },
            },
            "edges": [
                {"from": "cli", "to": "sk", "port": "cap"},
                {"from": "cli", "to": "mcp1", "port": "cap"},
                {"from": "cli", "to": "kit", "port": "cap"},
                {"from": "kit", "to": "rd", "port": "out"},
                {"from": "rd", "to": "kit", "port": "out"},  # cycle guard
                {"from": "cli", "to": "tk", "port": "cap"},
            ],
        }
        fake_subplan = {
            "id": "toolkits/sample",
            "nodes": [
                {"id": "sub_sk", "action": "harness.skill", "label": "子技能", "params": {"content": "Sub rule."}}
            ],
            "edges": [],
        }
        with patch("wirek.plugins.harness.flow_runner._load_plan", return_value=fake_subplan):
            bundle = _collect_cap_attachments("cli", graph, Path.cwd(), reg, project_id="default")

        self.assertIn("docs", bundle["mcp_servers"])
        self.assertEqual(bundle["mcp_servers"]["docs"]["command"], "npx")
        self.assertIn("FS Kit", bundle["kits"])
        self.assertTrue(any("fs.read" in t for t in bundle["tools"]))
        joined_sys = "\n".join(bundle["system_blocks"])
        self.assertIn("Do read-only checks.", joined_sys)
        self.assertIn("Sub rule.", joined_sys)

    def test_execute_injects_goal_todo_hctx_and_cap_mcp(self) -> None:
        step = AgentControlRunStep()
        ctx = RunContext(
            run_id="cap_test",
            initial_vars={
                "project_id": "default",
                "_harness_goal": {
                    "objective": "Review validate_flows.py",
                    "acceptance_criteria": ["Zero edits"],
                    "constraints": ["Read only"],
                },
                "_harness_todo": [
                    {"id": "t1", "title": "Inspect code", "status": "in_progress", "owner": "claude"}
                ],
            },
        )
        ctx.current_node_id = "cli"
        ctx.graph = {
            "nodes": {
                "cli": {"id": "cli", "action": "agent_control.run", "label": "CLI"},
                "sk": {
                    "id": "sk",
                    "action": "harness.skill",
                    "label": "规范",
                    "params": {"content": "Keep replies concise."},
                },
                "mcp1": {
                    "id": "mcp1",
                    "action": "harness.mcp",
                    "label": "CustomMCP",
                    "params": {"name": "custom_srv", "command": "python", "args": ["-V"]},
                },
            },
            "edges": [
                {"from": "cli", "to": "sk", "port": "cap"},
                {"from": "cli", "to": "mcp1", "port": "cap"},
            ],
        }
        captured: dict[str, str] = {}

        def fake_run_subprocess(self_step, *, spec, **kwargs):
            captured["system_prompt"] = ""
            if "--append-system-prompt" in spec.argv:
                idx = spec.argv.index("--append-system-prompt")
                captured["system_prompt"] = spec.argv[idx + 1]
            if "--mcp-config" in spec.argv:
                idx = spec.argv.index("--mcp-config")
                captured["mcp_cfg"] = Path(spec.argv[idx + 1]).read_text(encoding="utf-8")
            acc = StreamEventAccumulator("claude")
            acc.final_result_text = "CAP_OK"
            acc.session_id = "sid_cap_1"
            return 0, "", "", acc, False, False

        with (
            patch("wirek.plugins.agent_control.shutil.which", return_value="claude"),
            patch.object(AgentControlRunStep, "_run_subprocess", fake_run_subprocess),
        ):
            res = step.execute(
                ctx,
                {
                    "harness": "claude",
                    "prompt": "Check it",
                    "context": {
                        "context": {
                            "system": [{"text": "Upstream rule XYZ"}],
                            "messages": [{"role": "user", "content": "Prior note"}],
                        }
                    },
                },
            )

        self.assertTrue(res.ok, res.error)
        self.assertIn("Upstream rule XYZ", captured["system_prompt"])
        self.assertIn("Prior note", captured["system_prompt"])
        self.assertIn("Review validate_flows.py", captured["system_prompt"])
        self.assertIn("Inspect code", captured["system_prompt"])
        self.assertIn("Keep replies concise.", captured["system_prompt"])
        mcp_json = json.loads(captured["mcp_cfg"])
        self.assertIn("custom_srv", mcp_json["mcpServers"])
        self.assertEqual(res.meta["mcp_injection_mode"], "native_config")
        self.assertEqual(res.meta["cap_summary"]["mcp_servers"], ["custom_srv"])

    def test_worktree_baseline_snapshots_uncommitted_changes(self) -> None:
        """并行基线必须是"当前工作区"快照：未提交改动与未跟踪文件都要可见，且不污染用户仓库。"""
        import subprocess
        import tempfile

        def git(*args: str, cwd: Path) -> str:
            out = subprocess.run(
                ["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False
            )
            return out.stdout

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            git("init", "-q", ".", cwd=repo)
            git("config", "user.email", "t@example.com", cwd=repo)
            git("config", "user.name", "t", cwd=repo)
            (repo / "a.txt").write_text("base\n", encoding="utf-8")
            git("add", ".", cwd=repo)
            git("commit", "-qm", "init", cwd=repo)
            # 制造"脏工作区"：一处已跟踪文件改动 + 一个未跟踪新文件
            (repo / "a.txt").write_text("uncommitted\n", encoding="utf-8")
            (repo / "new.txt").write_text("brand new\n", encoding="utf-8")
            status_before = git("status", "--short", cwd=repo)
            log_before = git("log", "--oneline", cwd=repo)

            wt_dir, err, base_commit, base_tree, baseline = _create_git_worktree(repo)
            try:
                self.assertEqual(err, "", err)
                self.assertIsNotNone(wt_dir)
                self.assertEqual(baseline, "snapshot")
                self.assertTrue(base_commit)
                self.assertTrue(base_tree)
                # 并行工作区看到的是"当前真实状态"，而非最后一次提交
                self.assertEqual((wt_dir / "a.txt").read_text(encoding="utf-8").strip(), "uncommitted")
                self.assertTrue((wt_dir / "new.txt").exists())

                # 相对快照采集改动：Agent 新写的文件内容必须进入 diff
                (wt_dir / "agent_new.py").write_text("print('hi')\n", encoding="utf-8")
                info = _collect_worktree_diff(
                    wt_dir, base_commit=base_commit, base_tree=base_tree, baseline=baseline
                )
                self.assertIn("print('hi')", info["diff"])
                self.assertEqual(info["base_commit"], base_commit)
                self.assertEqual(info["base_tree"], base_tree)
                self.assertEqual(info["baseline"], "snapshot")

                # 同一工作区状态再开一路并行：基线指纹（tree）必须一致，否则合并校验会误判
                wt2, err2, _commit2, tree2, _ = _create_git_worktree(repo)
                try:
                    self.assertEqual(err2, "", err2)
                    self.assertEqual(tree2, base_tree)
                finally:
                    if wt2 is not None:
                        _remove_git_worktree(repo, wt2)
            finally:
                if wt_dir is not None:
                    _remove_git_worktree(repo, wt_dir)

            # 用户仓库：工作区与历史都不应被改动
            self.assertEqual(git("status", "--short", cwd=repo), status_before)
            self.assertEqual(git("log", "--oneline", cwd=repo), log_before)


class TestWorktreeAutoMode(unittest.TestCase):
    """worktree 隔离的自动判定：并行时自动开、串行时不动，且显式开关可覆盖。"""

    def _ctx(self, *, branch: str = "", parallel: bool = False) -> RunContext:
        ctx = RunContext(run_id="wt_mode")
        ctx.current_branch = branch
        ctx.graph = {"nodes": {"n1": {"id": "n1", "action": "agent_control.run", "parallel": parallel}}}
        return ctx

    def test_auto_skips_non_git_and_serial(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            enabled, mode = resolve_worktree_mode({}, self._ctx(), Path(td))
            self.assertFalse(enabled)
            self.assertEqual(mode, "auto:not_git")

    def test_auto_enables_inside_parallel_branch(self) -> None:
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            subprocess.run(["git", "init", "-q", "."], cwd=str(repo), check=False)
            enabled, mode = resolve_worktree_mode({}, self._ctx(), repo)
            self.assertFalse(enabled)
            self.assertEqual(mode, "auto:serial")

            enabled, mode = resolve_worktree_mode({}, self._ctx(branch="p1"), repo)
            self.assertTrue(enabled)
            self.assertIn("auto:branch", mode)

            enabled, mode = resolve_worktree_mode({}, self._ctx(parallel=True), repo)
            self.assertTrue(enabled)
            self.assertEqual(mode, "auto:parallel_graph")

    def test_explicit_switch_overrides_auto(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(resolve_worktree_mode({"git_worktree": "always"}, self._ctx(), Path(td)), (True, "always"))
            self.assertEqual(resolve_worktree_mode({"git_worktree": "never"}, self._ctx(), Path(td)), (False, "never"))
            self.assertEqual(resolve_worktree_mode({"git_worktree": True}, self._ctx(), Path(td)), (True, "always"))
            self.assertEqual(resolve_worktree_mode({"git_worktree": False}, self._ctx(), Path(td)), (False, "never"))


if __name__ == "__main__":
    unittest.main()