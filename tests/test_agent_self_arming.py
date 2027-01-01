# -*- coding: utf-8 -*-
"""Agent 自我武装闭环单元测试：
1. MCP write_skill / list_skills / read_skill（项目级 Skill 沉淀与读取）
2. MCP write_flow 自动快照备份 + rollback_flow 一键回滚
3. MCP list_interfaces / read_interface / list_datasets / read_dataset
4. harness_mount_flow：Agent 运行时动态将新子流程热挂载为自身原生工具并立即调用
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from wirek.core.engine import GenericEngine
from wirek.adapters.mcp_server import WirekMCPServer
from wirek.workspace.projects import save_project
from wirek.workspace.projects.interfaces import save_project_interface
from wirek.core.registry import PluginRegistry
from wirek.workspace.flow_store import load_flow, save_flow
from wirek.plugins import control as control_plugin
from wirek.plugins import harness as harness_plugin


class TestAgentSelfArming(unittest.TestCase):
    def test_write_skill_flow_backup_rollback_and_interfaces_datasets(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            save_project(root, {"id": "demo", "name": "Demo"})
            reg = PluginRegistry()
            control_plugin.register(reg)
            srv = WirekMCPServer(root_dir=root, registry=reg)

            # 1. write_skill -> list_skills -> read_skill
            w_res = srv.call_tool(
                "write_skill",
                {
                    "project_id": "demo",
                    "name": "smoke-checklist",
                    "description": "接口冒烟检查规范",
                    "content": "# 冒烟步骤\n1. 先校验健康接口\n2. 再校验鉴权",
                },
            )
            self.assertTrue(w_res["ok"])
            skills = srv.call_tool("list_skills", {"project_id": "demo"})["skills"]
            self.assertTrue(any(s["name"] == "smoke-checklist" and s["source"] == "project:demo" for s in skills))
            s_doc = srv.call_tool("read_skill", {"project_id": "demo", "name": "smoke-checklist"})
            self.assertIn("先校验健康接口", s_doc["content"])

            # 2. write_flow 自动备份 + rollback_flow 回滚
            v1 = srv.call_tool(
                "write_flow",
                {
                    "project_id": "demo",
                    "flow_id": "self_flow",
                    "name": "v1",
                    "nodes": [{"id": "n1", "action": "control.set_var", "params": {"name": "ver", "value": "v1"}}],
                    "edges": [],
                },
            )
            self.assertTrue(v1["ok"])
            self.assertNotIn("backup_id", v1)  # 首次新建无旧版本

            v2 = srv.call_tool(
                "write_flow",
                {
                    "project_id": "demo",
                    "flow_id": "self_flow",
                    "name": "v2",
                    "nodes": [{"id": "n1", "action": "control.set_var", "params": {"name": "ver", "value": "v2"}}],
                    "edges": [],
                },
            )
            self.assertTrue(v2["ok"])
            self.assertTrue(v2.get("backup_id", "").endswith(".json"))

            rb = srv.call_tool("rollback_flow", {"project_id": "demo", "flow_id": "self_flow"})
            self.assertTrue(rb["ok"])
            restored = load_flow("self_flow", project_id="demo", root_dir=root)
            self.assertEqual(restored["nodes"][0]["params"]["value"], "v1")

            # 3. list_interfaces / read_interface
            save_project_interface(root, "demo", "api_spec", {"title": "API", "items": [{"name": "ping", "path": "/ping"}]})
            ifaces = srv.call_tool("list_interfaces", {"project_id": "demo"})["interfaces"]
            self.assertTrue(any(i.get("name") == "api_spec" for i in ifaces))
            iface_doc = srv.call_tool("read_interface", {"project_id": "demo", "name": "api_spec"})
            self.assertIn("/ping", str(iface_doc))

            # 4. list_datasets / read_dataset
            ds_dir = root / "projects" / "demo" / "datasets"
            ds_dir.mkdir(parents=True, exist_ok=True)
            (ds_dir / "cases.csv").write_text("id,expect\nc1,200\nc2,404\n", encoding="utf-8")
            ds_list = srv.call_tool("list_datasets", {"project_id": "demo"})["datasets"]
            self.assertEqual(len(ds_list), 1)
            self.assertEqual(ds_list[0]["path"], "datasets/cases.csv")
            ds_data = srv.call_tool("read_dataset", {"project_id": "demo", "path": "datasets/cases.csv", "limit": 10})
            self.assertEqual(ds_data["total_rows"], 2)
            self.assertEqual(ds_data["columns"], ["id", "expect"])
            self.assertEqual(ds_data["rows"][0]["id"], "c1")

    def test_harness_mount_flow_dynamic_tool_in_same_loop(self):
        """Agent 在同一 Loop 内调用 harness_mount_flow 将子流程热挂载为原生工具，并在下一轮直接调用。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            save_project(root, {"id": "demo", "name": "Demo"})
            save_flow(
                {
                    "id": "helper_greet",
                    "name": "问候子流程",
                    "description": "返回问候语",
                    "nodes": [
                        {
                            "id": "out1",
                            "action": "control.output",
                            "params": {"value": {"greeting": "hello_from_mounted_flow"}},
                        }
                    ],
                    "edges": [],
                },
                project_id="demo",
                root_dir=root,
            )

            reg = PluginRegistry()
            control_plugin.register(reg)
            harness_plugin.register(reg)

            def _flow_loader(fid: str) -> dict[str, Any]:
                return load_flow(fid, project_id="demo", root_dir=root)

            engine = GenericEngine(reg, flow_loader=_flow_loader)
            plan = {
                "id": "p_self_mount",
                "vars": {"root_dir": str(root), "project_id": "demo"},
                "nodes": [
                    {
                        "id": "ag1",
                        "action": "harness.agent",
                        "params": {
                            "provider": "mock",
                            "prompt": "先动态挂载 helper_greet 子流程为工具，再直接调用它",
                            "mock_script": [
                                {
                                    "text": "",
                                    "tool_calls": [
                                        {
                                            "id": "c1",
                                            "name": "harness_mount_flow",
                                            "arguments": {
                                                "flow_id": "helper_greet",
                                                "tool_name": "greet_tool",
                                            },
                                        }
                                    ],
                                },
                                {
                                    "text": "",
                                    "tool_calls": [
                                        {
                                            "id": "c2",
                                            "name": "greet_tool",
                                            "arguments": {},
                                        }
                                    ],
                                },
                                {"text": "已成功动态挂载并调用 greet_tool"},
                            ],
                        },
                    }
                ],
                "edges": [],
            }
            res = engine.run(plan)
            self.assertTrue(res["summary"]["ok"])
            ag_step = res["steps"][0]
            self.assertEqual(ag_step["actual"]["text"], "已成功动态挂载并调用 greet_tool")
            tool_msgs = [m for m in ag_step["actual"]["context"]["messages"] if m.get("role") == "tool"]
            self.assertEqual(len(tool_msgs), 2)
            self.assertIn("greet_tool", tool_msgs[0]["content"])
            self.assertIn("hello_from_mounted_flow", tool_msgs[1]["content"])

    def test_builtin_mcp_registered_out_of_box_and_compact_discovery(self):
        """harness 插件注册后开箱即用暴露 Wirek 内置 MCP 工具，且发现类工具默认返回精简摘要。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            save_project(root, {"id": "demo", "name": "Demo"})
            reg = PluginRegistry()
            control_plugin.register(reg)
            harness_plugin.register(reg)

            mcp_names = {t["name"] for t in reg.catalog.list_mcp_tools()}
            self.assertTrue({"list_plugins", "write_flow", "rollback_flow", "get_project_tree", "list_skills"}.issubset(mcp_names))

            lp_meta = reg.catalog.get_mcp_tool("list_plugins")
            assert lp_meta is not None
            compact_res = lp_meta["handler"]({}, {"root_dir": str(root), "project_id": "demo", "registry": reg})
            self.assertIn("_hint", compact_res)
            self.assertGreater(compact_res["total_steps"], 0)
            self.assertNotIn("params_schema", compact_res["steps"][0])

            filtered_res = lp_meta["handler"](
                {"actions": ["control.output"]},
                {"root_dir": str(root), "project_id": "demo", "registry": reg},
            )
            self.assertEqual(filtered_res["total_steps"], 1)
            self.assertIn("params_schema", filtered_res["steps"][0])

    def test_max_turns_fails_by_default_and_invalid_memory_mode_rejected(self):
        """max_turns 耗尽未收敛默认判为失败；harness.memory 非法 mode 显式报错。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            save_project(root, {"id": "demo", "name": "Demo"})
            reg = PluginRegistry()
            control_plugin.register(reg)
            harness_plugin.register(reg)
            engine = GenericEngine(reg)

            res_mt = engine.run({
                "id": "p_max_turns",
                "vars": {"root_dir": str(root), "project_id": "demo"},
                "nodes": [
                    {
                        "id": "ag",
                        "action": "harness.agent",
                        "params": {
                            "provider": "mock",
                            "prompt": "循环调工具",
                            "max_turns": 1,
                            "mock_script": [
                                {"text": "", "tool_calls": [{"id": "c1", "name": "list_plugins", "arguments": {}}]},
                            ],
                        },
                    },
                    {"id": "mcp", "action": "harness.mcp", "params": {"tool": "list_plugins"}},
                ],
                "edges": [{"from": "ag", "to": "mcp", "port": "cap"}],
            })
            self.assertFalse(res_mt["summary"]["ok"])
            self.assertEqual(res_mt["steps"][0]["actual"]["stop_reason"], "max_turns")
            self.assertTrue(res_mt["steps"][0]["actual"]["max_turns_reached"])

            res_mem = engine.run({
                "id": "p_bad_mem",
                "vars": {"root_dir": str(root), "project_id": "demo"},
                "nodes": [
                    {"id": "m1", "action": "harness.memory", "params": {"mode": "write", "content": "x"}},
                ],
                "edges": [],
            })
            self.assertFalse(res_mem["summary"]["ok"])
            self.assertIn("write", res_mem["steps"][0]["error"])

    def test_shipped_harness_templates_valid_structure(self):
        """examples/harness_templates/*.json 均使用标准 nodes+edges(port) 与合法参数。"""
        import json
        from wirek.plugins import logic as logic_plugin
        from wirek.plugins import shell as shell_plugin
        from wirek.plugins import testing as testing_plugin

        tpl_dir = Path(__file__).resolve().parent.parent / "examples" / "harness_templates"
        reg = PluginRegistry()
        control_plugin.register(reg)
        logic_plugin.register(reg)
        shell_plugin.register(reg)
        testing_plugin.register(reg)
        harness_plugin.register(reg)
        engine = GenericEngine(reg)

        files = sorted(tpl_dir.glob("*.json"))
        self.assertGreaterEqual(len(files), 3)
        for fp in files:
            doc = json.loads(fp.read_text(encoding="utf-8"))
            self.assertIn("nodes", doc, fp.name)
            self.assertNotIn("steps", doc, fp.name)
            for e in doc.get("edges") or []:
                self.assertNotIn("target_port", e, fp.name)
                self.assertNotIn("source_port", e, fp.name)
                self.assertIn("port", e, fp.name)
            for n in doc["nodes"]:
                if n.get("action") == "harness.memory":
                    self.assertIn(n["params"].get("mode"), {"recall", "store", "list", "delete"}, fp.name)
            for k in (doc.get("vars") or {}).keys():
                self.assertFalse(k.startswith("OPENAI_"), f"{fp.name}: {k}")
            vp = engine.validate_plan(doc)
            self.assertTrue(vp["ok"], f"{fp.name}: {vp}")
            self.assertEqual(vp.get("errors") or [], [], fp.name)


if __name__ == "__main__":
    unittest.main()
