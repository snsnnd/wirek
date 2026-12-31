# -*- coding: utf-8 -*-
"""输出契约对账（内核能力）。

积木可以通过 `StepPlugin.writes` 声明自己会写哪些变量。声明一旦和真实行为脱钩就会
过期，而过期声明比没有声明更危险。这里用运行时观测到的写入集合与声明做对账：

  - undeclared：实际写了、但没声明（声明缺失）
  - stale     ：声明了、但一次都没写过（声明过期）
  - unobserved：尚未采集到运行数据的积木（需先跑一次）

只报告，不改变运行行为——写入依然宽松。
"""
from __future__ import annotations

from typing import Any, Callable


def _is_wildcard(key: str) -> bool:
    return key.endswith("*")


def _covered(key: str, declared: set[str]) -> bool:
    """写入的键是否被某条声明覆盖（精确名或通配前缀）。"""
    if key in declared:
        return True
    for d in declared:
        if _is_wildcard(d) and key.startswith(d[:-1]):
            return True
    return False


def audit_writes(
    records: list[dict[str, Any]],
    declared_writes: Callable[[str, dict[str, Any]], dict[str, str]],
    *,
    ignore_prefixes: tuple[str, ...] = ("_",),
) -> dict[str, Any]:
    """对比步骤记录里的实际写入与积木声明。

    records 为引擎返回的 steps 列表（含 action / params / meta.var_writes）。
    declared_writes(action, params) 返回该积木声明的写入键，通常直接传
    `registry.declared_writes`。
    """
    declared_by_action: dict[str, set[str]] = {}
    observed_by_action: dict[str, set[str]] = {}
    params_by_action: dict[str, dict[str, Any]] = {}

    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        action = str(rec.get("action") or "").strip()
        if not action:
            continue
        params = rec.get("params") if isinstance(rec.get("params"), dict) else {}
        params_by_action.setdefault(action, params)
        meta = rec.get("meta") if isinstance(rec.get("meta"), dict) else {}
        written = meta.get("var_writes") or []
        if isinstance(written, str):
            written = [written]
        keys = {str(k) for k in written if str(k) and not str(k).startswith(ignore_prefixes)}
        if keys:
            observed_by_action.setdefault(action, set()).update(keys)
        try:
            declared_by_action.setdefault(action, set()).update(dict(declared_writes(action, params) or {}))
        except Exception:
            declared_by_action.setdefault(action, set())

    undeclared: dict[str, list[str]] = {}
    stale: dict[str, list[str]] = {}
    for action, keys in observed_by_action.items():
        declared = declared_by_action.get(action, set())
        missing = sorted(k for k in keys if not _covered(k, declared))
        if missing:
            undeclared[action] = missing
    for action, declared in declared_by_action.items():
        keys = observed_by_action.get(action, set())
        if not keys:
            continue
        dead = sorted(d for d in declared if not _is_wildcard(d) and d not in keys)
        if dead:
            stale[action] = dead

    observed_actions = set(observed_by_action)
    checked = sorted(observed_actions | set(declared_by_action))
    return {
        "checked_actions": checked,
        "undeclared": undeclared,
        "stale": stale,
        "ok": not undeclared and not stale,
        "summary": _summary(undeclared, stale, len(checked)),
    }


def _summary(undeclared: dict[str, list[str]], stale: dict[str, list[str]], total: int) -> str:
    if not undeclared and not stale:
        return f"输出契约一致（核对 {total} 个积木）"
    parts = [f"核对 {total} 个积木"]
    if undeclared:
        parts.append(f"未声明输出 {len(undeclared)} 个积木")
    if stale:
        parts.append(f"声明过期 {len(stale)} 个积木")
    return "；".join(parts)


def detect_var_contention(records: list[dict[str, Any]]) -> dict[str, Any]:
    """检测「同一个变量键被多个不同积木写入」的争用情况。

    这是键归属问题的数据侧答案：不需要先定命名规范，跑一遍就能看出真实冲突。
    同一积木多次写同一键属正常（重试、循环），只有跨积木时才算争用。
    """
    owners: dict[str, set[str]] = {}
    for rec in records or []:
        if not isinstance(rec, dict):
            continue
        action = str(rec.get("action") or "").strip()
        if not action:
            continue
        meta = rec.get("meta") if isinstance(rec.get("meta"), dict) else {}
        written = meta.get("var_writes") or []
        if isinstance(written, str):
            written = [written]
        for key in {str(k) for k in written if str(k)}:
            owners.setdefault(key, set()).add(action)

    contended = {k: sorted(v) for k, v in owners.items() if len(v) > 1}
    return {
        "contended": contended,
        "contended_keys": sorted(contended),
        "ok": not contended,
        "summary": (
            "无变量键争用"
            if not contended
            else "；".join(f"{k} 被 {len(v)} 个积木写入" for k, v in sorted(contended.items()))
        ),
    }

