# -*- coding: utf-8 -*-
"""验证 Flow 逻辑 YAML 与 .layout.yaml 布局文件的分离、合并、MCP 保活及生命周期同步。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from wirek import ui_server
from wirek.workspace import flow_store
from wirek.workspace import save_project


class TestFlowLayoutSeparation(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        save_project(self.root, {"id": "p1", "name": "TestProj"})
        self._orig_root_fs = flow_store.ROOT_DIR
        self._orig_root_ui = ui_server._root
        flow_store.ROOT_DIR = self.root
        ui_server._root = lambda: self.root

    def tearDown(self) -> None:
        flow_store.ROOT_DIR = self._orig_root_fs
        ui_server._root = self._orig_root_ui
        self._tmp.cleanup()

    def test_save_load_list_and_mcp_layout_preservation(self) -> None:
        # 1. Web 保存带坐标、翻转与 viewport 的流程
        saved = flow_store.save_flow(
            {
                "id": "sub/demo",
                "viewport": {"x": 10, "y": 20, "zoom": 1.2},
                "nodes": [
                    {"id": "n1", "action": "control.set_var", "params": {"name": "a", "value": 1}, "x": 100, "y": 150, "flip_x": True},
                    {"id": "n2", "action": "control.output", "params": {"value": "{{a}}"}, "x": 380, "y": 150, "flip_y": True},
                ],
                "edges": [{"from": "n1", "to": "n2", "port": "out"}],
            },
            project_id="p1",
            root_dir=self.root,
        )
        self.assertEqual(saved["nodes"][0]["x"], 100)
        self.assertTrue(saved["nodes"][0]["flip_x"])

        # 逻辑 YAML 不含任何 UI 字段
        logic_path = flow_store._flow_path("sub/demo", "p1", root_dir=self.root)
        layout_path = flow_store._layout_path("sub/demo", "p1", root_dir=self.root)
        self.assertTrue(logic_path.is_file())
        self.assertTrue(layout_path.is_file())
        self.assertIn(".layouts", layout_path.parts)

        raw_logic = yaml.safe_load(logic_path.read_text(encoding="utf-8"))
        self.assertNotIn("viewport", raw_logic)
        for nd in raw_logic["nodes"]:
            for ui_key in flow_store.NODE_LAYOUT_FIELDS:
                self.assertNotIn(ui_key, nd)

        raw_layout = yaml.safe_load(layout_path.read_text(encoding="utf-8"))
        self.assertEqual(raw_layout["nodes"]["n1"]["x"], 100)
        self.assertTrue(raw_layout["nodes"]["n1"]["flip_x"])
        self.assertEqual(raw_layout["viewport"]["zoom"], 1.2)

        # list_flows 不应把 .layout.yaml 当成流程
        listed = flow_store.list_flows(project_id="p1", root_dir=self.root)
        self.assertEqual([it["id"] for it in listed], ["sub/demo"])

        # load_flow 透明合并回前端期望结构
        loaded = flow_store.load_flow("sub/demo", project_id="p1", root_dir=self.root)
        self.assertEqual(loaded["nodes"][0]["x"], 100)
        self.assertTrue(loaded["nodes"][1]["flip_y"])
        self.assertEqual(loaded["viewport"]["zoom"], 1.2)

        # 2. 模拟 MCP write_flow 纯逻辑更新（不传任何 x/y，删除 n2，新增 n3）
        flow_store.save_flow(
            {
                "id": "sub/demo",
                "nodes": [
                    {"id": "n1", "action": "control.set_var", "params": {"name": "a", "value": 99}},
                    {"id": "n3", "action": "control.output", "params": {"value": "{{a}}"}},
                ],
                "edges": [{"from": "n1", "to": "n3", "port": "out"}],
            },
            project_id="p1",
            root_dir=self.root,
        )
        reloaded = flow_store.load_flow("sub/demo", project_id="p1", root_dir=self.root)
        # 既有节点 n1 坐标被完整保活，已删节点 n2 被清理，新增节点 n3 等待前端 ELK 自动排版
        self.assertEqual(reloaded["nodes"][0]["x"], 100)
        self.assertTrue(reloaded["nodes"][0]["flip_x"])
        self.assertNotIn("x", reloaded["nodes"][1])
        raw_layout2 = yaml.safe_load(layout_path.read_text(encoding="utf-8"))
        self.assertNotIn("n2", raw_layout2["nodes"])
        self.assertEqual(raw_layout2["viewport"]["zoom"], 1.2)

    def test_legacy_inline_migration_rename_and_delete(self) -> None:
        # 写入一份旧版内联坐标的 YAML（无 .layout.yaml）
        legacy_path = flow_store._flow_path("legacy_flow", "p1", root_dir=self.root)
        legacy_path.parent.mkdir(parents=True, exist_ok=True)
        legacy_path.write_text(
            yaml.safe_dump(
                {
                    "id": "legacy_flow",
                    "nodes": [{"id": "n1", "action": "control.set_var", "params": {"name": "k", "value": "v"}, "x": 222, "y": 333}],
                    "edges": [],
                },
                allow_unicode=True,
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        loaded = flow_store.load_flow("legacy_flow", project_id="p1", root_dir=self.root)
        self.assertEqual(loaded["nodes"][0]["x"], 222)

        # 通过重命名接口迁移，验证旧 .yaml 与旧 .layout.yaml 均被清理，新 .layout.yaml 保留坐标
        flow_store.save_flow(loaded, project_id="p1", root_dir=self.root)
        old_lp = flow_store._layout_path("legacy_flow", "p1", root_dir=self.root)
        self.assertTrue(old_lp.is_file())

        client = TestClient(ui_server.app)
        resp = client.post(
            "/api/projects/p1/rename",
            json={"kind": "flow", "old_id": "legacy_flow", "new_id": "renamed_flow"},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(old_lp.exists())
        new_lp = flow_store._layout_path("renamed_flow", "p1", root_dir=self.root)
        self.assertTrue(new_lp.is_file())
        renamed = flow_store.load_flow("renamed_flow", project_id="p1", root_dir=self.root)
        self.assertEqual(renamed["nodes"][0]["x"], 222)

        # 删除流程同步删除 .layout.yaml
        self.assertTrue(flow_store.delete_flow("renamed_flow", project_id="p1"))
        self.assertFalse(new_lp.exists())


if __name__ == "__main__":
    unittest.main()
