# -*- coding: utf-8 -*-
"""
测试与断言插件包（testing）：
将测试领域专有的条件断言、批量软断言、JSON Schema 契约校验、快照对比、多值一致性、
指标阈值聚合、交叉对账、黄金基线回归对比与数据集批量评测抽离为可按项目开关的独立插件包。
"""
from __future__ import annotations

import fnmatch
import re
import statistics
from typing import Any

from ...core.assertions import eval_condition
from ...core.contracts import StepPlugin, StepResult
from ...core.registry import PluginRegistry
from ...sdk.views import kv_view, table_view
from .advanced import (
    AssertManyStep,
    BaselineStep,
    CONDITION_OPS,
    EvalSuiteStep,
    SchemaCheckStep,
    eval_testing_rule,
)


class AssertStep(StepPlugin):
    action = "testing.assert"
    group = "测试与断言"
    label = "条件断言"
    description = "对实际值与期望值执行条件断言（支持 approx 数值容差），并通过 pass / fail 端口路由。"
    color = "#059669"
    lane = "testing"
    ports = ["pass", "fail"]
    params_schema = {
        "type": "object",
        "properties": {
            "actual": {"title": "实际值（支持 {{var}}）"},
            "op": {
                "type": "string",
                "title": "比较符",
                "default": "eq",
                "enum": CONDITION_OPS,
            },
            "expected": {"title": "期望值"},
            "tolerance": {"type": "number", "title": "绝对容差（approx 或 eq 时可选）", "x_advanced": True},
            "rel_tol": {"type": "number", "title": "相对容差比例，如 0.02 表示 2%（可选）", "x_advanced": True},
            "strip": {"type": "boolean", "title": "比较前去除首尾空白", "default": False, "x_advanced": True},
        },
        "required": ["actual"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        actual = params.get("actual", "")
        op = str(params.get("op") or "eq")
        expected = params.get("expected") if params.get("expected") is not None else ""
        strip = bool(params.get("strip", False))
        tolerance = params.get("tolerance")
        rel_tol = params.get("rel_tol")
        passed, err = eval_testing_rule(
            op,
            expected,
            actual,
            strip=strip,
            tolerance=tolerance,
            rel_tol=rel_tol,
        )
        view_data: dict[str, Any] = {
            "status": "PASS" if passed else "FAIL",
            "op": op,
            "expected": str(expected),
            "actual": str(actual),
        }
        if err:
            view_data["error"] = err
        return StepResult(
            ok=passed,
            actual=actual if isinstance(actual, (int, float, bool)) else str(actual),
            error=err,
            next_port="pass" if passed else "fail",
            views=[kv_view(view_data, title="条件断言")],
        )


class DiffCheckStep(StepPlugin):
    action = "testing.diff_check"
    group = "测试与断言"
    label = "快照对比断言"
    description = "对比当前资源状态与先前 control.snapshot 保存的快照，断言实际变更项数是否符合预期。"
    color = "#0369a1"
    lane = "testing"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "快照名", "default": "base"},
            "resource": {"type": "string", "title": "资源名", "default": "default"},
            "expect_changes": {"type": "integer", "title": "期望变更数", "default": 0},
            "ignore_keys": {"type": "array", "title": "忽略的动态字段", "items": {"type": "string"}, "default": []},
            "track_keys": {"type": "array", "title": "仅追踪记录不判失败的动态字段", "items": {"type": "string"}, "default": []},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        snap_name = str(params.get("name") or "base")
        expect_changes = int(params.get("expect_changes", 0))
        ignore_patterns = [str(p) for p in (params.get("ignore_keys") or []) if str(p).strip()]
        track_patterns = [str(p) for p in (params.get("track_keys") or []) if str(p).strip()]
        res = ctx.get_resource(params.get("resource"))
        before = ctx.snapshots.get(snap_name) or {}
        after = res.snapshot()
        raw_changes = [k for k in sorted(set(before) | set(after)) if before.get(k) != after.get(k)]
        ignored: list[str] = []
        tracked: list[dict[str, Any]] = []
        changes: list[str] = []
        diff_rows: list[dict[str, Any]] = []
        for k in raw_changes:
            if any(fnmatch.fnmatch(k, pat) for pat in track_patterns):
                tracked.append({"key": k, "before": before.get(k), "after": after.get(k)})
                diff_rows.append({
                    "key": k,
                    "kind": "tracked",
                    "before": str(before.get(k)),
                    "after": str(after.get(k)),
                })
            elif any(fnmatch.fnmatch(k, pat) for pat in ignore_patterns):
                ignored.append(k)
            else:
                changes.append(k)
                diff_rows.append({
                    "key": k,
                    "kind": "changed",
                    "before": str(before.get(k)),
                    "after": str(after.get(k)),
                })
        passed = len(changes) == expect_changes
        actual_text = len(changes)
        err = "" if passed else f"期望变化 {expect_changes} 项，实际变化 {len(changes)} 项: {changes[:5]}"
        meta: dict[str, Any] = {}
        if ignored:
            meta["ignored_keys"] = ignored
        if tracked:
            meta["tracked_changes"] = tracked
        if changes:
            meta["changed_keys"] = changes
        views = (
            [table_view(diff_rows, title=f"快照差异明细 · {snap_name} ({len(changes)} 变更)")]
            if diff_rows
            else [
                kv_view(
                    {
                        "snapshot": snap_name,
                        "status": "PASS" if passed else "FAIL",
                        "expect_changes": expect_changes,
                        "diff_count": len(changes),
                        "ignored_count": len(ignored),
                    },
                    title="快照对比断言",
                )
            ]
        )
        return StepResult(
            ok=passed,
            actual=actual_text,
            error=err,
            metrics={
                "diff_count": len(changes),
                "tracked_diff_count": len(tracked),
                "ignored_diff_count": len(ignored),
            },
            meta=meta,
            views=views,
        )


class AllEqualStep(StepPlugin):
    action = "testing.all_equal"
    group = "测试与断言"
    label = "多值一致性断言"
    description = "断言一组结果（如多通道 TCP/UDP 返回）全部完全相等，防止空值或局部不一致。"
    color = "#059669"
    lane = "testing"
    params_schema = {
        "type": "object",
        "properties": {
            "values": {"type": "array", "title": "待比较值列表（支持 {{var}}）"},
            "require_non_empty": {"type": "boolean", "title": "禁止全为空（防空跑误判）", "default": True},
        },
        "required": ["values"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        vals = list(params.get("values") or [])
        if len(vals) < 2:
            return StepResult(ok=False, actual=str(vals), error="至少需要 2 个值才能做一致性对比")
        norm = [str(v) for v in vals]
        if bool(params.get("require_non_empty", True)) and any(v == "" for v in norm):
            return StepResult(ok=False, actual=str(norm), error="存在空值，无法确认多路一致性")
        uniq = list(dict.fromkeys(norm))
        passed = len(uniq) == 1
        return StepResult(
            ok=passed,
            actual=f"{len(norm)} 路一致: {uniq[0][:80]}" if passed else f"存在 {len(uniq)} 种不同值: {uniq[:3]}",
            error="" if passed else f"多值不一致（共 {len(uniq)} 种）",
            metrics={"value_count": len(norm), "unique_count": len(uniq)},
            views=[
                kv_view(
                    {
                        "status": "PASS" if passed else "FAIL",
                        "value_count": len(norm),
                        "unique_count": len(uniq),
                        "sample": uniq[0][:80] if uniq else "",
                    },
                    title="多值一致性断言",
                )
            ],
        )


class AggregateStep(StepPlugin):
    action = "testing.aggregate"
    group = "测试与断言"
    label = "指标聚合与阈值断言"
    description = "对收集的数值列表计算 count/avg/p50/p95/max/std，可选断言 max_p95、max_value、min_count 或针对状态列表计算 ok_rate。"
    color = "#0369a1"
    lane = "testing"
    params_schema = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "title": "列表变量名", "default": "samples"},
            "max_p95": {"type": "number", "title": "P95 上限（可选）"},
            "max_value": {"type": "number", "title": "最大值上限（可选）"},
            "min_count": {"type": "integer", "title": "最小采样数（可选）"},
            "expect_ok_regex": {"type": "string", "title": "按文本列表算成功率时的成功正则（可选）"},
            "min_ok_rate": {"type": "number", "title": "最小成功率 0~100（可选）"},
        },
        "required": ["name"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        name = str(params.get("name") or "").strip()
        raw = ctx.vars.get(name)
        if not isinstance(raw, list) or not raw:
            return StepResult(ok=False, actual="0 samples", error=f"列表变量 {name!r} 为空")
        errs: list[str] = []
        metrics: dict[str, float | int | str | bool] = {"count": len(raw)}
        if params.get("min_count") not in (None, "") and len(raw) < int(params["min_count"]):
            errs.append(f"采样数 {len(raw)} < 最小要求 {params['min_count']}")

        ok_re = str(params.get("expect_ok_regex") or "").strip()
        if ok_re:
            pat = re.compile(ok_re)
            ok_cnt = sum(1 for x in raw if pat.search(str(x)))
            ok_rate = round(ok_cnt / len(raw) * 100.0, 2)
            metrics.update({"ok_count": ok_cnt, "ok_rate": ok_rate})
            if params.get("min_ok_rate") not in (None, "") and ok_rate < float(params["min_ok_rate"]):
                errs.append(f"成功率 {ok_rate}% < 阈值 {params['min_ok_rate']}%")
            actual = f"ok={ok_cnt}/{len(raw)} ({ok_rate}%)"
        else:
            nums = [float(x) for x in raw]
            nums.sort()
            p95_idx = min(len(nums) - 1, max(0, (95 * len(nums) + 99) // 100 - 1))
            avg = round(statistics.mean(nums), 2)
            p50 = round(statistics.median(nums), 2)
            p95 = round(nums[p95_idx], 2)
            mx = round(nums[-1], 2)
            mn = round(nums[0], 2)
            std = round(statistics.stdev(nums), 2) if len(nums) >= 2 else 0.0
            metrics.update({"avg": avg, "p50": p50, "p95": p95, "max": mx, "min": mn, "std": std})
            if params.get("max_p95") not in (None, "") and p95 > float(params["max_p95"]):
                errs.append(f"P95={p95} > 阈值 {params['max_p95']}")
            if params.get("max_value") not in (None, "") and mx > float(params["max_value"]):
                errs.append(f"MAX={mx} > 阈值 {params['max_value']}")
            actual = f"n={len(nums)} avg={avg} p50={p50} p95={p95} max={mx} std={std}"
        return StepResult(
            ok=not errs,
            actual=actual,
            error="; ".join(errs),
            output_var=metrics,
            metrics=metrics,
            views=[kv_view(metrics, title=f"指标聚合 · {name}")],
        )


class CompareLedgersStep(StepPlugin):
    action = "testing.compare_ledgers"
    group = "测试与断言"
    label = "多本账交叉对账"
    description = "把多个来源的账目（如触发数/统计计数/通道输出/日志增量/存图增量）放到一起核对，支持按项配置比较符与数值容差。"
    color = "#7c3aed"
    lane = "testing"
    ports = ["pass", "fail"]
    params_schema = {
        "type": "object",
        "properties": {
            "ledgers": {
                "type": "object",
                "title": "账本映射 {名称: {actual, expected, op?, tolerance?, rel_tol?}}",
            },
        },
        "required": ["ledgers"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        ledgers = params.get("ledgers") or {}
        if not isinstance(ledgers, dict) or not ledgers:
            return StepResult(ok=False, error="ledgers 必须为非空字典", next_port="fail")
        sub_steps: list[dict[str, Any]] = []
        table_rows: list[dict[str, Any]] = []
        errs: list[str] = []
        for k, spec in ledgers.items():
            if not isinstance(spec, dict):
                continue
            act = spec.get("actual")
            exp = spec.get("expected")
            op = str(spec.get("op") or "eq")
            tol = spec.get("tolerance")
            rel = spec.get("rel_tol")
            strip = bool(spec.get("strip", False))
            ok, err = eval_testing_rule(op, exp, act, strip=strip, tolerance=tol, rel_tol=rel)
            if not ok:
                errs.append(f"{k}: {err or f'期望 {exp!r}, 实际 {act!r}'}")
            sub_steps.append({
                "id": str(k),
                "label": f"对账：{k}",
                "ok": ok,
                "actual": act,
                "expected": exp,
                "error": err,
            })
            table_rows.append({
                "ledger": str(k),
                "op": op,
                "expected": "" if exp is None else str(exp),
                "actual": "" if act is None else str(act),
                "status": "PASS" if ok else "FAIL",
                "error": err or "-",
            })
        ok_cnt = sum(1 for s in sub_steps if s["ok"])
        passed = not errs and len(sub_steps) > 0
        return StepResult(
            ok=passed,
            actual=f"对账一致 {ok_cnt}/{len(sub_steps)}",
            error="; ".join(errs),
            next_port="pass" if passed else "fail",
            metrics={"ledgers_total": len(sub_steps), "ledgers_matched": ok_cnt},
            sub_steps=sub_steps,
            views=[table_view(table_rows, title=f"交叉对账明细 ({ok_cnt}/{len(sub_steps)})")],
        )


PACK_META = {
    "id": "testing",
    "name": "测试与断言",
    "description": "条件断言、批量软断言、JSON Schema 契约校验、快照对比、多值一致性、指标聚合、交叉对账、黄金基线回归与数据集批量评测（可按项目开关）",
    "locked": False,
    "order": 12,
}


def register(registry: PluginRegistry) -> None:
    registry.register_step(AssertStep())
    registry.register_step(AssertManyStep())
    registry.register_step(SchemaCheckStep())
    registry.register_step(DiffCheckStep())
    registry.register_step(AllEqualStep())
    registry.register_step(AggregateStep())
    registry.register_step(CompareLedgersStep())
    registry.register_step(BaselineStep())
    registry.register_step(EvalSuiteStep())


__all__ = [
    "AggregateStep",
    "AllEqualStep",
    "AssertManyStep",
    "AssertStep",
    "BaselineStep",
    "CONDITION_OPS",
    "CompareLedgersStep",
    "DiffCheckStep",
    "EvalSuiteStep",
    "PACK_META",
    "SchemaCheckStep",
    "eval_condition",
    "eval_testing_rule",
    "register",
]
