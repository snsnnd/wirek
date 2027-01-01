# -*- coding: utf-8 -*-
"""多语言项目脚本协议（Polyglot Script Protocol）单元测试。"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from wirek.core.context import RunContext
from wirek.core.engine import GenericEngine
from wirek.workspace.projects import (
    build_project_registry,
    delete_project_script,
    list_project_scripts,
    load_project_script,
    save_project,
    save_project_script,
)
from wirek.plugins.logic.polyglot import parse_polyglot_header


class TestPolyglotScripts(unittest.TestCase):
    def test_parse_header_single_line_multiline_and_errors(self) -> None:
        # 1. Shell single-line with shorthand params
        sh_src = (
            "#!/usr/bin/env bash\n"
            '# @action {"name": "net.ping_check", "label": "Ping", "params": {"host": "string", "count": {"type": "integer", "default": 3}}}\n'
            "echo ok\n"
        )
        meta, err = parse_polyglot_header(sh_src, "ping_check.sh")
        self.assertEqual(err, "")
        assert meta is not None
        self.assertEqual(meta["name"], "net.ping_check")
        self.assertEqual(meta["label"], "Ping")
        self.assertEqual(meta["params_schema"]["required"], ["host"])
        self.assertEqual(meta["params_schema"]["properties"]["count"]["default"], 3)

        # 2. JS multi-line comment
        js_src = (
            "// @action {\n"
            '//   "name": "parse.sum",\n'
            '//   "label": "求和",\n'
            '//   "ports": ["out", "high"],\n'
            '//   "params": {\n'
            '//     "a": {"type": "number", "required": true},\n'
            '//     "b": {"type": "number", "default": 10}\n'
            "//   }\n"
            "// }\n"
            "console.log('{}');\n"
        )
        meta2, err2 = parse_polyglot_header(js_src, "sum.js")
        self.assertEqual(err2, "")
        assert meta2 is not None
        self.assertEqual(meta2["name"], "parse.sum")
        self.assertEqual(meta2["ports"], ["out", "high"])
        self.assertEqual(meta2["params_schema"]["required"], ["a"])

        # 3. Batch comment (::)
        bat_src = (
            "@echo off\n"
            ':: @action {"name": "win.svc", "params": {"svc": {"type": "string", "required": true}}}\n'
            "echo ok\n"
        )
        meta3, err3 = parse_polyglot_header(bat_src, "svc.bat")
        self.assertEqual(err3, "")
        assert meta3 is not None
        self.assertEqual(meta3["name"], "win.svc")

        # 4. Helper script without @action -> (None, "")
        meta4, err4 = parse_polyglot_header("#!/bin/sh\necho helper\n", "helper.sh")
        self.assertIsNone(meta4)
        self.assertEqual(err4, "")

        # 5. Broken JSON -> error
        meta5, err5 = parse_polyglot_header('# @action {"name": broken}\n', "bad.sh")
        self.assertIsNone(meta5)
        self.assertIn("JSON", err5)

        # 6. Missing name -> error
        meta6, err6 = parse_polyglot_header('# @action {"label": "no name"}\n', "noname.sh")
        self.assertIsNone(meta6)
        self.assertIn("name", err6)

    def test_shell_and_js_end_to_end_crud_and_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_project(root, {"id": "demo", "name": "Demo"})

            # Save a nested .sh script using WIREK_PARAM_* and plain JSON return
            sh_content = (
                "#!/usr/bin/env bash\n"
                '# @action {"name": "ops.greet_sh", "label": "Shell 问候", "params": {"who": {"type": "string", "default": "world"}}}\n'
                'printf \'{"greeting": "hello %s", "source": "bash"}\\n\' "${WIREK_PARAM_WHO:-world}"\n'
            )
            saved_sh = save_project_script(root, "demo", "utils/greet.sh", sh_content, validate_syntax=True)
            self.assertEqual(saved_sh["name"], "utils/greet.sh")
            self.assertEqual(saved_sh["rel_path"], "utils/greet.sh")
            self.assertEqual(saved_sh["language"], "shell")
            self.assertEqual(saved_sh["actions"], ["ops.greet_sh"])
            self.assertEqual(len(saved_sh["actions_meta"]), 1)

            # Save a .py script alongside to ensure backward compatibility
            py_content = (
                "from wirek.sdk import action\n"
                "@action('ops.double_py', label='Python 翻倍')\n"
                "def double_py(x: int = 2):\n"
                "    return {'val': x * 2}\n"
            )
            saved_py = save_project_script(root, "demo", "utils/math_ops", py_content, validate_syntax=True)
            self.assertEqual(saved_py["name"], "utils/math_ops")
            self.assertEqual(saved_py["rel_path"], "utils/math_ops.py")
            self.assertEqual(saved_py["language"], "python")

            # List & load
            listed = list_project_scripts(root, "demo")
            names = [s["name"] for s in listed]
            self.assertIn("utils/greet.sh", names)
            self.assertIn("utils/math_ops", names)

            loaded_sh = load_project_script(root, "demo", "utils/greet.sh")
            self.assertEqual(loaded_sh["actions"], ["ops.greet_sh"])

            # Execute via GenericEngine!
            reg = build_project_registry(root, "demo")
            self.assertTrue(reg.has_step("ops.greet_sh"))
            self.assertTrue(reg.has_step("ops.double_py"))

            plan = {
                "id": "poly_flow",
                "name": "Polyglot Flow",
                "nodes": [
                    {"id": "n1", "action": "ops.greet_sh", "params": {"who": "wirek"}, "save_as": "g"},
                    {"id": "n2", "action": "ops.double_py", "params": {"x": 21}, "save_as": "d"},
                ],
                "edges": [{"from": "n1", "to": "n2", "port": "out"}],
            }
            engine = GenericEngine(reg)
            res = engine.run(plan)
            self.assertTrue(res["summary"]["ok"], res)
            by_id = {s.get("step_id") or s.get("node_id") or s.get("id"): s for s in res["steps"]}
            self.assertEqual(by_id["n1"]["actual"], {"greeting": "hello wirek", "source": "bash"})
            self.assertEqual(by_id["n2"]["actual"], {"val": 42})

            # If node is available, also test a .js script with stdin JSON + full envelope + metrics
            if shutil.which("node"):
                js_content = (
                    "// @action {\n"
                    '//   "name": "ops.calc_js",\n'
                    '//   "label": "Node 计算",\n'
                    '//   "params": {"a": {"type": "number", "required": true}, "b": {"type": "number", "default": 5}}\n'
                    "// }\n"
                    'const fs = require("fs");\n'
                    'const req = JSON.parse(fs.readFileSync(0, "utf8") || "{}");\n'
                    "const total = Number(req.params.a) + Number(req.params.b);\n"
                    'process.stdout.write(JSON.stringify({ ok: true, actual: { total }, metrics: { sum: total } }) + "\\n");\n'
                )
                saved_js = save_project_script(root, "demo", "calc.js", js_content, validate_syntax=True)
                self.assertEqual(saved_js["language"], "javascript")
                self.assertEqual(saved_js["actions"], ["ops.calc_js"])

                reg2 = build_project_registry(root, "demo")
                step = reg2.get_step("ops.calc_js")
                ctx = RunContext(run_id="test_poly")
                ctx.vars["env_flag"] = "yes"
                sr = step.execute(ctx, {"a": 12, "b": 30})
                self.assertTrue(sr.ok, sr.error)
                self.assertEqual(sr.actual, {"total": 42})
                self.assertEqual(sr.metrics, {"sum": 42})

            # Delete script
            self.assertTrue(delete_project_script(root, "demo", "utils/greet.sh"))
            self.assertFalse(delete_project_script(root, "demo", "utils/greet.sh"))

    def test_custom_extension_text_files_crud(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_project(root, {"id": "demo", "name": "Demo"})

            saved_md = save_project_script(
                root, "demo", "notes/readme.md", "# 标题\n普通说明\n", validate_syntax=True
            )
            self.assertEqual(saved_md["name"], "notes/readme.md")
            self.assertEqual(saved_md["rel_path"], "notes/readme.md")
            self.assertEqual(saved_md["ext"], ".md")
            self.assertEqual(saved_md["language"], "text")
            self.assertEqual(saved_md["actions"], [])
            self.assertEqual(saved_md["syntax_error"], "")
            self.assertFalse(saved_md["autoload"])

            saved_custom = save_project_script(
                root, "demo", "data/sample.foo", "raw custom content", validate_syntax=True
            )
            self.assertEqual(saved_custom["name"], "data/sample.foo")
            self.assertEqual(saved_custom["ext"], ".foo")

            # 自定义后缀文件也出现在脚本/文件列表中
            listed = list_project_scripts(root, "demo")
            names = [s["name"] for s in listed]
            self.assertIn("notes/readme.md", names)
            self.assertIn("data/sample.foo", names)
            md_item = next(s for s in listed if s["name"] == "notes/readme.md")
            self.assertEqual(md_item["ext"], ".md")
            self.assertEqual(md_item["language"], "text")

            loaded = load_project_script(root, "demo", "notes/readme.md")
            self.assertEqual(loaded["content"], "# 标题\n普通说明\n")

            # 普通文本文件不会注册成脚本积木
            reg = build_project_registry(root, "demo")
            self.assertFalse(reg.catalog._load_errors)

            # 更新并删除自定义文件
            save_project_script(root, "demo", "notes/readme.md", "# 更新\n", validate_syntax=True)
            self.assertEqual(load_project_script(root, "demo", "notes/readme.md")["content"], "# 更新\n")
            self.assertTrue(delete_project_script(root, "demo", "notes/readme.md"))
            self.assertFalse(delete_project_script(root, "demo", "notes/readme.md"))

            # 非法后缀拒绝
            with self.assertRaises(ValueError):
                save_project_script(root, "demo", "bad.a b", "x", validate_syntax=True)


if __name__ == "__main__":
    unittest.main()
