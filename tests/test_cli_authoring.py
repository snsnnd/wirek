# -*- coding: utf-8 -*-
"""CLI 编写侧命令：flow new / flow validate / env init / env set 回归测试。"""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import yaml

from wirek import cli
from wirek.core import GenericEngine, get_default_registry
from wirek.workspace import flow_store
from wirek.workspace.projects.envs import load_env


def _run_cli(argv: list[str], root: Path) -> tuple[int, dict]:
    buf = io.StringIO()
    with (
        mock.patch.object(cli, "ROOT_DIR", root),
        mock.patch.object(flow_store, "ROOT_DIR", root),
        mock.patch("sys.argv", ["wirek", *argv]),
        redirect_stdout(buf),
    ):
        code = 0
        try:
            cli.main()
        except SystemExit as exc:
            code = int(exc.code or 0)
    out = buf.getvalue().strip()
    return code, (json.loads(out) if out else {})


class CliAuthoringTests(unittest.TestCase):
    def test_flow_new_templates_are_valid_and_runnable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for tpl in ("basic", "gate", "while-fix"):
                code, out = _run_cli(
                    ["flow", "new", f"tpl_{tpl}".replace("-", "_"), "--project", "demo", "--template", tpl, "--json"],
                    root,
                )
                self.assertEqual(code, 0, out)
                fid = out["flow_id"]
                self.assertTrue(Path(out["path"]).is_file())
                vcode, vout = _run_cli(["flow", "validate", fid, "--project", "demo", "--json"], root)
                self.assertEqual(vcode, 0, vout)
                self.assertTrue(vout["ok"], vout)
                self.assertEqual(vout["node_count"], out["node_count"])

            # while-fix 模板必须能直接跑通（echo OK 立即通过门禁）
            plan = flow_store.load_flow("tpl_while_fix", project_id="demo", root_dir=root)
            res = GenericEngine(get_default_registry()).run(plan, root_dir=root)
            self.assertTrue(res["summary"]["ok"], res["summary"])
            steps = {s["node_id"]: s for s in res["steps"]}
            self.assertIn("on_pass", steps)
            self.assertNotIn("on_fail", steps)

    def test_flow_new_refuses_overwrite_without_force(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            code, out = _run_cli(["flow", "new", "dup_flow", "--project", "demo", "--template", "basic", "--json"], root)
            self.assertEqual(code, 0, out)
            code2, out2 = _run_cli(["flow", "new", "dup_flow", "--project", "demo", "--template", "gate", "--json"], root)
            self.assertEqual(code2, 1)
            self.assertFalse(out2["ok"])
            self.assertIn("已存在", out2["error"])
            code3, out3 = _run_cli(
                ["flow", "new", "dup_flow", "--project", "demo", "--template", "gate", "--force", "--json"], root
            )
            self.assertEqual(code3, 0, out3)
            self.assertEqual(out3["template"], "gate")

    def test_flow_validate_reports_errors_warnings_and_strict_vars(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            flows_dir = root / "projects" / "demo" / "flows"
            flows_dir.mkdir(parents=True)
            bad = {
                "id": "bad_flow",
                "nodes": [
                    {"id": "s_bad", "action": "shell.exec", "params": {"timeout_s": 10}},
                    {"id": "g", "action": "testing.assert", "params": {"actual": "{{ghost_var}}", "op": "contains", "expected": "OK"}},
                ],
                "edges": [{"from": "s_bad", "to": "g", "port": "out"}],
            }
            (flows_dir / "bad_flow.yaml").write_text(
                yaml.safe_dump(bad, allow_unicode=True), encoding="utf-8"
            )
            code, out = _run_cli(["flow", "validate", "bad_flow", "--project", "demo", "--json"], root)
            self.assertEqual(code, 1, out)
            self.assertTrue(any("缺少必填参数" in e for e in out["errors"]), out)
            self.assertTrue(any("ghost_var" in w for w in out["warnings"]), out)

            # 合法参数但引用未定义变量：默认只告警，--strict-vars 升级为错误
            warner = {
                "id": "warn_flow",
                "vars": {},
                "nodes": [
                    {"id": "s1", "action": "shell.exec", "params": {"command": "echo {{ghost_var}}"}},
                ],
                "edges": [],
            }
            (flows_dir / "warn_flow.yaml").write_text(
                yaml.safe_dump(warner, allow_unicode=True), encoding="utf-8"
            )
            code_w, out_w = _run_cli(["flow", "validate", "warn_flow", "--project", "demo", "--json"], root)
            self.assertEqual(code_w, 0, out_w)
            self.assertIn("ghost_var", out_w["missing_vars"])
            code_s, out_s = _run_cli(
                ["flow", "validate", "warn_flow", "--project", "demo", "--strict-vars", "--json"], root
            )
            self.assertEqual(code_s, 1, out_s)

            # 通过路径校验（不依赖 project flows 目录）
            code_p, out_p = _run_cli(
                ["flow", "validate", str(flows_dir / "warn_flow.yaml"), "--project", "demo", "--json"], root
            )
            self.assertEqual(code_p, 0, out_p)
            self.assertEqual(out_p["flow_id"], "warn_flow")

            # 不存在的流程 -> 环境/参数错误（退出码 2）
            code_m, out_m = _run_cli(["flow", "validate", "nope_flow", "--project", "demo", "--json"], root)
            self.assertEqual(code_m, 2, out_m)

    def test_flow_validate_warns_misplaced_ai_slot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            flows_dir = root / "projects" / "demo" / "flows"
            flows_dir.mkdir(parents=True)
            doc = {
                "id": "ai_direct",
                "nodes": [
                    {
                        "id": "s1",
                        "action": "fs.read",
                        "params": {"path": "{{ai: 文件路径}}"},
                    },
                ],
                "edges": [],
            }
            (flows_dir / "ai_direct.yaml").write_text(
                yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8"
            )
            code, out = _run_cli(["flow", "validate", "ai_direct", "--project", "demo", "--json"], root)
            self.assertTrue(any("cap/hook" in w for w in out["warnings"]), out)

    def test_env_init_and_set_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            code, out = _run_cli(["env", "init", "dev", "--project", "demo", "--json"], root)
            self.assertEqual(code, 0, out)
            self.assertTrue(Path(out["path"]).is_file())
            code2, out2 = _run_cli(["env", "init", "dev", "--project", "demo", "--json"], root)
            self.assertEqual(code2, 1, out2)

            code3, out3 = _run_cli(
                ["env", "set", "dev", "host=192.168.1.10", "port=8080", "api_key=sk-abc", "--project", "demo", "--json"],
                root,
            )
            self.assertEqual(code3, 0, out3)
            self.assertEqual(out3["vars"]["host"], "192.168.1.10")
            self.assertEqual(out3["vars"]["port"], 8080)
            self.assertEqual(out3["vars"]["api_key"], "***")

            # 追加写入不能覆盖已有 key（尤其密钥）
            code4, out4 = _run_cli(["env", "set", "dev", "note=hello", "--project", "demo", "--json"], root)
            self.assertEqual(code4, 0, out4)
            self.assertEqual(out4["vars"]["note"], "hello")
            self.assertEqual(out4["vars"]["port"], 8080)

            env_data = load_env(root, "demo", "dev", reveal_secrets=True)
            self.assertEqual(env_data["vars"]["api_key"], "sk-abc")
            self.assertEqual(env_data["vars"]["host"], "192.168.1.10")

            # 未 init 直接 set 也能自动建文件
            code5, out5 = _run_cli(["env", "set", "staging", "host=10.0.0.1", "--project", "demo", "--json"], root)
            self.assertEqual(code5, 0, out5)
            self.assertTrue(out5["created"])
            self.assertEqual(load_env(root, "demo", "staging", reveal_secrets=True)["vars"]["host"], "10.0.0.1")

    def test_flow_validate_uses_env_var_keys(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            flows_dir = root / "projects" / "demo" / "flows"
            flows_dir.mkdir(parents=True)
            doc = {
                "id": "env_flow",
                "vars": {},
                "nodes": [
                    {"id": "s1", "action": "shell.exec", "params": {"command": "echo {{need_var}}"}},
                ],
                "edges": [],
            }
            (flows_dir / "env_flow.yaml").write_text(
                yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8"
            )
            _run_cli(["env", "set", "dev", "need_var=ok", "--project", "demo", "--json"], root)
            code, out = _run_cli(
                ["flow", "validate", "env_flow", "--project", "demo", "--env", "dev", "--json"], root
            )
            self.assertEqual(code, 0, out)
            self.assertEqual(out["missing_vars"], [])
            self.assertEqual(out["node_count"], 1)


if __name__ == "__main__":
    unittest.main()
