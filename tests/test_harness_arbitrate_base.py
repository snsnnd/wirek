# -*- coding: utf-8 -*-
"""harness.arbitrate 并行基线校验：防止"基于旧代码的成果"静默晋级。

验证三件事：
  1. 候选基线指纹 == 当前工作区指纹 → 正常晋级
  2. 候选基线过期 → 拒绝晋级，并在 base_check 中列出
  3. 候选未携带基线 → 不参与校验，不误伤历史流程
"""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

from wirek.core.context import RunContext
from wirek.plugins.agent_control import git_worktree_tree
from wirek.plugins.harness.arbitrate import HarnessArbitrateStep


def _git(*args: str, cwd: Path) -> str:
    out = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, check=False)
    return out.stdout


def _init_repo(td: str) -> Path:
    repo = Path(td)
    _git("init", "-q", ".", cwd=repo)
    _git("config", "user.email", "t@example.com", cwd=repo)
    _git("config", "user.name", "t", cwd=repo)
    (repo / "a.txt").write_text("base\n", encoding="utf-8")
    _git("add", ".", cwd=repo)
    _git("commit", "-qm", "init", cwd=repo)
    return repo


class TestArbitrateBaseVerify(unittest.TestCase):
    def _execute(self, params: dict[str, Any]) -> Any:
        return HarnessArbitrateStep().execute(RunContext(run_id="arbitrate_base"), params)

    def test_matching_baseline_passes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = _init_repo(td)
            current, err = git_worktree_tree(repo)
            self.assertEqual(err, "")
            self.assertTrue(current)

            res = self._execute({
                "candidates": [
                    {"name": "b1", "ok": True, "worktree": {"base_tree": current, "changed_files": ["a.txt"]}},
                ],
                "repo_dir": str(repo),
            })
            self.assertTrue(res.ok, res.error)
            self.assertEqual(res.next_port, "pass")
            self.assertTrue(res.actual["base_check"]["checked"])
            self.assertEqual(res.actual["base_check"]["matched"], ["b1"])
            self.assertEqual(res.actual["base_check"]["mismatched"], [])

    def test_stale_baseline_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = _init_repo(td)
            current, _ = git_worktree_tree(repo)
            # 另一个分支基于更早的状态产出（内容不同 → 指纹不同）
            (repo / "a.txt").write_text("someone else changed it\n", encoding="utf-8")
            newer, _ = git_worktree_tree(repo)
            self.assertNotEqual(current, newer)

            res = self._execute({
                "candidates": [
                    {"name": "stale", "ok": True, "worktree": {"base_tree": current, "changed_files": ["a.txt"]}},
                    {"name": "fresh", "ok": True, "worktree": {"base_tree": newer, "changed_files": ["b.txt"]}},
                ],
                "repo_dir": str(repo),
            })
            self.assertFalse(res.ok)
            self.assertEqual(res.next_port, "fail")
            self.assertIn("基线已过期", res.error)
            self.assertEqual(res.actual["base_check"]["mismatched"], ["stale"])
            self.assertEqual(res.actual["base_check"]["matched"], ["fresh"])
            self.assertEqual(res.metrics["stale_base_count"], 1)

    def test_allow_stale_base_downgrades_to_warning(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = _init_repo(td)
            _current, _ = git_worktree_tree(repo)
            res = self._execute({
                "candidates": [
                    {"name": "stale", "ok": True, "worktree": {"base_tree": "0" * 40, "changed_files": ["a.txt"]}},
                ],
                "repo_dir": str(repo),
                "allow_stale_base": True,
            })
            self.assertTrue(res.ok, res.error)
            self.assertIn("警告", res.actual["reason"])
            self.assertEqual(res.actual["base_check"]["mismatched"], ["stale"])

    def test_candidate_without_base_tree_is_not_penalized(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = _init_repo(td)
            res = self._execute({
                "candidates": [{"name": "legacy", "ok": True, "changed_files": ["a.txt"]}],
                "repo_dir": str(repo),
            })
            self.assertTrue(res.ok, res.error)
            self.assertEqual(res.actual["base_check"]["verified"], 0)
            self.assertIsNone(res.actual["selected"]["base_match"])


if __name__ == "__main__":
    unittest.main()
