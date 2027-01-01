# -*- coding: utf-8 -*-
"""内置 data 插件包（data.load_file / data.write_file / data.filter_rows）单元测试。"""
from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path

from wirek.core.engine import GenericEngine
from wirek.core.registry import PluginRegistry, get_default_registry


class TestDataPlugin(unittest.TestCase):
    def test_pack_registered(self) -> None:
        reg = get_default_registry()
        pack_ids = {p["id"] for p in reg.catalog.list_packs()}
        self.assertIn("data", pack_ids)
        for act in ("data.load_file", "data.write_file", "data.filter_rows"):
            self.assertTrue(reg.has_step(act), f"missing {act}")

    def test_csv_load_filter_pluck_and_write_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            csv_path = tmp_dir / "params.csv"
            with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
                w = csv.DictWriter(f, fieldnames=["name", "category", "visible", "default"])
                w.writeheader()
                w.writerow({"name": "ExposureTime", "category": "camera", "visible": "true", "default": "1000"})
                w.writerow({"name": "Gain", "category": "camera", "visible": "true", "default": "1.5"})
                w.writerow({"name": "DebugFlag", "category": "internal", "visible": "false", "default": "0"})

            out_csv = tmp_dir / "out" / "visible_params.csv"
            out_json = tmp_dir / "out" / "names.json"

            reg = get_default_registry()
            engine = GenericEngine(reg)
            plan = {
                "id": "data_pipeline",
                "name": "Data Pipeline",
                "nodes": [
                    {
                        "id": "load",
                        "action": "data.load_file",
                        "params": {"path": str(csv_path)},
                        "save_as": "all_rows",
                    },
                    {
                        "id": "filt",
                        "action": "data.filter_rows",
                        "params": {
                            "rows": "{{all_rows}}",
                            "column": "visible",
                            "op": "eq",
                            "value": "true",
                            "select_columns": ["name", "default"],
                        },
                        "save_as": "visible_rows",
                    },
                    {
                        "id": "pluck",
                        "action": "data.filter_rows",
                        "params": {
                            "rows": "{{visible_rows}}",
                            "pluck_column": "name",
                        },
                        "save_as": "param_names",
                    },
                    {
                        "id": "save_csv",
                        "action": "data.write_file",
                        "params": {"path": str(out_csv), "data": "{{visible_rows}}"},
                    },
                    {
                        "id": "save_json",
                        "action": "data.write_file",
                        "params": {"path": str(out_json), "data": "{{param_names}}"},
                    },
                ],
                "edges": [
                    {"from": "load", "to": "filt", "port": "out"},
                    {"from": "filt", "to": "pluck", "port": "out"},
                    {"from": "pluck", "to": "save_csv", "port": "out"},
                    {"from": "save_csv", "to": "save_json", "port": "out"},
                ],
            }
            res = engine.run(plan)
            self.assertTrue(res["summary"]["ok"], res)
            by_id = {s.get("node_id") or s.get("step_id") or s.get("id"): s for s in res["steps"]}
            self.assertEqual(len(by_id["load"]["actual"]), 3)
            self.assertEqual(by_id["pluck"]["actual"], ["ExposureTime", "Gain"])

            self.assertTrue(out_csv.is_file())
            self.assertTrue(out_json.is_file())
            self.assertEqual(json.loads(out_json.read_text(encoding="utf-8")), ["ExposureTime", "Gain"])

            with out_csv.open("r", encoding="utf-8-sig", newline="") as f:
                written = list(csv.DictReader(f))
            self.assertEqual(len(written), 2)
            self.assertEqual(written[0]["name"], "ExposureTime")


if __name__ == "__main__":
    unittest.main()
