# -*- coding: utf-8 -*-
"""Team 最小原语与可认领任务板/门禁/瘦信封回传单元测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from wirek.core.contracts import StepPlugin, StepResult
from wirek.core.registry import PluginRegistry
from wirek.plugins.control import register as register_control
from wirek.plugins.harness import register as register_harness
from wirek.plugins.harness.flow_runner import run_flow_by_id
from wirek.plugins.notify import register as register_notify


class _DummyGateStep(StepPlugin):
    action = "test.gate"
    label = "测试门禁"
    group = "测试"
    ports = ["out"]
    params_schema = {"type": "object", "properties": {"allow": {"type": "boolean"}, "reason": {"type": "string"}}}

    def execute(self, ctx, params):
        allow = bool(params.get("allow", True))
        reason = str(params.get("reason") or "")
        return StepResult(
            ok=allow,
            actual={"allow": allow, "reason": reason, "seen_task_id": getattr(ctx, "vars", {}).get("task_id")},
            error="" if allow else reason,
            next_port="out",
        )


class TestTeamPrimitives(unittest.TestCase):
    def setUp(self) -> None:
        self.reg = PluginRegistry()
        register_control(self.reg)
        register_notify(self.reg)
        register_harness(self.reg)
        self.reg.register_step(_DummyGateStep())

    def test_notify_mailbox_send_read_mark_and_broadcast(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = SimpleNamespace(vars={"project_dir": tmp}, resources={}, run_id="run_1")
            send_step = self.reg.get_step("notify.send")
            read_step = self.reg.get_step("notify.read")
            self.assertIsNotNone(send_step)
            self.assertIsNotNone(read_step)

            r1 = send_step.execute(
                ctx,
                {
                    "protocol": "mailbox",
                    "to": ["frontend"],
                    "subject": "API 契约变更",
                    "body": "新增 fields: teamName",
                },
            )
            self.assertTrue(r1.ok)
            self.assertEqual(r1.actual["protocol"], "mailbox")

            r2 = send_step.execute(
                ctx,
                {
                    "protocol": "mailbox",
                    "to": ["*"],
                    "subject": "构建通知",
                    "body": "main 分支已绿",
                },
            )
            self.assertTrue(r2.ok)

            b_unread = read_step.execute(ctx, {"recipient": "backend", "unread_only": True, "mark_read": True})
            self.assertTrue(b_unread.ok)
            self.assertEqual(b_unread.actual["count"], 1)
            self.assertEqual(b_unread.actual["messages"][0]["subject"], "构建通知")
            self.assertEqual(b_unread.meta["views"][0]["kind"], "notify_mailbox")

            b_again = read_step.execute(ctx, {"recipient": "backend", "unread_only": True, "mark_read": True})
            self.assertEqual(b_again.actual["count"], 0)

            f_unread = read_step.execute(ctx, {"recipient": "frontend", "unread_only": True, "mark_read": True})
            self.assertEqual(f_unread.actual["count"], 2)
            self.assertEqual(f_unread.actual["messages"][0]["subject"], "API 契约变更")
            self.assertTrue((Path(tmp) / ".wirek" / "mailbox" / "mailbox.jsonl").is_file())

    def test_harness_arbitrate_strategies_and_conflicts(self) -> None:
        arb = self.reg.get_step("harness.arbitrate")
        self.assertIsNotNone(arb)
        ctx = SimpleNamespace(vars={}, resources={}, run_id="run_2")

        ok_res = arb.execute(
            ctx,
            {
                "strategy": "all_pass",
                "candidates": [
                    {
                        "name": "backend",
                        "ok": True,
                        "usage": {"total_tokens": 300},
                        "worktree": {"changed_files": ["M  src/api.py"]},
                    },
                    {
                        "name": "frontend",
                        "ok": True,
                        "usage": {"prompt_tokens": 120, "completion_tokens": 80},
                        "worktree": {"changed_files": ["M  src/ui.tsx"]},
                    },
                ],
            },
        )
        self.assertTrue(ok_res.ok)
        self.assertEqual(ok_res.next_port, "pass")
        self.assertFalse(ok_res.actual["has_conflicts"])
        self.assertEqual(ok_res.actual["total_tokens"], 500)
        self.assertEqual(ok_res.meta["views"][0]["kind"], "harness_arbitrate")

        conflict_res = arb.execute(
            ctx,
            {
                "strategy": "all_pass",
                "candidates": [
                    {"name": "dev_a", "ok": True, "worktree": {"changed_files": ["M  src/shared.py"]}},
                    {"name": "dev_b", "ok": True, "worktree": {"changed_files": ["?? src/shared.py"]}},
                ],
            },
        )
        self.assertFalse(conflict_res.ok)
        self.assertEqual(conflict_res.next_port, "fail")
        self.assertTrue(conflict_res.actual["has_conflicts"])
        self.assertEqual(conflict_res.actual["conflicts"][0]["file"], "src/shared.py")

        warn_res = arb.execute(
            ctx,
            {
                "strategy": "all_pass",
                "on_conflict": "warn",
                "candidates": [
                    {"name": "dev_a", "ok": True, "worktree": {"changed_files": ["M  src/shared.py"]}},
                    {"name": "dev_b", "ok": True, "worktree": {"changed_files": ["M  src/shared.py"]}},
                ],
            },
        )
        self.assertTrue(warn_res.ok)
        self.assertTrue(warn_res.actual["has_conflicts"])

        maj_res = arb.execute(
            ctx,
            {
                "strategy": "majority_pass",
                "check_conflicts": False,
                "candidates": [
                    {"name": "a", "ok": True, "score": 0.7},
                    {"name": "b", "ok": False, "score": 0.9},
                    {"name": "c", "ok": True, "score": 0.85},
                ],
            },
        )
        self.assertTrue(maj_res.ok)
        self.assertEqual(maj_res.actual["passed_count"], 2)

        best_res = arb.execute(
            ctx,
            {
                "strategy": "best_score",
                "check_conflicts": False,
                "candidates": [
                    {"name": "a", "ok": True, "score": 0.7},
                    {"name": "b", "ok": False, "score": 0.99},
                    {"name": "c", "ok": True, "score": 0.85},
                ],
            },
        )
        self.assertTrue(best_res.ok)
        self.assertEqual(best_res.actual["selected"]["name"], "c")

    def test_harness_todo_depends_on_claim_next_and_task_completed_hook(self) -> None:
        todo = self.reg.get_step("harness.todo")
        self.assertIsNotNone(todo)
        ctx = SimpleNamespace(vars={}, registry=self.reg)

        # 1. set 带依赖的任务，t2 依赖 t1 自动置为 blocked
        r_set = todo.execute(
            ctx,
            {
                "mode": "set",
                "items": [
                    {"id": "t1", "title": "实现后端 API"},
                    {"id": "t2", "title": "前端联调", "depends_on": ["t1"]},
                ],
            },
        )
        self.assertTrue(r_set.ok)
        items_by_id = {x["id"]: x for x in r_set.actual["items"]}
        self.assertEqual(items_by_id["t1"]["status"], "pending")
        self.assertEqual(items_by_id["t2"]["status"], "blocked")
        self.assertEqual(r_set.actual["ready_count"], 1)

        # 2. claim_next 只认领未阻塞的 t1
        r_claim = todo.execute(ctx, {"mode": "claim_next", "owner": "dev_1"})
        self.assertTrue(r_claim.ok)
        self.assertEqual(r_claim.actual["claimed"]["id"], "t1")
        self.assertEqual(r_claim.actual["claimed"]["owner"], "dev_1")
        self.assertEqual(r_claim.actual["claimed"]["status"], "in_progress")

        # 3. 挂载拒绝型 task_completed 门禁，拦截 t1 标 done
        ctx.vars["_harness_task_completed_hooks"] = [
            {
                "node_id": "gate_fail",
                "action": "test.gate",
                "label": "stale.build 门禁",
                "event": "task_completed",
                "match_tools": [],
                "params": {"allow": False, "reason": "产物未重建"},
            }
        ]
        r_blocked = todo.execute(ctx, {"mode": "update", "id": "t1", "status": "done"})
        self.assertFalse(r_blocked.ok)
        self.assertTrue(r_blocked.actual["blocked_by_hook"])
        self.assertIn("产物未重建", r_blocked.error)
        # t1 仍为 in_progress，t2 仍为 blocked
        st_map = {x["id"]: x["status"] for x in ctx.vars["_harness_todo"]}
        self.assertEqual(st_map["t1"], "in_progress")
        self.assertEqual(st_map["t2"], "blocked")

        # 4. 门禁放行后，t1 标 done 且自动解锁 t2 为 pending
        ctx.vars["_harness_task_completed_hooks"] = [
            {
                "node_id": "gate_ok",
                "action": "test.gate",
                "label": "stale.build 门禁",
                "event": "task_completed",
                "match_tools": [],
                "params": {"allow": True},
            }
        ]
        r_done = todo.execute(ctx, {"mode": "update", "id": "t1", "status": "done"})
        self.assertTrue(r_done.ok)
        self.assertEqual(r_done.actual.get("unlocked_ids"), ["t2"])
        r_claim2 = todo.execute(ctx, {"mode": "claim_next", "owner": "dev_2"})
        self.assertEqual(r_claim2.actual["claimed"]["id"], "t2")
        self.assertEqual(r_claim2.actual["claimed"]["owner"], "dev_2")

    def test_flow_runner_thin_envelope_explicit_output_artifact_and_bubbling(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            inline_flows = {
                "sub_explicit": {
                    "id": "sub_explicit",
                    "name": "显式出口子流程",
                    "mode": "once",
                    "nodes": [
                        {
                            "id": "n1",
                            "action": "control.output",
                            "params": {"value": {"summary": "核验完成", "passed": 12}},
                        },
                        {
                            "id": "n2",
                            "action": "control.set_var",
                            "params": {"name": "noise", "value": "trailing_step"},
                        },
                    ],
                    "edges": [{"from": "n1", "to": "n2", "port": "out"}],
                },
                "sub_large": {
                    "id": "sub_large",
                    "name": "超长输出子流程",
                    "mode": "once",
                    "nodes": [
                        {
                            "id": "n1",
                            "action": "control.output",
                            "params": {"value": "X" * 5000},
                        }
                    ],
                    "edges": [],
                },
            }
            ctx = SimpleNamespace(
                vars={"project_dir": tmp, "_inline_flows": inline_flows},
                cancel_token=None,
                on_progress=None,
            )

            # 1. 即使尾部还有其他节点，envelope 也优先取 control.output
            res1 = run_flow_by_id("sub_explicit", ctx=ctx, registry=self.reg)
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["explicit_output"], {"summary": "核验完成", "passed": 12})
            env1 = res1["envelope"]
            self.assertEqual(env1["output_source"], "control.output")
            self.assertEqual(env1["summary"], "核验完成")
            self.assertEqual(env1["data"]["passed"], 12)
            self.assertEqual(env1["metrics"]["depth"], 1)

            # 2. 超长输出自动落盘 Artifact，只传引用
            res2 = run_flow_by_id("sub_large", ctx=ctx, registry=self.reg, max_inline_chars=500)
            self.assertTrue(res2["ok"])
            env2 = res2["envelope"]
            self.assertEqual(len(env2["artifact_refs"]), 1)
            self.assertIn("artifact_id", env2["data"])
            self.assertEqual(ctx.vars["_harness_bubbled_metrics"]["calls"], 2)
            self.assertEqual(ctx.vars["_harness_bubbled_metrics"]["max_depth"], 1)


if __name__ == "__main__":
    unittest.main()
