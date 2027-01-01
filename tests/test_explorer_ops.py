# -*- coding: utf-8 -*-
"""资源管理器文件夹删除与 Flow 子流程引用同步测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import yaml

from wirek.workspace import flow_store
from wirek.workspace.projects import (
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

    def test_flow_name_equals_file_id_and_rename_updates_references_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            save_project(root, {"id": "demo", "name": "Demo"})
            child = flow_store.save_flow(
                {"id": "child", "name": "Child Display", "nodes": [], "edges": []},
                project_id="demo", root_dir=root,
            )
            # 流程显示名称统一等于文件名 / 流程 ID
            self.assertEqual(child["name"], "child")
            self.assertEqual(flow_store.load_flow("child", project_id="demo", root_dir=root)["name"], "child")

            flow_store.save_flow(
                {
                    "id": "parent",
                    "name": "Parent",
                    "nodes": [
                        {
                            "id": "call_default",
                            "action": "control.call_flow",
                            "label": "child",
                            "params": {"flow_id": "child"},
                        },
                        {
                            "id": "call_custom",
                            "action": "control.call_flow",
                            "label": "本地自定义标题",
                            "params": {"flow_id": "child"},
                        },
                    ],
                    "edges": [],
                },
                project_id="demo", root_dir=root,
            )
            parent_path = root / "projects" / "demo" / "flows" / "parent.yaml"
            flow_store.propagate_flow_references(
                "demo", "child", "child_v2", "child", "child_v2", root_dir=root
            )
            parent2 = yaml.safe_load(parent_path.read_text(encoding="utf-8"))
            # 引用 flow_id 同步更新；默认标题更新；用户自定义本地标题保留
            self.assertEqual(parent2["nodes"][0]["params"]["flow_id"], "child_v2")
            self.assertEqual(parent2["nodes"][0]["label"], "child_v2")
            self.assertEqual(parent2["nodes"][1]["params"]["flow_id"], "child_v2")
            self.assertEqual(parent2["nodes"][1]["label"], "本地自定义标题")


if __name__ == "__main__":
    unittest.main()
