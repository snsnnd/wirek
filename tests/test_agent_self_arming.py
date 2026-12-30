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
from wirek.core.mcp_server import WirekMCPServer
from wirek.core.projects import save_project
from wirek.core.projects.interfaces import save_project_interface
from wirek.core.registry import PluginRegistry
from wirek.flow_store import load_flow, save_flow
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


if __name__ == "__main__":
    unittest.main()
