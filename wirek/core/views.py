# -*- coding: utf-8 -*-
"""默认视图推导（内核能力）。

插件的 `StepResult.views` 是显式富输出；但绝大多数积木不提供 views，前端只能退回原始
JSON。这里按值的实际形状推导一份「够用」的默认视图：

    dict           -> 键值卡
    list[dict]     -> 数据表
    list[标量]     -> 单列表格
    长文本/多行     -> 代码/日志块
    标量 / None    -> 不推导（前端按文本渲染即可）

插件显式提供 views 时完全不介入，保持「插件优先、推导兜底」。
"""
from __future__ import annotations

import json
from typing import Any

VIEW_SCHEMA_VERSION = 1

_MAX_ROWS = 100
_MAX_COLUMNS = 12
_MAX_ITEMS = 24
_BRIEF_CHARS = 120
_TEXT_CHARS = 4000


def _brief(value: Any) -> Any:
    """把值压缩成适合卡片展示的短表示。"""
    if isinstance(value, str):
        text = value
        if len(text) > _BRIEF_CHARS:
            return text[:_BRIEF_CHARS] + "…"
        return text
    if isinstance(value, (dict, list, tuple)):
        try:
            raw = json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            raw = str(value)
        return raw if len(raw) <= _BRIEF_CHARS else raw[:_BRIEF_CHARS] + "…"
    return value


def _kv(actual: dict[str, Any], title: str) -> dict[str, Any]:
    items = [
        {"label": str(k), "value": _brief(v)}
        for k, v in list(actual.items())[:_MAX_ITEMS]
    ]
    data: dict[str, Any] = {"items": items}
    if len(actual) > _MAX_ITEMS:
        data["truncated"] = True
        data["total"] = len(actual)
    return {"schema_version": VIEW_SCHEMA_VERSION, "kind": "kv", "title": title, "data": data}


def _table(rows: list[Any], title: str) -> dict[str, Any]:
    if rows and isinstance(rows[0], dict):
        columns: list[str] = []
        for row in rows[:_MAX_ROWS]:
            if isinstance(row, dict):
                for k in row.keys():
                    ks = str(k)
                    if ks not in columns:
                        columns.append(ks)
        columns = columns[:_MAX_COLUMNS]
        norm = [
            {c: _brief(r.get(c)) for c in columns}
            for r in rows[:_MAX_ROWS]
            if isinstance(r, dict)
        ]
    else:
        columns = ["value"]
        norm = [{"value": _brief(r)} for r in rows[:_MAX_ROWS]]
    return {
        "schema_version": VIEW_SCHEMA_VERSION,
        "kind": "table",
        "title": title,
        "data": {"columns": columns, "rows": norm, "total": len(rows)},
    }


def derive_views(actual: Any, *, title: str = "") -> list[dict[str, Any]]:
    """按实际输出推导默认视图；无法判断形状时返回空列表。"""
    if isinstance(actual, dict):
        if not actual:
            return []
        return [_kv(actual, title)]
    if isinstance(actual, tuple):
        actual = list(actual)
    if isinstance(actual, list):
        if not actual:
            return []
        return [_table(actual, title)]
    if isinstance(actual, str):
        if "\n" in actual or len(actual) > 200:
            content = actual[:_TEXT_CHARS]
            return [
                {
                    "schema_version": VIEW_SCHEMA_VERSION,
                    "kind": "code",
                    "title": title,
                    "data": {"content": content, "language": "text", "diff": False},
                }
            ]
    return []


__all__ = ["VIEW_SCHEMA_VERSION", "derive_views"]
