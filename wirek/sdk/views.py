# -*- coding: utf-8 -*-
"""
wirek 标准输出视图协议与可扩展视图类型注册表（wirek.sdk.views）。

设计原则：
  1. 业务数据（StepResult.actual / output_var）与 UI 展示（StepResult.views）彻底分离；
  2. 视图类型（kind）通过注册表动态注册：核心预注册 8 个正交基础原语，第三方插件可自由注册自定义 kind、
     schema 校验器与离线 HTML 渲染器；
  3. 每个视图块允许携带 fallback（标准降级数据），前端未注册该 kind 时自动降级展示，绝不白屏。
"""
from __future__ import annotations

import html
import json
import threading
from dataclasses import dataclass
from typing import Any, Callable

VIEW_SCHEMA_VERSION = 1

ViewValidator = Callable[[dict[str, Any]], list[str]]
ViewHtmlRenderer = Callable[[dict[str, Any]], str]


@dataclass
class ViewTypeSpec:
    kind: str
    label: str = ""
    description: str = ""
    validator: ViewValidator | None = None
    html_renderer: ViewHtmlRenderer | None = None

    def to_meta(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "label": self.label or self.kind,
            "description": self.description,
            "has_validator": self.validator is not None,
            "has_html_renderer": self.html_renderer is not None,
        }


_LOCK = threading.RLock()
_VIEW_TYPES: dict[str, ViewTypeSpec] = {}


def register_view_type(
    kind: str,
    *,
    label: str = "",
    description: str = "",
    validator: ViewValidator | None = None,
    html_renderer: ViewHtmlRenderer | None = None,
) -> ViewTypeSpec:
    """注册一个输出视图类型（插件可在 register() 中调用以扩展自定义渲染块）。"""
    k = str(kind or "").strip()
    if not k:
        raise ValueError("view kind 不能为空")
    spec = ViewTypeSpec(
        kind=k,
        label=str(label or k),
        description=str(description or ""),
        validator=validator,
        html_renderer=html_renderer,
    )
    with _LOCK:
        _VIEW_TYPES[k] = spec
    return spec


def get_view_type(kind: str) -> ViewTypeSpec | None:
    with _LOCK:
        return _VIEW_TYPES.get(str(kind or "").strip())


def list_view_types() -> list[dict[str, Any]]:
    with _LOCK:
        return [spec.to_meta() for spec in _VIEW_TYPES.values()]


