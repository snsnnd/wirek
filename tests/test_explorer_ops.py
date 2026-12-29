# -*- coding: utf-8 -*-
"""资源管理器文件夹删除与 Flow 子流程引用同步测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import yaml

from wirek import flow_store
from wirek.core.projects import (
    delete_project_script_folder,
    save_project,
    save_project_script,
)


class ExplorerOpsTests(unittest.TestCase):
    def test_delete_flow_and_script_folders(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_project(root, {"id": "demo", "name": "Demo"})
            flow_store.save_flow(
                {"id": "sub/a", "name": "A", "nodes": [], "edges": []},
                project_id="demo", root_dir=root,
            )
            flow_store.save_flow(
                {"id": "sub/nested/b", "name": "B", "nodes": [], "edges": []},
                project_id="demo", root_dir=root,
            )
            fd = root / "projects" / "demo" / "flows"
            self.assertTrue((fd / "sub" / "a.yaml").is_file())
            res = flow_store.delete_flow_folder("sub", project_id="demo", root_dir=root)
            self.assertTrue(res["ok"])
            self.assertFalse((fd / "sub").exists())

            save_project_script(root, "demo", "notes/sub/readme.md", "hello", validate_syntax=True)
            sdir = root / "projects" / "demo" / "scripts"
            self.assertTrue((sdir / "notes" / "sub" / "readme.md").is_file())
            res2 = delete_project_script_folder(root, "demo", "notes/sub")
            self.assertTrue(res2["ok"])
            self.assertFalse((sdir / "notes" / "sub").exists())

    def test_saving_display_name_updates_call_flow_node_label(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_project(root, {"id": "demo", "name": "Demo"})
            flow_store.save_flow(
                {"id": "child", "name": "Child Old", "nodes": [], "edges": []},
                project_id="demo", root_dir=root,
            )
            flow_store.save_flow(
                {
                    "id": "parent",
                    "name": "Parent",
                    "nodes": [
                        {
                            "id": "call1",
                            "action": "control.call_flow",
                            "label": "Child Old",
                            "params": {"flow_id": "child"},
                        }
                    ],
                    "edges": [],
                },
                project_id="demo", root_dir=root,
            )
            # 修改子流程显示名称 -> 父流程中自动生成的 label 同步刷新
            flow_store.save_flow(
                {
                    "id": "child",
                    "name": "Child New",
                    "nodes": [],
                    "edges": [],
                },
                project_id="demo", root_dir=root,
            )
            parent_path = root / "projects" / "demo" / "flows" / "parent.yaml"
            parent = yaml.safe_load(parent_path.read_text(encoding="utf-8"))
            call_node = parent["nodes"][0]
            self.assertEqual(call_node["params"]["flow_id"], "child")
            self.assertEqual(call_node["label"], "Child New")

            # 流程 ID 重命名时同步更新引用
            flow_store.propagate_flow_references(
                "demo", "child", "child_v2", "Child New", "Child New", root_dir=root
            )
            parent2 = yaml.safe_load(parent_path.read_text(encoding="utf-8"))
            self.assertEqual(parent2["nodes"][0]["params"]["flow_id"], "child_v2")


if __name__ == "__main__":
    unittest.main()
