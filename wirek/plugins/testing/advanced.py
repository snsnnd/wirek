# -*- coding: utf-8 -*-
"""Testing 高级验证与评测积木：
1. testing.assert_many  — 单节点批量软断言（支持点路径取值、数值容差与红绿检查表）
2. testing.schema_check — JSON Schema 契约校验（全量错误收集）
3. testing.baseline     — 黄金基线落盘与版本回归对比（防指标退化/结果漂移）
4. testing.eval_suite   — 数据集批量评测（驱动普通 Flow 或 Harness Agent Flow 统计通过率）
"""
from __future__ import annotations

import json
import math
import re
import time
from pathlib import Path
from typing import Any

from ...core.assertions import eval_condition
from ...core.context import _MISSING, resolve_var_path
from ...core.contracts import Metric, StepPlugin, StepResult
from ...core.env_data import load_dataset_file
from ...sdk.views import kv_view, table_view

CONDITION_OPS = [
    "eq", "neq", "eq_trim", "neq_trim",
    "contains", "not_contains", "regex", "range",
    "gt", "gte", "lt", "lte", "approx",
    "not_empty", "empty", "ok", "fail",
]


def eval_testing_rule(
    op: str,
    expected: Any,
    actual: Any,
    *,
    strip: bool = False,
    tolerance: float | None = None,
    rel_tol: float | None = None,
) -> tuple[bool, str]:
    """统一断言计算器：在核心 16 种比较符基础上补齐 approx 数值绝对/相对容差。"""
    op_norm = str(op or "eq").strip().lower()
    if op_norm == "approx" or (op_norm == "eq" and (tolerance is not None or rel_tol is not None)):
        try:
            a_num = float(actual)
            e_num = float(expected)
        except (TypeError, ValueError):
            return False, f"数值容差比较要求双方均为数字，实际={actual!r}，期望={expected!r}"
        diff = abs(a_num - e_num)
        abs_t = abs(float(tolerance)) if tolerance not in (None, "") else 0.0
        rel_t = abs(float(rel_tol)) if rel_tol not in (None, "") else 0.0
        if abs_t == 0.0 and rel_t == 0.0:
            abs_t = 1e-6
        limit = max(abs_t, rel_t * max(abs(e_num), 1e-12))
        if diff <= limit + 1e-12:
            return True, ""
        return False, f"实际 {a_num} 与期望 {e_num} 偏差 {diff:.6g} 超出容差 {limit:.6g}"
    return eval_condition(op_norm, expected, actual, ok=True, strip=strip)


def _resolve_root_and_project(ctx: Any) -> tuple[Path, str]:
    vars_map = getattr(ctx, "vars", None) if ctx is not None else None
    root_dir = Path.cwd()
    project_id = ""
    if isinstance(vars_map, dict):
        for k in ("root_dir", "workdir"):
            v = vars_map.get(k)
            if v and Path(str(v)).is_dir():
                root_dir = Path(str(v))
                break
        project_id = str(vars_map.get("project_id") or "").strip()
    return root_dir, project_id


def _extract_by_path(obj: Any, path: str) -> Any:
    if not path:
        return obj
    if isinstance(obj, dict):
        val = resolve_var_path(obj, path)
        if val is not _MISSING:
            return val
    cur = obj
    for part in str(path).split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except Exception:
                return _MISSING
        else:
            return _MISSING
    return cur


