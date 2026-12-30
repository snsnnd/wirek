# -*- coding: utf-8 -*-
"""Flow Bundle (.zip) 导入/导出、插件安装/卸载（风险扫描 + 版本校验）及 starter Flow 校验测试。"""
from __future__ import annotations

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import yaml

from wirek.core.bundle import (
    export_flow_bundle,
    import_flow_bundle,
    install_plugin,
    uninstall_plugin,
)
from wirek.core.engine import GenericEngine
from wirek.core.projects import save_env, save_project
from wirek.core.registry import PluginRegistry
from wirek.flow_store import save_flow
from wirek.plugins import control, harness, logic, testing, workspace


class TestBundleAndPluginInstall(unittest.TestCase):
    def test_flow_bundle_export_and_import_with_deps_and_secret_safety(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            save_project(root, {"id": "src", "name": "Source", "enabled_plugins": ["control", "logic", "testing"]})
            save_project(root, {"id": "dst", "name": "Dest", "enabled_plugins": ["control"]})  # testing intentionally off!
            save_env(root, "src", "prod", {"description": "prod", "vars": {"api_token": "SUPER-SECRET-999", "target_x": 42}})

            # Create project script
            sc_dir = root / "projects/src/scripts"
            sc_dir.mkdir(parents=True, exist_ok=True)
            (sc_dir / "helper.py").write_text(
                "from wirek.sdk import action\n"
                "@action('demo.add_one', label='加一')\n"
                "def add_one(v: int = 1):\n"
                "    return {'val': int(v) + 1}\n",
                encoding="utf-8",
            )
            # Create dataset
            ds_dir = root / "projects/src/datasets"
            ds_dir.mkdir(parents=True, exist_ok=True)
            (ds_dir / "cases.csv").write_text("id,expected\nc1,43\n", encoding="utf-8")

            # Create subflow + main flow referencing subflow, script action, dataset, and env var
            save_flow(
                {
                    "id": "common/inc",
                    "name": "自增子流程",
                    "nodes": [
                        {"id": "a1", "action": "demo.add_one", "params": {"v": "{{target_x}}"}, "save_as": "r"},
                        {"id": "o1", "action": "control.output", "params": {"value": "{{r.val}}"}},
                    ],
                    "edges": [{"from": "a1", "to": "o1", "port": "out"}],
                },
                project_id="src",
                root_dir=root,
            )
            save_flow(
                {
                    "id": "main_pipe",
                    "name": "主流程",
                    "dataset_file": "datasets/cases.csv",
                    "nodes": [
                        {"id": "s1", "action": "control.call_flow", "params": {"flow_id": "common/inc"}},
                        {"id": "t1", "action": "testing.assert", "params": {"actual": "{{api_token}}", "op": "not_empty"}},
                    ],
                    "edges": [{"from": "s1", "to": "t1", "port": "out"}],
                },
                project_id="src",
                root_dir=root,
            )

            zip_path = root / "main_pipe.wirek.zip"
            raw_bytes, manifest = export_flow_bundle("main_pipe", project_id="src", root_dir=root, out_path=zip_path)
            self.assertTrue(zip_path.is_file())
            self.assertEqual(manifest["flows"], ["common/inc", "main_pipe"])
            self.assertIn("helper.py", manifest["scripts"])
            self.assertIn("datasets/cases.csv", manifest["datasets"])
            self.assertNotIn("SUPER-SECRET-999", raw_bytes.decode("latin1", errors="ignore"))

            # Verify env_template.yaml has empty values (no secrets leaked)
            with zipfile.ZipFile(zip_path, "r") as zf:
                env_tpl = yaml.safe_load(zf.read("env_template.yaml").decode("utf-8"))
                self.assertIn("api_token", env_tpl["vars"])
                self.assertEqual(env_tpl["vars"]["api_token"], "")

            # Import into dst project (testing plugin disabled, no env selected)
            imp = import_flow_bundle(zip_path, project_id="dst", root_dir=root, env="")
            self.assertIn("flows/main_pipe.yaml", imp["imported_files"])
            self.assertIn("flows/common/inc.yaml", imp["imported_files"])
            self.assertIn("scripts/helper.py", imp["imported_files"])
            self.assertIn("datasets/cases.csv", imp["imported_files"])
            self.assertIn("api_token", imp["missing_vars"])
            self.assertTrue(any("testing" in p for p in imp["disabled_packs"]))

    def test_plugin_install_confirmation_risk_scan_version_check_and_uninstall(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src_pack = root / "src_demo_pack"
            src_pack.mkdir()
            (src_pack / "manifest.json").write_text(
                json.dumps({"id": "demo_ext", "title": "Demo Ext", "version": "1.2.0", "requires_wirek": ">=0.1.0"}),
                encoding="utf-8",
            )
            (src_pack / "__init__.py").write_text(
                'import subprocess\n'
                'from wirek.core.contracts import StepPlugin, StepResult\n'
                'PACK_META = {"id": "demo_ext", "name": "Demo Ext", "version": "1.2.0"}\n'
                'class PingStep(StepPlugin):\n'
                '    action = "demo_ext.ping"\n'
                '    group = "Demo Ext"\n'
                '    label = "Ping"\n'
                '    params_schema = {"type": "object", "properties": {}}\n'
                '    def execute(self, ctx, params):\n'
                '        return StepResult(ok=True, actual="pong")\n'
                'def register(registry):\n'
                '    registry.register_step(PingStep())\n',
                encoding="utf-8",
            )

            zip_file = root / "demo_ext.zip"
            with zipfile.ZipFile(zip_file, "w") as zf:
                for p in src_pack.iterdir():
                    zf.write(p, arcname=f"demo_ext/{p.name}")

            # 1. Without confirm=True -> must NOT install, surfaces risk findings!
            prev = install_plugin(str(zip_file), root_dir=root, confirm=False)
            self.assertFalse(prev["installed"])
            self.assertTrue(prev["needs_confirmation"])
            self.assertIn("subprocess", prev["inspection"]["risk_summary"])
            self.assertFalse((root / "plugins_installed" / "demo_ext").exists())

            # 2. Incompatible requires_wirek -> blocked!
            bad_pack = root / "bad_ver"
            bad_pack.mkdir()
            (bad_pack / "manifest.json").write_text(
                json.dumps({"id": "bad_ver", "version": "0.1.0", "requires_wirek": ">=99.0.0"}),
                encoding="utf-8",
            )
            (bad_pack / "__init__.py").write_text("def register(r): pass\n", encoding="utf-8")
            bad_res = install_plugin(str(bad_pack), root_dir=root, confirm=True)
            self.assertFalse(bad_res["installed"])
            self.assertTrue(bad_res["errors"])

            # 3. With confirm=True -> installs cleanly and validates!
            inst = install_plugin(str(zip_file), root_dir=root, confirm=True)
            self.assertTrue(inst["ok"], inst)
            self.assertTrue(inst["installed"])
            self.assertTrue((root / "plugins_installed" / "demo_ext" / "__init__.py").is_file())

            # 4. Uninstall cleanly
            uninst = uninstall_plugin("demo_ext", root_dir=root)
            self.assertTrue(uninst["ok"])
            self.assertFalse((root / "plugins_installed" / "demo_ext").exists())

    def test_starter_harness_flows_validate_cleanly(self):
        from wirek.plugins import shell as shell_plugin

        starter_dir = Path(__file__).resolve().parent.parent / "examples" / "base_harness"
        reg = PluginRegistry()
        for p in (control, workspace, logic, shell_plugin, testing, harness):
            p.register(reg)
        eng = GenericEngine(reg)
        files = sorted(starter_dir.glob("*.yaml"))
        self.assertEqual(len(files), 5)
        for fp in files:
            doc = yaml.safe_load(fp.read_text(encoding="utf-8"))
            chk = eng.validate_plan(doc)
            self.assertTrue(chk["ok"], f"{fp.name}: {chk}")
            self.assertEqual(chk.get("errors") or [], [], fp.name)

    def test_workspace_coding_mvp_upgrades(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".gitignore").write_text("*.log\nsecret_dir/\n", encoding="utf-8")
            (root / "AGENTS.md").write_text("Always keep functions concise.\n", encoding="utf-8")
            (root / "node_modules").mkdir()
            (root / "node_modules" / "junk.py").write_text("needle = 1\n", encoding="utf-8")
            (root / "secret_dir").mkdir()
            (root / "secret_dir" / "hid.py").write_text("needle = 2\n", encoding="utf-8")
            (root / "app.py").write_text("def add(a, b):\r\n    return a - b\r\n", encoding="utf-8")
            (root / "debug.log").write_text("needle = 3\n", encoding="utf-8")

            reg = PluginRegistry()
            workspace.register(reg)
            eng = GenericEngine(reg)

            # 1. workspace.open injects OS/shell/top_level/AGENTS.md; fs.list & fs.grep ignore junk
            r1 = eng.run({
                "id": "ws_chk",
                "vars": {"root_dir": str(root)},
                "nodes": [
                    {"id": "ws", "action": "workspace.open", "params": {"path": str(root)}},
                    {"id": "ls", "action": "fs.list", "params": {"path": ".", "glob": "*.py"}},
                    {"id": "gr", "action": "fs.grep", "params": {"pattern": "needle"}},
                    {"id": "rd1", "action": "fs.read", "params": {"path": "app.py"}},
                    {"id": "rd2", "action": "fs.read", "params": {"path": "app.py"}},  # should dedup!
                    # Tolerant edit with LF & slightly different leading spaces
                    {"id": "ed", "action": "fs.edit", "params": {"path": "app.py", "old_text": "def add(a, b):\n  return a - b", "new_text": "def add(a, b):\n    return a + b"}},
                    {"id": "rd3", "action": "fs.read", "params": {"path": "app.py"}},  # invalidated after edit!
                ],
                "edges": [
                    {"from": "ws", "to": "ls", "port": "out"},
                    {"from": "ls", "to": "gr", "port": "out"},
                    {"from": "gr", "to": "rd1", "port": "out"},
                    {"from": "rd1", "to": "rd2", "port": "out"},
                    {"from": "rd2", "to": "ed", "port": "out"},
                    {"from": "ed", "to": "rd3", "port": "out"},
                ],
            })
            self.assertTrue(r1["summary"]["ok"], r1)
            by_id = {s["node_id"]: s["actual"] for s in r1["steps"]}
            self.assertIn("AGENTS.md", by_id["ws"]["project_context"]["conventions"])
            self.assertEqual([e["path"] for e in by_id["ls"]["entries"]], ["app.py"])
            self.assertEqual(by_id["gr"]["count"], 0)
            self.assertFalse(by_id["rd1"].get("unchanged", False))
            self.assertTrue(by_id["rd2"].get("unchanged", False))
            self.assertEqual(by_id["ed"]["match_mode"], "whitespace_tolerant")
            self.assertFalse(by_id["rd3"].get("unchanged", False))
            self.assertIn("a + b", by_id["rd3"]["content"])


if __name__ == "__main__":
    unittest.main()
