# -*- coding: utf-8 -*-
"""Harness 阶段 1 升级单测：
1. 压缩升级：文件读取索引折叠、结构化规则摘要、compaction_history 压缩快照
2. 溢出兜底：is_context_overflow_error + Agent/Model 运行时自动紧急压缩重试
3. 长期记忆升级：SQLite FTS5 BM25 混合检索（中英文）、旧库自动回填、dedup_threshold 去重合并
4. 记忆策略口：harness.memory 顶部 hook 口挂载 before_memory_write 策略节点（过滤/改写）
"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from wirek.core.context import RunContext
from wirek.core.contracts import StepPlugin, StepResult
from wirek.core.engine import GenericEngine
from wirek.core.registry import PluginRegistry
from wirek.plugins.harness import register
from wirek.plugins.harness.compaction import (
    compact_context_in_place,
    is_context_overflow_error,
)
from wirek.plugins.harness.memory import HarnessMemoryStore
from wirek.plugins.harness.providers.base import ModelTurnResult
from wirek.plugins.harness.state import empty_context


class _MemoryFilterPolicyStep(StepPlugin):
    """测试用记忆写入策略节点：过滤含 NOISE 的内容，对正常内容自动补充标签并规范化文本。"""

    action = "demo.memory_policy"
    label = "Memory Policy"
    group = "Demo"
    ports = ["out"]
    params_schema = {"type": "object", "properties": {}}

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        content = str(ctx.vars.get("hook_memory_content") or "")
        raw_t = ctx.vars.get("hook_memory_tags")
        tags = [t.strip() for t in raw_t.split(",") if t.strip()] if isinstance(raw_t, str) else list(raw_t or [])
        if "NOISE" in content:
            return StepResult(ok=True, actual={"action": "reject", "reason": "低价值噪音，跳过写入"})
        return StepResult(
            ok=True,
            actual={
                "action": "allow",
                "content": f"[refined] {content}",
                "tags": tags + ["policy_checked"],
            },
        )


class TestHarnessPhase1Upgrades(unittest.TestCase):
    def test_overflow_error_detection(self) -> None:
        self.assertTrue(is_context_overflow_error(RuntimeError("maximum context length is 128000 tokens")))
        self.assertTrue(is_context_overflow_error("prompt is too long: 210000 tokens > 200000 maximum"))
        self.assertTrue(is_context_overflow_error("context_length_exceeded"))
        self.assertTrue(is_context_overflow_error("请求失败：超出最大上下文长度限制"))
        self.assertFalse(is_context_overflow_error("HTTP 502 Bad Gateway"))
        self.assertFalse(is_context_overflow_error("rate limit exceeded 429"))

    def test_file_read_folding_structured_summary_and_snapshot(self) -> None:
        hctx = empty_context("sys")
        big_file_content = "\n".join(f"line {i}: def func_{i}(): return {i}" for i in range(1, 80))
        hctx["messages"] = [
            {"role": "user", "content": "请检查 src/app.py 并修复报错"},
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "tc1", "name": "fs.read", "arguments": {"path": "src/app.py"}},
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "tc1",
                "name": "fs.read",
                "content": f"path: src/app.py\n{big_file_content}",
            },
            {
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {"id": "tc2", "name": "fs.patch", "arguments": {"path": "src/app.py"}},
                ],
            },
            {
                "role": "tool",
                "tool_call_id": "tc2",
                "name": "fs.patch",
                "content": "Error: patch hunk failed at line 42 in src/app.py",
            },
            {"role": "assistant", "content": "已发现第 42 行报错，正在重新定位"},
            {"role": "user", "content": "继续修复"},
            {"role": "assistant", "content": "已完成最终修复并通过测试"},
        ]

        res = compact_context_in_place(
            hctx,
            max_tokens_threshold=1,
            max_messages=4,
            keep_recent=2,
            strategy="rule",
            force=True,
        )
        self.assertTrue(res["compacted"])
        summary_msg = hctx["messages"][0]["content"]
        self.assertIn("src/app.py", summary_msg)
        self.assertTrue(
            ("修改" in summary_msg or "读取" in summary_msg or "报错" in summary_msg or "异常" in summary_msg),
            f"unexpected summary: {summary_msg}",
        )
        history = hctx["meta"].get("compaction_history") or []
        self.assertEqual(len(history), 1)
        self.assertGreaterEqual(history[0]["dropped_messages"], 1)
        self.assertGreater(history[0]["before_tokens"], history[0]["after_tokens"])

    def test_agent_and_model_overflow_auto_recovery(self) -> None:
        reg = PluginRegistry()
        register(reg)
        engine = GenericEngine(reg)

        for action_name in ("harness.agent", "harness.model"):
            with self.subTest(action=action_name):
                hctx = empty_context("你是一个助手")
                for i in range(10):
                    hctx["messages"].append({"role": "user", "content": f"第 {i} 轮详细问题 " + ("A" * 300)})
                    hctx["messages"].append({"role": "assistant", "content": f"第 {i} 轮详细回答 " + ("B" * 300)})

                call_counter = {"n": 0}

                def _fake_call_provider(*args: Any, **kwargs: Any) -> ModelTurnResult:
                    call_counter["n"] += 1
                    if call_counter["n"] == 1:
                        raise RuntimeError("This model's maximum context length is 8192 tokens (context_length_exceeded)")
                    return ModelTurnResult(
                        text="溢出恢复后成功回答",
                        tool_calls=[],
                        usage={"prompt_tokens": 120, "completion_tokens": 20, "total_tokens": 140},
                    )

                plan = {
                    "id": f"overflow_{action_name}",
                    "start_node": "n1",
                    "vars": {},
                    "nodes": [
                        {
                            "id": "n1",
                            "action": action_name,
                            "params": {
                                "provider": "openai",
                                "model": "gpt-4o-mini",
                                "api_key": "sk-test",
                                "prompt": "请总结前面结论",
                                "context": hctx,
                                "auto_compact_tokens": 0,
                            },
                        }
                    ],
                    "edges": [],
                }
                with patch("wirek.plugins.harness.runtime.call_provider", side_effect=_fake_call_provider):
                    res = engine.run(plan)
                self.assertTrue(res["summary"]["ok"], f"{action_name} failed: {res}")
                self.assertEqual(call_counter["n"], 2)
                step = next(s for s in res["steps"] if s["node_id"] == "n1")
                node_out = step["actual"]
                self.assertIn("溢出恢复后成功回答", str(node_out.get("text") or ""))
                hooks_log = node_out.get("hooks_log") or []
                self.assertTrue(
                    any(h.get("event") == "overflow_emergency_compact" for h in hooks_log),
                    f"missing overflow_emergency_compact in {hooks_log}",
                )

    def test_memory_fts5_hybrid_recall_backfill_and_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "memory.sqlite3"
            # 先模拟旧版本数据库（只有 memories 表，没有 memories_fts）
            with sqlite3.connect(str(db_path)) as conn:
                conn.execute(
                    """
                    CREATE TABLE memories (
                        id TEXT PRIMARY KEY,
                        namespace TEXT NOT NULL DEFAULT 'default',
                        mem_key TEXT NOT NULL DEFAULT '',
                        content TEXT NOT NULL,
                        tags TEXT NOT NULL DEFAULT '[]',
                        importance REAL NOT NULL DEFAULT 1.0,
                        hit_count INTEGER NOT NULL DEFAULT 0,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    """
                    INSERT INTO memories (id, namespace, mem_key, content, tags, importance, hit_count, created_at, updated_at)
                    VALUES ('mem_legacy_1', 'project', 'db_rule', '生产数据库 PostgreSQL 必须开启只读副本分流', '["database","prod"]', 0.9, 0, 1000.0, 1000.0)
                    """
                )
                conn.commit()

            store = HarnessMemoryStore(db_path)
            # 1. 验证旧记录已自动回填，中英文都能召回
            hits_cn = store.recall("数据库只读副本", namespace="project", top_k=3)
            self.assertEqual(len(hits_cn), 1)
            self.assertEqual(hits_cn[0]["id"], "mem_legacy_1")

            # 2. 写入英文和中文新记忆并验证 FTS5 BM25 召回排序
            store.store(
                content="Always run pytest with -q flag before pushing to main branch",
                namespace="project",
                key="ci_pytest",
                tags=["ci", "testing"],
                importance=0.8,
            )
            store.store(
                content="UI theme uses slate purple palette for harness nodes",
                namespace="project",
                key="ui_theme",
                tags=["ui"],
                importance=0.5,
            )
            hits_en = store.recall("pytest main branch", namespace="project", top_k=2)
            self.assertGreaterEqual(len(hits_en), 1)
            self.assertEqual(hits_en[0]["key"], "ci_pytest")

            # 3. 验证 dedup_threshold 近重复合并（不新增重复记录）
            r1 = store.store(
                content="部署到生产环境前必须先备份数据库快照并通知值班群",
                namespace="project",
                tags=["deploy"],
                importance=0.7,
                dedup_threshold=0.7,
            )
            r2 = store.store(
                content="部署到生产环境前必须先备份数据库快照并通知值班群！",
                namespace="project",
                tags=["ops"],
                importance=0.9,
                dedup_threshold=0.7,
            )
            self.assertEqual(r1["id"], r2["id"])
            self.assertTrue(r2.get("deduped"))
            all_items = store.list_items(namespace="project", limit=20)
            matching = [m for m in all_items if "备份数据库快照" in m["content"]]
            self.assertEqual(len(matching), 1)
            self.assertIn("ops", matching[0]["tags"])
            self.assertIn("deploy", matching[0]["tags"])

    def test_memory_hook_policy_filter_and_rewrite(self) -> None:
        reg = PluginRegistry()
        register(reg)
        reg.register_step(_MemoryFilterPolicyStep())
        engine = GenericEngine(reg)

        desc = reg.get_step("harness.memory").describe()
        self.assertEqual(desc["ports"], ["out"])
        self.assertEqual(desc["top_ports"], ["hook"])

        with tempfile.TemporaryDirectory() as tmp:
            # 1. 被策略节点拦截的低价值噪音不应落盘
            plan_reject = {
                "id": "mem_hook_reject",
                "start_node": "m1",
                "vars": {"root_dir": tmp},
                "nodes": [
                    {
                        "id": "m1",
                        "action": "harness.memory",
                        "params": {
                            "mode": "store",
                            "namespace": "project",
                            "key": "k_noise",
                            "content": "NOISE: 随便聊聊",
                            "tags": "chat",
                            "storage_dir": tmp,
                        },
                    },
                    {"id": "p1", "action": "demo.memory_policy", "params": {}},
                ],
                "edges": [{"from": "m1", "port": "hook", "to": "p1"}],
            }
            res_rej = engine.run(plan_reject)
            self.assertTrue(res_rej["summary"]["ok"], res_rej)
            step_rej = next(s for s in res_rej["steps"] if s["node_id"] == "m1")
            self.assertTrue(step_rej["actual"].get("skipped_by_policy"))
            store = HarnessMemoryStore(Path(tmp) / ".harness" / "memory.sqlite3")
            self.assertEqual(len(store.list_items(namespace="project")), 0)

            # 2. 通过策略节点的记忆会被改写内容并补充标签后落盘
            plan_allow = {
                "id": "mem_hook_allow",
                "start_node": "m1",
                "vars": {"root_dir": tmp},
                "nodes": [
                    {
                        "id": "m1",
                        "action": "harness.memory",
                        "params": {
                            "mode": "store",
                            "namespace": "project",
                            "key": "k_good",
                            "content": "发布前需要运行集成测试",
                            "tags": "release",
                            "storage_dir": tmp,
                        },
                    },
                    {"id": "p1", "action": "demo.memory_policy", "params": {}},
                ],
                "edges": [{"from": "m1", "port": "hook", "to": "p1"}],
            }
            res_ok = engine.run(plan_allow)
            self.assertTrue(res_ok["summary"]["ok"], res_ok)
            items = store.list_items(namespace="project")
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["content"], "[refined] 发布前需要运行集成测试")
            self.assertIn("policy_checked", items[0]["tags"])
            self.assertIn("release", items[0]["tags"])



