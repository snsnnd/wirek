# -*- coding: utf-8 -*-
"""通用控制流插件（变量、延时、条件分支、快照/回滚与采样收集，与具体业务/测试领域无关）。"""
from __future__ import annotations

import time
from typing import Any

import copy
from ...core.assertions import eval_condition
from ...core.context import _MISSING, resolve_var_path
from ...core.contracts import StepPlugin, StepResult
from ...core.expr import safe_eval_expr
from ...core.registry import PluginRegistry


class SetVarStep(StepPlugin):
    action = "control.set_var"
    group = "通用控制流"
    label = "设置变量"
    color = "#0891b2"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "变量名"},
            "value": {"title": "变量值（支持 {{var}}）"},
        },
        "required": ["name", "value"],
    }

    def declared_writes(self, params: dict[str, Any] | None = None) -> dict[str, str]:
        name = str((params or {}).get("name") or "").strip()
        return {name: "any"} if name else {}

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        name = str(params.get("name") or "").strip()
        val = params.get("value", "")
        if not name:
            return StepResult(ok=False, error="变量名不能为空")
        ctx.vars[name] = val
        return StepResult(ok=True, actual=val, output_var=val)



class FlowOutputStep(StepPlugin):
    action = "control.output"
    group = "通用控制流"
    label = "输出到上层"
    description = "在子流程中声明返回给父流程的最终结果；父流程 control.call_flow 节点的 result 与 output_var 将取该值"
    color = "#7c3aed"
    lane = "control"
    ports = ["out"]
    params_schema = {
        "type": "object",
        "properties": {
            "value": {"title": "返回给上层的结果（支持 {{var}} 或任意对象）"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        val = params.get("value", "")
        ctx.vars["__flow_output"] = val
        return StepResult(ok=True, actual=val, output_var=val)


class SleepStep(StepPlugin):
    action = "control.sleep"
    group = "通用控制流"
    label = "等待延时"
    color = "#64748b"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "ms": {"type": "integer", "title": "延时(ms)", "default": 100, "minimum": 0},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        ms = max(0, int(params.get("ms", 100)))
        if ctx.cancel_token.wait(ms / 1000.0):
            return StepResult(ok=False, actual="cancelled", error=f"等待被取消: {ctx.cancel_token.reason}")
        return StepResult(ok=True, actual=f"{ms}ms")


class BranchStep(StepPlugin):
    action = "control.branch"
    group = "通用控制流"
    label = "条件分支"
    color = "#7c3aed"
    lane = "control"
    ports = ["true", "false"]
    params_schema = {
        "type": "object",
        "properties": {
            "actual": {"title": "判断值"},
            "op": {
                "type": "string",
                "title": "比较符",
                "default": "eq",
                "enum": [
                    "eq", "neq", "eq_trim", "neq_trim",
                    "contains", "not_contains", "regex", "range",
                    "gt", "gte", "lt", "lte",
                    "not_empty", "empty", "ok", "fail",
                ],
            },
            "expected": {"title": "期望值"},
            "strip": {"type": "boolean", "title": "比较前去除首尾空白", "default": False},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        actual = params.get("actual", "")
        op = str(params.get("op") or "eq")
        expected = params.get("expected") if params.get("expected") is not None else ""
        strip = bool(params.get("strip", False))
        matched, _ = eval_condition(op, expected, actual, ok=True, strip=strip)
        return StepResult(
            ok=True,
            actual=actual if isinstance(actual, (int, float, bool)) else str(actual),
            next_port="true" if matched else "false",
        )


class SnapshotStep(StepPlugin):
    action = "control.snapshot"
    group = "通用控制流"
    label = "状态快照"
    description = "保存当前资源的配置状态快照，供后续对比（testing.diff_check）或恢复（control.restore_snapshot）使用。"
    color = "#0284c7"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "快照名", "default": "base"},
            "resource": {"type": "string", "title": "资源名", "default": "default"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        snap_name = str(params.get("name") or "base")
        res = ctx.get_resource(params.get("resource"))
        snap = res.snapshot()
        ctx.snapshots[snap_name] = snap
        return StepResult(ok=True, actual=f"captured {len(snap)} keys")


class RestoreSnapshotStep(StepPlugin):
    action = "control.restore_snapshot"
    group = "通用控制流"
    label = "按快照回滚"
    description = "调用资源的 restore(snapshot) 钩子，将漂移参数回滚至指定快照（即使由 shell.exec 外部脚本修改或异常中断也能兜底恢复）。"
    color = "#059669"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "快照名", "default": "base"},
            "resource": {"type": "string", "title": "资源名", "default": "default"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        snap_name = str(params.get("name") or "base")
        snap = ctx.snapshots.get(snap_name)
        if not isinstance(snap, dict):
            return StepResult(ok=False, actual="", error=f"未找到快照: {snap_name!r}")
        res = ctx.get_resource(params.get("resource"))
        out = res.restore(snap)
        if out.get("unsupported"):
            return StepResult(ok=False, actual="unsupported", error="当前资源插件未实现 restore() 回滚接口")
        failed = list(out.get("failed") or [])
        restored = int(out.get("restored") or 0)
        skipped = list(out.get("skipped") or [])
        passed = len(failed) == 0
        actual = f"已回滚 {restored} 项" + (f"（跳过动态/脉冲 {len(skipped)} 项）" if skipped else "")
        err = "" if passed else f"回滚失败 {len(failed)} 项: {', '.join(failed[:5])}"
        return StepResult(
            ok=passed,
            actual=actual,
            error=err,
            metrics={"restored_count": restored, "restore_failed_count": len(failed)},
            meta={"failed": failed, "skipped": skipped},
        )


class CollectStep(StepPlugin):
    action = "control.collect"
    group = "通用控制流"
    label = "收集采样值"
    description = "将循环中产生的耗时或结果追加到列表变量，供后续聚合统计使用。"
    color = "#0891b2"
    lane = "control"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "列表变量名", "default": "samples"},
            "value": {"title": "追加值（支持 {{var}}）"},
        },
        "required": ["name", "value"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        name = str(params.get("name") or "").strip()
        if not name:
            return StepResult(ok=False, error="变量名不能为空")
        buf = ctx.vars.get(name)
        if not isinstance(buf, list):
            buf = []
            ctx.vars[name] = buf
        buf.append(params.get("value"))
        return StepResult(ok=True, actual=f"{name}[{len(buf)}]={params.get('value')}")


class PollUntilStep(StepPlugin):
    action = "control.poll_until"
    group = "通用控制流"
    label = "轮询等待"
    description = "按固定间隔重复调用目标积木或检查表达式，直到条件满足、超时或被取消。"
    color = "#0d9488"
    lane = "control"
    ports = ["pass", "fail"]
    params_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "title": "轮询目标积木（可选）", "x_widget": "action_select"},
            "action_params": {"type": "object", "title": "目标积木参数", "default": {}},
            "op": {
                "type": "string",
                "title": "判断条件",
                "default": "ok",
                "enum": [
                    "ok", "fail", "eq", "neq", "eq_trim", "neq_trim",
                    "contains", "not_contains", "regex", "range",
                    "gt", "gte", "lt", "lte", "not_empty", "empty",
                ],
            },
            "expected": {"title": "期望值"},
            "until_expr": {"type": "string", "title": "自定义满足表达式（优先于 op，如 actual == 'ready'）"},
            "interval_ms": {"type": "integer", "title": "轮询间隔(ms)", "default": 500, "minimum": 10},
            "timeout_s": {"type": "number", "title": "总超时(秒)", "default": 10.0, "minimum": 0.01},
            "max_attempts": {"type": "integer", "title": "最大次数（0 表示不限）", "default": 0, "minimum": 0},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        target_action = str(params.get("action") or "").strip()
        action_params = params.get("action_params") if isinstance(params.get("action_params"), dict) else {}
        op = str(params.get("op") or "ok")
        expected = params.get("expected") if params.get("expected") is not None else ""
        until_expr = str(params.get("until_expr") or "").strip()
        interval_s = max(0.01, int(params.get("interval_ms", 500)) / 1000.0)
        timeout_s = max(0.01, float(params.get("timeout_s", 10.0)))
        max_attempts = max(0, int(params.get("max_attempts", 0)))

        t0 = time.perf_counter()
        deadline = t0 + timeout_s
        attempts = 0
        last_actual: Any = ""
        last_error = ""

        while True:
            if ctx.cancel_token.cancelled:
                return StepResult(
                    ok=False,
                    actual=last_actual,
                    error=f"轮询被取消: {ctx.cancel_token.reason}",
                    next_port="fail",
                    metrics={"attempts": attempts, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)},
                    meta={"attempts": attempts, "cancelled": True},
                )

            attempts += 1
            step_res: StepResult | None = None
            if target_action:
                step_res = ctx.call(target_action, action_params)
                last_actual = step_res.actual
                last_error = step_res.error
                step_ok = step_res.ok
            else:
                last_actual = ctx.vars.get("last", "")
                step_ok = True

            matched = False
            if until_expr:
                env = dict(ctx.vars)
                env.update({"actual": last_actual, "ok": step_ok, "attempt": attempts, "result": step_res})
                try:
                    matched = bool(safe_eval_expr(until_expr, env, strict=False))
                except Exception as exc:
                    last_error = f"表达式求值失败: {exc}"
            else:
                matched, _ = eval_condition(op, expected, last_actual, ok=step_ok)

            if matched:
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                return StepResult(
                    ok=True,
                    actual=last_actual,
                    output_var=last_actual,
                    next_port="pass",
                    metrics={"attempts": attempts, "elapsed_ms": elapsed_ms},
                    meta={"attempts": attempts, "matched": True},
                )

            if max_attempts > 0 and attempts >= max_attempts:
                break
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                break
            if ctx.cancel_token.wait(min(interval_s, remaining)):
                return StepResult(
                    ok=False,
                    actual=last_actual,
                    error=f"轮询被取消: {ctx.cancel_token.reason}",
                    next_port="fail",
                    metrics={"attempts": attempts, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2)},
                    meta={"attempts": attempts, "cancelled": True},
                )

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        err = f"轮询未满足条件（共 {attempts} 次，耗时 {elapsed_ms}ms）"
        if last_error:
            err = f"{err}: {last_error}"
        return StepResult(
            ok=False,
            actual=last_actual,
            error=err,
            next_port="fail",
            metrics={"attempts": attempts, "elapsed_ms": elapsed_ms},
            meta={"attempts": attempts, "timed_out": True},
        )


class EmitEventStep(StepPlugin):
    action = "control.emit_event"
    group = "通用控制流"
    label = "发送运行事件"
    description = "触发运行内命名软信号并附带数据，立即唤醒等待该事件的并行分支（适用于测试同步与多 Agent 协作）。"
    color = "#0284c7"
    lane = "control"
    ports = ["out"]
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "事件名称"},
            "payload": {"title": "附带数据（支持 {{var}} 或任意对象）"},
        },
        "required": ["name"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        name = str(params.get("name") or "").strip()
        if not name:
            return StepResult(ok=False, error="事件名称不能为空")
        payload = params.get("payload")
        ver = ctx.emit_event(name, payload)
        actual = payload if payload is not None else name
        return StepResult(
            ok=True,
            actual=actual,
            output_var=payload,
            meta={"event": name, "version": ver},
        )


class WaitEventStep(StepPlugin):
    action = "control.wait_event"
    group = "通用控制流"
    label = "等待运行事件"
    description = "阻塞等待指定命名软信号触发，支持超时与取消透传；收到后从 pass 端口继续并输出事件 payload。"
    color = "#0284c7"
    lane = "control"
    ports = ["pass", "fail"]
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "事件名称"},
            "timeout_s": {"type": "number", "title": "等待超时(秒)", "default": 10.0, "minimum": 0},
            "reset": {"type": "boolean", "title": "收到后重置事件状态（便于循环重复等待）", "default": False},
        },
        "required": ["name"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        name = str(params.get("name") or "").strip()
        if not name:
            return StepResult(ok=False, error="事件名称不能为空", next_port="fail")
        timeout_s = max(0.0, float(params.get("timeout_s", 10.0)))
        reset = bool(params.get("reset", False))
        received, payload = ctx.wait_event(
            name, timeout_s=timeout_s, reset=reset, cancel_token=ctx.cancel_token
        )
        if received:
            actual = payload if payload is not None else name
            return StepResult(
                ok=True,
                actual=actual,
                output_var=payload,
                next_port="pass",
                meta={"event": name, "received": True},
            )
        if ctx.cancel_token.cancelled:
            return StepResult(
                ok=False,
                actual="",
                error=f"等待事件 {name!r} 被取消: {ctx.cancel_token.reason}",
                next_port="fail",
                meta={"event": name, "cancelled": True},
            )
        return StepResult(
            ok=False,
            actual="",
            error=f"等待事件 {name!r} 超时 (>{timeout_s}s)",
            next_port="fail",
            meta={"event": name, "timed_out": True},
        )



def _deep_merge_into(target: dict[str, Any], incoming: dict[str, Any], conflict: str) -> None:
    """将 incoming 合并进 target；支持 overwrite / keep_first / list 冲突策略。"""
    for k, v in incoming.items():
        if k not in target:
            target[k] = copy.deepcopy(v)
            continue
        cur = target[k]
        if isinstance(cur, dict) and isinstance(v, dict):
            _deep_merge_into(cur, v, conflict)
        elif conflict == "keep_first":
            continue
        elif conflict == "list":
            if isinstance(cur, list):
                cur.append(copy.deepcopy(v))
            else:
                target[k] = [cur, copy.deepcopy(v)]
        else:
            target[k] = copy.deepcopy(v)


def _shallow_merge_key(target: dict[str, Any], key: str, val: Any, conflict: str) -> None:
    if key not in target:
        target[key] = copy.deepcopy(val)
    elif conflict == "keep_first":
        return
    elif conflict == "list":
        cur = target[key]
        if isinstance(cur, list):
            cur.append(copy.deepcopy(val))
        else:
            target[key] = [cur, copy.deepcopy(val)]
    else:
        target[key] = copy.deepcopy(val)


class MergeStep(StepPlugin):
    action = "control.merge"
    group = "通用控制流"
    label = "分支合并"
    description = (
        "将多个并行或上游分支的结构化输出合并为统一字典或列表。"
        "留空 sources 时自动收集所有连入当前节点的上游分支输出，无需手写变量名。"
    )
    color = "#0284c7"
    lane = "control"
    ports = ["out"]
    params_schema = {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "title": "合并模式",
                "default": "dict",
                "enum": ["dict", "deep_dict", "keyed", "list"],
                "description": (
                    "dict：浅合并字典；deep_dict：递归深合并嵌套字典；"
                    "keyed：按分支键名保留各自完整输出；list：聚合为列表"
                ),
            },
            "sources": {
                "title": "待合并来源（留空自动收集所有连入的上游节点；支持变量名列表、逗号分隔字符串或 {key: value} 映射）",
            },
            "flatten": {
                "type": "boolean",
                "title": "展开列表元素（list 模式将各分支的列表拼接为一个扁平列表）",
                "default": False,
                "x_visible_when": {"mode": "list"},
            },
            "conflict": {
                "type": "string",
                "title": "同名字段冲突策略",
                "default": "overwrite",
                "enum": ["overwrite", "keep_first", "list"],
                "x_advanced": True,
            },
            "skip_empty": {
                "type": "boolean",
                "title": "跳过空值（None / 空字符串）",
                "default": True,
                "x_advanced": True,
            },
        },
    }

    def _collect_entries(self, ctx: Any, raw_sources: Any) -> list[tuple[str, Any]]:
        vars_map = ctx.vars if isinstance(getattr(ctx, "vars", None), dict) else {}
        node_outputs = getattr(ctx, "node_outputs", None)
        if not isinstance(node_outputs, dict):
            node_outputs = {}

        # 1. 显式 dict 映射：{"branch_a": val_a, ...}
        if isinstance(raw_sources, dict):
            return [(str(k), v) for k, v in raw_sources.items()]

        # 2. 显式逗号/换行分隔的变量名字符串："a, b"
        if isinstance(raw_sources, str) and raw_sources.strip():
            tokens = [t.strip() for t in raw_sources.replace("\n", ",").split(",") if t.strip()]
            out: list[tuple[str, Any]] = []
            for tok in tokens:
                val = resolve_var_path(vars_map, tok)
                if val is _MISSING and tok in node_outputs:
                    val = node_outputs[tok]
                if val is not _MISSING:
                    out.append((tok, val))
            return out

        # 3. 显式列表：变量名或已插值的字面量/对象
        if isinstance(raw_sources, list) and len(raw_sources) > 0:
            out = []
            for idx, item in enumerate(raw_sources):
                if isinstance(item, str) and item.strip():
                    tok = item.strip()
                    resolved = resolve_var_path(vars_map, tok)
                    if resolved is not _MISSING:
                        out.append((tok, resolved))
                        continue
                    if tok in node_outputs:
                        out.append((tok, node_outputs[tok]))
                        continue
                out.append((f"item_{idx}", item))
            return out

        # 4. 留空：自动根据当前图连入边收集所有上游节点输出（保持连线顺序）
        graph = getattr(ctx, "graph", None)
        cur_nid = str(getattr(ctx, "current_node_id", "") or "").strip()
        if isinstance(graph, dict) and cur_nid:
            edges = graph.get("edges") or []
            nodes = graph.get("nodes") or []
            node_map = nodes if isinstance(nodes, dict) else {str(n.get("id") or ""): n for n in nodes if isinstance(n, dict) and n.get("id")}
            seen_src: set[str] = set()
            out = []
            for edge in edges:
                if not isinstance(edge, dict):
                    continue
                if str(edge.get("to") or "") != cur_nid:
                    continue
                port = str(edge.get("port") or "out").strip().lower()
                if port in ("cap", "hook"):
                    continue
                src_nid = str(edge.get("from") or "").strip()
                if not src_nid or src_nid in seen_src:
                    continue
                seen_src.add(src_nid)
                src_node = node_map.get(src_nid) or {}
                save_as = str(src_node.get("save_as") or (src_node.get("params") or {}).get("save_as") or "").strip()
                key = save_as or src_nid
                if src_nid in node_outputs:
                    out.append((key, node_outputs[src_nid]))
                elif save_as and save_as in vars_map:
                    out.append((key, vars_map[save_as]))
            return out

        return []

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        mode = str(params.get("mode") or "dict").strip().lower()
        if mode not in ("dict", "deep_dict", "keyed", "list"):
            return StepResult(ok=False, error=f"不支持的合并模式: {mode!r}")
        conflict = str(params.get("conflict") or "overwrite").strip().lower()
        if conflict not in ("overwrite", "keep_first", "list"):
            conflict = "overwrite"
        flatten = bool(params.get("flatten", False))
        skip_empty = bool(params.get("skip_empty", True))

        raw_entries = self._collect_entries(ctx, params.get("sources"))
        entries = [
            (k, v) for k, v in raw_entries
            if not (skip_empty and (v is None or v == ""))
        ]

        if mode == "list":
            merged_list: list[Any] = []
            for _, val in entries:
                if flatten and isinstance(val, list):
                    merged_list.extend(copy.deepcopy(val))
                else:
                    merged_list.append(copy.deepcopy(val))
            result: Any = merged_list
        elif mode == "keyed":
            keyed: dict[str, Any] = {}
            for k, val in entries:
                out_key = k
                idx = 2
                while out_key in keyed:
                    out_key = f"{k}_{idx}"
                    idx += 1
                keyed[out_key] = copy.deepcopy(val)
            result = keyed
        elif mode == "deep_dict":
            merged_deep: dict[str, Any] = {}
            for src_key, val in entries:
                if isinstance(val, dict):
                    _deep_merge_into(merged_deep, val, conflict)
                else:
                    _shallow_merge_key(merged_deep, src_key, val, conflict)
            result = merged_deep
        else:  # dict
            merged_dict: dict[str, Any] = {}
            for src_key, val in entries:
                if isinstance(val, dict):
                    for k, v in val.items():
                        _shallow_merge_key(merged_dict, str(k), v, conflict)
                else:
                    _shallow_merge_key(merged_dict, src_key, val, conflict)
            result = merged_dict

        return StepResult(
            ok=True,
            actual=result,
            output_var=result,
            next_port="out",
            meta={
                "mode": mode,
                "source_count": len(entries),
                "sources": [k for k, _ in entries],
            },
        )

PACK_META = {
    "id": "control",
    "name": "通用控制流",
    "description": "变量、延时、条件分支、轮询等待、运行内事件同步、快照/回滚与采样收集（内核基础能力）",
    "locked": True,
    "order": 1,
}


def register(registry: PluginRegistry) -> None:
    registry.register_step(SetVarStep())
    registry.register_step(SleepStep())
    registry.register_step(FlowOutputStep())
    registry.register_step(BranchStep())
    registry.register_step(PollUntilStep())
    registry.register_step(EmitEventStep())
    registry.register_step(WaitEventStep())
    registry.register_step(SnapshotStep())
    registry.register_step(RestoreSnapshotStep())
    registry.register_step(CollectStep())
    registry.register_step(MergeStep())


__all__ = [
    "BranchStep",
    "CollectStep",
    "EmitEventStep",
    "FlowOutputStep",
    "MergeStep",
    "PACK_META",
    "PollUntilStep",
    "RestoreSnapshotStep",
    "SetVarStep",
    "SleepStep",
    "SnapshotStep",
    "WaitEventStep",
    "register",
]