def view(
    kind: str,
    data: Any,
    *,
    title: str = "",
    fallback: Any = None,
    meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """构造通用 OutputView 字典。"""
    k = str(kind or "").strip()
    if not k:
        raise ValueError("view kind 不能为空")
    out: dict[str, Any] = {
        "schema_version": VIEW_SCHEMA_VERSION,
        "kind": k,
        "data": data,
    }
    if title:
        out["title"] = str(title)
    if fallback is not None:
        out["fallback"] = fallback
    if meta:
        out["meta"] = dict(meta)
    return out


def kv_view(
    items: list[dict[str, Any]] | dict[str, Any],
    *,
    title: str = "",
) -> dict[str, Any]:
    """键值摘要卡片视图。"""
    norm: list[dict[str, Any]] = []
    if isinstance(items, dict):
        for k, v in items.items():
            norm.append({"label": str(k), "value": v})
    else:
        for it in items or []:
            if isinstance(it, dict):
                norm.append({
                    "label": str(it.get("label") or it.get("key") or ""),
                    "value": it.get("value"),
                    **({"tone": str(it["tone"])} if it.get("tone") else {}),
                })
    return view("kv", {"items": norm}, title=title)


def table_view(
    rows: list[dict[str, Any]] | list[list[Any]],
    *,
    columns: list[str] | None = None,
    title: str = "",
    total: int | None = None,
) -> dict[str, Any]:
    """二维表格视图（支持 dict 行列表或二维数组）。"""
    cols = list(columns or [])
    norm_rows: list[dict[str, Any]] = []
    if rows and isinstance(rows[0], dict):
        if not cols:
            seen: list[str] = []
            for r in rows[:50]:
                if isinstance(r, dict):
                    for k in r.keys():
                        ks = str(k)
                        if ks not in seen:
                            seen.append(ks)
            cols = seen
        norm_rows = [dict(r) for r in rows if isinstance(r, dict)]
    elif rows and isinstance(rows[0], (list, tuple)):
        if not cols:
            cols = [f"col_{i + 1}" for i in range(len(rows[0]))]
        for r in rows:
            if isinstance(r, (list, tuple)):
                norm_rows.append({cols[i]: r[i] if i < len(r) else None for i in range(len(cols))})
    payload: dict[str, Any] = {
        "columns": cols,
        "rows": norm_rows,
        "total": total if total is not None else len(norm_rows),
    }
    return view("table", payload, title=title)


def chart_view(chart_spec: dict[str, Any], *, title: str = "") -> dict[str, Any]:
    """标准图表/波形视图（复用 wirek.sdk.charts 协议）。"""
    return view("chart", dict(chart_spec), title=title or str(chart_spec.get("title") or ""))


def code_view(
    content: str,
    *,
    language: str = "text",
    title: str = "",
    diff: bool = False,
) -> dict[str, Any]:
    """代码、终端日志或 Diff 视图。"""
    return view(
        "code",
        {"content": str(content), "language": str(language or "text"), "diff": bool(diff)},
        title=title,
    )


def markdown_view(content: str, *, title: str = "") -> dict[str, Any]:
    """Markdown 富文本视图。"""
    return view("markdown", {"content": str(content)}, title=title)


def media_view(items: list[dict[str, Any]], *, title: str = "") -> dict[str, Any]:
    """图片/附件媒体预览视图。"""
    return view("media", {"items": [dict(x) for x in (items or []) if isinstance(x, dict)]}, title=title)


def json_view(data: Any, *, title: str = "") -> dict[str, Any]:
    """结构化 JSON 折叠树视图。"""
    return view("json", data, title=title)


def agent_view(data: dict[str, Any], *, title: str = "") -> dict[str, Any]:
    """Agent 对话、工具轨迹与 Token 统计视图。"""
    return view("agent", dict(data), title=title)


def validate_view(spec: Any) -> list[str]:
    """校验单个 OutputView 字典，返回问题列表（空列表表示合规）。"""
    if not isinstance(spec, dict):
        return ["view 必须是 dict"]
    kind = str(spec.get("kind") or "").strip()
    if not kind:
        return ["view 缺少非空 kind 字段"]
    if "data" not in spec:
        return [f"view(kind={kind!r}) 缺少 data 字段"]
    vt = get_view_type(kind)
    if vt is None:
        # 允许前端自定义但后端未注册的 kind，只提示非阻断或由调用方决定；此处返回空让扩展更灵活
        return []
    if vt.validator is not None:
        return list(vt.validator(spec))
    return []


def render_view_html(spec: dict[str, Any]) -> str:
    """将 OutputView 渲染为离线 HTML 报告片段（若该 kind 未注册渲染器则降级为 JSON <pre>）。"""
    kind = str(spec.get("kind") or "").strip()
    vt = get_view_type(kind)
    if vt and vt.html_renderer:
        try:
            return vt.html_renderer(spec)
        except Exception:
            pass
    raw = json.dumps(spec.get("data"), ensure_ascii=False, indent=2, default=str)
    title = html.escape(str(spec.get("title") or kind or "output"))
    return f"<div class='wirek-view'><h4>{title}</h4><pre>{html.escape(raw)}</pre></div>"


# ---- 内置基础原语校验器与 HTML 渲染器 ----

def _validate_kv(spec: dict[str, Any]) -> list[str]:
    data = spec.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return ["kv 视图的 data 必须包含 items 列表"]
    return []


def _validate_table(spec: dict[str, Any]) -> list[str]:
    data = spec.get("data")
    if not isinstance(data, dict):
        return ["table 视图的 data 必须是 dict"]
    if not isinstance(data.get("columns"), list) or not isinstance(data.get("rows"), list):
        return ["table 视图的 data 必须包含 columns 与 rows 列表"]
    return []


def _validate_code(spec: dict[str, Any]) -> list[str]:
    data = spec.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("content"), str):
        return ["code 视图的 data 必须包含字符串 content"]
    return []


