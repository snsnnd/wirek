# -*- coding: utf-8 -*-
import shutil
import tempfile
import unittest
from pathlib import Path

from scptest.core.mcp_server import TOOLS, TestHubMCPServer
from scptest.core.projects import save_project


class TestMCPWorkspaceLoop(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="mcp_ws_test_"))
        save_project(
            self.tmp,
            {
                "id": "demo",
                "name": "Demo Project",
                "enabled_plugins": ["control", "logic"],
            },
        )
        self.server = TestHubMCPServer(root_dir=self.tmp)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_tools_list_exposes_workspace_loop(self) -> None:
        names = {t["name"] for t in TOOLS}
        expected = {
            "list_projects",
            "get_project_tree",
            "list_plugins",
            "read_flow",
            "write_flow",
            "run_flow",
            "read_script",
            "write_script",
            "read_env",
            "write_env",
            "validate_plan",
            "run_plan",
            "list_runs",
            "inspect_run",
        }
        self.assertTrue(expected.issubset(names))

    def test_agent_full_write_script_flow_env_and_run_loop(self) -> None:
        # 1. list_projects
        projs = self.server.call_tool("list_projects")["projects"]
        self.assertEqual([p["id"] for p in projs], ["demo"])

        # 2. write_script + read_script + list_plugins sees @action
        code = (
            "from scptest.plugins.logic import action\n\n"
            "@action('agent.scale', label='缩放数值')\n"
            "def scale(ctx, value: int = 1, factor: int = 2):\n"
            "    return int(value) * int(factor)\n"
        )
        w_sc = self.server.call_tool(
            "write_script",
            {"project_id": "demo", "name": "math_ops", "content": code},
        )
        self.assertIn("agent.scale", w_sc["actions"])
        r_sc = self.server.call_tool("read_script", {"project_id": "demo", "name": "math_ops"})
        self.assertEqual(r_sc["content"], code)

        plugins = self.server.call_tool("list_plugins", {"project_id": "demo"})
        self.assertIn("agent.scale", {s["action"] for s in plugins["steps"]})

        # 3. write_env + read_env (secret masking)
        self.server.call_tool(
            "write_env",
            {
                "project_id": "demo",
                "env_name": "dev",
                "description": "开发环境",
                "vars": {"factor": 3, "api_token": "tok-secret-123"},
            },
        )
        env_info = self.server.call_tool("read_env", {"project_id": "demo", "env_name": "dev"})
        self.assertEqual(env_info["vars"]["factor"], 3)
        self.assertEqual(env_info["vars"]["api_token"], "__KEEP_SECRET__")

        # 4. write_flow: nested subflow + main flow calling subflow
        self.server.call_tool(
            "write_flow",
            {
                "project_id": "demo",
                "flow_id": "common/calc",
                "name": "缩放子流程",
                "nodes": [
                    {
                        "id": "c1",
                        "action": "agent.scale",
                        "label": "缩放数值",
                        "save_as": "scaled",
                        "params": {"value": 7, "factor": "{{factor}}"},
                    }
                ],
                "edges": [],
            },
        )
        self.server.call_tool(
            "write_flow",
            {
                "project_id": "demo",
                "flow_id": "pipelines/main",
                "name": "主流程",
                "nodes": [
                    {
                        "id": "n1",
                        "action": "control.call_flow",
                        "label": "调用缩放子流程",
                        "params": {"flow_id": "common/calc"},
                    }
                ],
                "edges": [],
            },
        )

        # 5. get_project_tree + read_flow
        tree = self.server.call_tool("get_project_tree", {"project_id": "demo"})
        flow_ids = {f["id"] for f in tree["flows"]}
        self.assertEqual(flow_ids, {"common/calc", "pipelines/main"})
        self.assertEqual(set(tree["flow_folders"]), {"common", "pipelines"})

        loaded = self.server.call_tool("read_flow", {"project_id": "demo", "flow_id": "pipelines/main"})
        self.assertEqual(loaded["nodes"][0]["params"]["flow_id"], "common/calc")

        # 6. run_flow with env="dev" (reporters disabled -> returns steps directly, no forced disk report)
        run_res = self.server.call_tool(
            "run_flow",
            {"project_id": "demo", "flow_id": "pipelines/main", "env": "dev"},
        )
        self.assertTrue(run_res["summary"]["ok"])
        scale_step = next(s for s in run_res["steps"] if s["action"] == "agent.scale")
        self.assertEqual(scale_step["actual"], 21)
        self.assertEqual(scale_step["branch"], "sub:common/calc")
        self.assertEqual(run_res["report_html"], "")


if __name__ == "__main__":
    unittest.main()
