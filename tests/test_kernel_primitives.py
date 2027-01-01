# -*- coding: utf-8 -*-
"""第一课验证：内核 4 项基础原语（Actor / InputHandler / StepMiddleware / VarReducer）。"""
from __future__ import annotations

import threading
import time
import unittest
from typing import Any

from wirek.core import Actor, GenericEngine, PluginRegistry, StepPlugin, StepResult
from wirek.runtime import JobManager


class _AskStep(StepPlugin):
    action = "demo.ask"
    label = "询问审批"
    ports = ["out"]

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        resp = ctx.request_input({"kind": "decision", "title": "确认发布？"}, timeout_s=5.0)
        if resp.get("unsupported"):
            return StepResult(ok=False, error="unsupported")
        return StepResult(ok=True, actual=resp.get("choice", ""), output_var=resp)


class _AddScoreStep(StepPlugin):
    action = "demo.add_score"
    label = "累加分数"
    ports = ["out"]

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        delta = int(params.get("delta", 1))
        ctx.vars["score"] = int(ctx.vars.get("score", 0)) + delta
        return StepResult(ok=True, actual=ctx.vars["score"], output_var=ctx.vars["score"])


class _EchoActorStep(StepPlugin):
    action = "demo.echo_actor"
    label = "读取执行身份"
    ports = ["out"]

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        val = f"{ctx.actor.kind}:{ctx.actor.id}:{params.get('tag', '')}"
        return StepResult(ok=True, actual=val, output_var=val)


class KernelPrimitivesTests(unittest.TestCase):
    def test_request_input_works_with_plan_and_step_timeout(self) -> None:
        """即使配置了 plan.timeout_s 和 node.timeout_s，派生 CancelToken 也不再破坏 request_input。"""
        reg = PluginRegistry()
        reg.register_step(_AskStep())
        engine = GenericEngine(reg)
        jm = JobManager()

        plan = {
            "id": "ask_with_timeout",
            "timeout_s": 10,
            "nodes": [
                {"id": "n1", "action": "demo.ask", "timeout_s": 5},
            ],
            "edges": [],
        }
        job = jm.start(engine, plan)
        job_id = job["job_id"]

        # 后台等待进入 waiting_input 后提交审批
        deadline = time.monotonic() + 3.0
        submitted = False
        while time.monotonic() < deadline:
            snap = jm.get(job_id, include_result=False)
            if snap and snap.get("pending_input"):
                submitted = jm.submit_input(
                    job_id,
                    {"prompt_id": snap["pending_input"]["prompt_id"], "choice": "approve"},
                )
                break
            time.sleep(0.02)

        self.assertTrue(submitted, "应成功进入 waiting_input 并提交响应")
        done = jm.wait(job_id, timeout_s=5.0)
        self.assertIsNotNone(done)
        self.assertEqual(done["status"], "completed")
        self.assertEqual(done["result"]["steps"][0]["actual"], "approve")

    def test_step_middleware_can_intercept_and_short_circuit(self) -> None:
        """插件通过 StepMiddleware 拦截节点：可改参、记录、甚至不执行原步骤直接短路返回。"""
        reg = PluginRegistry()
        reg.register_step(_EchoActorStep())
        trace: list[str] = []

        def _audit_mw(ctx, node, params, call_next):
            trace.append(f"before:{node['id']}")
            res = call_next(ctx, {**params, "tag": "audited"})
            trace.append(f"after:{node['id']}")
            return res

        def _block_agent_mw(ctx, node, params, call_next):
            if node["id"] == "blocked" and ctx.actor.kind == "agent":
                return StepResult(ok=False, error="agent 禁止执行该高危节点")
            return call_next(ctx, params)

        reg.register_step_middleware("audit", _audit_mw, order=10)
        reg.register_step_middleware("policy", _block_agent_mw, order=20)

        engine = GenericEngine(reg)
        plan = {
            "id": "mw_demo",
            "nodes": [
                {"id": "ok_node", "action": "demo.echo_actor"},
                {"id": "blocked", "action": "demo.echo_actor"},
            ],
            "edges": [{"from": "ok_node", "to": "blocked", "port": "out"}],
        }
        out = engine.run(plan, actor=Actor(id="mcp-bot", kind="agent", scopes=("read",)))
        self.assertEqual(out["manifest"]["actor"]["id"], "mcp-bot")
        self.assertEqual(out["manifest"]["actor"]["kind"], "agent")
        self.assertEqual(out["steps"][0]["actual"], "agent:mcp-bot:audited")
        self.assertFalse(out["steps"][1]["ok"])
        self.assertIn("agent 禁止执行", out["steps"][1]["error"])
        self.assertEqual(trace, ["before:ok_node", "after:ok_node", "before:blocked", "after:blocked"])

    def test_var_reducer_merges_parallel_branches_without_hardcoding(self) -> None:
        """并行分支通过注册 VarReducer 累加变量，不再需要在 runner.py 里写死变量名。"""
        reg = PluginRegistry()
        reg.register_step(_AddScoreStep())
        reg.register_step(_EchoActorStep())

        def _sum_delta(base_val: Any, cur_val: Any, branch_val: Any) -> int:
            base_i = int(base_val or 0)
            cur_i = int(cur_val or base_i)
            return cur_i + (int(branch_val or 0) - base_i)

        reg.register_var_reducer("score", _sum_delta)

        engine = GenericEngine(reg)
        plan = {
            "id": "parallel_reducer_demo",
            "vars": {"score": 10},
            "nodes": [
                {"id": "start", "action": "demo.echo_actor", "parallel": True},
                {"id": "b1", "action": "demo.add_score", "params": {"delta": 3}},
                {"id": "b2", "action": "demo.add_score", "params": {"delta": 7}},
                {"id": "end", "action": "demo.echo_actor", "params": {"tag": "{{score}}"}},
            ],
            "edges": [
                {"from": "start", "to": "b1", "port": "out"},
                {"from": "start", "to": "b2", "port": "out"},
                {"from": "b1", "to": "end", "port": "out"},
                {"from": "b2", "to": "end", "port": "out"},
            ],
        }
        out = engine.run(plan, actor=Actor(id="alice", kind="human"))
        self.assertTrue(out["summary"]["ok"])
        self.assertEqual(out["extra"]["parallel_conflicts"], [])
        end_rec = [s for s in out["steps"] if s["node_id"] == "end"][0]
        # 初始 10 + 分支1(+3) + 分支2(+7) = 20，且 Actor 透传到了并行分支
        self.assertEqual(end_rec["actual"], "human:alice:20")


if __name__ == "__main__":
    unittest.main()
