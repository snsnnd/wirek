# -*- coding: utf-8 -*-
"""业务逻辑插件（logic）与 ctx.call / ctx.ops 总线单元测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Literal

from wirek.core import (
    GenericEngine,
    PluginRegistry,
    ResourcePlugin,
    RunContext,
    StepPlugin,
    StepResult,
    get_default_registry,
)
from wirek.plugins.logic import LogicScriptStep, load_project_scripts
from wirek.sdk import action, port
from wirek.sdk.action import infer_params_schema


class _EchoStep(StepPlugin):
    action = "demo.echo"
    group = "示例"
    label = "回显"
    params_schema = {
        "type": "object",
        "properties": {
            "text": {"type": "string", "title": "文本"},
            "token": {"type": "string", "title": "令牌"},
        },
        "required": ["text"],
    }

    def execute(self, ctx: RunContext, params: dict) -> StepResult:
        return StepResult(ok=True, actual=f"echo:{params['text']}", output_var=f"echo:{params['text']}")


class _RecursiveStep(StepPlugin):
    action = "demo.loop_self"

    def execute(self, ctx: RunContext, params: dict) -> StepResult:
        return ctx.call("demo.loop_self")


class _ExclusiveRes(ResourcePlugin):
    resource_type = "mock_hw"
    exclusive = True

    def __init__(self) -> None:
        self.calls: list[str] = []

    def connect(self, config: dict) -> None:
        pass

    def disconnect(self) -> None:
        pass


class _HwReadStep(StepPlugin):
    action = "hw.read"
    required_resource = "mock_hw"

    def execute(self, ctx: RunContext, params: dict) -> StepResult:
        hw = ctx.res("default")
        hw.calls.append(str(params.get("key") or "k"))
        return StepResult(ok=True, actual=42, output_var=42)


class TestLogicPluginAndBus(unittest.TestCase):
    def test_registry_discovers_logic_pack_without_errors(self) -> None:
        reg = get_default_registry()
        self.assertTrue(reg.has_step("logic.script"))
        pack_ids = [p["id"] for p in reg.catalog.list_packs()]
        self.assertIn("logic", pack_ids)
        self.assertEqual(reg.catalog.list_load_errors(), [])

    def test_ctx_call_and_ops_validation_redaction_and_depth_guard(self) -> None:
        reg = PluginRegistry()
        reg.register_step(_EchoStep())
        reg.register_step(_RecursiveStep())
        reg.register_step(_HwReadStep())
        hw = _ExclusiveRes()

        ctx = RunContext(run_id="r_bus", resources={"default": hw}, registry=reg)
        ctx._begin_sub_steps()

        # 正常关键字调用 + 点号代理调用 + 资源访问
        r1 = ctx.call("demo.echo", text="hello", token="super_secret_123")
        self.assertTrue(r1.is_ok)
        self.assertEqual(r1.actual, "echo:hello")

        r2 = ctx.ops.demo.echo(text="world")
        self.assertTrue(r2.is_ok)
        self.assertEqual(r2.actual, "echo:world")

        r3 = ctx.ops.hw.read(key="temp")
        self.assertTrue(r3.is_ok)
        self.assertEqual(r3.actual, 42)
        self.assertEqual(hw.calls, ["temp"])

        # Schema 参数校验失败应 Fail-Closed
        r_bad = ctx.ops.demo.echo(text=12345)
        self.assertFalse(r_bad.is_ok)
        self.assertIn("类型错误", r_bad.error)

        # 递归调用深度保护
        r_rec = ctx.call("demo.loop_self")
        self.assertFalse(r_rec.is_ok)
        self.assertIn("递归调用深度超过上限", r_rec.error)

        subs = ctx._end_sub_steps()
        self.assertGreaterEqual(len(subs), 4)
        # token 敏感参数已在 sub_steps 中自动脱敏
        self.assertEqual(subs[0]["params"]["token"], "***")

    def test_logic_script_return_port_routing_fail_and_error_line(self) -> None:
        reg = PluginRegistry()
        reg.register_step(LogicScriptStep())
        reg.register_step(_EchoStep())
        eng = GenericEngine(reg)

        # 1. 行内脚本调用 ctx.ops 并通过 port() 路由到指定分支
        plan = {
            "id": "p_logic_branch",
            "nodes": [
                {
                    "id": "decide",
                    "action": "logic.script",
                    "params": {
                        "code": """
                            r = ctx.ops.demo.echo(text="fast")
                            if not r.is_ok:
                                fail("echo failed")
                            speed = 135
                            if speed > 120:
                                return port("slow_down", {"speed": speed, "echo": r.actual})
                            return {"speed": speed}
                        """
                    },
                    "save_as": "decision",
                },
                {
                    "id": "brake",
                    "action": "demo.echo",
                    "params": {"text": "braking_{{decision.speed}}"},
                    "save_as": "brake_res",
                },
                {
                    "id": "cruise",
                    "action": "demo.echo",
                    "params": {"text": "cruising"},
                    "save_as": "cruise_res",
                },
            ],
            "edges": [
                {"from": "decide", "port": "slow_down", "to": "brake"},
                {"from": "decide", "port": "out", "to": "cruise"},
            ],
        }
        res = eng.run(plan)
        self.assertTrue(res["summary"]["ok"])
        executed_ids = [s["node_id"] for s in res["steps"]]
        self.assertIn("brake", executed_ids)
        self.assertNotIn("cruise", executed_ids)
        # 子步骤轨迹已自动记录在 decide 节点
        self.assertEqual(res["steps"][0]["node_id"], "decide")

        # 2. 主动 fail() 与精确行号报错
        res_fail = eng.run({
            "id": "p_fail",
            "steps": [{"id": "s1", "action": "logic.script", "params": {"code": "fail('温度超限')"}}],
        })
        self.assertFalse(res_fail["summary"]["ok"])
        self.assertIn("温度超限", res_fail["steps"][0]["error"])

        res_err = eng.run({
            "id": "p_err",
            "steps": [{"id": "s1", "action": "logic.script", "params": {"code": "x = 1\ny = x / 0\nreturn y"}}],
        })
        self.assertFalse(res_err["summary"]["ok"])
        self.assertIn("第 2 行", res_err["steps"][0]["error"])
        self.assertIn("y = x / 0", res_err["steps"][0]["error"])

    def test_action_decorator_schema_inference_and_execution(self) -> None:
        @action("pid.tune", label="PID 调参", group="控制算法", ports=["ok", "retry"])
        def tune_pid(
            ctx: RunContext,
            kp: float = 1.2,
            rounds: int = 3,
            mode: Literal["fast", "safe"] = "safe",
            tag: str = "v1",
            extra: dict | None = None,
        ) -> dict:
            """自动调整 PID 参数"""
            r = ctx.ops.demo.echo(text=f"{mode}:{kp}")
            return port("ok", {"kp": kp, "rounds": rounds, "echo": r.actual, "tag": tag})

        schema = infer_params_schema(tune_pid)
        self.assertNotIn("ctx", schema["properties"])
        self.assertEqual(schema["properties"]["kp"]["type"], "number")
        self.assertEqual(schema["properties"]["kp"]["default"], 1.2)
        self.assertEqual(schema["properties"]["rounds"]["type"], "integer")
        self.assertEqual(schema["properties"]["mode"]["enum"], ["fast", "safe"])
        self.assertEqual(schema["properties"]["extra"]["type"], "object")
        self.assertNotIn("required", schema)

        # 直接注册进 Registry，并在引擎与另一个脚本中互调
        reg = PluginRegistry()
        reg.register_step(_EchoStep())
        reg.register_step(LogicScriptStep())
        reg.register_step(tune_pid._wirek_step)
        eng = GenericEngine(reg)

        res = eng.run({
            "id": "p_act",
            "steps": [
                {
                    "id": "call_it",
                    "action": "logic.script",
                    "params": {
                        "code": "r = ctx.ops.pid.tune(kp=1.5, mode='fast')\nreturn r.actual"
                    },
                    "save_as": "tuned",
                }
            ],
        })
        self.assertTrue(res["summary"]["ok"])
        self.assertEqual(res["steps"][0]["actual"]["echo"], "echo:fast:1.5")

    def test_load_project_scripts_registers_decorated_actions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            sdir = Path(td) / "scripts"
            sdir.mkdir()
            (sdir / "biz_calc.py").write_text(
                "from wirek.sdk import action\n\n"
                "@action('biz.add', label='加法计算', group='业务')\n"
                "def add_nums(ctx, a: int, b: int = 10) -> int:\n"
                "    '''计算两数之和'''\n"
                "    return a + b\n",
                encoding="utf-8",
            )
            reg = PluginRegistry()
            loaded = load_project_scripts(sdir, reg)
            self.assertEqual(loaded, ["biz.add"])
            self.assertTrue(reg.has_step("biz.add"))
            step = reg.get_step("biz.add")
            self.assertEqual(step.params_schema["required"], ["a"])
            self.assertEqual(step.params_schema["properties"]["b"]["default"], 10)

            eng = GenericEngine(reg)
            res = eng.run({
                "id": "p_script_mod",
                "steps": [{"id": "s1", "action": "biz.add", "params": {"a": 7}}],
            })
            self.assertTrue(res["summary"]["ok"])
            self.assertEqual(res["steps"][0]["actual"], 17)


    def test_build_project_registry_isolation_and_error_quarantine(self) -> None:
        from wirek.workspace import build_project_registry, save_project

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            save_project(root, {"id": "proj_a", "name": "项目 A"})
            save_project(root, {"id": "proj_b", "name": "项目 B"})
            sdir_a = root / "projects" / "proj_a" / "scripts"
            self.assertTrue(sdir_a.is_dir())
            (sdir_a / "good.py").write_text(
                "from wirek.sdk import action\n\n"
                "@action('proj_a.double', label='翻倍')\n"
                "def dbl(ctx, x: int) -> int:\n"
                "    return x * 2\n",
                encoding="utf-8",
            )
            (sdir_a / "broken.py").write_text("def oops(:\n    pass\n", encoding="utf-8")

            base = PluginRegistry()
            base.discover_package("wirek.plugins")
            reg_a = build_project_registry(root, "proj_a", base_registry=base)
            reg_b = build_project_registry(root, "proj_b", base_registry=base)

            # 项目 A 加载成功且坏脚本被隔离记录，不污染 base 和项目 B
            self.assertTrue(reg_a.has_step("proj_a.double"))
            self.assertFalse(base.has_step("proj_a.double"))
            self.assertFalse(reg_b.has_step("proj_a.double"))
            self.assertIs(reg_b, base)
            errs = reg_a.catalog.list_load_errors()
            self.assertTrue(any("project_script:broken.py" in e["source"] for e in errs))

    def test_ui_cli_and_mcp_auto_load_project_scripts(self) -> None:
        import io
        import json
        from contextlib import redirect_stdout
        from unittest import mock

        from fastapi.testclient import TestClient

        from wirek import cli, ui_server
        from wirek.workspace import flow_store
        from wirek.workspace import save_project
        from wirek.adapters.mcp_server import WirekMCPServer

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            save_project(root, {"id": "alpha", "name": "Alpha", "enabled_plugins": ["control", "logic", "reporters"]})
            save_project(root, {"id": "beta", "name": "Beta", "enabled_plugins": ["control", "logic", "reporters"]})
            (root / "projects" / "alpha" / "scripts" / "calc.py").write_text(
                "from wirek.sdk import action\n\n"
                "@action('alpha.mul', label='乘法')\n"
                "def mul(ctx, a: int, b: int = 3) -> int:\n"
                "    return a * b\n",
                encoding="utf-8",
            )
            plan = {
                "id": "fl_mul",
                "name": "乘法流程",
                "project_id": "alpha",
                "steps": [{"id": "s1", "action": "alpha.mul", "params": {"a": 6, "b": 7}}],
            }
            flow_file = root / "projects" / "alpha" / "flows" / "fl_mul.yaml"
            flow_file.write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")

            # 1) UI Server: /api/flow/meta、/api/plans/validate、/api/plans/run、/api/flow/run
            with (
                mock.patch.object(ui_server, "_root", return_value=root),
                mock.patch.object(flow_store, "ROOT_DIR", root),
            ):
                client = TestClient(ui_server.app)

                meta_a = client.get("/api/flow/meta", params={"project_id": "alpha"}).json()
                actions_a = {a["action"]: a for a in meta_a["atoms"]}
                self.assertIn("alpha.mul", actions_a)
                self.assertTrue(actions_a["alpha.mul"]["enabled"])
                self.assertEqual(actions_a["alpha.mul"]["pack_id"], "project_scripts")

                meta_b = client.get("/api/flow/meta", params={"project_id": "beta"}).json()
                actions_b = {a["action"] for a in meta_b["atoms"]}
                self.assertNotIn("alpha.mul", actions_b)

                val_resp = client.post(
                    "/api/plans/validate",
                    json={"plan": plan, "project_id": "alpha"},
                ).json()
                self.assertTrue(val_resp["ok"])
                self.assertEqual(val_resp["disabled_packs"], [])

                run_resp = client.post(
                    "/api/plans/run",
                    json={"plan": plan, "project_id": "alpha"},
                ).json()
                self.assertTrue(run_resp["summary"]["ok"])
                self.assertEqual(run_resp["steps"][0]["actual"], 42)

                fl_resp = client.post(
                    "/api/flow/run",
                    json={"flow_id": "fl_mul", "project_id": "alpha"},
                ).json()
                self.assertTrue(fl_resp["summary"]["ok"])
                self.assertEqual(fl_resp["steps"][0]["actual"], 42)

            # 2) CLI: plugin list --project & flow run
            with (
                mock.patch.object(cli, "ROOT_DIR", root),
                mock.patch.object(flow_store, "ROOT_DIR", root),
            ):
                buf_list = io.StringIO()
                with (
                    mock.patch("sys.argv", ["wirek", "plugin", "list", "--project", "alpha", "--json"]),
                    redirect_stdout(buf_list),
                ):
                    with self.assertRaises(SystemExit) as cm_list:
                        cli.main()
                self.assertEqual(cm_list.exception.code, 0)
                list_out = json.loads(buf_list.getvalue())
                self.assertIn("alpha.mul", {s["action"] for s in list_out["steps"]})

                buf_run = io.StringIO()
                with (
                    mock.patch("sys.argv", ["wirek", "flow", "run", "fl_mul", "--project", "alpha", "--json"]),
                    redirect_stdout(buf_run),
                ):
                    with self.assertRaises(SystemExit) as cm_run:
                        cli.main()
                self.assertEqual(cm_run.exception.code, 0)
                run_out = json.loads(buf_run.getvalue())
                self.assertTrue(run_out["summary"]["ok"])

            # 3) MCP Server: list_plugins / validate_plan / run_plan
            mcp = WirekMCPServer(root_dir=root)
            mcp_plg = mcp.call_tool("list_plugins", {"project_id": "alpha"})
            self.assertIn("alpha.mul", {s["action"] for s in mcp_plg["steps"]})
            mcp_val = mcp.call_tool("validate_plan", {"plan": plan})
            self.assertTrue(mcp_val["ok"])
            mcp_run = mcp.call_tool("run_plan", {"plan": plan, "project_id": "alpha"})
            self.assertTrue(mcp_run["summary"]["ok"])

    def test_ui_project_scripts_crud_and_hot_reload(self) -> None:
        from unittest import mock

        from fastapi.testclient import TestClient

        from wirek import ui_server
        from wirek.workspace import flow_store
        from wirek.workspace import save_project

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            save_project(root, {"id": "demo", "name": "Demo"})
            with (
                mock.patch.object(ui_server, "_root", return_value=root),
                mock.patch.object(flow_store, "ROOT_DIR", root),
            ):
                client = TestClient(ui_server.app)

                # 初始列表为空
                r0 = client.get("/api/projects/demo/scripts")
                self.assertEqual(r0.status_code, 200)
                self.assertEqual(r0.json(), [])

                # 语法错误被 400 拦截
                r_bad = client.put(
                    "/api/projects/demo/scripts/my_ops",
                    json={"content": "def broken(:\n    pass\n"},
                )
                self.assertEqual(r_bad.status_code, 400)
                self.assertIn("SyntaxError", r_bad.json()["detail"])

                # 非法文件名拦截
                r_inv = client.put(
                    "/api/projects/demo/scripts/-bad",
                    json={"content": "x = 1\n"},
                )
                self.assertEqual(r_inv.status_code, 400)

                # 保存合法脚本并返回自动推导的 actions_meta
                code_v1 = (
                    "from wirek.sdk import action\n\n"
                    "@action('demo.square', label='求平方')\n"
                    "def sq(ctx, n: int) -> int:\n"
                    "    return n * n\n"
                )
                r_save = client.put("/api/projects/demo/scripts/my_ops", json={"content": code_v1})
                self.assertEqual(r_save.status_code, 200)
                saved = r_save.json()
                self.assertEqual(saved["name"], "my_ops")
                self.assertTrue(saved["autoload"])
                self.assertEqual(saved["actions"], ["demo.square"])
                self.assertEqual(saved["load_errors"], [])
                self.assertEqual(len(saved["actions_meta"]), 1)
                self.assertEqual(saved["actions_meta"][0]["params_schema"]["required"], ["n"])

                # 列表与详情读取
                lst = client.get("/api/projects/demo/scripts").json()
                self.assertEqual([x["name"] for x in lst], ["my_ops"])
                detail = client.get("/api/projects/demo/scripts/my_ops.py").json()
                self.assertEqual(detail["content"], code_v1)

                # 立即运行计划验证热加载生效
                plan = {
                    "id": "p_sq",
                    "project_id": "demo",
                    "steps": [{"id": "s1", "action": "demo.square", "params": {"n": 5}}],
                }
                res1 = client.post("/api/plans/run", json={"plan": plan, "project_id": "demo"}).json()
                self.assertEqual(res1["steps"][0]["actual"], 25)

                # 在线修改脚本后无需重启即刻生效
                code_v2 = code_v1.replace("return n * n", "return n * n + 1")
                self.assertEqual(
                    client.put("/api/projects/demo/scripts/my_ops", json={"content": code_v2}).status_code,
                    200,
                )
                res2 = client.post("/api/plans/run", json={"plan": plan, "project_id": "demo"}).json()
                self.assertEqual(res2["steps"][0]["actual"], 26)

                # 下划线开头模块标记 autoload=False
                r_helper = client.put("/api/projects/demo/scripts/_helper", json={"content": "K = 1\n"})
                self.assertEqual(r_helper.status_code, 200)
                self.assertFalse(r_helper.json()["autoload"])

                # 删除脚本
                r_del = client.delete("/api/projects/demo/scripts/my_ops")
                self.assertEqual(r_del.status_code, 200)
                self.assertEqual(client.get("/api/projects/demo/scripts/my_ops").status_code, 404)

if __name__ == "__main__":
    unittest.main()
