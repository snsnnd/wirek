# -*- coding: utf-8 -*-
"""Harness 6 项生产级增强单元测试：
1. output_schema 自动纠错重试（harness.model & harness.agent）
2. harness.context 只读分叉（readonly=True 不覆写原会话文件）
3. Turn 执行时间线与 Token 明细视图（turn_traces + table view）
4. Agent 内部 Turn 级断点落盘与续跑（避免重复追加初始 prompt）
5. 环境级 llm_fallbacks 解析 + 429/5xx 指数退避重试
6. Prompt Caching 友好排序（静态块前置 + 工具字典序稳定）
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any

from wirek.core.contracts import StepPlugin, StepResult
from wirek.core.engine import GenericEngine
from wirek.core.registry import PluginRegistry
from wirek.plugins import harness as harness_plugin
from wirek.plugins.harness.providers import call_provider, resolve_llm_fallbacks
from wirek.plugins.harness.providers.base import ModelTurnResult, ProviderTransientError, with_retries
from wirek.plugins.harness.state import (
    load_session_context,
    prepare_cache_friendly_context,
    resolve_harness_storage_dir,
)


class CountedToolStep(StepPlugin):
    action = "test.counted_tool"
    label = "计数工具"
    group = "测试"

    def __init__(self, counter: dict[str, int]) -> None:
        self._counter = counter

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        self._counter["calls"] = self._counter.get("calls", 0) + 1
        return StepResult(ok=True, actual={"call_no": self._counter["calls"]}, output_var={"call_no": self._counter["calls"]})


class TestHarnessReliabilityUpgrades(unittest.TestCase):
    def test_single_model_output_schema_auto_repair_and_trace_view(self):
        """harness.model 在 output_schema 校验失败时自动回灌报错重试，并产出 Turn 时间线视图。"""
        with tempfile.TemporaryDirectory() as td:
            reg = PluginRegistry()
            harness_plugin.register(reg)
            engine = GenericEngine(reg)
            plan = {
                "id": "p_schema_repair",
                "vars": {"root_dir": td},
                "nodes": [
                    {
                        "id": "m1",
                        "action": "harness.model",
                        "params": {
                            "provider": "mock",
                            "prompt": "返回状态 JSON",
                            "output_schema": {
                                "type": "object",
                                "required": ["status", "score"],
                                "properties": {
                                    "status": {"type": "string"},
                                    "score": {"type": "integer"},
                                },
                            },
                            "mock_script": [
                                {"text": "这不是JSON", "usage": {"input_tokens": 10, "output_tokens": 5}},
                                {"text": '{"status": "ok"}', "usage": {"input_tokens": 20, "output_tokens": 8}},
                                {"text": '{"status": "ok", "score": 98}', "usage": {"input_tokens": 30, "output_tokens": 12}},
                            ],
                        },
                    }
                ],
                "edges": [],
            }
            res = engine.run(plan)
            self.assertTrue(res["summary"]["ok"])
            step = res["steps"][0]
            self.assertEqual(step["actual"]["data"], {"status": "ok", "score": 98})
            traces = step["actual"]["turn_traces"]
            self.assertEqual(len(traces), 3)
            self.assertEqual(traces[2]["out_tokens"], 12)
            views = step.get("views") or []
            self.assertTrue(any(v.get("kind") == "harness_chat" for v in views))
            self.assertTrue(any(v.get("kind") == "table" for v in views))

    def test_context_readonly_fork_preserves_original_session(self):
        """readonly=True 加载已有会话到内存副本，下游 Agent 运行不会覆写原会话 JSON。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            reg = PluginRegistry()
            harness_plugin.register(reg)
            engine = GenericEngine(reg)

            # 1. 主流程写入持久化会话 sess_main
            plan_main = {
                "id": "p_main_sess",
                "vars": {"root_dir": td},
                "nodes": [
                    {"id": "c1", "action": "harness.context", "params": {"session_id": "sess_main"}},
                    {
                        "id": "a1",
                        "action": "harness.agent",
                        "params": {
                            "provider": "mock",
                            "prompt": "主流程任务",
                            "mock_script": [{"text": "主流程已完成"}],
                        },
                    },
                ],
                "edges": [{"from": "c1", "to": "a1"}],
            }
            res1 = engine.run(plan_main)
            self.assertTrue(res1["summary"]["ok"])
            storage_dir = resolve_harness_storage_dir(root, "")
            saved_before = load_session_context("sess_main", storage_dir)
            assert saved_before is not None
            orig_msg_count = len(saved_before["messages"])
            self.assertEqual(orig_msg_count, 2)

            # 2. 旁路只读评审加载 sess_main (readonly=True)
            plan_fork = {
                "id": "p_fork_review",
                "vars": {"root_dir": td},
                "nodes": [
                    {
                        "id": "c_ro",
                        "action": "harness.context",
                        "params": {"session_id": "sess_main", "readonly": True},
                    },
                    {
                        "id": "a_rev",
                        "action": "harness.agent",
                        "params": {
                            "provider": "mock",
                            "prompt": "请评审上述会话",
                            "mock_script": [{"text": "评审通过，无问题"}],
                        },
                    },
                ],
                "edges": [{"from": "c_ro", "to": "a_rev"}],
            }
            res2 = engine.run(plan_fork)
            self.assertTrue(res2["summary"]["ok"])
            rev_step = next(s for s in res2["steps"] if s["node_id"] == "a_rev")
            # 内存中看到了原会话 + 本次评审共 4 条消息
            self.assertEqual(len(rev_step["actual"]["context"]["messages"]), 4)
            # 磁盘上的原会话文件完全未被污染
            saved_after = load_session_context("sess_main", storage_dir)
            assert saved_after is not None
            self.assertEqual(len(saved_after["messages"]), orig_msg_count)

    def test_turn_checkpoint_and_resume_without_duplicate_prompt(self):
        """Agent 每轮自动落盘 checkpoint；中断后以同 session_id 续跑时不会重复追加 prompt 或重跑已完成工具。"""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            counter = {"calls": 0}
            reg = PluginRegistry()
            harness_plugin.register(reg)
            reg.register_step(CountedToolStep(counter))
            engine = GenericEngine(reg)

            # 第 1 次运行：Turn 1 调工具成功并落盘 checkpoint，Turn 2 耗尽 max_turns=1 模拟中断
            plan_run1 = {
                "id": "p_ckpt_1",
                "vars": {"root_dir": td},
                "nodes": [
                    {"id": "c1", "action": "harness.context", "params": {"session_id": "sess_ckpt"}},
                    {
                        "id": "a1",
                        "action": "harness.agent",
                        "params": {
                            "provider": "mock",
                            "max_turns": 1,
                            "fail_on_max_turns": False,
                            "prompt": "执行两步任务",
                            "mock_script": [
                                {
                                    "text": "",
                                    "tool_calls": [{"id": "tc1", "name": "test_counted_tool", "arguments": {}}],
                                }
                            ],
                        },
                    },
                    {"id": "t1", "action": "test.counted_tool", "params": {}},
                ],
                "edges": [
                    {"from": "c1", "to": "a1"},
                    {"from": "a1", "to": "t1", "port": "cap"},
                ],
            }
            res1 = engine.run(plan_run1)
            self.assertTrue(res1["summary"]["ok"])
            self.assertEqual(counter["calls"], 1)

            storage_dir = resolve_harness_storage_dir(root, "")
            ckpt = load_session_context("sess_ckpt", storage_dir)
            assert ckpt is not None
            self.assertEqual(ckpt["meta"].get("checkpoint_turn"), 1)

            # 第 2 次运行（断点续跑）：同 session_id + 同 prompt，直接基于已落盘工具结果给出最终答复
            plan_run2 = {
                "id": "p_ckpt_2",
                "vars": {"root_dir": td},
                "nodes": [
                    {"id": "c1", "action": "harness.context", "params": {"session_id": "sess_ckpt"}},
                    {
                        "id": "a1",
                        "action": "harness.agent",
                        "params": {
                            "provider": "mock",
                            "prompt": "执行两步任务",
                            "mock_script": [{"text": "基于断点续跑完成"}],
                        },
                    },
                    {"id": "t1", "action": "test.counted_tool", "params": {}},
                ],
                "edges": [
                    {"from": "c1", "to": "a1"},
                    {"from": "a1", "to": "t1", "port": "cap"},
                ],
            }
            res2 = engine.run(plan_run2)
            self.assertTrue(res2["summary"]["ok"])
            self.assertEqual(counter["calls"], 1)
            a_step = next(s for s in res2["steps"] if s["node_id"] == "a1")
            user_msgs = [m for m in a_step["actual"]["context"]["messages"] if m.get("role") == "user"]
            # 未重复追加 "执行两步任务"
            self.assertEqual(len(user_msgs), 1)
            self.assertEqual(a_step["actual"]["text"], "基于断点续跑完成")

    def test_env_fallbacks_retry_backoff_and_cache_friendly_ordering(self):
        """验证环境级 llm_fallbacks 解析、429 瞬时错误退避重试与 Prompt Caching 友好排序。"""
        class _DummyCtx:
            vars = {
                "llm_fallbacks": json.dumps([{"provider": "mock", "model": "fallback-m"}]),
            }

        fbs = resolve_llm_fallbacks(_DummyCtx(), {})
        self.assertEqual(len(fbs), 1)
        self.assertEqual(fbs[0]["provider"], "mock")

        # with_retries 在 429 瞬时错误后成功恢复
        attempts = {"n": 0}
        def _flaky() -> ModelTurnResult:
            attempts["n"] += 1
            if attempts["n"] < 2:
                raise ProviderTransientError("HTTP 429 rate limited")
            return ModelTurnResult(text="recovered")

        res = with_retries(_flaky, max_retries=2, base_delay_s=0.01, max_delay_s=0.02, jitter_ratio=0.1)
        self.assertEqual(res.text, "recovered")
        self.assertEqual(attempts["n"], 2)

        # call_provider 主模型无效时自动切换到 env fallback mock
        fb_res = call_provider(
            provider="invalid_provider_xyz",
            model="bad",
            hctx={"system": [], "messages": [{"role": "user", "content": "hi"}]},
            fallbacks=fbs,
            mock_response={"text": "from_fallback"},
        )
        self.assertEqual(fb_res.text, "from_fallback")

        # Prompt Caching 友好排序：静态块前置、动态块后置、工具按名称字典序排序
        hctx = {
            "system": [
                {"text": "dynamic_turn_note", "source": "hook", "cache": False},
                {"text": "static_rules", "source": "system", "cache": True},
                {"text": "static_memory", "source": "harness:memory", "cache": True},
            ],
            "messages": [],
        }
        tools = [
            {"name": "z_tool", "description": "z"},
            {"name": "a_tool", "description": "a"},
            {"name": "m_tool", "description": "m"},
        ]
        ordered_ctx, ordered_tools = prepare_cache_friendly_context(
            hctx,
            extra_system=[{"text": "dir_prompt", "source": "harness:directory", "cache": False}],
            tools=tools,
        )
        sys_texts = [b["text"] for b in ordered_ctx["system"]]
        self.assertEqual(sys_texts, ["static_rules", "static_memory", "dynamic_turn_note", "dir_prompt"])
        assert ordered_tools is not None
        self.assertEqual([t["name"] for t in ordered_tools], ["a_tool", "m_tool", "z_tool"])


if __name__ == "__main__":
    unittest.main()
