# -*- coding: utf-8 -*-
"""内核并发域探测（characterization probe，不改生产代码）。

背景：内核的隔离域只有两种——节点级串行、以及 `parallel: true` 的 fan-out 分支。
harness 引入了第三种用法：**单个节点内部用线程池并发调用 `ctx.call`**，而内核从未
对这条路径承诺过任何线程安全。本文件用可执行断言把当前行为固定下来，作为后续
"让并发变安全"的设计依据。

四个探针：
  P1 `ctx.call` 的 `_call_depth` 计数是否线程安全（是否泄漏 / 误触发深度上限）
  P2 叶子线程对 `ctx.vars` 的 read-modify-write 是否丢更新
  P3 `_begin_sub_steps` / `_end_sub_steps` 帧栈在并发下是否串帧
  P4 fan-out 分支合并时，累计型账本 `_agent_budget` 是否被覆盖而非累加

运行：
    uv run python -m unittest tests.test_kernel_concurrency_probe -v
"""
from __future__ import annotations

import sys
import threading
import time
import unittest
from typing import Any

from wirek.core.contracts import StepPlugin, StepResult
from wirek.core.context import RunContext
from wirek.core.engine import GenericEngine
from wirek.core.registry import PluginRegistry

_THREADS = 8
_ITERS = 400


class NoopStep(StepPlugin):
    """最小调用：只为了让 ctx.call 走完整总线（校验 + 追踪 + 深度计数）。"""

    action = "probe.noop"
    label = "探测空转"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        time.sleep(0)
        return StepResult(ok=True, actual={"ok": True})


class TaggedStep(StepPlugin):
    action = "probe.tagged"
    label = "探测打标"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        time.sleep(0.002)
        return StepResult(ok=True, actual={"tag": str(params.get("tag") or "")})


class NestStep(StepPlugin):
    """可重入调用：模拟 harness 里 subflow_tool → run_flow_by_id → ctx.call 的嵌套路径。"""

    action = "probe.nest"
    label = "探测嵌套调用"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        depth = int(params.get("depth") or 1)
        if depth > 1:
            time.sleep(0.002)
            inner = ctx.call("probe.nest", {"depth": depth - 1})
            if not inner.ok:
                return inner
        return StepResult(ok=True, actual={"depth": depth})


class VarIncrStep(StepPlugin):
    """非原子 read-modify-write：模拟任意插件在并发下直接写共享变量。"""

    action = "probe.var_incr"
    label = "探测计数自增"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        ctx.vars["probe_counter"] = int(ctx.vars.get("probe_counter", 0)) + 1
        return StepResult(ok=True, actual={"counter": ctx.vars["probe_counter"]})


class BudgetWriteStep(StepPlugin):
    """模拟 harness 账本写入：整字典替换，而不是累加。"""

    action = "probe.budget_write"
    label = "探测预算写入"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        tokens = int(params.get("tokens") or 0)
        ctx.vars["_agent_budget"] = {"tokens": tokens, "calls": 1}
        return StepResult(ok=True, actual={"tokens": tokens})


class BudgetReadStep(StepPlugin):
    action = "probe.budget_read"
    label = "探测预算读取"

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        return StepResult(ok=True, actual={"budget": dict(ctx.vars.get("_agent_budget") or {})})


