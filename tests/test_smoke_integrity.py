# -*- coding: utf-8 -*-
"""重构防断链门禁：
1. AST 扫描 wirek/ 全包，禁止出现断链的相对导入或 wirek.* 绝对导入；
2. 核心 API 路由 TestClient 冒烟（覆盖 /api/projects、/api/runs、/api/triggers、/api/plugins、Harness 会话与参数校验）；
3. control.call_flow 端到端用例（params.vars 覆盖 + 字符串模板插值 + 退出恢复父级变量）。
"""

from __future__ import annotations

import ast
import importlib.util
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from wirek.core import GenericEngine, get_default_registry
from wirek.ui_server import app


class TestSmokeIntegrity(unittest.TestCase):
    def test_no_broken_internal_imports_in_wirek(self) -> None:
        root = Path(__file__).resolve().parent.parent / "wirek"
        broken: list[str] = []
        for py in sorted(root.rglob("*.py")):
            rel = py.relative_to(root.parent).with_suffix("")
            pkg_parts = list(rel.parts[:-1])
            src = py.read_text(encoding="utf-8", errors="replace")
            tree = ast.parse(src, filename=str(py))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom):
                    continue
                if node.level > 0:
                    up = node.level - 1
                    base = pkg_parts[: len(pkg_parts) - up] if up <= len(pkg_parts) else []
                    mod_parts = node.module.split(".") if node.module else []
                    target = ".".join(base + mod_parts)
                elif node.module and node.module.startswith("wirek."):
                    target = node.module
                else:
                    continue
                if not target:
                    continue
                try:
                    spec = importlib.util.find_spec(target)
                except Exception:
                    spec = None
                if spec is None:
                    broken.append(f"{py.relative_to(root.parent)}:{node.lineno} -> missing {target}")
        self.assertEqual(broken, [], f"发现断链内部导入:\n" + "\n".join(broken))

    def test_core_api_routes_smoke(self) -> None:
        client = TestClient(app)

        r_proj = client.get("/api/projects")
        self.assertEqual(r_proj.status_code, 200, r_proj.text)

        r_tree = client.get("/api/projects/default/tree")
        self.assertEqual(r_tree.status_code, 200, r_tree.text)

        r_runs = client.get("/api/runs", params={"project_id": "default"})
        self.assertEqual(r_runs.status_code, 200, r_runs.text)
        runs = r_runs.json()
        self.assertIsInstance(runs, list)
        if runs:
            rid = runs[0]["run_id"]
            r_detail = client.get(f"/api/runs/{rid}", params={"project_id": "default"})
            self.assertEqual(r_detail.status_code, 200, r_detail.text)
            self.assertIn("steps", r_detail.json())

        r_sess = client.get("/api/projects/default/harness/sessions")
        self.assertEqual(r_sess.status_code, 200, r_sess.text)
        sessions = r_sess.json()
        if sessions:
            sid = sessions[0]["session_id"]
            r_sdet = client.get(f"/api/projects/default/harness/sessions/{sid}")
            self.assertEqual(r_sdet.status_code, 200, r_sdet.text)
            self.assertIn("messages", r_sdet.json())

        r_trig = client.get("/api/triggers", params={"project_id": "default"})
        self.assertEqual(r_trig.status_code, 200, r_trig.text)

        r_plug = client.get("/api/plugins", params={"project_id": "default"})
        self.assertEqual(r_plug.status_code, 200, r_plug.text)

        # 验证 data-files/preview 路由不发生 ImportError 500（缺 path 应返回 400/422）
        r_df = client.get("/api/projects/default/data-files/preview", params={"path": ""})
        self.assertIn(r_df.status_code, (400, 404, 422), r_df.text)

        # 验证 providers/models 路由挂载正常（无 key 返回 400/422 而非 404/500）
        r_mod = client.post(
            "/api/harness/providers/models",
            json={"provider": "openai_compatible", "base_url": "https://api.example.invalid/v1", "api_key": ""},
        )
        self.assertNotIn(r_mod.status_code, (404, 500), r_mod.text)

    def test_call_flow_vars_interpolation_and_restore(self) -> None:
        reg = get_default_registry(auto_discover=True)
        sub = {
            "id": "sub_child",
            "vars": {"child_sid": "", "msg": "default"},
            "nodes": [
                {
                    "id": "out",
                    "action": "control.output",
                    "params": {"value": "{{child_sid}}|{{msg}}"},
                }
            ],
            "edges": [],
        }
        eng = GenericEngine(reg, flow_loader=lambda fid: sub if fid == "sub_child" else None)
        res = eng.run(
            {
                "id": "parent_flow",
                "vars": {"session_id": "main_01", "msg": "parent_val"},
                "nodes": [
                    {
                        "id": "call",
                        "action": "control.call_flow",
                        "save_as": "call_out",
                        "params": {
                            "flow_id": "sub_child",
                            "vars": {
                                "child_sid": "{{session_id}}__critic",
                                "msg": "override_val",
                            },
                        },
                    },
                    {
                        "id": "after",
                        "action": "control.output",
                        "params": {"value": "{{msg}}||{{call_out.result}}"},
                    },
                ],
                "edges": [{"from": "call", "to": "after", "port": "out"}],
            }
        )
        self.assertTrue(res["summary"]["ok"], res)
        after_val = next(s["actual"] for s in res["steps"] if s["node_id"] == "after")
        self.assertEqual(after_val, "parent_val||main_01__critic|override_val")


if __name__ == "__main__":
    unittest.main()
