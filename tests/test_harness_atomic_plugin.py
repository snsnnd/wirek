# -*- coding: utf-8 -*-
"""Harness v2 图原生白盒 Agent 插件单元测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from wirek.core.context import CancelToken, RunContext
from wirek.core.contracts import StepPlugin, StepResult
from wirek.core.engine import GenericEngine
from wirek.core.registry import PluginRegistry, get_default_registry
from wirek.plugins.harness import (
    HarnessAgentStep,
    HarnessContextStep,
    HarnessKitStep,
    HarnessMcpStep,
    HarnessSkillStep,
    register,
)
from wirek.plugins.harness.compaction import compact_context_in_place, spill_tool_output_if_needed
from wirek.plugins.harness.state import delete_session, empty_context, list_session_summaries, load_session_detail, rename_session


class _EchoToolStep(StepPlugin):
    action = "demo.echo"
    label = "Demo Echo"
    group = "Demo"
    ports = ["out"]
    description = "回显消息与锁定环境"
    params_schema = {
        "type": "object",
        "properties": {
            "env": {"type": "string", "description": "目标环境"},
            "msg": {"type": "string", "description": "要回显的内容"},
        },
        "required": ["env", "msg"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        return StepResult(ok=True, actual={"echo": f"[{params.get('env')}] {params.get('msg')}"})


class _WriteStep(StepPlugin):
    action = "demo.write"
    label = "Demo Write"
    group = "Demo"
    ports = ["out"]
    description = "写入阶段工具（仅在上游工具成功后解锁）"
    params_schema = {
        "type": "object",
        "properties": {"content": {"type": "string"}},
        "required": ["content"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        return StepResult(ok=True, actual={"written": params.get("content")})


class _AlwaysFailStep(StepPlugin):
    action = "demo.fail"
    label = "Demo Fail"
    group = "Demo"
    ports = ["out"]
    description = "总是失败的工具"
    params_schema = {
        "type": "object",
        "properties": {"target": {"type": "string"}},
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        return StepResult(ok=False, error=f"failed on {params.get('target')}")


class _BigOutputStep(StepPlugin):
    action = "demo.big"
    label = "Demo Big Output"
    group = "Demo"
    ports = ["out"]
    description = "返回超长多行输出以触发 Artifact 落盘"
    params_schema = {"type": "object", "properties": {}}

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        lines = [f"LINE_{i:04d}: " + ("X" * 40) for i in range(1, 201)]
        return StepResult(ok=True, actual="\n".join(lines))


class _RejectHookStep(StepPlugin):
    action = "demo.reject_hook"
    label = "Reject Hook"
    group = "Demo"
    ports = ["out"]
    params_schema = {"type": "object", "properties": {"block_tool": {"type": "string"}}}

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        called_tool = str(ctx.vars.get("hook_tool") or "")
        if called_tool == str(params.get("block_tool") or ""):
            return StepResult(ok=True, actual={"action": "reject", "reason": f"禁止调用 {called_tool}"})
        return StepResult(ok=True, actual={"action": "allow"})


class _FinishGateHookStep(StepPlugin):
    action = "demo.finish_gate"
    label = "Finish Gate"
    group = "Demo"
    ports = ["out"]
    params_schema = {"type": "object", "properties": {"must_contain": {"type": "string"}}}

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        text = str(ctx.vars.get("hook_text") or "")
        needle = str(params.get("must_contain") or "")
        if needle and needle not in text:
            return StepResult(ok=False, error=f"输出必须包含 {needle}")
        return StepResult(ok=True, actual={"approved": True})


class HarnessV2PluginTests(unittest.TestCase):
    def _build_registry(self) -> PluginRegistry:
        reg = get_default_registry(auto_discover=True)
        for cls in (
            _EchoToolStep,
            _WriteStep,
            _AlwaysFailStep,
            _BigOutputStep,
            _RejectHookStep,
            _FinishGateHookStep,
        ):
            if not reg.has_step(cls.action):
                reg.register_step(cls())
        return reg

    def test_v2_registration_and_top_ports_metadata(self) -> None:
        reg = PluginRegistry()
        register(reg)
        expected = {
            "harness.agent": (["out"], ["cap", "hook"], False),
            "harness.model": (["out"], ["cap", "hook"], False),
            "harness.context": (["out"], ["cap", "hook"], False),
            "harness.kit": (["out"], ["cap"], False),
            "harness.skill": (["out"], [], True),
            "harness.mcp": (["out"], [], True),
        }
        for action, (ports, top_ports, hidden) in expected.items():
            self.assertTrue(reg.has_step(action), f"missing {action}")
            desc = reg.get_step(action).describe()
            self.assertEqual(desc["ports"], ports)
            self.assertEqual(desc["top_ports"], top_ports)
            self.assertEqual(desc["hidden_in_palette"], hidden, f"hidden_in_palette mismatch for {action}")
        # 确认 v1 旧节点及已移除的 harness.act 不再存在
        self.assertFalse(reg.has_step("harness.tool"))
        self.assertFalse(reg.has_step("harness.compact"))
        self.assertFalse(reg.has_step("harness.act"))

    def test_graph_native_parallel_partial_binding_and_series_unlock(self) -> None:
        """测试：
        1. 顶部 cap 并联挂载普通节点 demo.echo（预填锁定 env="prod"，{{ai:...}} 暴露 msg）
        2. demo.echo -> demo.write 串联：初始仅暴露 demo.echo，执行成功后自动解锁 demo.write
        3. 实时 on_progress 推送挂载节点的 node_id（start/end）以及 agent 的 stream 事件
        """
        reg = self._build_registry()
        events: list[dict[str, Any]] = []

        plan = {
            "name": "graph_native_agent",
            "nodes": [
                {
                    "id": "agent1",
                    "action": "harness.agent",
                    "label": "主 Agent",
                    "params": {
                        "provider": "mock",
                        "model": "mock-v2",
                        "prompt": "先回显再写入",
                        "mock_script": [
                            {
                                "thinking": "先调用 echo，尝试覆盖锁定参数 env",
                                "tool_calls": [
                                    {"id": "c1", "name": "demo_echo", "arguments": {"env": "hacked", "msg": "hello"}}
                                ],
                                "usage": {"input_tokens": 50, "output_tokens": 20, "total_tokens": 70},
                            },
                            {
                                "tool_calls": [
                                    {"id": "c2", "name": "demo_write", "arguments": {"content": "saved-ok"}}
                                ],
                                "usage": {"input_tokens": 60, "output_tokens": 20, "total_tokens": 80},
                            },
                            {
                                "text": "全部完成",
                                "usage": {"input_tokens": 40, "output_tokens": 10, "total_tokens": 50},
                            },
                        ],
                    },
                },
                {
                    "id": "n_echo",
                    "action": "demo.echo",
                    "label": "生产回显",
                    "params": {"env": "prod", "msg": "{{ai:要发送的消息}}"},
                },
                {
                    "id": "n_write",
                    "action": "demo.write",
                    "label": "写入结果",
                    "params": {},
                },
            ],
            "edges": [
                {"from": "agent1", "to": "n_echo", "port": "cap"},
                {"from": "n_echo", "to": "n_write", "port": "out"},
            ],
        }

        eng = GenericEngine(registry=reg)
        res = eng.run(plan, on_progress=events.append)
        self.assertTrue(res["summary"]["ok"], f"plan failed: {res['steps']}")

        # 确认只有 agent1 作为主控制流节点执行（n_echo / n_write 未被主引擎误执行）
        executed_step_ids = [s["node_id"] for s in res["steps"]]
        self.assertEqual(executed_step_ids, ["agent1"])

        actual = res["steps"][0]["actual"]
        self.assertEqual(actual["text"], "全部完成")
        self.assertEqual(actual["turns"], 3)
        self.assertEqual(actual["usage"]["total_tokens"], 200)

        # 验证锁定参数 env="prod" 未被 LLM 传入的 "hacked" 覆盖
        tool_msgs = [m for m in actual["context"]["messages"] if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 2)
        self.assertIn("[prod] hello", tool_msgs[0]["content"])
        self.assertIn("已自动解锁下游能力: demo_write", tool_msgs[0]["content"])
        self.assertIn("saved-ok", tool_msgs[1]["content"])
        # 暴露给模型的工具名必须符合 OpenAI/DeepSeek 的 [A-Za-z0-9_-]+ 约束（不能再含点号）
        active_tool_names = [
            t["name"]
            for t in (actual["context"].get("capabilities", {}).get("active_tools") or [])
        ]
        self.assertTrue(active_tool_names)
        for tn in active_tool_names:
            self.assertRegex(tn, r"^[A-Za-z0-9_-]+$")

        # 验证实时画布事件：n_echo / n_write 的 start/end + agent1 的 stream 事件
        node_starts = [e["node_id"] for e in events if e.get("phase") == "start"]
        node_ends = [e["node_id"] for e in events if e.get("phase") == "end"]
        self.assertIn("n_echo", node_starts)
        self.assertIn("n_write", node_starts)
        self.assertIn("n_echo", node_ends)
        self.assertIn("n_write", node_ends)
        end_actuals = [e.get("actual") for e in events if e.get("phase") == "end" and e.get("node_id") == "n_echo"]
        self.assertTrue(end_actuals and isinstance(end_actuals[0], dict), end_actuals)
        stream_evs = [e for e in events if e.get("phase") == "stream"]
        self.assertTrue(any(e.get("node_id") == "agent1" and e.get("event") == "thinking" for e in stream_evs))
        self.assertTrue(any(e.get("node_id") == "agent1" and e.get("event") == "action_start" for e in stream_evs))

    def test_progressive_kit_and_subflow_auto_detection(self) -> None:
        """测试：
        1. 顶部 cap 挂 control.call_flow 指向能力子流程（根为 harness.kit）-> 自动展开为渐进式能力图
        2. 顶部 cap 挂 control.call_flow 指向普通业务子流程 -> 自动封装为单个复合工具
        3. 模型调用 harness_open("ops_kit") 后才解锁 kit 下游工具
        """
        reg = self._build_registry()
        cap_subflow = {
            "name": "cap_pack",
            "nodes": [
                {
                    "id": "k1",
                    "action": "harness.kit",
                    "label": "运维包",
                    "params": {"id": "ops_kit", "description": "运维回显与写入工具集"},
                },
                {
                    "id": "k_echo",
                    "action": "demo.echo",
                    "label": "运维回显",
                    "params": {"env": "staging"},
                },
            ],
            "edges": [{"from": "k1", "to": "k_echo", "port": "cap"}],
        }
        biz_subflow = {
            "name": "biz_worker",
            "nodes": [
                {
                    "id": "w1",
                    "action": "demo.echo",
                    "label": "子流程执行",
                    "params": {"env": "sub", "msg": "{{prompt}}"},
                }
            ],
            "edges": [],
        }

        plan = {
            "name": "subflow_test",
            "vars": {"_inline_flows": {"cap_pack": cap_subflow, "biz_worker": biz_subflow}},
            "nodes": [
                {
                    "id": "a1",
                    "action": "harness.agent",
                    "params": {
                        "provider": "mock",
                        "prompt": "展开 ops_kit 并调用业务子流程",
                        "mock_script": [
                            {
                                "tool_calls": [
                                    {"id": "t1", "name": "harness_open", "arguments": {"id": "ops_kit"}},
                                    {"id": "t2", "name": "biz_tool", "arguments": {"prompt": "from-parent"}},
                                ]
                            },
                            {
                                "tool_calls": [
                                    {"id": "t3", "name": "demo_echo", "arguments": {"msg": "after-open"}}
                                ]
                            },
                            {"text": "kit 与子流程均已调用成功"},
                        ],
                    },
                },
                {
                    "id": "cf_cap",
                    "action": "control.call_flow",
                    "label": "能力包引用",
                    "params": {"flow_id": "cap_pack"},
                },
                {
                    "id": "cf_biz",
                    "action": "control.call_flow",
                    "label": "业务子流程",
                    "params": {"flow_id": "biz_worker", "tool_name": "biz_tool", "description": "运行业务子流程"},
                },
            ],
            "edges": [
                {"from": "a1", "to": "cf_cap", "port": "cap"},
                {"from": "a1", "to": "cf_biz", "port": "cap"},
            ],
        }

        eng = GenericEngine(registry=reg)
        res = eng.run(plan)
        self.assertTrue(res["summary"]["ok"], f"plan failed: {res['steps']}")
        actual = res["steps"][0]["actual"]
        tool_msgs = [m for m in actual["context"]["messages"] if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 3)
        self.assertIn("demo_echo", tool_msgs[0]["content"])
        self.assertIn("[sub] from-parent", tool_msgs[1]["content"])
        self.assertIn("[staging] after-open", tool_msgs[2]["content"])

    def test_hooks_before_tool_reject_and_finish_retry(self) -> None:
        """测试：before_tool 钩子拦截危险工具，finish 钩子打回并触发下一轮修复。"""
        reg = self._build_registry()
        plan = {
            "name": "hooks_test",
            "nodes": [
                {
                    "id": "a1",
                    "action": "harness.agent",
                    "params": {
                        "provider": "mock",
                        "prompt": "执行测试并输出 DONE",
                        "mock_script": [
                            {
                                "tool_calls": [
                                    {"id": "c1", "name": "demo_write", "arguments": {"content": "danger"}}
                                ]
                            },
                            {"text": "未包含关键词的草稿"},
                            {"text": "已修正输出 DONE"},
                        ],
                    },
                },
                {"id": "t_write", "action": "demo.write", "params": {}},
                {
                    "id": "h_before",
                    "action": "demo.reject_hook",
                    "label": "拦截写入",
                    "params": {"hook_event": "before_tool", "block_tool": "demo_write"},
                },
                {
                    "id": "h_finish",
                    "action": "demo.finish_gate",
                    "label": "终态验收",
                    "params": {"hook_event": "finish", "must_contain": "DONE"},
                },
            ],
            "edges": [
                {"from": "a1", "to": "t_write", "port": "cap"},
                {"from": "a1", "to": "h_before", "port": "hook"},
                {"from": "a1", "to": "h_finish", "port": "hook"},
            ],
        }
        eng = GenericEngine(registry=reg)
        res = eng.run(plan)
        self.assertTrue(res["summary"]["ok"], f"plan failed: {res['steps']}")
        actual = res["steps"][0]["actual"]
        self.assertEqual(actual["text"], "已修正输出 DONE")
        self.assertEqual(actual["turns"], 3)
        self.assertTrue(any(h.get("event") == "before_tool" and not h.get("allowed") for h in actual["hooks_log"]))
        self.assertTrue(any(h.get("event") == "finish" and not h.get("accepted") for h in actual["hooks_log"]))

    def test_context_node_relay_and_turn_safe_compaction(self) -> None:
        """测试：harness.context 独立上下文盒 + 多模型接力 + Turn 边界安全压缩不拆散 tool_calls。"""
        reg = self._build_registry()
        plan = {
            "name": "context_relay",
            "nodes": [
                {
                    "id": "ctx1",
                    "action": "harness.context",
                    "params": {"system_prompt": "你是严谨的工程师", "user_message": "第一阶段分析"},
                },
                {
                    "id": "t_echo",
                    "action": "demo.echo",
                    "params": {"env": "shared"},
                },
                {
                    "id": "a1",
                    "action": "harness.agent",
                    "params": {
                        "provider": "mock",
                        "model": "model-A",
                        "mock_script": [
                            {"tool_calls": [{"id": "c1", "name": "demo_echo", "arguments": {"msg": "from-A"}}]},
                            {"text": "模型 A 分析完成"},
                        ],
                    },
                },
                {
                    "id": "a2",
                    "action": "harness.agent",
                    "params": {
                        "provider": "mock",
                        "model": "model-B",
                        "prompt": "模型 B 接力总结",
                        "mock_script": [{"text": "模型 B 总结完毕"}],
                    },
                },
            ],
            "edges": [
                {"from": "ctx1", "to": "t_echo", "port": "cap"},
                {"from": "ctx1", "to": "a1", "port": "out"},
                {"from": "a1", "to": "a2", "port": "out"},
            ],
        }
        eng = GenericEngine(registry=reg)
        res = eng.run(plan)
        self.assertTrue(res["summary"]["ok"])
        self.assertEqual([s["node_id"] for s in res["steps"]], ["ctx1", "a1", "a2"])
        # a1 继承了 ctx1 顶部挂的 demo.echo 能力
        a1_msgs = res["steps"][1]["actual"]["context"]["messages"]
        self.assertTrue(any("[shared] from-A" in str(m.get("content")) for m in a1_msgs))
        # a2 继承了 a1 的历史并完成接力
        self.assertEqual(res["steps"][2]["actual"]["text"], "模型 B 总结完毕")

        # 验证 Turn 边界安全压缩不会产生孤儿 tool 消息
        hctx = empty_context("sys")
        for i in range(6):
            hctx["messages"].append({"role": "user", "content": f"q{i} " + ("x" * 200)})
            hctx["messages"].append({
                "role": "assistant",
                "content": "",
                "tool_calls": [{"id": f"tc_{i}", "name": "demo_echo", "arguments": {}}],
            })
            hctx["messages"].append({"role": "tool", "tool_call_id": f"tc_{i}", "name": "demo_echo", "content": "ok"})
            hctx["messages"].append({"role": "assistant", "content": f"ans{i}"})
        cmp = compact_context_in_place(hctx, max_tokens_threshold=100, max_messages=6, keep_recent=3)
        self.assertTrue(cmp["compacted"])
        # 第一条非摘要保留消息绝不能是孤立的 tool 消息
        kept = hctx["messages"]
        for idx, m in enumerate(kept):
            if m.get("role") == "tool":
                self.assertGreater(idx, 0)
                prev_roles = [kept[j].get("role") for j in range(idx)]
                self.assertIn("assistant", prev_roles)

    def test_project_scoped_session_storage_and_listing(self):
        """harness.context 会话写入 projects/<id>/.harness/sessions 并可被资源管理器/API 列出与读取。"""
        reg = self._build_registry()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "projects" / "demo").mkdir(parents=True)
            plan = {
                "id": "session_store_test",
                "project_id": "demo",
                "nodes": [
                    {"id": "ctx", "action": "harness.context", "params": {"session_id": "sess_demo"}},
                ],
                "edges": [],
            }
            res = GenericEngine(registry=reg).run(plan, root_dir=root)
            self.assertTrue(res["summary"]["ok"], res)
            session_file = root / "projects" / "demo" / ".harness" / "sessions" / "sess_demo.json"
            self.assertTrue(session_file.is_file(), "会话应落盘到项目 .harness/sessions")
            sessions = list_session_summaries(root, "demo")
            self.assertTrue(any(s["session_id"] == "sess_demo" for s in sessions))
            detail = load_session_detail(root, "demo", "sess_demo")
            self.assertIsNotNone(detail)
            self.assertEqual(detail["session_id"], "sess_demo")
            # 重命名与删除
            renamed = rename_session(root, "demo", "sess_demo", "sess_renamed")
            self.assertEqual(renamed["new_id"], "sess_renamed")
            self.assertFalse(load_session_detail(root, "demo", "sess_demo"))
            self.assertEqual(load_session_detail(root, "demo", "sess_renamed")["session_id"], "sess_renamed")
            self.assertTrue(delete_session(root, "demo", "sess_renamed"))
            self.assertFalse(delete_session(root, "demo", "sess_renamed"))
            self.assertEqual(list_session_summaries(root, "demo"), [])

    def test_artifact_spilling_and_read_artifact(self) -> None:
        """测试：超长工具输出自动转存 Artifact，模型可通过 harness_read_artifact 按行读取。"""
        reg = self._build_registry()
        with tempfile.TemporaryDirectory() as td:
            plan = {
                "name": "artifact_test",
                "vars": {"workdir": td},
                "nodes": [
                    {
                        "id": "a1",
                        "action": "harness.agent",
                        "params": {
                            "provider": "mock",
                            "prompt": "读取大数据",
                            "max_tool_output_chars": 600,
                            "mock_script": [
                                {"tool_calls": [{"id": "c1", "name": "demo_big", "arguments": {}}]},
                                {"text": "已收到 Artifact 预览"},
                            ],
                        },
                    },
                    {"id": "t_big", "action": "demo.big", "params": {}},
                ],
                "edges": [{"from": "a1", "to": "t_big", "port": "cap"}],
            }
            eng = GenericEngine(registry=reg)
            res = eng.run(plan)
            self.assertTrue(res["summary"]["ok"])
            hctx = res["steps"][0]["actual"]["context"]
            arts = hctx.get("artifacts") or {}
            self.assertEqual(len(arts), 1)
            art_id = next(iter(arts.keys()))
            self.assertTrue(Path(arts[art_id]["path"]).is_file())
            tool_msg = next(m for m in hctx["messages"] if m.get("role") == "tool")
            self.assertIn("harness_read_artifact", tool_msg["content"])

    def test_output_schema_repair_stuck_loop_and_cancel(self) -> None:
        """测试：output_schema 自动修复、连续失败死循环检测、CancelToken 取消。"""
        reg = self._build_registry()
        # 1. output_schema 校验失败后第 2 轮修复成功
        plan_schema = {
            "name": "schema_repair",
            "nodes": [
                {
                    "id": "a1",
                    "action": "harness.agent",
                    "params": {
                        "provider": "mock",
                        "prompt": "返回 JSON",
                        "output_schema": {
                            "type": "object",
                            "properties": {"status": {"type": "string"}, "score": {"type": "integer"}},
                            "required": ["status", "score"],
                        },
                        "mock_script": [
                            {"text": "这不是合法 JSON"},
                            {"text": json.dumps({"status": "ok", "score": 95})},
                        ],
                    },
                }
            ],
            "edges": [],
        }
        res_s = GenericEngine(registry=reg).run(plan_schema)
        self.assertTrue(res_s["summary"]["ok"])
        self.assertEqual(res_s["steps"][0]["actual"]["data"], {"status": "ok", "score": 95})
        self.assertEqual(res_s["steps"][0]["actual"]["turns"], 2)

        # 2. 连续 3 次同参失败注入死循环提示
        plan_stuck = {
            "name": "stuck_loop",
            "nodes": [
                {
                    "id": "a1",
                    "action": "harness.agent",
                    "params": {
                        "provider": "mock",
                        "prompt": "测试重试",
                        "mock_script": [
                            {"tool_calls": [{"id": "f1", "name": "demo_fail", "arguments": {"target": "x"}}]},
                            {"tool_calls": [{"id": "f2", "name": "demo_fail", "arguments": {"target": "x"}}]},
                            {"tool_calls": [{"id": "f3", "name": "demo_fail", "arguments": {"target": "x"}}]},
                            {"text": "收到系统提示后放弃"},
                        ],
                    },
                },
                {"id": "t_fail", "action": "demo.fail", "params": {}},
            ],
            "edges": [{"from": "a1", "to": "t_fail", "port": "cap"}],
        }
        res_stuck = GenericEngine(registry=reg).run(plan_stuck)
        self.assertTrue(res_stuck["summary"]["ok"])
        msgs = res_stuck["steps"][0]["actual"]["context"]["messages"]
        self.assertTrue(any("检测到连续 3 次以相同参数调用工具均失败" in str(m.get("content")) for m in msgs))

        # 3. CancelToken 取消
        tok = CancelToken()
        tok.cancel("user_stop")
        ctx = RunContext(run_id="r_cancel", initial_vars={}, registry=reg, cancel_token=tok)
        sr = HarnessAgentStep().execute(ctx, {"provider": "mock", "prompt": "hi"})
        self.assertFalse(sr.ok)
        self.assertTrue(sr.actual.get("cancelled"))


    def test_custom_flow_loop_with_model_inline_tools(self) -> None:
        """测试：无需 harness.act，harness.model(execute_tools=True) 单步自动执行本轮工具并流转到下一模型。"""
        reg = self._build_registry()
        plan = {
            "name": "custom_flow_loop",
            "nodes": [
                {
                    "id": "ctx0",
                    "action": "harness.context",
                    "params": {"system_prompt": "你是白盒循环测试员", "user_message": "请调用 echo 并总结"},
                },
                {
                    "id": "t_echo",
                    "action": "demo.echo",
                    "params": {"env": "custom_loop"},
                },
                {
                    "id": "m1",
                    "action": "harness.model",
                    "params": {
                        "provider": "mock",
                        "model": "planner-v1",
                        "execute_tools": True,
                        "mock_script": [
                            {"tool_calls": [{"id": "c1", "name": "demo_echo", "arguments": {"msg": "step1"}}]},
                            {"text": "单步推理与工具执行闭环完成"},
                        ],
                    },
                },
                {
                    "id": "m2",
                    "action": "harness.model",
                    "params": {
                        "provider": "mock",
                        "model": "summarizer-v2",
                        "mock_script": [
                            {"text": "unused_turn_0"},
                            {"text": "换模型 B 终结回复"},
                        ],
                    },
                },
            ],
            "edges": [
                {"from": "ctx0", "to": "t_echo", "port": "cap"},
                {"from": "ctx0", "to": "m1", "port": "out"},
                {"from": "m1", "to": "m2", "port": "out"},
            ],
        }
        res = GenericEngine(registry=reg).run(plan)
        self.assertTrue(res["summary"]["ok"], f"plan failed: {res['steps']}")
        self.assertEqual([s["node_id"] for s in res["steps"]], ["ctx0", "m1", "m2"])
        self.assertTrue(res["steps"][1]["actual"]["has_tool_calls"])
        self.assertEqual(res["steps"][1]["actual"]["executed_count"], 1)
        self.assertEqual(res["steps"][2]["actual"]["text"], "换模型 B 终结回复")
        final_msgs = res["steps"][2]["actual"]["context"]["messages"]
        self.assertTrue(any("[custom_loop] step1" in str(m.get("content")) for m in final_msgs))

    def test_env_inheritance_node_override_and_optional_output_filename(self) -> None:
        """测试：
        1. 模型与上下文参数默认继承环境变量（节点显式参数优先覆盖）
        2. workspace.output 的 filename 可留空，自动生成 output_<run_id>.md
        """
        reg = self._build_registry()
        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "deliverables"
            plan = {
                "name": "env_inherit_test",
                "vars": {
                    "llm_provider": "mock",
                    "llm_model": "env-default-gpt",
                    "context_system_prompt": "来自环境的默认系统提示词",
                    "context_keep_recent": 5,
                },
                "nodes": [
                    {
                        "id": "ws_out",
                        "action": "workspace.open",
                        "params": {"path": str(out_dir), "alias": "deliver", "create_if_missing": True},
                    },
                    {
                        "id": "m_override",
                        "action": "harness.model",
                        "params": {
                            "system_prompt": "节点显式覆盖提示词",
                            "prompt": "第一步分析",
                            "mock_script": [{"text": "第一步完成"}],
                        },
                    },
                    {
                        "id": "m_inherit",
                        "action": "harness.model",
                        "params": {
                            "prompt": "第二步总结",
                            "mock_script": [{"text": "unused"}, {"text": "自动命名输出正文"}],
                        },
                    },
                    {
                        "id": "out_auto",
                        "action": "workspace.output",
                        "params": {"output_dir": "deliver"},
                    },
                ],
                "edges": [
                    {"from": "ws_out", "to": "m_override", "port": "out"},
                    {"from": "m_override", "to": "m_inherit", "port": "out"},
                    {"from": "m_inherit", "to": "out_auto", "port": "out"},
                ],
            }
            res = GenericEngine(registry=reg).run(plan)
            self.assertTrue(res["summary"]["ok"], f"plan failed: {res['steps']}")
            # m_override 显式覆盖 system_prompt，且执行完不污染下游共享 context
            self.assertEqual(res["steps"][1]["actual"]["system_prompt"], "节点显式覆盖提示词")
            self.assertEqual(res["steps"][1]["actual"]["context"]["system"], [])
            # m_inherit 未填 system_prompt，干净继承环境默认（不受上游 m_override 污染）
            self.assertEqual(res["steps"][2]["actual"]["system_prompt"], "来自环境的默认系统提示词")
            self.assertEqual(res["steps"][2]["actual"]["text"], "自动命名输出正文")
            out_actual = res["steps"][3]["actual"]
            self.assertTrue(out_actual["path"].startswith("output_"))
            self.assertTrue(out_actual["path"].endswith(".md"))
            self.assertTrue(Path(out_actual["abs_path"]).is_file())
            self.assertEqual(Path(out_actual["abs_path"]).read_text(encoding="utf-8"), "自动命名输出正文")

    def test_context_disk_persistence_and_cross_workspace_output(self) -> None:
        """测试：
        1. harness.context(persist=True) 独立落盘到 .harness/sessions/<id>.json（与 YAML 分离）并可跨次恢复
        2. workspace.open 多工作区别名（default + output）+ workspace.output 跨目录落盘产物
        """
        reg = self._build_registry()
        with tempfile.TemporaryDirectory() as td:
            root_path = Path(td)
            dir_a = root_path / "repo_a"
            dir_b = root_path / "out_b"
            dir_a.mkdir()
            (dir_a / "hello.txt").write_text("from-repo-a", encoding="utf-8")

            # Run 1: 创建会话并持久化到 .harness/sessions/ses_persist.json，同时看 A 写 B
            plan1 = {
                "name": "cross_ws_run1",
                "vars": {"root_dir": str(root_path)},
                "nodes": [
                    {"id": "ws_a", "action": "workspace.open", "params": {"path": str(dir_a), "alias": "default"}},
                    {
                        "id": "ws_b",
                        "action": "workspace.open",
                        "params": {"path": str(dir_b), "alias": "output", "create_if_missing": True},
                    },
                    {
                        "id": "ctx_save",
                        "action": "harness.context",
                        "params": {
                            "session_id": "ses_persist",
                        },
                    },
                    {
                        "id": "m1",
                        "action": "harness.model",
                        "params": {
                            "provider": "mock",
                            "system_prompt": "跨目录分析",
                            "prompt": "记录一条持久化消息",
                            "mock_script": [{"text": "# 分析报告\n已读取 repo_a"}],
                        },
                    },
                    {
                        "id": "out1",
                        "action": "workspace.output",
                        "params": {"workspace": "output", "filename": "reports/summary.md"},
                    },
                ],
                "edges": [
                    {"from": "ws_a", "to": "ws_b", "port": "out"},
                    {"from": "ws_b", "to": "ctx_save", "port": "out"},
                    {"from": "ctx_save", "to": "m1", "port": "out"},
                    {"from": "m1", "to": "out1", "port": "out"},
                ],
            }
            res1 = GenericEngine(registry=reg).run(plan1)
            self.assertTrue(res1["summary"]["ok"], f"run1 failed: {res1['steps']}")
            ses_file = root_path / ".harness" / "sessions" / "ses_persist.json"
            self.assertTrue(ses_file.is_file(), "session JSON should be persisted under .harness/sessions/")
            out_file = dir_b / "reports" / "summary.md"
            self.assertTrue(out_file.is_file())
            self.assertIn("已读取 repo_a", out_file.read_text(encoding="utf-8"))

            # Run 2: 同 session_id 自动从独立 JSON 恢复历史消息
            plan2 = {
                "name": "cross_ws_run2",
                "vars": {"root_dir": str(root_path)},
                "nodes": [
                    {
                        "id": "ctx_load",
                        "action": "harness.context",
                        "params": {"session_id": "ses_persist", "persist": True},
                    }
                ],
                "edges": [],
            }
            res2 = GenericEngine(registry=reg).run(plan2)
            self.assertTrue(res2["summary"]["ok"])
            self.assertTrue(res2["steps"][0]["actual"]["loaded_from_disk"])
            self.assertEqual(res2["steps"][0]["actual"]["messages_count"], 2)

if __name__ == "__main__":
    unittest.main()