class TestKernelConcurrencyProbe(unittest.TestCase):
    def setUp(self) -> None:
        # 把 GIL 切换间隔压到极小，让数据竞争从"偶发"变成"稳定可观测"
        self._old_switch = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        self.reg = PluginRegistry()
        for step in (NoopStep(), TaggedStep(), VarIncrStep(), BudgetWriteStep(), BudgetReadStep(), NestStep()):
            self.reg.register_step(step)

    def tearDown(self) -> None:
        sys.setswitchinterval(self._old_switch)

    def _ctx(self) -> RunContext:
        return RunContext(run_id="probe", registry=self.reg)

    def test_p1_call_depth_counts_global_concurrency_as_nesting(self):
        """P1：N 个线程各做 1 次顶层 ctx.call，深度语义上恒应为 1；实际被累加成了全局并发数。"""
        n = 32
        ctx = self._ctx()
        observed: list[int] = []
        failures: list[str] = []
        lock = threading.Lock()

        class ObservedStep(NoopStep):
            def execute(self, inner_ctx: Any, params: dict[str, Any]) -> StepResult:
                with lock:
                    observed.append(int(inner_ctx._call_depth))
                return super().execute(inner_ctx, params)

        reg = PluginRegistry()
        reg.register_step(ObservedStep())
        ctx.registry = reg
        barrier = threading.Barrier(n)

        def worker() -> None:
            barrier.wait()
            res = ctx.call("probe.noop")
            if not res.ok:
                with lock:
                    failures.append(str(res.error))

        threads = [threading.Thread(target=worker) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(
            failures,
            [],
            f"{len(failures)}/{n} 次纯并发（非嵌套）调用被伪深度上限拒绝：{failures[:2]}",
        )
        self.assertEqual(
            max(observed) if observed else 0,
            1,
            f"顶层调用的深度读数达到 {max(observed)}（期望 1），说明深度被当成全局并发计数",
        )

    def test_p5_nested_calls_under_leaf_concurrency_trip_depth_limit(self):
        """P5：8 线程 × 5 层嵌套 = 全局计数 40 > 16，触发与真实嵌套无关的伪深度超限。"""
        n, per_thread_depth = 8, 5
        ctx = self._ctx()
        barrier = threading.Barrier(n)
        failures: list[str] = []
        lock = threading.Lock()

        def worker() -> None:
            barrier.wait()
            res = ctx.call("probe.nest", {"depth": per_thread_depth})
            if not res.ok:
                with lock:
                    failures.append(str(res.error))

        threads = [threading.Thread(target=worker) for _ in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(
            failures,
            [],
            f"8 线程 × 5 层嵌套（真实深度仅 5）触发了 {len(failures)} 次伪深度超限：{failures[:2]}",
        )

    @unittest.expectedFailure
    def test_p2_vars_read_modify_write_loses_updates(self):
        """P2（已知缺口，待做"叶子写隔离"）：8 线程各自增 400 次，最终计数必须等于 3200。

        当前内核的 ctx.vars 是共享可变字典，read-modify-write 天然丢更新；
        在叶子并发域（leaf isolation）落地前，harness 侧已默认关闭 parallel_tools 规避。
        """
        ctx = self._ctx()
        ctx.vars["probe_counter"] = 0
        barrier = threading.Barrier(_THREADS)

        def worker() -> None:
            barrier.wait()
            for _ in range(_ITERS):
                ctx.call("probe.var_incr")

        threads = [threading.Thread(target=worker) for _ in range(_THREADS)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        expected = _THREADS * _ITERS
        self.assertEqual(
            ctx.vars["probe_counter"],
            expected,
            f"计数丢更新：实际 {ctx.vars['probe_counter']} / 期望 {expected}",
        )

    def test_p3_sub_step_frames_do_not_cross_assign(self):
        """P3：两个线程各自 push→call→pop，取回的帧必须只含自己那次调用（帧栈是全局的不是线程本地的）。"""
        ctx = self._ctx()
        a_called = threading.Event()
        b_called = threading.Event()
        frames: dict[str, list[dict[str, Any]]] = {}

        def worker_a() -> None:
            ctx._begin_sub_steps()
            ctx.call("probe.tagged", {"tag": "A"})
            a_called.set()
            b_called.wait(5)
            frames["A"] = ctx._end_sub_steps()

        def worker_b() -> None:
            a_called.wait(5)
            ctx._begin_sub_steps()
            ctx.call("probe.tagged", {"tag": "B"})
            b_called.set()
            frames["B"] = ctx._end_sub_steps()

        ta = threading.Thread(target=worker_a)
        tb = threading.Thread(target=worker_b)
        ta.start(); tb.start()
        ta.join(); tb.join()

        for tag in ("A", "B"):
            frame = frames.get(tag) or []
            self.assertEqual(
                len(frame),
                1,
                f"线程 {tag} 取回的帧含 {len(frame)} 条记录（期望 1），帧栈发生串帧：{frame}",
            )
            self.assertEqual(
                str((frame[0].get("params") or {}).get("tag")),
                tag,
                f"线程 {tag} 拿到了别人的记录：{frame[0].get('params')}",
            )

    def test_p4_fanout_budget_ledger_is_overwritten(self):
        """P4：fan-out 两个分支各写 100/200 token，合并后账本应为 300，而非其中一个分支的值。"""
        engine = GenericEngine(self.reg)
        plan = {
            "id": "probe_fanout_budget",
            "nodes": [
                {"id": "fan", "action": "probe.noop", "params": {}, "parallel": True},
                {"id": "a", "action": "probe.budget_write", "params": {"tokens": 100}},
                {"id": "b", "action": "probe.budget_write", "params": {"tokens": 200}},
                {"id": "join", "action": "probe.budget_read", "params": {}, "join_mode": "all"},
            ],
            "edges": [
                {"from": "fan", "to": "a", "port": "out"},
                {"from": "fan", "to": "b", "port": "out"},
                {"from": "a", "to": "join", "port": "out"},
                {"from": "b", "to": "join", "port": "out"},
            ],
        }
        res = engine.run(plan)
        self.assertTrue(res["summary"]["ok"], res["summary"])

        join_steps = [s for s in res["steps"] if s.get("node_id") == "join" or s.get("id") == "join"]
        self.assertTrue(join_steps, f"未找到 join 节点记录: {[s.get('node_id') for s in res['steps']]}")
        budget = (join_steps[-1].get("actual") or {}).get("budget") or {}

        self.assertEqual(
            int(budget.get("tokens") or 0),
            300,
            f"预算账本被覆盖：合并后 tokens={budget.get('tokens')}（期望 300）",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
