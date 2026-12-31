# -*- coding: utf-8 -*-
"""Tests for swappable harness.compact node, hybrid strategy, custom prompt, and hook precedence."""

from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from wirek.core.context import RunContext
from wirek.core.registry import get_default_registry
from wirek.plugins.harness.compaction import compact_context_in_place
from wirek.plugins.harness.hooks import resolve_hook_spec
from wirek.plugins.harness.runtime import AgentRuntime
from wirek.plugins.harness.state import estimate_context_tokens, normalize_context
from wirek.plugins.harness.steps import HarnessCompactStep


class TestHarnessCompactNode(unittest.TestCase):
    def test_register_and_before_model_hook_inference(self) -> None:
        reg = get_default_registry(auto_discover=True)
        step = reg.get_step("harness.compact")
        self.assertIsNotNone(step)
        strat_prop = step.params_schema["properties"]["strategy"]
        self.assertEqual(strat_prop["default"], "auto")
        self.assertTrue(strat_prop.get("x_advanced"))
        spec = resolve_hook_spec({"id": "cmp", "action": "harness.compact", "params": {"strategy": "hybrid"}})
        self.assertEqual(spec["event"], "before_model")

    def test_auto_strategy_follows_hook_owner(self) -> None:
        def make_hctx():
            return normalize_context({
                "messages": [
                    {"role": "user", "content": "old 1 " * 40},
                    {"role": "assistant", "content": "old 2 " * 40},
                    {"role": "user", "content": "recent"},
                ]
            })

        # 1) Hook on harness.context -> auto resolves to rule
        ctx_c = RunContext(run_id="r_auto_c", initial_vars={"hook_context": make_hctx(), "hook_owner_action": "harness.context"})
        res_c = HarnessCompactStep().execute(ctx_c, {"keep_recent": 1, "force": True})
        self.assertEqual(res_c.actual["resolved_strategy"], "rule")
        self.assertEqual(res_c.actual["strategy_used"], "rule")

        # 2) Hook on harness.agent -> auto resolves to hybrid
        ctx_a = RunContext(
            run_id="r_auto_a",
            initial_vars={
                "hook_context": make_hctx(),
                "hook_owner_action": "harness.agent",
                "llm_provider": "openai_compatible",
                "llm_api_key": "k",
            },
        )
        with patch("wirek.plugins.harness.compaction.call_provider", return_value=SimpleNamespace(text="AUTO_HYBRID")):
            res_a = HarnessCompactStep().execute(ctx_a, {"keep_recent": 1, "force": True})
        self.assertEqual(res_a.actual["resolved_strategy"], "hybrid")
        self.assertEqual(res_a.actual["strategy_used"], "hybrid")

        # 3) Spine mode -> auto resolves to rule
        ctx_s = RunContext(run_id="r_auto_s", initial_vars={})
        ctx_s.vars["last"] = {"context": make_hctx()}
        res_s = HarnessCompactStep().execute(ctx_s, {"keep_recent": 1, "force": True})
        self.assertEqual(res_s.actual["resolved_strategy"], "rule")

    def test_hybrid_fold_skips_llm_when_folding_suffices(self) -> None:
        hctx = normalize_context({
            "messages": [
                {"role": "user", "content": "read big file"},
                {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "name": "fs_read", "arguments": {}}]},
                {"role": "tool", "name": "fs_read", "tool_call_id": "c1", "content": "X" * 6000},
                {"role": "user", "content": "recent 1"},
                {"role": "assistant", "content": "recent 2"},
            ]
        })
        with patch("wirek.plugins.harness.compaction.call_provider") as mock_llm:
            res = compact_context_in_place(
                hctx,
                max_tokens_threshold=600,
                max_messages=99,
                keep_recent=2,
                strategy="hybrid",
            )
            mock_llm.assert_not_called()
        self.assertTrue(res["compacted"])
        self.assertEqual(res["strategy_used"], "hybrid_fold")
        self.assertLess(res["after_tokens"], res["before_tokens"])

    def test_hybrid_calls_llm_with_custom_prompt_and_falls_back(self) -> None:
        hctx = normalize_context({
            "messages": [
                {"role": "user", "content": "msg " * 60},
                {"role": "assistant", "content": "ans " * 60},
                {"role": "user", "content": "msg2 " * 60},
                {"role": "assistant", "content": "ans2 " * 60},
                {"role": "user", "content": "latest"},
            ]
        })
        captured_sys: list[str] = []

        def fake_call_provider(*, hctx: dict, **kwargs):
            blk = hctx["system"][0]
            captured_sys.append(str(blk.get("text") if isinstance(blk, dict) else blk))
            return SimpleNamespace(text="KEY_FACT: preserved")

        with patch("wirek.plugins.harness.compaction.call_provider", side_effect=fake_call_provider):
            res = compact_context_in_place(
                hctx,
                keep_recent=1,
                strategy="hybrid",
                summary_prompt="Keep API endpoints only.",
                force=True,
            )
        self.assertTrue(res["compacted"])
        self.assertEqual(res["strategy_used"], "hybrid")
        self.assertEqual(captured_sys[0], "Keep API endpoints only.")
        self.assertIn("KEY_FACT: preserved", hctx["messages"][0]["content"])

        # Fallback on provider error
        with patch("wirek.plugins.harness.compaction.call_provider", side_effect=RuntimeError("boom")):
            res_fb = compact_context_in_place(
                hctx,
                keep_recent=1,
                strategy="llm",
                force=True,
            )
        self.assertTrue(res_fb["compacted"])
        self.assertEqual(res_fb["strategy_used"], "rule_fallback")

    def test_compact_step_spine_and_cache_clear(self) -> None:
        hctx = normalize_context({
            "messages": [
                {"role": "user", "content": "old 1 " * 40},
                {"role": "assistant", "content": "old 2 " * 40},
                {"role": "user", "content": "recent"},
            ]
        })
        ctx = RunContext(run_id="r_cmp", initial_vars={"_fs_read_cache": {"k": "v"}})
        ctx.vars["last"] = {"context": hctx}
        res = HarnessCompactStep().execute(ctx, {"strategy": "rule", "keep_recent": 1, "force": True})
        self.assertTrue(res.ok)
        self.assertTrue(res.actual["compacted"])
        self.assertEqual(res.actual["strategy_used"], "rule")
        self.assertEqual(ctx.vars["_fs_read_cache"], {})
        self.assertIn("context", res.actual)
        self.assertEqual(res.views[0]["kind"], "kv")

    def test_runtime_yields_to_mounted_compact_hook(self) -> None:
        reg = get_default_registry(auto_discover=True)
        hctx = normalize_context({
            "messages": [
                {"role": "user", "content": "long " * 200},
                {"role": "assistant", "content": "reply " * 200},
                {"role": "user", "content": "now"},
            ]
        })
        ctx = RunContext(run_id="r_rt", initial_vars={"llm_provider": "openai_compatible", "llm_api_key": "k"})
        ctx.registry = reg
        ctx.current_node_id = "agent"
        ctx.graph = {
            "nodes": {
                "agent": {"id": "agent", "action": "harness.agent", "label": "A"},
                "cmp": {
                    "id": "cmp",
                    "action": "harness.compact",
                    "label": "自定义压缩",
                    "params": {"strategy": "rule", "max_tokens_threshold": 10, "keep_recent": 1, "force": True},
                },
            },
            "edges": [{"from": "agent", "to": "cmp", "port": "hook"}],
            "out_edges": {"agent": {"hook": ["cmp"]}},
        }
        rt = AgentRuntime(
            ctx=ctx,
            reg=reg,
            root_dir=Path.cwd(),
            project_id="default",
            hctx=hctx,
            params={"auto_compact_tokens": 10, "keep_recent": 1, "max_turns": 2},
            owner_node_id="agent",
        )
        fake_llm_res = SimpleNamespace(
            text="DONE",
            tool_calls=[],
            usage={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
            stop_reason="stop",
            thinking=[],
            raw=None,
        )
        with (
            patch("wirek.plugins.harness.runtime.compact_context_in_place") as mock_builtin_cmp,
            patch("wirek.plugins.harness.runtime.call_provider", return_value=fake_llm_res),
        ):
            res = rt.run()
            self.assertTrue(res.ok, res.error)
            # Built-in auto_compact must be skipped because harness.compact hook is mounted
            mock_builtin_cmp.assert_not_called()
        self.assertGreaterEqual(int(hctx["meta"].get("compactions") or 0), 1)
        self.assertLessEqual(estimate_context_tokens(hctx), 200)


if __name__ == "__main__":
    unittest.main()