def _validate_markdown(spec: dict[str, Any]) -> list[str]:
    data = spec.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("content"), str):
        return ["markdown 视图的 data 必须包含字符串 content"]
    return []


def _validate_media(spec: dict[str, Any]) -> list[str]:
    data = spec.get("data")
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return ["media 视图的 data 必须包含 items 列表"]
    return []


def _validate_chart_view(spec: dict[str, Any]) -> list[str]:
    from .charts import validate_chart
    return validate_chart(spec.get("data"))


def _render_kv_html(spec: dict[str, Any]) -> str:
    items = (spec.get("data") or {}).get("items") or []
    rows = "".join(
        f"<tr><th>{html.escape(str(it.get('label', '')))}</th><td>{html.escape(str(it.get('value', '')))}</td></tr>"
        for it in items
        if isinstance(it, dict)
    )
    title = f"<h4>{html.escape(str(spec.get('title')))}</h4>" if spec.get("title") else ""
    return f"<div class='wirek-view wirek-view-kv'>{title}<table>{rows}</table></div>"


def _render_table_html(spec: dict[str, Any]) -> str:
    data = spec.get("data") or {}
    cols = data.get("columns") or []
    rows = data.get("rows") or []
    thead = "".join(f"<th>{html.escape(str(c))}</th>" for c in cols)
    tbody = "".join(
        "<tr>" + "".join(f"<td>{html.escape(str(r.get(c, '')))}</td>" for c in cols) + "</tr>"
        for r in rows[:200]
        if isinstance(r, dict)
    )
    title = f"<h4>{html.escape(str(spec.get('title')))}</h4>" if spec.get("title") else ""
    return f"<div class='wirek-view wirek-view-table'>{title}<table><thead><tr>{thead}</tr></thead><tbody>{tbody}</tbody></table></div>"


def _render_code_html(spec: dict[str, Any]) -> str:
    data = spec.get("data") or {}
    content = html.escape(str(data.get("content") or ""))
    lang = html.escape(str(data.get("language") or "text"))
    title = f"<h4>{html.escape(str(spec.get('title')))}</h4>" if spec.get("title") else ""
    return f"<div class='wirek-view wirek-view-code'>{title}<pre data-lang='{lang}'>{content}</pre></div>"


def _register_builtin_view_types() -> None:
    register_view_type("kv", label="键值摘要", description="键值对摘要卡片", validator=_validate_kv, html_renderer=_render_kv_html)
    register_view_type("table", label="数据表", description="二维结构化表格", validator=_validate_table, html_renderer=_render_table_html)
    register_view_type("chart", label="图表/波形", description="交互式图表与多通道波形", validator=_validate_chart_view)
    register_view_type("code", label="代码/日志", description="源码、终端输出或 Diff", validator=_validate_code, html_renderer=_render_code_html)
    register_view_type("markdown", label="Markdown", description="富文本说明或报告", validator=_validate_markdown)
    register_view_type("media", label="媒体预览", description="图片与附件预览", validator=_validate_media)
    register_view_type("json", label="JSON 树", description="可折叠结构化数据树")
    register_view_type("agent", label="Agent 轨迹", description="对话回复、工具调用与 Token 统计")


_register_builtin_view_types()

__all__ = [
    "VIEW_SCHEMA_VERSION",
    "ViewHtmlRenderer",
    "ViewTypeSpec",
    "ViewValidator",
    "agent_view",
    "chart_view",
    "code_view",
    "get_view_type",
    "json_view",
    "kv_view",
    "list_view_types",
    "markdown_view",
    "media_view",
    "register_view_type",
    "render_view_html",
    "table_view",
    "validate_view",
    "view",
]