class _GoalVerifierStep(StepPlugin):
    action = "demo.goal_verifier"
    label = "Goal Verifier"
    group = "Demo"
    ports = ["out"]
    params_schema = {"type": "object", "properties": {"must_contain": {"type": "string"}}}

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        text = str(ctx.vars.get("hook_text") or "")
        needle = str(params.get("must_contain") or "")
        if needle and needle not in text:
            return StepResult(ok=False, error=f"目标验收未通过：缺少 {needle}")
        return StepResult(ok=True, actual={"approved": True})


class TestHarnessPortsBadgesAndPopupSlimming(unittest.TestCase):
    def test_harness_ports_alignment_and_advanced_slimming(self) -> None:
        reg = PluginRegistry()
        register(reg)
        # 1. 右侧仅走主干，顶部统一挂 cap / hook
        self.assertEqual(reg.get_step("harness.todo").describe()["ports"], ["out"])
        self.assertEqual(reg.get_step("harness.todo").describe()["top_ports"], ["hook"])
        self.assertEqual(reg.get_step("harness.goal").describe()["ports"], ["out"])
        self.assertEqual(reg.get_step("harness.goal").describe()["top_ports"], ["hook"])
        self.assertEqual(reg.get_step("harness.memory").describe()["ports"], ["out"])
        self.assertEqual(reg.get_step("harness.memory").describe()["top_ports"], ["hook"])
        self.assertEqual(reg.get_step("harness.subagent").describe()["ports"], ["out", "fail"])
        self.assertEqual(reg.get_step("harness.subagent").describe()["top_ports"], ["cap", "hook"])

        # 2. 属性栏瘦身：compact* 和 subagent.allowed_tools 均已收进 x_advanced
        ctx_props = reg.get_step("harness.context").describe()["params_schema"]["properties"]
        self.assertTrue(ctx_props["compact"].get("x_advanced"))
        self.assertTrue(ctx_props["compact_strategy"].get("x_advanced"))
        sub_props = reg.get_step("harness.subagent").describe()["params_schema"]["properties"]
        self.assertTrue(sub_props["allowed_tools"].get("x_advanced"))

    def test_goal_top_hook_enforces_downstream_agent_finish_and_badges(self) -> None:
        reg = PluginRegistry()
        register(reg)
        reg.register_step(_GoalVerifierStep())
        engine = GenericEngine(reg)

        calls = {"n": 0}

        def _fake_call(*args: Any, **kwargs: Any) -> ModelTurnResult:
            calls["n"] += 1
            if calls["n"] == 1:
                return ModelTurnResult(
                    text="初版草稿（未附测试结果）",
                    tool_calls=[],
                    usage={"prompt_tokens": 500, "completion_tokens": 100, "total_tokens": 600},
                )
            return ModelTurnResult(
                text="已补充 VERIFIED_OK 验收证据",
                tool_calls=[],
                usage={"prompt_tokens": 600, "completion_tokens": 120, "total_tokens": 720},
            )

        plan = {
            "id": "goal_hook_gate",
            "start_node": "g1",
            "nodes": [
                {
                    "id": "g1",
                    "action": "harness.goal",
                    "params": {"mode": "set", "objective": "完成并验收功能"},
                },
                {
                    "id": "v1",
                    "action": "demo.goal_verifier",
                    "params": {"must_contain": "VERIFIED_OK"},
                },
                {
                    "id": "t1",
                    "action": "harness.todo",
                    "params": {"mode": "set", "items": ["步骤1", "步骤2"]},
                },
                {
                    "id": "a1",
                    "action": "harness.agent",
                    "params": {
                        "provider": "openai",
                        "model": "gpt-4o-mini",
                        "api_key": "sk-test",
                        "prompt": "请完成任务",
                        "max_turns": 3,
                    },
                },
            ],
            "edges": [
                {"from": "g1", "port": "hook", "to": "v1"},
                {"from": "g1", "port": "out", "to": "t1"},
                {"from": "t1", "port": "out", "to": "a1"},
            ],
        }
        with patch("wirek.plugins.harness.runtime.call_provider", side_effect=_fake_call):
            res = engine.run(plan)
        self.assertTrue(res["summary"]["ok"], res)
        self.assertEqual(calls["n"], 2)

        step_g = next(s for s in res["steps"] if s["node_id"] == "g1")
        step_t = next(s for s in res["steps"] if s["node_id"] == "t1")
        step_a = next(s for s in res["steps"] if s["node_id"] == "a1")

        # 动态信息放外部徽章 (meta.badges)
        self.assertTrue(any(b["label"] == "验收门禁" for b in (step_g["meta"].get("badges") or [])))
        self.assertTrue(any(b["label"] == "进度" and b["value"] == "0/2" for b in (step_t["meta"].get("badges") or [])))
        a_badges = step_a["meta"].get("badges") or []
        self.assertTrue(any(b["label"] == "Tokens" and b["value"] == "1.3k" for b in a_badges))
        self.assertTrue(any(b["label"] == "轮数" and b["value"] == "2轮" for b in a_badges))

        # 输出弹窗视图精简：不重复塞入庞大的 context 对象
        chat_view = next(v for v in step_a["views"] if v["kind"] == "harness_chat")
        self.assertNotIn("context", chat_view["data"])
        self.assertIn("VERIFIED_OK", chat_view["data"]["text"])

    def test_builtin_memory_policy_node_filters_noise_and_enriches_tags(self) -> None:
        reg = PluginRegistry()
        register(reg)
        self.assertTrue(reg.has_step("harness.memory_policy"))
        engine = GenericEngine(reg)

        with tempfile.TemporaryDirectory() as tmp:
            # 1. 短句/寒暄噪音被内置 harness.memory_policy 自动拦截
            plan_noise = {
                "id": "mem_builtin_noise",
                "start_node": "m1",
                "vars": {"root_dir": tmp},
                "nodes": [
                    {
                        "id": "m1",
                        "action": "harness.memory",
                        "params": {
                            "mode": "store",
                            "namespace": "project",
                            "content": "好的谢谢收到",
                            "tags": "chat",
                        },
                    },
                    {
                        "id": "mp1",
                        "action": "harness.memory_policy",
                        "params": {"strategy": "rule", "min_chars": 10},
                    },
                ],
                "edges": [{"from": "m1", "port": "hook", "to": "mp1"}],
            }
            r_noise = engine.run(plan_noise)
            self.assertTrue(r_noise["summary"]["ok"], r_noise)
            step_n = next(s for s in r_noise["steps"] if s["node_id"] == "m1")
            self.assertTrue(step_n["actual"].get("skipped_by_policy"))

            # 2. 有价值的规则放行、自动清洗空白并追加 auto_tags
            plan_good = {
                "id": "mem_builtin_good",
                "start_node": "m1",
                "vars": {"root_dir": tmp},
                "nodes": [
                    {
                        "id": "m1",
                        "action": "harness.memory",
                        "params": {
                            "mode": "store",
                            "namespace": "project",
                            "key": "arch_rule",
                            "content": "  所有状态仓库节点   右侧只留主干口，顶部挂 hook 策略口  ",
                            "tags": "design",
                        },
                    },
                    {
                        "id": "mp1",
                        "action": "harness.memory_policy",
                        "params": {"strategy": "rule", "min_chars": 10, "auto_tags": "verified,harness"},
                    },
                ],
                "edges": [{"from": "m1", "port": "hook", "to": "mp1"}],
            }
            r_good = engine.run(plan_good)
            self.assertTrue(r_good["summary"]["ok"], r_good)
            store = HarnessMemoryStore(Path(tmp) / ".harness" / "memory.sqlite3")
            items = store.list_items(namespace="project")
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]["content"], "所有状态仓库节点 右侧只留主干口，顶部挂 hook 策略口")
            self.assertIn("verified", items[0]["tags"])
            self.assertIn("harness", items[0]["tags"])
            self.assertIn("design", items[0]["tags"])

if __name__ == "__main__":
    unittest.main()
