# -*- coding: utf-8 -*-
"""验证输出视图、端口规格、图表类型、数据集格式与交互弹窗 5 大可扩展注册表。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from wirek import ui_server
from wirek.core import GenericEngine, PluginRegistry, StepPlugin, StepResult
from wirek.core.env_data import list_dataset_extensions, load_dataset_file, register_dataset_loader
from wirek.sdk import (
    code_view,
    kv_view,
    list_chart_types,
    list_view_types,
    ok,
    register_chart_type,
    register_view_type,
    render_view_html,
    table_view,
    validate_chart,
    validate_view,
    view,
)


class _CustomViewStep(StepPlugin):
    action = "demo.emit_views"
    group = "示例"
    label = "自定义视图输出"

    def execute(self, ctx, params):
        return ok(
            {"voltage": 3.31},
            views=[
                kv_view({"voltage": "3.31V", "status": "OK"}, title="测量摘要"),
                view("can.frames", {"frames": [{"id": "0x101", "data": "AA BB"}]}, title="CAN 帧"),
            ],
        )


class TestExtensibleRegistries(unittest.TestCase):
    def test_custom_view_type_registry_and_engine_serialization(self):
        register_view_type(
            "can.frames",
            label="CAN 帧解码",
            validator=lambda spec: [] if isinstance((spec.get("data") or {}).get("frames"), list) else ["缺少 frames 列表"],
            html_renderer=lambda spec: f"<div class='can'>{len(spec['data']['frames'])} frames</div>",
        )
        kinds = {vt["kind"] for vt in list_view_types()}
        self.assertTrue({"kv", "table", "chart", "code", "markdown", "media", "json", "agent", "can.frames"}.issubset(kinds))

        good = view("can.frames", {"frames": [{"id": "0x100"}]})
        bad = view("can.frames", {"frames": "not_a_list"})
        self.assertEqual(validate_view(good), [])
        self.assertEqual(validate_view(bad), ["缺少 frames 列表"])
        self.assertIn("1 frames", render_view_html(good))

        # 端到端通过 GenericEngine 验证 StepResult.views 序列化到 step record
        reg = PluginRegistry()
        reg.register_step(_CustomViewStep())
        eng = GenericEngine(registry=reg)
        res = eng.run({
            "name": "views_test",
            "nodes": [{"id": "n1", "action": "demo.emit_views", "params": {}}],
            "edges": [],
        })
        self.assertTrue(res["summary"]["ok"])
        rec = res["steps"][0]
        self.assertEqual(len(rec["views"]), 2)
        self.assertEqual(rec["views"][0]["kind"], "kv")
        self.assertEqual(rec["views"][1]["kind"], "can.frames")

    def test_shell_and_data_plugins_emit_standard_views(self):
        from wirek.plugins.data import DataLoadFileStep
        from wirek.plugins.shell import ShellExecStep

        reg = PluginRegistry()
        reg.register_step(ShellExecStep())
        reg.register_step(DataLoadFileStep())
        eng = GenericEngine(registry=reg)

        with tempfile.TemporaryDirectory() as td:
            csv_p = Path(td) / "sample.csv"
            csv_p.write_text("name,val\na,1\nb,2\n", encoding="utf-8")

            r_sh = eng.run({
                "name": "sh_views",
                "nodes": [{"id": "s1", "action": "shell.exec", "params": {"command": "echo hello_views"}}],
                "edges": [],
            })
            self.assertTrue(r_sh["summary"]["ok"])
            sh_views = r_sh["steps"][0].get("views") or []
            self.assertTrue(any(v["kind"] == "kv" for v in sh_views))
            self.assertTrue(any(v["kind"] == "code" for v in sh_views))
            for v in sh_views:
                self.assertEqual(validate_view(v), [])

            r_data = eng.run({
                "name": "data_views",
                "nodes": [{"id": "d1", "action": "data.load_file", "params": {"path": str(csv_p)}}],
                "edges": [],
            })
            self.assertTrue(r_data["summary"]["ok"])
            data_views = r_data["steps"][0].get("views") or []
            self.assertEqual(len(data_views), 1)
            self.assertEqual(data_views[0]["kind"], "table")
            self.assertEqual(data_views[0]["data"]["columns"], ["name", "val"])
            self.assertEqual(validate_view(data_views[0]), [])

    def test_port_spec_prompt_chart_and_dataset_registries(self):
        # 1. 自定义图表类型注册
        register_chart_type(
            "spectrum",
            lambda spec: [] if isinstance(spec.get("freqs"), list) else ["spectrum 缺少 freqs"],
        )
        self.assertIn("spectrum", list_chart_types())
        self.assertEqual(validate_chart({"type": "spectrum", "title": "FFT", "freqs": [10, 20]}), [])
        self.assertTrue(validate_chart({"type": "spectrum", "title": "FFT"}))

        # 2. 自定义数据集加载器注册
        register_dataset_loader(
            ".kvlines",
            lambda p, _: [
                {"k": line.split("=", 1)[0], "v": line.split("=", 1)[1]}
                for line in p.read_text(encoding="utf-8").splitlines()
                if "=" in line
            ],
        )
        self.assertIn(".kvlines", list_dataset_extensions())
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "demo.kvlines"
            f.write_text("baud=115200\nmode=canfd\n", encoding="utf-8")
            rows = load_dataset_file(str(f))
            self.assertEqual(rows, [{"k": "baud", "v": "115200"}, {"k": "mode", "v": "canfd"}])

        # 3. 端口规格与弹窗类型通过 /api/flow/meta 暴露
        client = TestClient(ui_server.app)
        resp = client.get("/api/flow/meta")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("port_specs", body)
        self.assertEqual(body["port_specs"]["cap"]["position"], "top")
        self.assertEqual(body["port_specs"]["cap"]["tone"], "violet")
        self.assertEqual(body["port_specs"]["hook"]["position"], "top")
        self.assertEqual(body["port_specs"]["hook"]["tone"], "amber")
        self.assertIn("view_types", body)
        self.assertIn("prompt_types", body)
        self.assertIn("chart_types", body)
        self.assertIn("dataset_extensions", body)
        self.assertTrue(any(pt["kind"] == "decision" for pt in body["prompt_types"]))


if __name__ == "__main__":
    unittest.main()
