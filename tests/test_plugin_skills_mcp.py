# -*- coding: utf-8 -*-
"""插件动态附带 Skills 与 MCP 工具加载测试。"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from wirek.adapters.mcp_server import WirekMCPServer
from wirek.core.registry import PluginRegistry


class TestPluginSkillsAndMcp(unittest.TestCase):
    def test_auto_discover_plugin_skill_and_dynamic_mcp_tool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plug_root = root / "plugins"
            my_pkg = plug_root / "fake_hw"
            skill_dir = my_pkg / "skills" / "fake-hw-usage"
            skill_dir.mkdir(parents=True)

            (skill_dir / "SKILL.md").write_text(
                "---\n"
                "name: fake-hw-usage\n"
                "description: Best practices for fake_hw device.\n"
                "---\n"
                "# Fake HW Rules\n"
                "Always read before writing.\n",
                encoding="utf-8",
            )

            (my_pkg / "__init__.py").write_text(
                'PACK_META = {"id": "fake_hw", "name": "Fake HW"}\n'
                "def _echo_tool(args, mcp_ctx):\n"
                '    return {"ok": True, "device": args.get("device"), "has_engine": mcp_ctx.get("engine") is not None}\n'
                "def register(registry):\n"
                "    registry.catalog.register_mcp_tool(\n"
                '        "fake_hw_ping",\n'
                '        "Ping a fake_hw device",\n'
                '        {"type": "object", "properties": {"device": {"type": "string"}}, "required": ["device"]},\n'
                "        _echo_tool,\n"
                "    )\n",
                encoding="utf-8",
            )

            reg = PluginRegistry()
            reg.discover_directory(plug_root)
            try:
                packs = {p["id"]: p for p in reg.catalog.list_packs()}
                self.assertIn("fake_hw", packs)
                self.assertIn("fake-hw-usage", packs["fake_hw"]["skill_ids"])
                self.assertIn("fake_hw_ping", packs["fake_hw"]["mcp_tool_ids"])

                server = WirekMCPServer(registry=reg, root_dir=root)

                # Dynamic MCP tools appear in tools/list
                resp_list = server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
                assert resp_list is not None
                tool_names = [t["name"] for t in resp_list["result"]["tools"]]
                self.assertIn("list_skills", tool_names)
                self.assertIn("read_skill", tool_names)
                self.assertIn("fake_hw_ping", tool_names)

                # Invoke plugin MCP tool
                out = server.call_tool("fake_hw_ping", {"device": "MS1020"})
                self.assertEqual(out, {"ok": True, "device": "MS1020", "has_engine": True})

                # List & read plugin skill
                sk_list = server.call_tool("list_skills", {})
                sk_names = [s["name"] for s in sk_list["skills"]]
                self.assertIn("fake-hw-usage", sk_names)

                sk_doc = server.call_tool("read_skill", {"name": "fake-hw-usage"})
                self.assertEqual(sk_doc["source"], "plugin")
                self.assertEqual(sk_doc["pack_id"], "fake_hw")
                self.assertIn("Always read before writing.", sk_doc["content"])
            finally:
                sys.modules.pop("fake_hw", None)


if __name__ == "__main__":
    unittest.main()
