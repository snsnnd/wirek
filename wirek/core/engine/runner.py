# -*- coding: utf-8 -*-
"""通用 DAG 流程执行器（wirek.core.engine.runner）。"""
from __future__ import annotations

import concurrent.futures
import copy
import json
import platform
import random
import re
import statistics
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from ..assertions import eval_condition
from ..context import CancelToken, RunContext, _MISSING, _VAR_RE, resolve_var_path
from ..contracts import Actor, Attachment, InputHandler, Metric, ResourcePlugin, ResultListener, StepResult, record_ok
from ..env_data import load_dataset_file, load_env_profile, merge_env_into_plan
from ..expr import check_expr_syntax, safe_eval_expr
from ..runtime_registry import RuntimeRegistry
from ..resource_locks import derive_resource_lock_key, get_resource_lock_manager
from ..storage import compute_content_hash
from ..utils import redact_sensitive, validate_params
from .graph import (
    DEFAULT_MAX_CALL_DEPTH,
    DEFAULT_MAX_LOOPS,
    DEFAULT_MAX_PARALLEL_WORKERS,
    DEFAULT_MAX_STEPS,
    HARD_MAX_LOOPS,
    MAX_GRAPH_DEPTH,
    _BUILTIN_ACTIONS,
    _VALID_MODES,
    _detect_cycles,
    _diff_snapshots,
    _enrich_image_previews,
    _exec_with_timeout,
    _find_undefined_vars,
    _is_template,
    _nearest_rank_percentile,
    normalize_graph,
)
from .scheduler import DAGExecutor
from .validator import validate_plan_graph


_RUN_END_HOOKS_LOCK = threading.RLock()
_RUN_END_HOOKS: dict[str, Callable[[dict[str, Any]], None]] = {}


def register_run_end_hook(hook_id: str, fn: Callable[[dict[str, Any]], None]) -> None:
    """注册内核级运行结束钩子（供触发器、遥测等外围服务反向插入，内核不反向依赖它们）。"""
    hid = str(hook_id or "").strip()
    if not hid:
        raise ValueError("register_run_end_hook 缺少 hook_id")
    if not callable(fn):
        raise ValueError(f"register_run_end_hook({hid}) 回调必须可调用")
    with _RUN_END_HOOKS_LOCK:
        _RUN_END_HOOKS[hid] = fn


def unregister_run_end_hook(hook_id: str) -> None:
    with _RUN_END_HOOKS_LOCK:
        _RUN_END_HOOKS.pop(str(hook_id or "").strip(), None)


def _dispatch_run_end_hooks(event: dict[str, Any]) -> None:
    with _RUN_END_HOOKS_LOCK:
        hooks = list(_RUN_END_HOOKS.values())
    for fn in hooks:
        try:
            fn(event)
        except Exception:
            pass


# 运行身份：描述「这次运行为什么存在」。
RUN_ORIGINS: tuple[str, ...] = ("cli", "api", "job", "trigger", "agent", "flow")
EXTERNAL_ORIGINS = frozenset({"cli", "api", "job", "trigger"})


def normalize_run_origin(origin: Any) -> str:
    """归一化运行身份；未知值按外部入口 api 处理，保持既有行为。"""
    value = str(origin or "").strip().lower()
    return value if value in RUN_ORIGINS else "api"