class AssertManyStep(StepPlugin):
    action = "testing.assert_many"
    group = "测试与断言"
    label = "批量软断言"
    description = "在单个节点内对同一对象或多项指标一次性校验多条规则（支持点路径取值与数值容差），默认跑完所有规则并输出红绿明细表。"
    color = "#059669"
    lane = "testing"
    ports = ["pass", "fail"]
    params_schema = {
        "type": "object",
        "properties": {
            "target": {"title": "目标对象（可选；规则中填写 path 时从此对象提取字段）"},
            "rules": {
                "type": "array",
                "title": "断言规则列表",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string", "title": "规则名称"},
                        "path": {"type": "string", "title": "字段路径（如 data.voltage）"},
                        "actual": {"title": "直接传入实际值（优先于 path）"},
                        "op": {"type": "string", "enum": CONDITION_OPS, "default": "eq"},
                        "expected": {"title": "期望值"},
                        "tolerance": {"type": "number", "title": "绝对容差（可选）"},
                        "rel_tol": {"type": "number", "title": "相对容差比例，如 0.02 表示 2%（可选）"},
                        "strip": {"type": "boolean", "default": False},
                    },
                },
            },
            "fail_fast": {
                "type": "boolean",
                "title": "遇首个失败立即中止（关闭则执行软断言收集全部失败）",
                "default": False,
                "x_advanced": True,
            },
        },
        "required": ["rules"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        rules = params.get("rules")
        if not isinstance(rules, list) or not rules:
            return StepResult(ok=False, error="rules 必须为非空数组", next_port="fail")

        target = params.get("target")
        if isinstance(target, str) and target.strip().startswith(("{", "[")):
            try:
                target = json.loads(target)
            except Exception:
                pass
        fail_fast = bool(params.get("fail_fast", False))

        sub_steps: list[dict[str, Any]] = []
        table_rows: list[dict[str, Any]] = []
        errs: list[str] = []

        for idx, rule in enumerate(rules, 1):
            if not isinstance(rule, dict):
                continue
            rname = str(rule.get("name") or rule.get("path") or f"rule_{idx}")
            path = str(rule.get("path") or "").strip()
            if "actual" in rule and rule.get("actual") is not None:
                act = rule.get("actual")
            elif path:
                extracted = _extract_by_path(target, path)
                act = None if extracted is _MISSING else extracted
            else:
                act = target

            op = str(rule.get("op") or "eq")
            exp = rule.get("expected")
            tol = rule.get("tolerance")
            rel = rule.get("rel_tol")
            strip = bool(rule.get("strip", False))

            if path and act is None and op not in ("empty", "neq", "not_contains"):
                ok, err = False, f"字段 {path!r} 不存在或为空"
            else:
                ok, err = eval_testing_rule(op, exp, act, strip=strip, tolerance=tol, rel_tol=rel)

            if not ok:
                errs.append(f"{rname}: {err}")

            sub_steps.append({
                "id": f"r{idx}",
                "label": rname,
                "ok": ok,
                "actual": act,
                "expected": exp,
                "error": err,
            })
            table_rows.append({
                "rule": rname,
                "op": op,
                "expected": "" if exp is None else str(exp),
                "actual": "" if act is None else str(act),
                "status": "PASS" if ok else "FAIL",
                "error": err or "-",
            })
            if not ok and fail_fast:
                break

        total = len(sub_steps)
        passed_cnt = sum(1 for s in sub_steps if s["ok"])
        all_ok = len(errs) == 0 and total > 0
        summary = {
            "passed": passed_cnt,
            "failed": total - passed_cnt,
            "total": total,
            "all_ok": all_ok,
            "results": table_rows,
        }
        return StepResult(
            ok=all_ok,
            actual=f"通过 {passed_cnt}/{total}",
            error="; ".join(errs),
            output_var=summary,
            next_port="pass" if all_ok else "fail",
            metrics={"rules_total": total, "rules_passed": passed_cnt, "rules_failed": total - passed_cnt},
            sub_steps=sub_steps,
            views=[table_view(table_rows, title=f"批量断言明细 ({passed_cnt}/{total})")],
        )


def _validate_json_schema(schema: dict[str, Any], data: Any, path: str = "$") -> list[str]:
    """零依赖 JSON Schema 递归校验，收集全部违规项。"""
    errors: list[str] = []
    if not isinstance(schema, dict):
        return errors

    expected_type = schema.get("type")
    if expected_type:
        types = expected_type if isinstance(expected_type, list) else [expected_type]
        type_ok = False
        for t in types:
            if t == "object" and isinstance(data, dict):
                type_ok = True
            elif t == "array" and isinstance(data, list):
                type_ok = True
            elif t == "string" and isinstance(data, str):
                type_ok = True
            elif t == "integer" and isinstance(data, int) and not isinstance(data, bool):
                type_ok = True
            elif t == "number" and isinstance(data, (int, float)) and not isinstance(data, bool):
                type_ok = True
            elif t == "boolean" and isinstance(data, bool):
                type_ok = True
            elif t == "null" and data is None:
                type_ok = True
        if not type_ok:
            errors.append(f"{path}: 期望类型 {expected_type}，实际为 {type(data).__name__}")
            return errors

    if "enum" in schema and isinstance(schema["enum"], list):
        if data not in schema["enum"]:
            errors.append(f"{path}: 值 {data!r} 不在允许枚举 {schema['enum']!r} 中")

    if isinstance(data, (int, float)) and not isinstance(data, bool):
        if "minimum" in schema and data < schema["minimum"]:
            errors.append(f"{path}: {data} < minimum({schema['minimum']})")
        if "maximum" in schema and data > schema["maximum"]:
            errors.append(f"{path}: {data} > maximum({schema['maximum']})")

    if isinstance(data, str):
        if "minLength" in schema and len(data) < int(schema["minLength"]):
            errors.append(f"{path}: 长度 {len(data)} < minLength({schema['minLength']})")
        if "pattern" in schema and not re.search(str(schema["pattern"]), data):
            errors.append(f"{path}: 不匹配正则 {schema['pattern']!r}")

    if isinstance(data, dict):
        for req in schema.get("required") or []:
            if req not in data or data[req] is None:
                errors.append(f"{path}.{req}: 缺少必填字段")
        props = schema.get("properties")
        if isinstance(props, dict):
            for k, sub_schema in props.items():
                if k in data and isinstance(sub_schema, dict):
                    errors.extend(_validate_json_schema(sub_schema, data[k], f"{path}.{k}"))

    if isinstance(data, list):
        if "minItems" in schema and len(data) < int(schema["minItems"]):
            errors.append(f"{path}: 元素数 {len(data)} < minItems({schema['minItems']})")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for i, elem in enumerate(data):
                errors.extend(_validate_json_schema(item_schema, elem, f"{path}[{i}]"))

    return errors


class SchemaCheckStep(StepPlugin):
    action = "testing.schema_check"
    group = "测试与断言"
    label = "JSON Schema 契约校验"
    description = "校验接口响应、设备数据或 Agent 结构化输出是否符合 JSON Schema 契约，一次性收集全部字段违规项。"
    color = "#0d9488"
    lane = "testing"
    ports = ["pass", "fail"]
    params_schema = {
        "type": "object",
        "properties": {
            "data": {"title": "待校验数据（JSON 对象或 JSON 字符串）"},
            "schema": {"type": "object", "title": "JSON Schema 契约定义"},
        },
        "required": ["data", "schema"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        raw_data = params.get("data")
        raw_schema = params.get("schema")

        if isinstance(raw_data, str):
            try:
                raw_data = json.loads(raw_data)
            except Exception as exc:
                return StepResult(
                    ok=False,
                    actual="invalid_json",
                    error=f"待校验数据不是合法 JSON: {exc}",
                    next_port="fail",
                )
        if isinstance(raw_schema, str):
            try:
                raw_schema = json.loads(raw_schema)
            except Exception as exc:
                return StepResult(
                    ok=False,
                    actual="invalid_schema",
                    error=f"schema 不是合法 JSON 对象: {exc}",
                    next_port="fail",
                )
        if not isinstance(raw_schema, dict):
            return StepResult(ok=False, error="schema 必须为 JSON 对象", next_port="fail")

        violations = _validate_json_schema(raw_schema, raw_data)
        passed = len(violations) == 0
        out = {"ok": passed, "error_count": len(violations), "errors": violations}
        views = (
            [kv_view({"status": "PASS", "errors": 0}, title="Schema 契约校验")]
            if passed
            else [
                table_view(
                    [{"index": i, "violation": v} for i, v in enumerate(violations, 1)],
                    title=f"Schema 违规明细 ({len(violations)})",
                )
            ]
        )
        return StepResult(
            ok=passed,
            actual="契约校验通过" if passed else f"发现 {len(violations)} 处契约违规",
            error="; ".join(violations[:5]),
            output_var=out,
            next_port="pass" if passed else "fail",
            metrics={"schema_errors": len(violations)},
            views=views,
        )


class BaselineStep(StepPlugin):
    action = "testing.baseline"
    group = "测试与断言"
    label = "黄金基线回归对比"
    description = "记录（record）或对比（compare）关键指标黄金基线，自动检测性能退化或通过率下滑并输出前后对比表。"
    color = "#4f46e5"
    lane = "testing"
    ports = ["pass", "fail"]
    params_schema = {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "title": "操作模式",
                "default": "compare",
                "enum": ["compare", "record", "record_if_missing"],
            },
            "name": {"type": "string", "title": "基线名称（如 api_latency_v1）", "default": "default"},
            "metrics": {"type": "object", "title": "当前指标字典（如 {{agg_result}}）"},
            "rules": {
                "type": "object",
                "title": "分指标回归规则 {指标名: {direction: lower_is_better|higher_is_better|exact, max_pct, max_delta}}",
                "default": {},
            },
            "default_max_pct": {
                "type": "number",
                "title": "默认最大允许漂移百分比（%，如 10 表示允许 ±10%）",
                "default": 10.0,
            },
            "update_on_pass": {
                "type": "boolean",
                "title": "对比通过后自动刷新基线",
                "default": False,
                "x_advanced": True,
            },
        },
        "required": ["name", "metrics"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        mode = str(params.get("mode") or "compare").strip().lower()
        raw_name = str(params.get("name") or "default").strip()
        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", raw_name).strip("_") or "default"
        cur_metrics = params.get("metrics")
        if not isinstance(cur_metrics, dict) or not cur_metrics:
            return StepResult(ok=False, error="metrics 必须为非空字典", next_port="fail")

        root_dir, project_id = _resolve_root_and_project(ctx)
        base_dir = (
            root_dir / "projects" / project_id / ".wirek_baselines"
            if project_id
            else root_dir / ".wirek_baselines"
        )
        base_dir.mkdir(parents=True, exist_ok=True)
        bfile = base_dir / f"{safe_name}.json"

        if mode == "record" or (mode == "record_if_missing" and not bfile.is_file()):
            payload = {
                "name": safe_name,
                "recorded_at": time.time(),
                "metrics": cur_metrics,
            }
            bfile.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            rows = [{"metric": k, "baseline": str(v)} for k, v in cur_metrics.items()]
            return StepResult(
                ok=True,
                actual=f"已记录基线 {safe_name} ({len(cur_metrics)} 项指标)",
                output_var={"mode": "recorded", "name": safe_name, "path": str(bfile), "metrics": cur_metrics},
                next_port="pass",
                views=[table_view(rows, title=f"已写入黄金基线 · {safe_name}")],
            )

        if not bfile.is_file():
            return StepResult(
                ok=False,
                actual="missing_baseline",
                error=f"未找到基线文件 {safe_name!r}，请先以 mode='record' 或 'record_if_missing' 记录基线",
                next_port="fail",
            )

        saved = json.loads(bfile.read_text(encoding="utf-8"))
        base_metrics = saved.get("metrics") if isinstance(saved.get("metrics"), dict) else {}
        rules = params.get("rules") if isinstance(params.get("rules"), dict) else {}
        default_max_pct = float(params.get("default_max_pct", 10.0) or 0.0)

        rows: list[dict[str, Any]] = []
        sub_steps: list[dict[str, Any]] = []
        regressions: list[str] = []

        for k, cur_v in cur_metrics.items():
            if k not in base_metrics:
                rows.append({"metric": k, "baseline": "-", "current": str(cur_v), "delta": "-", "status": "NEW"})
                continue
            base_v = base_metrics[k]
            rule = rules.get(k) if isinstance(rules.get(k), dict) else {}
            direction = str(rule.get("direction") or "symmetric").strip().lower()
            max_pct = rule.get("max_pct")
            max_delta = rule.get("max_delta")
            if max_pct is None and max_delta is None and direction != "exact":
                max_pct = default_max_pct

            is_num = (
                isinstance(cur_v, (int, float))
                and not isinstance(cur_v, bool)
                and isinstance(base_v, (int, float))
                and not isinstance(base_v, bool)
            )
            ok = True
            err = ""
            delta_str = "-"
            if is_num:
                delta = float(cur_v) - float(base_v)
                pct = (delta / abs(float(base_v)) * 100.0) if abs(float(base_v)) > 1e-12 else (0.0 if delta == 0 else 100.0)
                delta_str = f"{delta:+.4g} ({pct:+.1f}%)"
                if direction == "exact":
                    ok = math.isclose(float(cur_v), float(base_v), rel_tol=1e-9, abs_tol=1e-9)
                elif direction == "lower_is_better":
                    if max_delta is not None and delta > float(max_delta):
                        ok = False
                    if max_pct is not None and pct > float(max_pct):
                        ok = False
                elif direction == "higher_is_better":
                    if max_delta is not None and (-delta) > float(max_delta):
                        ok = False
                    if max_pct is not None and (-pct) > float(max_pct):
                        ok = False
                else:  # symmetric
                    if max_delta is not None and abs(delta) > float(max_delta):
                        ok = False
                    if max_pct is not None and abs(pct) > float(max_pct):
                        ok = False
                if not ok:
                    err = f"{k} 回归超限: 基线 {base_v} -> 当前 {cur_v} ({delta_str})"
            else:
                ok = str(cur_v) == str(base_v)
                delta_str = "same" if ok else "changed"
                if not ok:
                    err = f"{k} 值漂移: 基线 {base_v!r} -> 当前 {cur_v!r}"

            if not ok:
                regressions.append(err)
            rows.append({
                "metric": k,
                "baseline": str(base_v),
                "current": str(cur_v),
                "delta": delta_str,
                "status": "PASS" if ok else "REGRESSED",
            })
            sub_steps.append({
                "id": str(k),
                "label": f"基线对比：{k}",
                "ok": ok,
                "actual": cur_v,
                "expected": base_v,
                "error": err,
            })

        all_ok = len(regressions) == 0
        if all_ok and bool(params.get("update_on_pass", False)):
            bfile.write_text(
                json.dumps({"name": safe_name, "recorded_at": time.time(), "metrics": cur_metrics}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        out = {
            "mode": "compared",
            "name": safe_name,
            "ok": all_ok,
            "regressions": regressions,
            "rows": rows,
        }
        return StepResult(
            ok=all_ok,
            actual=f"基线对比通过 ({len(rows)} 项)" if all_ok else f"检测到 {len(regressions)} 项指标退化",
            error="; ".join(regressions),
            output_var=out,
            next_port="pass" if all_ok else "fail",
            metrics={"baseline_metrics": len(rows), "baseline_regressions": len(regressions)},
            sub_steps=sub_steps,
            views=[table_view(rows, title=f"黄金基线回归对比 · {safe_name}")],
        )


class EvalSuiteStep(StepPlugin):
    action = "testing.eval_suite"
    group = "测试与断言"
    label = "数据集批量评测"
    description = "读取 CSV/JSON 数据集或内联用例列表，批量驱动指定子 Flow（支持普通接口/设备流或 Harness Agent 流），自动汇总通过率、耗时与错题明细。"
    color = "#7c3aed"
    lane = "testing"
    ports = ["pass", "fail"]
    params_schema = {
        "type": "object",
        "properties": {
            "flow_id": {"type": "string", "title": "被测子流程 ID"},
            "dataset": {"title": "数据集文件路径（如 datasets/cases.csv）或内联用例数组"},
            "env": {"type": "string", "title": "运行环境名（可选）", "default": ""},
            "expected_field": {"type": "string", "title": "期望值字段名（默认 expected）", "default": "expected"},
            "actual_path": {"type": "string", "title": "从子流程输出提取实际值的路径（如 text 或 data.status，留空取完整输出）", "default": ""},
            "op": {"type": "string", "title": "单用例判定比较符", "default": "contains", "enum": CONDITION_OPS},
            "min_pass_rate": {"type": "number", "title": "套件最低通过率 0~100（默认 100）", "default": 100.0},
            "max_cases": {"type": "integer", "title": "最多评测条数（0 表示全部）", "default": 0, "minimum": 0, "x_advanced": True},
        },
        "required": ["flow_id", "dataset"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        from ...core.engine import GenericEngine
        from ...core.registry import get_default_registry
        from ...workspace.flow_store import load_flow

        fid = str(params.get("flow_id") or "").strip()
        ds_arg = params.get("dataset")
        if not fid:
            return StepResult(ok=False, error="flow_id 不能为空", next_port="fail")

        root_dir, project_id = _resolve_root_and_project(ctx)
        proj_dir = (root_dir / "projects" / project_id) if project_id else root_dir

        if isinstance(ds_arg, list):
            cases = [r for r in ds_arg if isinstance(r, dict)]
        elif isinstance(ds_arg, str) and ds_arg.strip():
            try:
                cases = load_dataset_file(ds_arg.strip(), base_dir=proj_dir)
            except Exception as exc:
                return StepResult(ok=False, error=f"加载数据集失败: {exc}", next_port="fail")
        else:
            return StepResult(ok=False, error="dataset 必须为文件路径或用例数组", next_port="fail")

        max_cases = max(0, int(params.get("max_cases") or 0))
        if max_cases > 0:
            cases = cases[:max_cases]
        if not cases:
            return StepResult(ok=False, error="数据集为空，无可执行用例", next_port="fail")

        try:
            sub_plan = load_flow(fid, project_id=project_id or "hub", root_dir=root_dir)
        except Exception as exc:
            return StepResult(ok=False, error=f"加载被测流程 {fid!r} 失败: {exc}", next_port="fail")

        reg = getattr(ctx, "registry", None) or get_default_registry(auto_discover=True, root_dir=root_dir)
        env_name = str(params.get("env") or getattr(ctx, "env", "") or "")
        expected_field = str(params.get("expected_field") or "expected").strip()
        actual_path = str(params.get("actual_path") or "").strip()
        op = str(params.get("op") or "contains").strip().lower()
        min_pass_rate = float(params.get("min_pass_rate", 100.0))

        def _flow_loader(sub_fid: str) -> dict[str, Any]:
            return load_flow(sub_fid, project_id=project_id or "hub", root_dir=root_dir)

        engine = GenericEngine(reg, flow_loader=_flow_loader)
        case_rows: list[dict[str, Any]] = []
        sub_steps: list[dict[str, Any]] = []
        durations: list[float] = []

        for idx, row in enumerate(cases, 1):
            if ctx is not None and getattr(ctx, "cancelled", False):
                break
            cid = str(row.get("id") or row.get("case_id") or f"case_{idx}")
            merged_vars = dict(sub_plan.get("vars") or {})
            merged_vars.update(row)
            merged_vars.setdefault("root_dir", str(root_dir))
            if project_id:
                merged_vars.setdefault("project_id", project_id)
            run_plan = {**sub_plan, "vars": merged_vars}

            t0 = time.monotonic()
            res = engine.run(run_plan, env=env_name, root_dir=root_dir, origin="flow")
            dur_ms = round((time.monotonic() - t0) * 1000.0, 1)
            durations.append(dur_ms)

            flow_ok = bool((res.get("summary") or {}).get("ok", False))
            steps = res.get("steps") or []
            last_actual: Any = steps[-1].get("actual") if steps else ""
            # 若子流程使用了 control.output，优先取其值
            for st in reversed(steps):
                if st.get("action") == "control.output":
                    last_actual = st.get("actual")
                    break

            extracted = _extract_by_path(last_actual, actual_path) if actual_path else last_actual
            if extracted is _MISSING:
                extracted = ""

            exp_val = row.get(expected_field) if expected_field else None
            if not flow_ok:
                case_ok = False
                step_errs = [str(st.get("error")) for st in steps if not st.get("ok") and st.get("error")]
                err = "; ".join(step_errs[:3]) or str((res.get("summary") or {}).get("error") or "子流程执行失败")
            elif op == "ok" or (exp_val is None and op not in ("not_empty", "empty")):
                case_ok, err = True, ""
            else:
                case_ok, err = eval_testing_rule(op, exp_val, extracted)

            case_rows.append({
                "case_id": cid,
                "status": "PASS" if case_ok else "FAIL",
                "ms": dur_ms,
                "expected": "" if exp_val is None else str(exp_val)[:80],
                "actual": str(extracted)[:80],
                "error": err[:120] if err else "-",
            })
            sub_steps.append({
                "id": cid,
                "label": f"评测用例：{cid}",
                "ok": case_ok,
                "actual": extracted,
                "expected": exp_val,
                "duration_ms": dur_ms,
                "error": err,
            })

        total = len(case_rows)
        passed_cnt = sum(1 for r in case_rows if r["status"] == "PASS")
        pass_rate = round((passed_cnt / total * 100.0), 2) if total else 0.0
        avg_ms = round(sum(durations) / len(durations), 1) if durations else 0.0
        suite_ok = total > 0 and pass_rate >= min_pass_rate

        out = {
            "flow_id": fid,
            "total": total,
            "passed": passed_cnt,
            "failed": total - passed_cnt,
            "pass_rate": pass_rate,
            "avg_ms": avg_ms,
            "cases": case_rows,
        }
        return StepResult(
            ok=suite_ok,
            actual=f"通过率 {pass_rate}% ({passed_cnt}/{total}) · 平均 {avg_ms}ms",
            error="" if suite_ok else f"通过率 {pass_rate}% < 最低要求 {min_pass_rate}%",
            output_var=out,
            next_port="pass" if suite_ok else "fail",
            metrics={
                "eval_total": total,
                "eval_passed": passed_cnt,
                "pass_rate": pass_rate,
                "avg_ms": avg_ms,
            },
            measurements=[
                Metric(name="eval.pass_rate", value=pass_rate, unit="%"),
                Metric(name="eval.avg_ms", value=avg_ms, unit="ms"),
            ],
            sub_steps=sub_steps,
            views=[
                kv_view(
                    {
                        "flow_id": fid,
                        "pass_rate": f"{pass_rate}%",
                        "passed": f"{passed_cnt}/{total}",
                        "avg_ms": f"{avg_ms}ms",
                    },
                    title="批量评测汇总",
                ),
                table_view(case_rows, title=f"用例评测明细 ({passed_cnt}/{total})"),
            ],
        )


__all__ = [
    "AssertManyStep",
    "BaselineStep",
    "CONDITION_OPS",
    "EvalSuiteStep",
    "SchemaCheckStep",
    "eval_testing_rule",
]
