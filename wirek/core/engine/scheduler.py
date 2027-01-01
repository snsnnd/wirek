# -*- coding: utf-8 -*-
"""显式 DAG 队列调度器（wirek.core.engine.scheduler）。

用显式工作队列（worklist）替代深层递归 DFS：
  - 普通节点跳转不再消耗 Python 调用栈，彻底解除 40 层图深度硬限制；
  - 将图调度、控制流节点（loop / for_each / while / call_flow）与普通插件执行解耦为独立方法。
"""
from __future__ import annotations

import json
import random
import threading
from pathlib import Path
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from ..context import RunContext, _MISSING, resolve_var_path
from ..contracts import StepResult, record_ok
from ..expr import safe_eval_expr
from ..runtime_registry import RuntimeRegistry
from ..utils import redact_sensitive, validate_params
from ..views import derive_views
from .graph import (
    DEFAULT_MAX_CALL_DEPTH,
    DEFAULT_MAX_LOOPS,
    DEFAULT_MAX_PARALLEL_WORKERS,
    DEFAULT_MAX_STEPS,
    HARD_MAX_LOOPS,
    _enrich_image_previews,
    _exec_with_timeout,
    _find_undefined_vars,
    normalize_graph,
)


class DAGExecutor:
    """单次图执行器（显式 worklist 调度，支持串行/并行扇出、汇合去重与控制流子调度）。"""

    def __init__(
        self,
        *,
        registry: RuntimeRegistry,
        ctx: RunContext,
        plan: dict[str, Any],
        exec_plan_body: Callable[..., tuple[list[dict[str, Any]], bool, bool, bool]],
        flow_loader: Callable[[str], dict[str, Any]] | None = None,
        env_loader: Callable[[str], dict[str, Any]] | None = None,
        branch: str = "",
        start_no: int = 1,
        max_steps: int = DEFAULT_MAX_STEPS,
        default_on_error: str = "continue",
        subflows: dict[str, dict[str, Any]] | None = None,
        call_depth: int = 0,
        ignore_cancel: bool = False,
        stop_event: threading.Event | None = None,
        root_dir: Any = None,
        allow_external_dataset: bool = True,
    ) -> None:
        self.registry = registry
        self.ctx = ctx
        self.plan = plan
        self._exec_plan_body = exec_plan_body
        self.flow_loader = flow_loader
        self.env_loader = env_loader
        self.branch = branch
        self.max_steps = max_steps
        self.default_on_error = default_on_error
        self.subflows = subflows or {}
        self.call_depth = call_depth
        self.ignore_cancel = ignore_cancel
        self.stop_event = stop_event
        self.root_dir = root_dir
        self.allow_external_dataset = allow_external_dataset

        nodes, edges = normalize_graph(plan)
        self.linear_plan = bool(plan.get("_linear")) or (not plan.get("nodes") and bool(plan.get("steps")))
        self.node_map: dict[str, dict[str, Any]] = {
            n["id"]: n for n in nodes if isinstance(n, dict) and n.get("id")
        }
        self.out_edges: dict[str, dict[str, list[str]]] = {}
        self.in_edges: dict[str, list[str]] = {nid: [] for nid in self.node_map}
        self.in_deg: dict[str, int] = {nid: 0 for nid in self.node_map}
        for e in edges:
            fr, to, port = e.get("from", ""), e.get("to", ""), e.get("port") or "out"
            if fr in self.node_map and to in self.node_map:
                self.out_edges.setdefault(fr, {}).setdefault(port, []).append(to)
                self.in_edges.setdefault(to, []).append(fr)
                self.in_deg[to] = self.in_deg.get(to, 0) + 1

        self.ctx.graph = {"nodes": self.node_map, "edges": edges, "out_edges": self.out_edges}
        self.records: list[dict[str, Any]] = []
        self.state: dict[str, Any] = {
            "n": start_no,
            "stop": False,
            "truncated": False,
            "parallel_conflicts": [],
        }
        self.state_lock = ctx._state_lock

    # ---- 基础辅助 ----
    def _is_cancelled(self) -> bool:
        if self.ignore_cancel:
            return False
        if self.stop_event is not None and self.stop_event.is_set() and not self.ctx.cancel_token.cancelled:
            self.ctx.cancel_token.cancel("stop_event")
        return self.ctx.cancel_token.cancelled

    def _reachable(self, starts: list[str]) -> set[str]:
        seen: set[str] = set()
        stack = list(starts)
        while stack:
            cur = stack.pop()
            if cur in seen or cur not in self.node_map:
                continue
            seen.add(cur)
            for tgts in self.out_edges.get(cur, {}).values():
                for t in tgts:
                    if t not in seen:
                        stack.append(t)
        return seen

    def _is_join_node(self, nid: str) -> bool:
        nd = self.node_map.get(nid) or {}
        return bool(nd.get("join") or self.in_deg.get(nid, 0) > 1)

    def _emit_rec(
        self,
        target_ctx: RunContext,
        nid: str,
        action: str,
        label: str,
        params: dict[str, Any],
        res: StepResult,
        cur_branch: str,
    ) -> None:
        with self.state_lock:
            step_no = self.state["n"]
            self.state["n"] += 1
        safe_params = redact_sensitive(params)
        rec = res.to_record(step_no, nid, action, label, safe_params, branch=cur_branch)
        rec["actual"] = redact_sensitive(rec.get("actual"))
        if rec.get("error"):
            rec["error"] = redact_sensitive(rec["error"])
        if rec.get("meta"):
            rec["meta"] = redact_sensitive(rec["meta"])
        saved_files: list[str] = []
        per_att_saved: list[str] = []
        if getattr(res, "views", None):
            rec["views"] = [dict(v) for v in res.views if isinstance(v, dict)]
        else:
            derived = derive_views(res.actual, title=label or action)
            if derived:
                rec["views"] = derived
        for att in res.attachments:
            att_saved = target_ctx.emit_attachment(att, step_no)
            saved_files.extend(att_saved)
            per_att_saved.append(att_saved[0] if att_saved else "")
        if saved_files:
            rec["saved_files"] = saved_files
        _enrich_image_previews(rec, res.attachments, per_att_saved)
        try:
            written = target_ctx.node_writes(nid)
        except Exception:
            written = []
        if written:
            rec.setdefault("meta", {})
            if isinstance(rec["meta"], dict):
                rec["meta"]["var_writes"] = written
        with self.state_lock:
            self.records.append(rec)
        target_ctx.emit_step(rec)
        for m in res.measurements:
            target_ctx.emit_metric(m, step_no)
        ckpt_cb = getattr(self.ctx, "_on_checkpoint", None)
        if self.call_depth == 0 and callable(ckpt_cb) and not (isinstance(res.meta, dict) and res.meta.get("resumed")):
            try:
                ckpt_cb({
                    "step_seq": step_no,
                    "node_id": nid,
                    "next_port": res.next_port,
                    "ok": res.ok,
                    "vars": dict(target_ctx.vars),
                })
            except Exception:
                pass

    def _merge_branch_vars(
        self,
        parent_ctx: RunContext,
        base_vars: dict[str, Any],
        branch_results: list[tuple[int, dict[str, Any]]],
    ) -> None:
        written_by: dict[str, tuple[int, Any]] = {}
        for b_idx, b_vars in branch_results:
            for k, v in b_vars.items():
                changed = (k not in base_vars) or (base_vars[k] != v)
                if not changed:
                    continue
                if k == "last":
                    parent_ctx.vars[k] = v
                    continue
                reducer = self.registry.get_var_reducer(k)
                if reducer is not None:
                    parent_ctx.vars[k] = reducer(base_vars.get(k), parent_ctx.vars.get(k, base_vars.get(k)), v)
                    continue
                if (k == "_agent_control_usage" or parent_ctx.var_merge_policy(k) == "sum_by_key") and isinstance(v, dict):
                    base_d = base_vars.get(k) if isinstance(base_vars.get(k), dict) else {}
                    cur_d = parent_ctx.vars.get(k) if isinstance(parent_ctx.vars.get(k), dict) else dict(base_d)
                    merged_d = dict(cur_d)
                    for fk, fv in v.items():
                        if isinstance(fv, (int, float)):
                            base_f = base_d.get(fk, 0) if isinstance(base_d.get(fk), (int, float)) else 0
                            cur_f = cur_d.get(fk, base_f) if isinstance(cur_d.get(fk), (int, float)) else base_f
                            merged_d[fk] = cur_f + (fv - base_f)
                    parent_ctx.vars[k] = merged_d
                    continue
                if k in written_by and written_by[k][1] != v:
                    prev_idx, prev_val = written_by[k]
                    msg = f"并行分支变量冲突: '{k}' (分支 p{prev_idx + 1}={prev_val!r} vs p{b_idx + 1}={v!r})，已按分支顺序取 p{b_idx + 1}"
                    with self.state_lock:
                        self.state["parallel_conflicts"].append(msg)
                    parent_ctx.log("kernel", msg)
                written_by[k] = (b_idx, v)
                parent_ctx.vars[k] = v

    # ---- 显式 worklist 核心调度 ----
    def _enqueue_targets(
        self,
        worklist: list[tuple[Any, ...]],
        targets: list[str],
        from_nid: str,
        *,
        parallel: bool = False,
        max_workers: int = DEFAULT_MAX_PARALLEL_WORKERS,
    ) -> None:
        if not targets:
            return
        if len(targets) == 1:
            worklist.append(("visit", targets[0], from_nid))
            return
        if parallel:
            worklist.append(("parallel", list(targets), from_nid, max_workers))
            return
        # 串行多分支：逆序压入 worklist，使弹出顺序与 targets 一致，并在兄弟分支间延迟共享汇合节点
        local_deferred: list[str] = []
        worklist.append(("flush_defer", local_deferred))
        for idx in range(len(targets) - 1, -1, -1):
            tgt = targets[idx]
            rem_reach = self._reachable(targets[idx + 1 :]) if idx + 1 < len(targets) else set()
            if rem_reach:
                worklist.append(("pop_defer",))
            worklist.append(("visit", tgt, from_nid))
            if rem_reach:
                worklist.append(("push_defer", rem_reach, local_deferred))

    def _run_worklist(
        self,
        v_ctx: RunContext,
        targets: list[str],
        cur_branch: str,
        from_nid: str = "",
        *,
        parallel: bool = False,
        max_workers: int = DEFAULT_MAX_PARALLEL_WORKERS,
        cur_joined: set[str],
        cur_arrived: dict[str, set[str]],
        d_stack: list[tuple[set[str], list[str]]],
    ) -> None:
        """纯迭代 DAG 调度循环：O(1) 调用栈深度，支持任意长度链路。"""
        worklist: list[tuple[Any, ...]] = []
        self._enqueue_targets(worklist, targets, from_nid, parallel=parallel, max_workers=max_workers)

        while worklist:
            item = worklist.pop()
            op = item[0]

            if op == "pop_defer":
                if d_stack:
                    d_stack.pop()
                continue

            if op == "push_defer":
                _, rem_reach, bucket = item
                d_stack.append((rem_reach, bucket))
                continue

            if self.state["stop"] or self._is_cancelled():
                if self._is_cancelled():
                    with self.state_lock:
                        self.state["stop"] = True
                # 清理本帧残留的 defer 压栈，保持栈平衡
                continue

            if op == "flush_defer":
                _, bucket = item
                ready_joins: list[str] = []
                flushed: set[str] = set()
                for jid in bucket:
                    if jid in flushed:
                        continue
                    flushed.add(jid)
                    nd = self.node_map.get(jid) or {}
                    if str(nd.get("join_mode") or "any").lower() == "all":
                        needed = set(self.in_edges.get(jid) or [])
                        got = cur_arrived.get(jid, set())
                        if not needed.issubset(got):
                            continue
                    ready_joins.append(jid)
                for jid in reversed(ready_joins):
                    worklist.append(("visit", jid, ""))
                continue

            if op == "parallel":
                _, p_targets, p_from, p_workers = item
                self._run_parallel(
                    v_ctx,
                    p_targets,
                    cur_branch,
                    p_from,
                    max_workers=p_workers,
                    cur_joined=cur_joined,
                    cur_arrived=cur_arrived,
                    d_stack=d_stack,
                    parent_worklist=worklist,
                )
                continue

            if op == "visit":
                _, nid, src_nid = item
                self._visit_node(
                    v_ctx,
                    nid,
                    cur_branch,
                    src_nid,
                    cur_joined=cur_joined,
                    cur_arrived=cur_arrived,
                    d_stack=d_stack,
                    worklist=worklist,
                )

    def _run_parallel(
        self,
        target_ctx: RunContext,
        targets: list[str],
        cur_branch: str,
        from_nid: str,
        *,
        max_workers: int,
        cur_joined: set[str],
        cur_arrived: dict[str, set[str]],
        d_stack: list[tuple[set[str], list[str]]],
        parent_worklist: list[tuple[Any, ...]],
    ) -> None:
        reach_counts: dict[str, int] = {}
        for t in targets:
            for rn in self._reachable([t]):
                reach_counts[rn] = reach_counts.get(rn, 0) + 1
        shared_joins = {
            rn for rn, cnt in reach_counts.items()
            if cnt >= 2 and self._is_join_node(rn)
        }
        deferred_list: list[str] = []
        base_vars = dict(target_ctx.vars)
        workers = max(1, min(len(targets), max_workers, DEFAULT_MAX_PARALLEL_WORKERS))

        def _run_one(idx: int, tgt: str) -> tuple[int, dict[str, Any]]:
            b_ctx = target_ctx.spawn_branch()
            b_tag = f"{cur_branch}[p{idx + 1}]" if cur_branch else f"p{idx + 1}"
            b_defer: list[tuple[set[str], list[str]]] = list(d_stack)
            if shared_joins:
                b_defer.append((shared_joins, deferred_list))
            b_joined = set(cur_joined)
            self._run_worklist(
                b_ctx,
                [tgt],
                b_tag,
                from_nid=from_nid,
                cur_joined=b_joined,
                cur_arrived=cur_arrived,
                d_stack=b_defer,
            )
            return idx, b_ctx.vars

        branch_outputs: list[tuple[int, dict[str, Any]]] = []
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="wirek-fanout") as pool:
            futs = [pool.submit(_run_one, idx, tgt) for idx, tgt in enumerate(targets)]
            for fut in futs:
                branch_outputs.append(fut.result())

        branch_outputs.sort(key=lambda x: x[0])
        self._merge_branch_vars(target_ctx, base_vars, branch_outputs)
        if deferred_list:
            parent_worklist.append(("flush_defer", deferred_list))

    # ---- 单节点执行与分发 ----
    def _visit_node(
        self,
        v_ctx: RunContext,
        nid: str,
        cur_branch: str,
        from_nid: str,
        *,
        cur_joined: set[str],
        cur_arrived: dict[str, set[str]],
        d_stack: list[tuple[set[str], list[str]]],
        worklist: list[tuple[Any, ...]],
    ) -> None:
        with self.state_lock:
            if self.state["stop"] or nid not in self.node_map:
                return
            if len(self.records) >= self.max_steps:
                self.state["truncated"] = True
                self.state["stop"] = True
                return
        if self._is_cancelled():
            with self.state_lock:
                self.state["stop"] = True
            return

        node = self.node_map[nid]
        if self._is_join_node(nid):
            with self.state_lock:
                if from_nid:
                    cur_arrived.setdefault(nid, set()).add(from_nid)
                for rem_reach, bucket in reversed(d_stack):
                    if nid in rem_reach:
                        if nid not in bucket:
                            bucket.append(nid)
                        return
                if nid in cur_joined:
                    return
                if str(node.get("join_mode") or "any").lower() == "all" and from_nid:
                    needed = set(self.in_edges.get(nid) or [])
                    if not needed.issubset(cur_arrived.get(nid, set())):
                        return
                cur_joined.add(nid)

        action = str(node.get("action") or "")
        raw_params = dict(node.get("params") or {})
        if node.get("resource") and "resource" not in raw_params:
            raw_params["resource"] = node["resource"]

        raw_label = str(node.get("label") or action)
        try:
            label = str(v_ctx.interpolate(raw_label)) if "{{" in raw_label else raw_label
        except Exception:
            label = raw_label

        # ---- 断点续跑跳过 ----
        resumed_map = getattr(self.ctx, "_resume_completed", None) if self.call_depth == 0 else None
        if isinstance(resumed_map, dict) and nid in resumed_map:
            saved_entry = resumed_map.get(nid) or {}
            saved_port = str(saved_entry.get("next_port") or "out")
            self._emit_rec(
                v_ctx,
                nid,
                action,
                label,
                raw_params,
                StepResult(
                    ok=True,
                    actual="resumed (from checkpoint)",
                    next_port=saved_port,
                    meta={"skipped": True, "resumed": True},
                ),
                cur_branch,
            )
            edge_map = self.out_edges.get(nid, {})
            next_tgts = edge_map.get(saved_port) or (edge_map.get("out") if saved_port != "out" else []) or []
            self._enqueue_targets(
                worklist,
                next_tgts,
                nid,
                parallel=bool(node.get("parallel", False)),
                max_workers=int(node.get("max_workers") or DEFAULT_MAX_PARALLEL_WORKERS),
            )
            return

        # ---- 条件跳过：skip_if_undefined / when ----
        skip_reason = ""
        skip_cfg = node.get("skip_if_undefined")
        if skip_cfg:
            if isinstance(skip_cfg, (list, tuple)):
                undef = [str(v) for v in skip_cfg if resolve_var_path(v_ctx.vars, str(v)) is _MISSING]
            else:
                undef = _find_undefined_vars(raw_params, v_ctx.vars)
            if undef:
                skip_reason = f"未定义变量: {', '.join(undef)}"

        if not skip_reason and node.get("when") not in (None, ""):
            when_expr = str(node["when"]).strip()
            try:
                cond_ok = bool(safe_eval_expr(when_expr, v_ctx.vars, strict=False))
            except Exception:
                cond_ok = False
            if not cond_ok:
                skip_reason = f"条件不满足: {when_expr}"

        if skip_reason:
            self._emit_rec(
                v_ctx,
                nid,
                action,
                label,
                raw_params,
                StepResult(ok=True, actual=f"skipped ({skip_reason})", meta={"skipped": True, "reason": skip_reason}),
                cur_branch,
            )
            edge_map = self.out_edges.get(nid, {})
            next_tgts = edge_map.get("out") or []
            self._enqueue_targets(
                worklist,
                next_tgts,
                nid,
                parallel=bool(node.get("parallel", False)),
                max_workers=int(node.get("max_workers") or DEFAULT_MAX_PARALLEL_WORKERS),
            )
            return

        # control.while 的 condition 需保留原始表达式，每轮动态求值
        raw_while_cond = raw_params.pop("condition", None) if action == "control.while" else None
        try:
            params = v_ctx.interpolate(raw_params)
        except Exception as exc:
            res = StepResult(ok=False, error=f"参数插值失败: {exc}")
            v_ctx.last_ok = False
            self._emit_rec(v_ctx, nid, action, label, raw_params, res, cur_branch)
            if str(node.get("on_error") or self.default_on_error) == "stop":
                with self.state_lock:
                    self.state["stop"] = True
            return
        if action == "control.while" and raw_while_cond is not None:
            params["condition"] = raw_while_cond

        on_error = str(node.get("on_error") or self.default_on_error)
        fan_parallel = bool(node.get("parallel", False))
        fan_workers = int(node.get("max_workers") or DEFAULT_MAX_PARALLEL_WORKERS)

        if action == "control.loop":
            self._exec_control_loop(v_ctx, nid, node, params, cur_branch, on_error, fan_parallel, fan_workers, worklist)
            return
        if action == "control.for_each":
            self._exec_control_for_each(v_ctx, nid, node, params, cur_branch, on_error, fan_parallel, fan_workers, worklist)
            return
        if action == "control.while":
            self._exec_control_while(v_ctx, nid, node, params, cur_branch, on_error, fan_parallel, fan_workers, worklist)
            return
        if action == "control.call_flow":
            self._exec_control_call_flow(v_ctx, nid, node, params, cur_branch, on_error, fan_parallel, fan_workers, worklist)
            return

        self._exec_plugin_step(v_ctx, nid, node, action, label, params, cur_branch, on_error, fan_parallel, fan_workers, worklist)

    # ---- 4 个独立控制流处理器 ----
    def _exec_control_loop(
        self,
        v_ctx: RunContext,
        nid: str,
        node: dict[str, Any],
        params: dict[str, Any],
        cur_branch: str,
        on_error: str,
        fan_parallel: bool,
        fan_workers: int,
        worklist: list[tuple[Any, ...]],
    ) -> None:
        label = str(node.get("label") or "循环")
        v_ctx.emit_step_start(nid, "control.loop", label, cur_branch)
        try:
            raw_cnt = int(params.get("count", 1))
        except (TypeError, ValueError):
            res = StepResult(ok=False, error=f"循环次数非法: {params.get('count')!r}")
            v_ctx.last_ok = False
            self._emit_rec(v_ctx, nid, "control.loop", label, params, res, cur_branch)
            if on_error == "stop":
                with self.state_lock:
                    self.state["stop"] = True
            return

        try:
            explicit_cap = params.get("max_loops") if params.get("max_loops") not in (None, "") else self.plan.get("max_loops")
            loop_cap = int(explicit_cap) if explicit_cap not in (None, "") else DEFAULT_MAX_LOOPS
        except (TypeError, ValueError):
            loop_cap = DEFAULT_MAX_LOOPS
        loop_cap = max(1, min(loop_cap, HARD_MAX_LOOPS))
        capped = raw_cnt > loop_cap
        count = max(0, min(raw_cnt, loop_cap))
        var_name = str(params.get("var") or "i")
        loop_res = StepResult(
            ok=not capped,
            actual=f"{count} 次",
            error=f"循环次数 {raw_cnt} 超过上限 {loop_cap}，已截断" if capped else "",
        )
        if capped:
            with self.state_lock:
                self.state["truncated"] = True
        v_ctx.last_ok = loop_res.is_ok
        self._emit_rec(v_ctx, nid, "control.loop", label, params, loop_res, cur_branch)

        body_targets = self.out_edges.get(nid, {}).get("body") or []
        for idx in range(1, count + 1):
            if self.state["stop"] or self._is_cancelled():
                break
            v_ctx.vars[var_name] = idx
            sub_branch = f"{cur_branch}[{idx}]" if cur_branch else f"loop[{idx}]"
            self._run_worklist(
                v_ctx,
                body_targets,
                sub_branch,
                from_nid=nid,
                parallel=fan_parallel,
                max_workers=fan_workers,
                cur_joined=set(),
                cur_arrived={},
                d_stack=[],
            )
        if self.state["stop"] or self._is_cancelled():
            return
        done_targets = self.out_edges.get(nid, {}).get("done") or self.out_edges.get(nid, {}).get("out") or []
        self._enqueue_targets(worklist, done_targets, nid)

    def _exec_control_for_each(
        self,
        v_ctx: RunContext,
        nid: str,
        node: dict[str, Any],
        params: dict[str, Any],
        cur_branch: str,
        on_error: str,
        fan_parallel: bool,
        fan_workers: int,
        worklist: list[tuple[Any, ...]],
    ) -> None:
        label = str(node.get("label") or "遍历集合")
        v_ctx.emit_step_start(nid, "control.for_each", label, cur_branch)
        raw_items = params.get("items")
        items_list: list[Any] | None = None
        if isinstance(raw_items, (list, tuple)):
            items_list = list(raw_items)
        elif isinstance(raw_items, str):
            try:
                parsed = json.loads(raw_items)
                if isinstance(parsed, list):
                    items_list = parsed
            except Exception:
                items_list = None
        if items_list is None:
            res = StepResult(ok=False, error=f"for_each 的 items 必须为列表或 JSON 数组，实际: {type(raw_items).__name__}")
            v_ctx.last_ok = False
            self._emit_rec(v_ctx, nid, "control.for_each", label, params, res, cur_branch)
            if on_error == "stop":
                with self.state_lock:
                    self.state["stop"] = True
            return

        try:
            explicit_fe_cap = params.get("max_items") if params.get("max_items") not in (None, "") else self.plan.get("max_loops")
            fe_cap = int(explicit_fe_cap) if explicit_fe_cap not in (None, "") else DEFAULT_MAX_LOOPS
        except (TypeError, ValueError):
            fe_cap = DEFAULT_MAX_LOOPS
        max_items = max(1, min(fe_cap, HARD_MAX_LOOPS))
        capped = len(items_list) > max_items
        run_items = items_list[:max_items]
        item_var = str(params.get("var") or "item")
        idx_var = str(params.get("index_var") or "index")
        fe_res = StepResult(
            ok=not capped,
            actual=f"{len(run_items)}/{len(items_list)} 项",
            error=f"集合长度 {len(items_list)} 超过上限 {max_items}，已截断" if capped else "",
        )
        if capped:
            with self.state_lock:
                self.state["truncated"] = True
        v_ctx.last_ok = fe_res.is_ok
        self._emit_rec(v_ctx, nid, "control.for_each", label, params, fe_res, cur_branch)

        body_targets = self.out_edges.get(nid, {}).get("body") or []
        for idx, item in enumerate(run_items, 1):
            if self.state["stop"] or self._is_cancelled():
                break
            v_ctx.vars[item_var] = item
            v_ctx.vars[idx_var] = idx
            sub_branch = f"{cur_branch}[{idx}]" if cur_branch else f"each[{idx}]"
            self._run_worklist(
                v_ctx,
                body_targets,
                sub_branch,
                from_nid=nid,
                parallel=fan_parallel,
                max_workers=fan_workers,
                cur_joined=set(),
                cur_arrived={},
                d_stack=[],
            )
        if self.state["stop"] or self._is_cancelled():
            return
        done_targets = self.out_edges.get(nid, {}).get("done") or self.out_edges.get(nid, {}).get("out") or []
        self._enqueue_targets(worklist, done_targets, nid)

    def _exec_control_while(
        self,
        v_ctx: RunContext,
        nid: str,
        node: dict[str, Any],
        params: dict[str, Any],
        cur_branch: str,
        on_error: str,
        fan_parallel: bool,
        fan_workers: int,
        worklist: list[tuple[Any, ...]],
    ) -> None:
        label = str(node.get("label") or "条件循环")
        v_ctx.emit_step_start(nid, "control.while", label, cur_branch)
        cond_expr = str(params.get("condition") or "").strip()
        try:
            explicit_w_cap = params.get("max_loops") if params.get("max_loops") not in (None, "") else self.plan.get("max_loops")
            w_cap = int(explicit_w_cap) if explicit_w_cap not in (None, "") else DEFAULT_MAX_LOOPS
            w_cap = max(1, min(w_cap, HARD_MAX_LOOPS))
            max_iters = max(1, min(int(params.get("max_iters", 50)), w_cap))
            interval_ms = max(0, int(params.get("interval_ms", 0)))
        except (TypeError, ValueError) as exc:
            res = StepResult(ok=False, error=f"while 参数非法: {exc}")
            v_ctx.last_ok = False
            self._emit_rec(v_ctx, nid, "control.while", label, params, res, cur_branch)
            if on_error == "stop":
                with self.state_lock:
                    self.state["stop"] = True
            return

        var_name = str(params.get("var") or "i")
        body_targets = self.out_edges.get(nid, {}).get("body") or []
        self._emit_rec(
            v_ctx,
            nid,
            "control.while",
            label,
            params,
            StepResult(ok=True, actual=f"condition: {cond_expr} (max={max_iters})"),
            cur_branch,
        )

        def _eval_cond() -> bool:
            eff = v_ctx.interpolate(cond_expr) if "{{" in cond_expr else cond_expr
            if isinstance(eff, bool):
                return eff
            return bool(safe_eval_expr(str(eff), v_ctx.vars, strict=v_ctx.strict_vars))

        iters = 0
        hit_limit = False
        cond_err = ""
        try:
            while True:
                if self.state["stop"] or self._is_cancelled():
                    break
                if not _eval_cond():
                    break
                if iters >= max_iters:
                    hit_limit = True
                    break
                iters += 1
                v_ctx.vars[var_name] = iters
                sub_branch = f"{cur_branch}[w{iters}]" if cur_branch else f"while[{iters}]"
                self._run_worklist(
                    v_ctx,
                    body_targets,
                    sub_branch,
                    from_nid=nid,
                    parallel=fan_parallel,
                    max_workers=fan_workers,
                    cur_joined=set(),
                    cur_arrived={},
                    d_stack=[],
                )
                if self.state["stop"] or self._is_cancelled():
                    break
                if interval_ms > 0:
                    if not self.ignore_cancel and v_ctx.cancel_token.wait(interval_ms / 1000.0):
                        with self.state_lock:
                            self.state["stop"] = True
                        break
                    if self.ignore_cancel:
                        time.sleep(interval_ms / 1000.0)
        except Exception as exc:
            cond_err = f"while 条件求值失败: {exc}"

        if hit_limit:
            with self.state_lock:
                self.state["truncated"] = True
        ok_w = (not hit_limit) and (not cond_err)
        v_ctx.last_ok = ok_w
        if not ok_w:
            err_w = cond_err or f"while 超过最大轮询次数 ({max_iters}) 仍未退出"
            self._emit_rec(
                v_ctx,
                nid,
                "control.while",
                f"{label} (异常退出)",
                params,
                StepResult(ok=False, actual=f"{iters} 轮", error=err_w),
                cur_branch,
            )
            if on_error == "stop":
                with self.state_lock:
                    self.state["stop"] = True
                return
        if self.state["stop"] or self._is_cancelled():
            return
        done_targets = self.out_edges.get(nid, {}).get("done") or self.out_edges.get(nid, {}).get("out") or []
        self._enqueue_targets(worklist, done_targets, nid)

    def _exec_control_call_flow(
        self,
        v_ctx: RunContext,
        nid: str,
        node: dict[str, Any],
        params: dict[str, Any],
        cur_branch: str,
        on_error: str,
        fan_parallel: bool,
        fan_workers: int,
        worklist: list[tuple[Any, ...]],
    ) -> None:
        fid = str(params.get("flow_id") or "").strip()
        label = str(node.get("label") or f"调用子流程 {fid}")
        v_ctx.emit_step_start(nid, "control.call_flow", label, cur_branch)
        if self.call_depth >= DEFAULT_MAX_CALL_DEPTH:
            res = StepResult(ok=False, error=f"子流程递归深度超过上限 ({DEFAULT_MAX_CALL_DEPTH})")
        else:
            sub_plan = self.subflows.get(fid)
            load_err = ""
            if sub_plan is None and self.flow_loader is not None:
                try:
                    sub_plan = self.flow_loader(fid)
                except Exception as exc:
                    load_err = f"加载子流程失败 ({fid}): {exc}"
            if load_err:
                res = StepResult(ok=False, error=load_err)
            elif sub_plan is None:
                res = StepResult(ok=False, error=f"未找到子流程: {fid}")
            else:
                sub_branch = f"{cur_branch}/{fid}" if cur_branch else f"sub:{fid}"
                with self.state_lock:
                    sub_budget = max(0, self.max_steps - len(self.records))
                    sub_start_no = self.state["n"]
                sub_env_name = str(params.get("env") or sub_plan.get("default_env") or "").strip()
                call_vars = params.get("vars") if isinstance(params.get("vars"), dict) else {}
                isolate = bool(params.get("isolate_vars", False))
                saved_vars = dict(v_ctx.vars) if (isolate or sub_env_name or call_vars) else None
                sub_extra: dict[str, Any] = {}
                if sub_env_name and self.env_loader is not None:
                    try:
                        sub_env_data = self.env_loader(sub_env_name) or {}
                        for ek, ev in (sub_env_data.get("vars") or {}).items():
                            v_ctx.vars[ek] = ev
                    except Exception as exc:
                        v_ctx.log(f"加载子流程环境 {sub_env_name} 失败: {exc}")
                if sub_plan.get("vars"):
                    for k, v in sub_plan["vars"].items():
                        v_ctx.vars.setdefault(k, v)
                for k, v in call_vars.items():
                    v_ctx.vars[k] = v
                prev_flow_id = v_ctx.vars.get("flow_id")
                v_ctx.vars["flow_id"] = str(sub_plan.get("id") or fid)
                prev_flow_output = v_ctx.vars.pop("__flow_output", _MISSING)
                sub_flow_output: Any = _MISSING
                try:
                    sub_recs, sub_stop, sub_trunc, sub_cancel = self._exec_plan_body(
                        v_ctx,
                        sub_plan,
                        branch=sub_branch,
                        start_no=sub_start_no,
                        max_steps=sub_budget,
                        default_on_error=self.default_on_error,
                        subflows=self.subflows,
                        call_depth=self.call_depth + 1,
                        stop_event=self.stop_event,
                        root_dir=self.root_dir,
                        allow_external_dataset=self.allow_external_dataset,
                        ignore_cancel=self.ignore_cancel,
                        extra_out=sub_extra,
                    )
                    sub_flow_output = v_ctx.vars.pop("__flow_output", _MISSING)
                finally:
                    if prev_flow_id is None:
                        v_ctx.vars.pop("flow_id", None)
                    else:
                        v_ctx.vars["flow_id"] = prev_flow_id
                    v_ctx.vars.pop("__flow_output", None)
                    if prev_flow_output is not _MISSING:
                        v_ctx.vars["__flow_output"] = prev_flow_output
                    if saved_vars is not None:
                        v_ctx.vars.clear()
                        v_ctx.vars.update(saved_vars)
                        if prev_flow_output is not _MISSING:
                            v_ctx.vars["__flow_output"] = prev_flow_output
                with self.state_lock:
                    self.records.extend(sub_recs)
                    self.state["n"] += len(sub_recs)
                    if sub_trunc:
                        self.state["truncated"] = True
                    if sub_stop or sub_cancel:
                        self.state["stop"] = True
                    sub_conflicts = sub_extra.get("parallel_conflicts") or []
                    if sub_conflicts:
                        self.state["parallel_conflicts"].extend(sub_conflicts)
                ok_sub = all(record_ok(r) for r in sub_recs) and not sub_stop and not sub_trunc and not sub_cancel
                ok_count = sum(1 for r in sub_recs if r.get("ok"))
                body_recs = [
                    r for r in sub_recs
                    if "teardown" not in str(r.get("branch") or "")
                    and "setup" not in str(r.get("branch") or "")
                ]
                last_rec = body_recs[-1] if body_recs else (sub_recs[-1] if sub_recs else {})
                result_value = (
                    sub_flow_output
                    if sub_flow_output is not _MISSING
                    else last_rec.get("actual", "")
                )
                sub_result = {
                    "flow_id": fid,
                    "ok": ok_sub,
                    "summary": f"{ok_count}/{len(sub_recs)} ok",
                    "total": len(sub_recs),
                    "ok_count": ok_count,
                    "result": result_value,
                    "last_node": str(last_rec.get("node_id") or ""),
                    "last_action": str(last_rec.get("action") or ""),
                    "last_label": str(last_rec.get("label") or ""),
                }
                res = StepResult(
                    ok=ok_sub,
                    actual=sub_result,
                    output_var=sub_result,
                    next_port="pass" if ok_sub else "fail",
                )
        v_ctx.last_ok = res.is_ok
        saved_val = res.output_var if res.output_var is not None else res.actual
        if res.output_var is not None:
            v_ctx.vars["last"] = res.output_var
        save_as = str(node.get("save_as") or params.get("save_as") or "").strip()
        if save_as and saved_val is not None:
            v_ctx.vars[save_as] = saved_val
        v_ctx.record_node_output(nid, saved_val)
        self._emit_rec(v_ctx, nid, "control.call_flow", label, params, res, cur_branch)
        if not res.is_ok and on_error == "stop":
            with self.state_lock:
                self.state["stop"] = True
            return
        port = res.next_port or "out"
        edge_map = self.out_edges.get(nid, {})
        targets = edge_map.get(port)
        if targets is None:
            targets = edge_map.get("out") or []
        self._enqueue_targets(worklist, targets, nid, parallel=fan_parallel, max_workers=fan_workers)

    # ---- 普通插件步骤执行 ----
    def _enter_isolation(
        self,
        ctx: RunContext,
        node: dict[str, Any],
    ) -> tuple[Any, dict[str, Any] | None, Any]:
        from ..workspace import node_isolation_spec, open_isolation
        spec = node_isolation_spec(node, self.plan)
        if not spec:
            return None, None, None
        vars_map = ctx.vars if isinstance(ctx.vars, dict) else {}
        base_raw = str(vars_map.get("_workspace_root") or vars_map.get("cwd") or "").strip()
        base_dir = Path(base_raw) if base_raw else Path.cwd()
        prev_root = vars_map.get("_workspace_root")
        handle, info = open_isolation(spec, ctx, base_dir)
        if handle is None:
            return None, info, None
        vars_map["_workspace_root"] = str(handle.path)
        vars_map["_workspace_isolation_active"] = True
        info["base_dir"] = str(base_dir)
        return handle, info, prev_root

    def _exit_isolation(
        self,
        ctx: RunContext,
        handle: Any,
        prev_root: Any,
        node: dict[str, Any],
        iso_info: dict[str, Any] | None,
    ) -> dict[str, Any]:
        from ..workspace import close_isolation
        vars_map = ctx.vars if isinstance(ctx.vars, dict) else {}
        vars_map.pop("_workspace_isolation_active", None)
        if prev_root is None:
            vars_map.pop("_workspace_root", None)
        else:
            vars_map["_workspace_root"] = prev_root
        keep = bool(node.get("keep_workspace")) if isinstance(node, dict) else False
        return close_isolation(handle, iso_info or {}, keep=keep)

    def _exec_plugin_step(
        self,
        v_ctx: RunContext,
        nid: str,
        node: dict[str, Any],
        action: str,
        label: str,
        params: dict[str, Any],
        cur_branch: str,
        on_error: str,
        fan_parallel: bool,
        fan_workers: int,
        worklist: list[tuple[Any, ...]],
    ) -> None:
        t0 = time.perf_counter()
        res = StepResult(ok=False, error="未执行")
        attempts = 0
        retry_delays_ms: list[int] = []
        explicit_ports = False
        iso_handle = None
        iso_info: dict[str, Any] | None = None
        iso_prev_root: Any = None
        try:
            timeout_raw = node.get("timeout_s")
            timeout_s = float(timeout_raw) if timeout_raw not in (None, "") else None
            retry = max(0, int(node.get("retry") or 0))
            retry_delay_ms = max(0, int(node.get("retry_delay_ms") or 0))
            retry_backoff = max(1.0, float(node.get("retry_backoff") if node.get("retry_backoff") not in (None, "") else 1.0))
            retry_max_delay_ms = max(0, int(node.get("retry_max_delay_ms") if node.get("retry_max_delay_ms") not in (None, "") else 30000))
            retry_jitter = bool(node.get("retry_jitter", False))
            raw_ros = node.get("retry_on_status")
            retry_on_status = {int(x) for x in raw_ros} if isinstance(raw_ros, (list, tuple)) and raw_ros else None

            plugin = self.registry.get_step(action)
            raw_step_label = str(node.get("label") or plugin.label or action)
            try:
                label = str(v_ctx.interpolate(raw_step_label)) if "{{" in raw_step_label else raw_step_label
            except Exception:
                label = raw_step_label
            explicit_ports = bool(set(plugin.ports) - {"out"})
            v_ctx.emit_step_start(nid, action, label, cur_branch)
            val_err = validate_params(plugin.params_schema, params)
            if val_err:
                res = StepResult(ok=False, error=val_err)
            else:
                res_key = ""
                req_name = str(params.get("resource") or "").strip()
                if req_name:
                    res_key = req_name if req_name in v_ctx.resources else ""
                elif plugin.required_resource:
                    if "default" in v_ctx.resources:
                        res_key = "default"
                    elif len(v_ctx.resources) == 1:
                        res_key = next(iter(v_ctx.resources.keys()))
                res_obj = v_ctx.resources.get(res_key) if res_key else None
                ex_lock = (
                    v_ctx.resource_locks.get(res_key)
                    if (res_obj is not None and getattr(res_obj, "exclusive", False))
                    else None
                )
                middlewares = self.registry.get_step_middlewares()

                def _invoke_step(c: RunContext, eff_params: dict[str, Any]) -> StepResult:
                    def _base(ic: RunContext, ip: dict[str, Any]) -> StepResult:
                        return plugin.execute(ic, ip)

                    chain = _base
                    for mw in reversed(middlewares):
                        nxt = chain
                        chain = lambda ic, ip, _mw=mw, _nxt=nxt: _mw(ic, node, ip, _nxt)
                    return chain(c, eff_params)

                def _run_with_nid(c: RunContext) -> StepResult:
                    prev_nid = c.current_node_id
                    prev_branch = c.current_branch
                    c.current_node_id = nid
                    c.current_branch = cur_branch
                    try:
                        return _invoke_step(c, params)
                    finally:
                        c.current_node_id = prev_nid
                        c.current_branch = prev_branch

                iso_handle, iso_info, iso_prev_root = self._enter_isolation(v_ctx, node)

                for attempt in range(retry + 1):
                    if attempt > 0 and self._is_cancelled():
                        with self.state_lock:
                            self.state["stop"] = True
                        break
                    attempts = attempt + 1
                    if ex_lock is not None:
                        with ex_lock:
                            res, timed_out, live_t = _exec_with_timeout(v_ctx, _run_with_nid, timeout_s)
                            if timed_out and res_obj is not None:
                                try:
                                    res_obj.reset_on_timeout()
                                except Exception:
                                    pass
                    else:
                        res, timed_out, live_t = _exec_with_timeout(v_ctx, _run_with_nid, timeout_s)
                        if timed_out:
                            res_name = str(params.get("resource") or "")
                            try:
                                if plugin.required_resource or res_name:
                                    r_obj = v_ctx.get_resource(res_name or None)
                                    r_obj.reset_on_timeout()
                            except Exception:
                                pass
                    if timed_out and live_t is not None and live_t.is_alive() and attempt < retry:
                        res.meta["retry_suppressed_after_timeout"] = True
                        v_ctx.log("kernel", f"步骤 {nid} 超时且后台线程未退出，中止重试以防并发污染")
                        break
                    if res.is_ok:
                        break
                    if attempt < retry:
                        if retry_on_status is not None:
                            got_st = res.meta.get("status_code")
                            if got_st is not None and int(got_st) not in retry_on_status:
                                break
                        delay_ms = min(float(retry_max_delay_ms), float(retry_delay_ms) * (retry_backoff ** attempt))
                        if retry_jitter and delay_ms > 0:
                            delay_ms *= random.uniform(0.8, 1.2)
                        delay_ms_int = max(0, int(round(delay_ms)))
                        retry_delays_ms.append(delay_ms_int)
                        if delay_ms_int > 0:
                            if not self.ignore_cancel and v_ctx.cancel_token.wait(delay_ms_int / 1000.0):
                                with self.state_lock:
                                    self.state["stop"] = True
                                break
                            if self.ignore_cancel:
                                time.sleep(delay_ms_int / 1000.0)
        except Exception as exc:
            res = StepResult(ok=False, error=str(exc))
        finally:
            if iso_handle is not None:
                iso_info = self._exit_isolation(v_ctx, iso_handle, iso_prev_root, node, iso_info)
            elif iso_info:
                iso_info.pop("_prev_root", None)

        if iso_info:
            res.meta["workspace_isolation"] = iso_info

        if res.duration_ms <= 0:
            res.duration_ms = (time.perf_counter() - t0) * 1000.0
        if attempts > 1:
            res.meta["attempts"] = attempts
        if retry_delays_ms:
            res.meta["retry_delays_ms"] = retry_delays_ms

        v_ctx.last_ok = res.is_ok
        saved_val = res.output_var if res.output_var is not None else res.actual
        if res.output_var is not None:
            v_ctx.vars["last"] = res.output_var
        save_as = str(node.get("save_as") or params.get("save_as") or "").strip()
        if save_as and saved_val is not None:
            v_ctx.vars[save_as] = saved_val
        v_ctx.record_node_output(nid, saved_val)

        self._emit_rec(v_ctx, nid, action, label, params, res, cur_branch)

        if res.sub_steps:
            sub_branch = f"{cur_branch}/{nid}" if cur_branch else nid
            for s_idx, sub in enumerate(res.sub_steps, 1):
                if not isinstance(sub, dict):
                    continue
                s_id = str(sub.get("id") or f"c{s_idx}")
                s_label = str(sub.get("label") or sub.get("name") or s_id)
                s_ok = bool(sub.get("ok", False))
                s_actual = sub.get("actual", "")
                s_err = str(sub.get("error") or "")
                if not s_ok and not s_err and sub.get("expected") not in (None, ""):
                    s_err = f"期望 {sub.get('expected')!r}，实际 {s_actual!r}"
                s_dur = 0.0
                try:
                    s_dur = float(sub.get("duration_ms") or 0.0)
                except (TypeError, ValueError):
                    pass
                s_res = StepResult(
                    ok=s_ok,
                    actual=s_actual,
                    error=s_err,
                    duration_ms=s_dur,
                    metrics=sub.get("metrics") if isinstance(sub.get("metrics"), dict) else {},
                    meta={"parent_node": nid, **({"expected": sub.get("expected")} if "expected" in sub else {})},
                )
                self._emit_rec(v_ctx, f"{nid}.{s_id}", str(sub.get("action") or f"{action}.case"), s_label, {}, s_res, sub_branch)

        if not res.is_ok and on_error == "stop":
            with self.state_lock:
                self.state["stop"] = True
            return

        port = res.next_port or "out"
        edge_map = self.out_edges.get(nid, {})
        if explicit_ports:
            targets = edge_map.get(port) or (edge_map.get("out") if self.linear_plan else []) or []
        else:
            targets = edge_map.get(port) or edge_map.get("out") or []
        self._enqueue_targets(worklist, targets, nid, parallel=fan_parallel, max_workers=fan_workers)

    # ---- 入口 ----
    def run(self) -> tuple[list[dict[str, Any]], bool, bool, list[str]]:
        marked_roots = [nid for nid, nd in self.node_map.items() if bool(nd.get("start_node"))]
        roots = marked_roots or [nid for nid, deg in self.in_deg.items() if deg == 0]
        if not roots and self.node_map:
            roots = [next(iter(self.node_map.keys()))]

        try:
            root_workers = max(1, int(self.plan.get("max_workers") or 4))
        except (TypeError, ValueError):
            root_workers = 4
        root_parallel = (len(marked_roots) > 1) if marked_roots else bool(self.plan.get("parallel", False))

        self._run_worklist(
            self.ctx,
            roots,
            self.branch,
            from_nid="",
            parallel=root_parallel,
            max_workers=root_workers,
            cur_joined=set(),
            cur_arrived={},
            d_stack=[],
        )
        return self.records, bool(self.state["stop"]), bool(self.state["truncated"]), list(self.state["parallel_conflicts"])