class GenericEngine:
    def __init__(
        self,
        registry: RuntimeRegistry | None = None,
        flow_loader: Callable[[str], dict[str, Any]] | None = None,
        env_loader: Callable[[str], dict[str, Any]] | None = None,
    ) -> None:
        if registry is None:
            from ..registry import get_default_registry
            registry = get_default_registry()
        self.registry = registry
        self.flow_loader = flow_loader
        self.env_loader = env_loader

    def validate_plan(
        self,
        plan: dict[str, Any],
        resources_config: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        return validate_plan_graph(self.registry, plan, resources_config=resources_config)

    def run(
        self,
        plan: dict[str, Any],
        resources_config: dict[str, dict[str, Any]] | None = None,
        listeners: list[ResultListener] | None = None,
        initial_vars: dict[str, Any] | None = None,
        interface_items: list[dict[str, Any]] | None = None,
        command_line: str = "",
        cancel_token: CancelToken | None = None,
        stop_event: threading.Event | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        env: str = "",
        root_dir: Any = None,
        strict_vars: bool = False,
        allow_external_dataset: bool | None = None,
        resume_from: dict[str, Any] | None = None,
        on_checkpoint: Callable[[dict[str, Any]], None] | None = None,
        actor: Actor | None = None,
        input_handler: InputHandler | None = None,
        origin: str = "api",
    ) -> dict[str, Any]:
        plan_id = str(plan.get("id") or "custom")
        safe_id = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fa5]+", "_", plan_id).strip("_") or "run"
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        mode = str(plan.get("mode") or "once")
        short_uid = uuid.uuid4().hex[:6]
        run_id = f"{ts}_{mode}_{safe_id}_{short_uid}"
        eff_origin = normalize_run_origin(origin)
        max_steps = DEFAULT_MAX_STEPS
        try:
            if plan.get("max_steps") is not None:
                max_steps = max(1, int(plan["max_steps"]))
        except (TypeError, ValueError):
            pass
        default_on_error = str(plan.get("on_error") or "continue")
        subflows: dict[str, dict[str, Any]] = dict(plan.get("subflows") or {})
        allow_ext_ds = (root_dir is None) if allow_external_dataset is None else bool(allow_external_dataset)

        tok = cancel_token or CancelToken()
        if stop_event is not None and stop_event.is_set():
            tok.cancel("stop_event")

        manifest: dict[str, Any] = {
            "run_id": run_id,
            "plan_id": plan_id,
            "plan_name": str(plan.get("name") or plan_id),
            "project_id": str(plan.get("project_id") or "default"),
            "env": str(env or "").strip(),
            "version": str(plan.get("version") or "1"),
            "origin": eff_origin,
            "content_hash": compute_content_hash(plan),
            "created_by": str(plan.get("created_by") or "local"),
            "actor": (actor if isinstance(actor, Actor) else Actor()).to_dict(),
            "tags": list(plan.get("tags") or []),
            "mode": mode,
            "os": platform.platform(),
            "command": command_line,
            "resources": {},
            "started_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }

        merged_initial_vars = dict(initial_vars or {})
        if isinstance(resume_from, dict) and isinstance(resume_from.get("vars"), dict):
            merged_initial_vars = {**resume_from["vars"], **merged_initial_vars}
        ctx = RunContext(
            run_id=run_id,
            resources={},
            listeners=listeners or [],
            initial_vars=merged_initial_vars,
            interface_items=interface_items,
            cancel_token=tok,
            on_progress=on_progress,
            strict_vars=strict_vars,
            env=str(env or "").strip(),
            registry=self.registry,
            actor=actor,
            input_handler=input_handler,
        )
        setattr(ctx, "_resume_completed", dict((resume_from or {}).get("completed_nodes") or {}) if isinstance(resume_from, dict) else {})
        setattr(ctx, "_on_checkpoint", on_checkpoint)

        # ---- Phase 0: 静态预检（无需连接外部资源） ----
        preflight = self.validate_plan(plan, resources_config=resources_config)
        records: list[dict[str, Any]] = []
        extra: dict[str, Any] = {
            "truncated": False,
            "aborted": False,
            "cancelled": False,
            "error": "",
            "preflight": preflight,
            "parallel_conflicts": [],
        }
        if eff_origin != "api":
            extra["origin"] = eff_origin
        diff: list[dict[str, Any]] = []
        active_resources: dict[str, ResourcePlugin] = {}
        before_snaps: dict[str, dict[str, Any]] = {}
        t_all = time.perf_counter()
        started = False

        try:
            if not preflight["ok"]:
                ctx.emit_start(manifest, plan)
                started = True
                err_msg = "; ".join(preflight["errors"])
                extra["error"] = err_msg
                extra["aborted"] = True
                rec = StepResult(ok=False, error=f"计划预检失败: {err_msg}").to_record(
                    1, "__preflight__", "kernel.preflight", "计划预检", {}, branch="preflight"
                )
                records.append(rec)
                ctx.emit_step(rec)
            else:
                proj_id = str(plan.get("project_id") or "default")
                # 注入内置运行时路径变量，避免 Flow 中硬编码本机绝对路径
                ctx.vars.setdefault("run_id", run_id)
                ctx.vars.setdefault("project_id", proj_id)
                ctx.vars.setdefault("flow_id", str(plan.get("id") or plan_id or ""))
                ctx.vars.setdefault("python_exe", sys.executable)
                if root_dir is not None:
                    root_p = Path(root_dir).resolve()
                    ctx.vars.setdefault("root_dir", str(root_p))
                    ctx.vars.setdefault("project_dir", str(root_p / "projects" / proj_id))
                env_profile = load_env_profile(root_dir, env, project_id=proj_id) if (env and root_dir) else {}
                merged_vars, res_defs = merge_env_into_plan(
                    env_profile, plan, initial_vars=initial_vars, resources_config=resources_config
                )
                ctx.vars.update(merged_vars)

                for name, cfg in res_defs.items():
                    rtype = str(cfg.get("type") or "")
                    if not rtype:
                        continue
                    inst = self.registry.create_resource(rtype)
                    inst.connect(cfg)
                    active_resources[name] = inst
                    ctx.resources[name] = inst
                    if getattr(inst, "exclusive", False):
                        from ..resource_locks import get_resource_lock_manager
                        ctx.resource_locks[name] = get_resource_lock_manager().get_lock(inst.lock_key(cfg))
                    else:
                        ctx.resource_locks[name] = threading.RLock()

                identities = {name: r.identity() for name, r in active_resources.items()}
                manifest["resources"] = identities

                def _snap_resource(res_obj: ResourcePlugin) -> dict[str, Any]:
                    had_attr = hasattr(res_obj, "_cancel_token")
                    old_tok = getattr(res_obj, "_cancel_token", None)
                    try:
                        setattr(res_obj, "_cancel_token", tok)
                        return res_obj.snapshot()
                    finally:
                        if had_attr:
                            setattr(res_obj, "_cancel_token", old_tok)
                        else:
                            try:
                                delattr(res_obj, "_cancel_token")
                            except Exception:
                                pass

                before_snaps = {}
                for name, r in active_resources.items():
                    if stop_event is not None and stop_event.is_set() and not tok.cancelled:
                        tok.cancel("stop_event")
                    if tok.cancelled:
                        extra["cancelled"] = True
                        break
                    try:
                        before_snaps[name] = _snap_resource(r)
                    except Exception as exc:
                        ctx.log(name, f"[kernel] pre-run snapshot 异常: {exc}")
                        before_snaps[name] = {}
                ctx.snapshots["__before__"] = before_snaps

                ctx.emit_start(manifest, plan)
                started = True

                # ---- Phase 1-3: 执行主计划（setup / body / teardown） ----
                if tok.cancelled or (stop_event is not None and stop_event.is_set()):
                    if not tok.cancelled:
                        tok.cancel("stop_event")
                    extra["cancelled"] = True
                    plan_recs, p_stop, p_trunc, p_cancel = [], False, False, True
                else:
                    plan_recs, p_stop, p_trunc, p_cancel = self._exec_plan_body(
                        ctx,
                        plan,
                        branch="",
                        start_no=1,
                        max_steps=max_steps,
                        default_on_error=default_on_error,
                        subflows=subflows,
                        call_depth=0,
                        stop_event=stop_event,
                        root_dir=root_dir,
                        allow_external_dataset=allow_ext_ds,
                        extra_out=extra,
                    )
                records.extend(plan_recs)
                extra["aborted"] = extra["aborted"] or p_stop
                extra["truncated"] = extra["truncated"] or p_trunc
                extra["cancelled"] = extra["cancelled"] or p_cancel

                for name, r in active_resources.items():
                    try:
                        for line in r.drain_logs():
                            ctx.log(name, line)
                    except Exception as exc:
                        ctx.log(name, f"[kernel] drain_logs 异常: {exc}")

                after_snaps: dict[str, dict[str, Any]] = {}
                if not extra["cancelled"]:
                    for name, r in active_resources.items():
                        if tok.cancelled:
                            extra["cancelled"] = True
                            break
                        try:
                            after_snaps[name] = _snap_resource(r)
                        except Exception as exc:
                            ctx.log(name, f"[kernel] post-run snapshot 异常: {exc}")
                            after_snaps[name] = before_snaps.get(name) or {}
                    for name in sorted(set(before_snaps.keys()) | set(after_snaps.keys())):
                        for d in _diff_snapshots(before_snaps.get(name) or {}, after_snaps.get(name) or {}):
                            diff.append({"resource": name, **d})

        except Exception as exc:
            if not started:
                ctx.emit_start(manifest, plan)
                started = True
            err_msg = f"{type(exc).__name__}: {exc}"
            extra["error"] = err_msg
            extra["aborted"] = True
            rec = StepResult(ok=False, error=err_msg).to_record(
                len(records) + 1, "__kernel__", "kernel.error", "内核异常", {}, branch="kernel"
            )
            records.append(rec)
            ctx.emit_step(rec)
        finally:
            for r in active_resources.values():
                try:
                    r.disconnect()
                except Exception:
                    pass

        node_status: dict[str, dict[str, Any]] = {}
        for rec in records:
            nid = rec.get("node_id", "")
            if not nid:
                continue
            st = node_status.setdefault(nid, {
                "count": 0,
                "ok_count": 0, "error_count": 0, "ok": True,
                "last_actual": "", "total_ms": 0.0,
            })
            st["count"] += 1
            if record_ok(rec):
                st["ok_count"] += 1
            else:
                st["error_count"] += 1
                st["ok"] = False
            st["last_actual"] = str(rec.get("actual", ""))[:160]
            st["total_ms"] = round(st["total_ms"] + float(rec.get("duration_ms", 0.0)), 2)

        ok_count = sum(1 for r in records if record_ok(r))
        error_count = len(records) - ok_count
        skipped = sum(1 for r in records if (r.get("meta") or {}).get("skipped") is True)
        total = len(records)
        if extra["error"]:
            exec_status = "error"
        elif extra.get("timed_out"):
            exec_status = "timed_out"
        elif extra["cancelled"]:
            exec_status = "cancelled"
        elif extra["truncated"]:
            exec_status = "truncated"
        elif extra["aborted"]:
            exec_status = "aborted"
        elif error_count > 0:
            exec_status = "error"
        elif total == 0:
            exec_status = "empty"
        else:
            exec_status = "completed"

        overall_ok = (exec_status == "completed")
        summary: dict[str, Any] = {
            "exec_status": exec_status,
            "ok": overall_ok,
            "total": total,
            "ok_count": ok_count,
            "error_count": error_count,
            "skipped": skipped,
            "pass_rate": round(ok_count / total * 100, 1) if total else 0.0,
            "duration_ms": round((time.perf_counter() - t_all) * 1000, 2),
            "config_changed_count": len(diff),
        }
        if extra.get("timed_out"):
            summary["timed_out"] = True
            summary["cancel_reason"] = str(extra.get("timeout_reason") or ctx.cancel_token.reason)
        elif extra["cancelled"]:
            summary["cancelled"] = True
            summary["cancel_reason"] = ctx.cancel_token.reason
        if extra["error"]:
            summary["error"] = extra["error"]
        teardown_error = any(
            (not record_ok(r)) and str(r.get("branch", "")).endswith("teardown")
            for r in records
        )
        if teardown_error:
            extra["teardown_error"] = True
            extra["teardown_failed"] = True
            summary["teardown_error"] = True
            summary["teardown_failed"] = True
        if "repeat_stats" in extra:
            summary["repeat_stats"] = extra["repeat_stats"]
        if extra.get("parallel_conflicts"):
            summary["parallel_conflicts"] = len(extra["parallel_conflicts"])
        if ctx.listener_errors:
            extra["listener_errors"] = list(ctx.listener_errors)

        listener_out = ctx.emit_end(summary, diff, extra) if started else {}
        # 通知外部注册的运行结束钩子（如 TriggerScheduler 事件派发），内核不再反向依赖外围服务
        _dispatch_run_end_hooks({
            "run_id": run_id,
            "plan": plan,
            "plan_id": str(plan.get("id") or plan_id or ""),
            "project_id": manifest["project_id"],
            "origin": eff_origin,
            "manifest": manifest,
            "summary": summary,
            "extra": extra,
            "vars": dict(ctx.vars),
            "root_dir": root_dir,
        })
        return {
            "run_id": run_id,
            "manifest": manifest,
            "summary": summary,
            "steps": records,
            "node_status": node_status,
            "diff": diff,
            "extra": extra,
            **listener_out,
        }

    def _exec_plan_body(
        self,
        ctx: RunContext,
        plan: dict[str, Any],
        *,
        branch: str,
        start_no: int,
        max_steps: int,
        default_on_error: str,
        subflows: dict[str, dict[str, Any]],
        call_depth: int,
        stop_event: threading.Event | None,
        root_dir: Any,
        allow_external_dataset: bool,
        ignore_cancel: bool = False,
        extra_out: dict[str, Any] | None = None,
    ) -> tuple[list[dict[str, Any]], bool, bool, bool]:
        """执行完整计划结构（setup / once|repeat|dataset / teardown），供主流程和 call_flow 共用。"""
        mode = str(plan.get("mode") or "once")
        local_on_error = str(plan.get("on_error") or default_on_error)
        merged_subflows = dict(subflows)
        if plan.get("subflows"):
            merged_subflows.update(plan["subflows"])

        records: list[dict[str, Any]] = []
        aborted = False
        truncated = False
        cancelled = False
        conflicts: list[str] = []

        def _is_cancelled() -> bool:
            if ignore_cancel:
                return False
            if stop_event is not None and stop_event.is_set() and not ctx.cancel_token.cancelled:
                ctx.cancel_token.cancel("stop_event")
            return ctx.cancel_token.cancelled

        def _br(tag: str) -> str:
            return f"{branch}/{tag}" if branch else tag

        # ---- 流程级总超时（plan.timeout_s）：派生子令牌，确保 teardown 仍可正常执行 ----
        plan_timeout_raw = plan.get("timeout_s")
        plan_timeout_s = float(plan_timeout_raw) if (plan_timeout_raw is not None and float(plan_timeout_raw) > 0) else 0.0
        orig_cancel_tok = ctx.cancel_token
        plan_cancel_tok: CancelToken | None = None
        plan_timer: threading.Timer | None = None
        plan_timed_out = threading.Event()
        if plan_timeout_s > 0 and not ignore_cancel:
            plan_cancel_tok = orig_cancel_tok.derive()
            ctx.cancel_token = plan_cancel_tok

            def _on_plan_timeout() -> None:
                plan_timed_out.set()
                plan_cancel_tok.cancel(f"流程执行总超时 (>{plan_timeout_s}s)")

            plan_timer = threading.Timer(plan_timeout_s, _on_plan_timeout)
            plan_timer.daemon = True
            plan_timer.start()

        # ---- Setup & Main ----
        setup_failed = False
        try:
            if plan.get("setup"):
                s_recs, s_stop, s_trunc, s_conf = self._exec_once(
                    ctx, {"steps": plan["setup"]}, branch=_br("setup"), start_no=start_no + len(records),
                    max_steps=max(0, max_steps - len(records)), default_on_error="stop",
                    subflows=merged_subflows, call_depth=call_depth, ignore_cancel=ignore_cancel,
                    stop_event=stop_event, root_dir=root_dir, allow_external_dataset=allow_external_dataset,
                )
                records.extend(s_recs)
                conflicts.extend(s_conf)
                if s_stop or s_trunc or any(not record_ok(r) for r in s_recs):
                    setup_failed = True
                    aborted = True
                    truncated = truncated or s_trunc
            if not setup_failed:
                if mode == "repeat":
                    repeat_cfg = plan.get("repeat") or {}
                    count = max(1, int(repeat_cfg.get("count", 1)))
                    interval_ms = max(0, int(repeat_cfg.get("interval_ms", 0)))
                    fixed_rate = bool(repeat_cfg.get("fixed_rate", False))
                    period_s = interval_ms / 1000.0
                    next_deadline = time.perf_counter()
                    latencies: list[float] = []
                    for idx in range(1, count + 1):
                        if _is_cancelled():
                            cancelled = True
                            break
                        ctx.vars["iteration"] = idx
                        t_iter = time.perf_counter()
                        iter_recs, stop, trunc, iter_conf = self._exec_once(
                            ctx, plan, branch=_br(f"iter#{idx}"), start_no=start_no + len(records),
                            max_steps=max(0, max_steps - len(records)), default_on_error=local_on_error,
                            subflows=merged_subflows, call_depth=call_depth, ignore_cancel=ignore_cancel,
                            stop_event=stop_event, root_dir=root_dir, allow_external_dataset=allow_external_dataset,
                        )
                        records.extend(iter_recs)
                        conflicts.extend(iter_conf)
                        latencies.append((time.perf_counter() - t_iter) * 1000.0)
                        if _is_cancelled():
                            cancelled = True
                            break
                        if trunc:
                            truncated = True
                            break
                        if stop:
                            aborted = True
                            break
                        if interval_ms > 0 and idx < count:
                            if fixed_rate:
                                next_deadline += period_s
                                now = time.perf_counter()
                                wait_s = next_deadline - now
                                if wait_s < -period_s:
                                    # 单轮超期超过完整周期：重置节拍基准，避免连续追赶爆发
                                    next_deadline = now
                                    wait_s = 0.0
                            else:
                                wait_s = period_s
                            if wait_s > 0:
                                if not ignore_cancel and ctx.cancel_token.wait(wait_s):
                                    cancelled = True
                                    break
                                if ignore_cancel:
                                    time.sleep(wait_s)
                    sl = sorted(latencies) or [0.0]
                    if extra_out is not None:
                        extra_out["repeat_stats"] = {
                            "count": len(latencies),
                            "p50_ms": round(statistics.median(sl), 2),
                            "p95_ms": round(_nearest_rank_percentile(sl, 95), 2),
                            "max_ms": round(max(sl), 2),
                        }
                elif mode == "dataset":
                    if plan.get("dataset_file"):
                        rows = load_dataset_file(
                            str(plan["dataset_file"]),
                            base_dir=root_dir,
                            allow_external=allow_external_dataset,
                        )
                    else:
                        rows = list(plan.get("dataset") or [{}])
                    base_vars = dict(ctx.vars)
                    for idx, row in enumerate(rows, 1):
                        if _is_cancelled():
                            cancelled = True
                            break
                        # 每行重置到进入 dataset 前的干净变量快照，彻底防止行间变量串扰
                        ctx.vars.clear()
                        ctx.vars.update(base_vars)
                        if isinstance(row, dict):
                            ctx.vars.update(row)
                        ctx.vars["row_index"] = idx
                        row_recs, stop, trunc, row_conf = self._exec_once(
                            ctx, plan, branch=_br(f"row#{idx}"), start_no=start_no + len(records),
                            max_steps=max(0, max_steps - len(records)), default_on_error=local_on_error,
                            subflows=merged_subflows, call_depth=call_depth, ignore_cancel=ignore_cancel,
                            stop_event=stop_event, root_dir=root_dir, allow_external_dataset=allow_external_dataset,
                        )
                        records.extend(row_recs)
                        conflicts.extend(row_conf)
                        if _is_cancelled():
                            cancelled = True
                            break
                        if trunc:
                            truncated = True
                            break
                        if stop:
                            aborted = True
                            break
                    # 结束后还原变量快照
                    ctx.vars.clear()
                    ctx.vars.update(base_vars)
                    if extra_out is not None:
                        extra_out["dataset_size"] = len(rows)
                else:
                    once_recs, stop, trunc, once_conf = self._exec_once(
                        ctx, plan, branch=branch, start_no=start_no + len(records),
                        max_steps=max(0, max_steps - len(records)), default_on_error=local_on_error,
                        subflows=merged_subflows, call_depth=call_depth, ignore_cancel=ignore_cancel,
                        stop_event=stop_event, root_dir=root_dir, allow_external_dataset=allow_external_dataset,
                    )
                    records.extend(once_recs)
                    conflicts.extend(once_conf)
                    if _is_cancelled():
                        cancelled = True
                    aborted = aborted or stop
                    truncated = truncated or trunc
        finally:
            if plan_timer is not None:
                plan_timer.cancel()
            if plan_cancel_tok is not None:
                if plan_timed_out.is_set():
                    cancelled = True
                    if extra_out is not None:
                        extra_out["timed_out"] = True
                        extra_out["timeout_reason"] = plan_cancel_tok.reason
                plan_cancel_tok.detach()
                ctx.cancel_token = orig_cancel_tok
            # ---- Teardown（始终执行，且不受 cancel 阻断） ----
            if plan.get("teardown"):
                t_recs, _t_stop, _t_trunc, t_conf = self._exec_once(
                    ctx, {"steps": plan["teardown"]}, branch=_br("teardown"), start_no=start_no + len(records),
                    max_steps=max(0, max_steps - len(records)) + len(plan["teardown"]),
                    default_on_error="continue", subflows=merged_subflows, call_depth=call_depth,
                    ignore_cancel=True, stop_event=None, root_dir=root_dir,
                    allow_external_dataset=allow_external_dataset,
                )
                records.extend(t_recs)
                conflicts.extend(t_conf)

        if extra_out is not None:
            extra_out["parallel_conflicts"] = list(conflicts)

        return records, aborted, truncated, cancelled

    def _exec_once(
        self,
        ctx: RunContext,
        plan: dict[str, Any],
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
    ) -> tuple[list[dict[str, Any]], bool, bool, list[str]]:
        return DAGExecutor(
            registry=self.registry,
            ctx=ctx,
            plan=plan,
            exec_plan_body=self._exec_plan_body,
            flow_loader=self.flow_loader,
            env_loader=self.env_loader,
            branch=branch,
            start_no=start_no,
            max_steps=max_steps,
            default_on_error=default_on_error,
            subflows=subflows,
            call_depth=call_depth,
            ignore_cancel=ignore_cancel,
            stop_event=stop_event,
            root_dir=root_dir,
            allow_external_dataset=allow_external_dataset,
        ).run()
