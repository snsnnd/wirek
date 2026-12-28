# -*- coding: utf-8 -*-
"""
条件断言求值模块（后续随 testing 插件整体抽离）：
  - eval_condition — 通用条件断言求值

注：通用底座工具函数已拆至 scptest/core/utils.py，此处保留向后兼容重导出。
"""
from __future__ import annotations

import re
from typing import Any

from .utils import (  # noqa: F401 - backward-compatible re-exports
    _check_type,
    _matches_json_type,
    default_root_dir,
    redact_sensitive,
    redact_text,
    validate_json_schema,
    validate_params,
)

_FALSY_STRINGS = frozenset({"", "false", "0", "no", "fail", "failed", "error", "err", "none", "null"})


def eval_condition(
    op: str,
    expect_val: Any,
    actual: Any,
    *,
    ok: bool = True,
    strip: bool = False,
) -> tuple[bool, str]:
    """通用条件断言求值。"""
    op_n = str(op or "ok").strip().lower()
    act_s = str(actual if actual is not None else "")
    exp_s = str(expect_val if expect_val is not None else "")

    if op_n == "ok":
        if not ok:
            return False, f"期望成功，实际失败: {act_s}"
        if act_s.strip().lower() in _FALSY_STRINGS and actual in (False, 0, None):
            return False, f"期望成功，实际值判定为假: {act_s}"
        return True, ""

    if op_n == "fail":
        if not ok:
            return True, ""
        if actual in (False, 0, None) or act_s.strip().lower() in _FALSY_STRINGS:
            return True, ""
        return False, f"期望失败/假值，实际返回: {act_s}"

    if not ok:
        return False, f"操作失败无法断言({op_n}): {act_s}"

    if op_n == "eq":
        lhs = act_s.strip() if strip else act_s
        rhs = exp_s.strip() if strip else exp_s
        p = lhs == rhs
        return p, "" if p else f"期望 {rhs!r}，实际 {lhs!r}"

    if op_n == "eq_trim":
        p = act_s.strip() == exp_s.strip()
        return p, "" if p else f"期望(去空白) {exp_s.strip()!r}，实际 {act_s.strip()!r}"

    if op_n == "neq":
        lhs = act_s.strip() if strip else act_s
        rhs = exp_s.strip() if strip else exp_s
        p = lhs != rhs
        return p, "" if p else f"期望不等于 {rhs!r}，实际 {lhs!r}"

    if op_n == "neq_trim":
        p = act_s.strip() != exp_s.strip()
        return p, "" if p else f"期望(去空白)不等于 {exp_s.strip()!r}，实际 {act_s.strip()!r}"

    if op_n == "contains":
        p = exp_s in act_s
        return p, "" if p else f"期望包含 {exp_s!r}，实际 {act_s!r}"

    if op_n == "not_contains":
        p = exp_s not in act_s
        return p, "" if p else f"期望不包含 {exp_s!r}，实际 {act_s!r}"

    if op_n == "not_empty":
        p = bool(act_s.strip())
        return p, "" if p else "期望非空，实际为空"

    if op_n == "empty":
        p = not act_s.strip()
        return p, "" if p else f"期望为空，实际 {act_s!r}"

    if op_n == "regex":
        try:
            p = bool(re.search(exp_s, act_s))
            return p, "" if p else f"正则 {exp_s!r} 未匹配 {act_s!r}"
        except re.error as exc:
            return False, f"断言正则非法: {exc}"

    if op_n == "range":
        try:
            lo_s, hi_s = exp_s.split(",", 1)
            lo, hi = float(lo_s.strip()), float(hi_s.strip())
            if lo > hi:
                return False, f"区间下界大于上界: [{lo}, {hi}]"
            num = float(act_s.strip())
            p = lo <= num <= hi
            return p, "" if p else f"期望区间 [{lo}, {hi}]，实际 {num}"
        except Exception as exc:
            return False, f"区间断言解析失败: {exc}"

    if op_n in ("gt", "gte", "lt", "lte"):
        try:
            lhs_f = float(act_s.strip())
            rhs_f = float(exp_s.strip())
        except Exception as exc:
            return False, f"数值比较解析失败({op_n}): {exc}"
        ok_cmp = {
            "gt": lhs_f > rhs_f,
            "gte": lhs_f >= rhs_f,
            "lt": lhs_f < rhs_f,
            "lte": lhs_f <= rhs_f,
        }[op_n]
        sym = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[op_n]
        return ok_cmp, "" if ok_cmp else f"期望 {lhs_f} {sym} {rhs_f}"

    return False, f"未知断言符: {op_n}"
