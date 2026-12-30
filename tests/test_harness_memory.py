# -*- coding: utf-8 -*-
"""Harness 长期记忆插件（harness.memory）单元测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from wirek.core.engine import GenericEngine
from wirek.core.registry import PluginRegistry
from wirek.plugins.harness import register as register_harness
from wirek.plugins.harness.memory import HarnessMemoryStore


class TestHarnessMemory(unittest.TestCase):
    def test_memory_store_crud_and_bilingual_recall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = HarnessMemoryStore(Path(tmp) / "memory.sqlite3")
            m1 = store.store(
                "串口波特率必须设置为 115200，不能使用 9600",
                namespace="project_rules",
                key="serial_baud",
                tags="serial,hardware",
                importance=2.0,
            )
            self.assertFalse(m1["updated"])
            self.assertEqual(m1["tags"], ["serial", "hardware"])

            # 同 key 覆盖更新，不产生重复条目
            m1_upd = store.store(
                "串口波特率统一使用 115200bps，流控关闭",
                namespace="project_rules",
                key="serial_baud",
                tags=["serial", "uart"],
                importance=2.5,
            )
            self.assertTrue(m1_upd["updated"])
            self.assertEqual(m1_upd["id"], m1["id"])

            store.store(
                "HTTP 接口超时默认 5 秒，重试 2 次",
                namespace="project_rules",
                key="http_retry",
                tags="http",
                importance=1.0,
            )

            # 中文关键词检索命中串口规则
            hits = store.recall("波特率", namespace="project_rules", top_k=3)
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["key"], "serial_baud")
            self.assertEqual(hits[0]["hit_count"], 1)

            # 标签过滤检索
            http_hits = store.recall("", namespace="project_rules", tags="http", top_k=5)
            self.assertEqual(len(http_hits), 1)
            self.assertEqual(http_hits[0]["key"], "http_retry")

            # 按 key 删除
            deleted = store.delete(key="http_retry", namespace="project_rules")
            self.assertEqual(deleted, 1)
            self.assertEqual(len(store.list_items(namespace="project_rules")), 1)

    def test_memory_horizontal_flow_injects_into_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reg = PluginRegistry()
            register_harness(reg)
            engine = GenericEngine(reg)

            # 先写入一条长期记忆
            plan_store = {
                "id": "p_mem_store",
                "vars": {"root_dir": str(root)},
                "nodes": [
                    {
                        "id": "m_save",
                        "action": "harness.memory",
                        "params": {
                            "mode": "store",
                            "namespace": "team",
                            "key": "code_style",
                            "content": "所有异步接口必须透传 CancelToken",
                            "tags": "arch,kernel",
                        },
                    }
                ],
                "edges": [],
            }
            r1 = engine.run(plan_store)
            self.assertTrue(r1["summary"]["ok"])

            # 横向编排：harness.context -> harness.memory(recall) -> harness.agent(mock)
            plan_recall = {
                "id": "p_mem_recall",
                "vars": {"root_dir": str(root)},
                "nodes": [
                    {"id": "ctx1", "action": "harness.context", "params": {}},
                    {
                        "id": "mem1",
                        "action": "harness.memory",
                        "params": {
                            "mode": "recall",
                            "namespace": "team",
                            "query": "CancelToken",
                            "inject_to_context": True,
                        },
                    },
                    {
                        "id": "ag1",
                        "action": "harness.agent",
                        "params": {
                            "provider": "mock",
                            "prompt": "记住规范了吗？",
                            "mock_script": [{"text": "已记住 CancelToken 规范"}],
                        },
                    },
                ],
                "edges": [
                    {"from": "ctx1", "to": "mem1", "port": "out"},
                    {"from": "mem1", "to": "ag1", "port": "out"},
                ],
            }
            r2 = engine.run(plan_recall)
            self.assertTrue(r2["summary"]["ok"])
            mem_step = next(s for s in r2["steps"] if s["node_id"] == "mem1")
            self.assertTrue(mem_step["actual"]["injected_to_context"])
            self.assertEqual(mem_step["actual"]["count"], 1)
            ag_step = next(s for s in r2["steps"] if s["node_id"] == "ag1")
            sys_blocks = ag_step["actual"]["context"]["system"]
            self.assertTrue(any("CancelToken" in str(b.get("text", "")) for b in sys_blocks))

    def test_memory_attached_as_cap_tool_for_autonomous_write(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reg = PluginRegistry()
            register_harness(reg)
            engine = GenericEngine(reg)

            # 将 harness.memory 挂在 Agent 顶部 cap 口，锁定 namespace 和 mode=store
            plan = {
                "id": "p_mem_cap",
                "vars": {"root_dir": str(root)},
                "nodes": [
                    {
                        "id": "ag1",
                        "action": "harness.agent",
                        "params": {
                            "provider": "mock",
                            "prompt": "请记住设备重启需要等待 3 秒",
                            "mock_script": [
                                {
                                    "text": "",
                                    "tool_calls": [
                                        {
                                            "id": "tc_1",
                                            "name": "harness_memory",
                                            "arguments": {
                                                "key": "reboot_delay",
                                                "content": "设备重启后需等待 3 秒再发 AT 指令",
                                                "tags": "dut,reboot",
                                            },
                                        }
                                    ],
                                },
                                {"text": "已将重启等待规则存入长期记忆"},
                            ],
                        },
                    },
                    {
                        "id": "mem_tool",
                        "action": "harness.memory",
                        "label": "记住经验",
                        "params": {
                            "mode": "store",
                            "namespace": "dut_notes",
                        },
                    },
                ],
                "edges": [
                    {"from": "ag1", "to": "mem_tool", "port": "cap"},
                ],
            }
            res = engine.run(plan)
            self.assertTrue(res["summary"]["ok"])

            # 验证跨会话已落盘在 .harness/memory.sqlite3
            store = HarnessMemoryStore(root / ".harness" / "memory.sqlite3")
            recalled = store.recall("重启", namespace="dut_notes", top_k=3)
            self.assertEqual(len(recalled), 1)
            self.assertEqual(recalled[0]["key"], "reboot_delay")
            self.assertIn("3 秒", recalled[0]["content"])


    def test_selective_tool_hooks_preserve_parallel_and_emit_views_and_stream(self) -> None:
        import threading
        import time
        from wirek.core.contracts import StepPlugin, StepResult

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            reg = PluginRegistry()
            register_harness(reg)

            # 两个只读工具：若并发执行，两者会同时处于 in_flight
            barrier = threading.Barrier(2, timeout=1.5)
            parallel_confirmed = {"ok": False}

            class ReadToolA(StepPlugin):
                action = "test.read_a"
                def execute(self, ctx, params):
                    try:
                        barrier.wait()
                        parallel_confirmed["ok"] = True
                    except threading.BrokenBarrierError:
                        pass
                    return StepResult(ok=True, actual="data_a")

            class ReadToolB(StepPlugin):
                action = "test.read_b"
                def execute(self, ctx, params):
                    try:
                        barrier.wait()
                        parallel_confirmed["ok"] = True
                    except threading.BrokenBarrierError:
                        pass
                    return StepResult(ok=True, actual="data_b")

            class DangerWriteTool(StepPlugin):
                action = "test.danger_write"
                def execute(self, ctx, params):
                    return StepResult(ok=True, actual="should_be_blocked")

            class DenyHookStep(StepPlugin):
                action = "test.deny_hook"
                def execute(self, ctx, params):
                    return StepResult(ok=False, error="禁止高危写入")

            reg.register_step(ReadToolA())
            reg.register_step(ReadToolB())
            reg.register_step(DangerWriteTool())
            reg.register_step(DenyHookStep())
            engine = GenericEngine(reg)

            stream_events: list[dict] = []
            plan = {
                "id": "p_selective_hook",
                "vars": {"root_dir": str(root)},
                "nodes": [
                    {
                        "id": "ag1",
                        "action": "harness.agent",
                        "params": {
                            "provider": "mock",
                            "prompt": "先并发读 A/B，再尝试危险写入",
                            "mock_script": [
                                {
                                    "text": "",
                                    "tool_calls": [
                                        {"id": "c1", "name": "test_read_a", "arguments": {}},
                                        {"id": "c2", "name": "test_read_b", "arguments": {}},
                                    ],
                                },
                                {
                                    "text": "",
                                    "tool_calls": [
                                        {"id": "c3", "name": "test_danger_write", "arguments": {}},
                                    ],
                                },
                                {"text": "读取完成，危险写入已被拦截"},
                            ],
                        },
                    },
                    {"id": "t_a", "action": "test.read_a", "params": {}},
                    {"id": "t_b", "action": "test.read_b", "params": {}},
                    {"id": "t_w", "action": "test.danger_write", "params": {}},
                    {
                        "id": "hk1",
                        "action": "test.deny_hook",
                        "params": {
                            "hook_event": "before_tool",
                            "match_tools": "test.danger_*",
                        },
                    },
                ],
                "edges": [
                    {"from": "ag1", "to": "t_a", "port": "cap"},
                    {"from": "ag1", "to": "t_b", "port": "cap"},
                    {"from": "ag1", "to": "t_w", "port": "cap"},
                    {"from": "ag1", "to": "hk1", "port": "hook"},
                ],
            }
            res = engine.run(plan, on_progress=lambda ev: stream_events.append(ev))
            self.assertTrue(res["summary"]["ok"])
            # 1. 未命中 match_tools 的只读工具保持并发执行（Barrier 同步成功）
            self.assertTrue(parallel_confirmed["ok"])
            # 2. 只有 test_danger_write 触发了 before_tool 钩子并被拦截
            ag_step = next(s for s in res["steps"] if s["node_id"] == "ag1")
            hooks_log = ag_step["actual"]["hooks_log"]
            self.assertEqual(len(hooks_log), 1)
            self.assertEqual(hooks_log[0]["tool"], "test_danger_write")
            self.assertFalse(hooks_log[0]["allowed"])
            # 3. 接入统一 ctx.emit_stream（含 channel="harness" 与 run_id）
            harness_streams = [e for e in stream_events if e.get("phase") == "stream" and e.get("channel") == "harness"]
            self.assertTrue(len(harness_streams) >= 2)
            self.assertTrue(all(e.get("run_id") for e in harness_streams))
            # 4. 接入统一 View Registry（StepResult.views 含 harness_chat）
            views = ag_step.get("views") or []
            self.assertTrue(any(v.get("kind") == "harness_chat" for v in views))

    def test_trimmed_params_schema_and_memory_delete_by_id_in_key(self):
        """验证清理后的 Harness 节点参数精简，且 harness.memory delete 支持在 key 中直接传 mem_xxx ID。"""
        from wirek.plugins.harness.steps import (
            HarnessAgentStep,
            HarnessContextStep,
            HarnessMemoryStep,
            HarnessModelStep,
        )

        agent_props = set(HarnessAgentStep.params_schema["properties"].keys())
        for removed in (
            "allowed_tools",
            "blocked_tools",
            "stream",
            "parallel_tools",
            "timeout_s",
            "fallbacks",
            "auto_compact_tokens",
            "max_budget_tokens",
        ):
            self.assertNotIn(removed, agent_props)

        model_props = set(HarnessModelStep.params_schema["properties"].keys())
        for removed in ("stream", "timeout_s", "fallbacks"):
            self.assertNotIn(removed, model_props)

        ctx_props = set(HarnessContextStep.params_schema["properties"].keys())
        for removed in ("compact_provider", "compact_model"):
            self.assertNotIn(removed, ctx_props)

        mem_props = set(HarnessMemoryStep.params_schema["properties"].keys())
        for removed in ("mem_id", "importance", "context"):
            self.assertNotIn(removed, mem_props)

        with tempfile.TemporaryDirectory() as td:
            store = HarnessMemoryStore(Path(td) / "memory.sqlite3")
            item = store.store("按 ID 经由 key 删除测试", namespace="ns_del")
            self.assertEqual(store.delete(key=item["id"], namespace="ns_del"), 1)
            self.assertEqual(store.list_items(namespace="ns_del"), [])

if __name__ == "__main__":
    unittest.main()
