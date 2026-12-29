# -*- coding: utf-8 -*-
"""通用控制流插件（变量、延时、条件分支、快照/回滚与采样收集，与具体业务/测试领域无关）。"""
from __future__ import annotations

from typing import Any

from ...core.assertions import eval_condition
from ...core.contracts import StepPlugin, StepResult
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


PACK_META = {
    "id": "control",
    "name": "通用控制流",
    "description": "变量、延时、条件分支、快照/回滚与采样收集（内核基础能力）",
    "locked": True,
    "order": 1,
}


def register(registry: PluginRegistry) -> None:
    registry.register_step(SetVarStep())
    registry.register_step(SleepStep())
    registry.register_step(FlowOutputStep())
    registry.register_step(BranchStep())
    registry.register_step(SnapshotStep())
    registry.register_step(RestoreSnapshotStep())
    registry.register_step(CollectStep())


__all__ = [
    "BranchStep",
    "CollectStep",
    "FlowOutputStep",
    "PACK_META",
    "RestoreSnapshotStep",
    "SetVarStep",
    "SleepStep",
    "SnapshotStep",
    "register",
]
