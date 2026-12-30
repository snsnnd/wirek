# -*- coding: utf-8 -*-
"""
wirek 标准图表与波形协议 (Chart / Waveform Protocol v1.0)

所有插件、项目脚本或外部语言插件只要在 StepResult.meta["charts"] 中输出本协议定义的字典，
即可同时被：
  1. Web 工作台节点浮窗内联示波器波形图（含滚轮缩放、拖拽平移、十字游标、放大弹窗）
  2. Reporters 插件生成的离线 HTML 报告
自动识别与渲染，无需编写任何前端代码。
"""
from __future__ import annotations

import math
from typing import Any, Sequence

CHART_SCHEMA_VERSION = "1.0"
DEFAULT_WAVE_COLORS = ("#4f46e5", "#10b981", "#f59e0b", "#ec4899", "#06b6d4", "#8b5cf6")


def _clean_floats(values: Sequence[Any]) -> list[float]:
    out: list[float] = []
    for v in values:
        try:
            f = float(v)
            if math.isfinite(f):
                out.append(f)
        except (TypeError, ValueError):
            continue
    return out


def _fmt_num(v: float) -> str:
    if abs(v) >= 1000:
        return f"{v:.0f}"
    if float(v).is_integer():
        return str(int(v))
    return f"{v:.3f}" if abs(v) < 1 else f"{v:.2f}"


def _normalize_series(
    series: dict[str, Sequence[Any]] | Sequence[dict[str, Any]] | Sequence[int | float],
    x: Sequence[Any] | None = None,
) -> list[dict[str, Any]]:
    """将 dict / list[dict] / list[float] 统一规范为标准 series 列表。"""
    x_list = list(x) if x is not None else None
    result: list[dict[str, Any]] = []

    if isinstance(series, dict):
        for idx, (name, raw_vals) in enumerate(series.items()):
            vals = _clean_floats(raw_vals)
            if not vals:
                continue
            item: dict[str, Any] = {
                "name": str(name),
                "values": vals,
                "color": DEFAULT_WAVE_COLORS[idx % len(DEFAULT_WAVE_COLORS)],
            }
            if x_list is not None:
                item["x"] = x_list[: len(vals)]
            result.append(item)
        return result

    seq = list(series)
    if not seq:
        return []

    if isinstance(seq[0], dict):
        for idx, raw in enumerate(seq):
            if not isinstance(raw, dict):
                continue
            vals = _clean_floats(raw.get("values") or raw.get("data") or [])
            if not vals:
                continue
            item = {
                "name": str(raw.get("name") or f"CH{idx + 1}"),
                "values": vals,
                "color": str(raw.get("color") or DEFAULT_WAVE_COLORS[idx % len(DEFAULT_WAVE_COLORS)]),
            }
            sx = raw.get("x")
            if isinstance(sx, (list, tuple)):
                item["x"] = list(sx)[: len(vals)]
            elif x_list is not None:
                item["x"] = x_list[: len(vals)]
            result.append(item)
        return result

    vals = _clean_floats(seq)
    if vals:
        item = {"name": "CH1", "values": vals, "color": DEFAULT_WAVE_COLORS[0]}
        if x_list is not None:
            item["x"] = x_list[: len(vals)]
        result.append(item)
    return result


def waveform(
    title: str,
    series: dict[str, Sequence[Any]] | Sequence[dict[str, Any]] | Sequence[int | float],
    *,
    x: Sequence[Any] | None = None,
    x_label: str = "",
    unit: str = "",
    subtitle: str = "",
    summary: str = "",
    limit_max: float | None = None,
    limit_min: float | None = None,
    chart_type: str = "waveform",
) -> dict[str, Any]:
    """构造标准多通道波形图规格（兼容示波器/硬件采样/性能时序曲线）。

    示例：
        waveform("电源纹波", {"V_core": [...], "V_io": [...]}, x=["0ms", "1ms", ...], unit="V", limit_max=3.6)
    """
    norm_series = _normalize_series(series, x=x)
    auto_summary = summary
    if not auto_summary and norm_series:
        first = norm_series[0]
        vals = first["values"]
        lo, hi = min(vals), max(vals)
        avg = sum(vals) / len(vals)
        vpp = hi - lo
        u = unit
        auto_summary = (
            f"{first['name']}: min {_fmt_num(lo)}{u} · max {_fmt_num(hi)}{u} "
            f"· avg {_fmt_num(avg)}{u} · Vpp {_fmt_num(vpp)}{u}"
        )

    spec: dict[str, Any] = {
        "schema_version": CHART_SCHEMA_VERSION,
        "type": chart_type,
        "title": str(title or "信号波形"),
        "unit": str(unit or ""),
        "x_label": str(x_label or ""),
        "series": norm_series,
    }
    if x is not None:
        spec["labels"] = [str(v) for v in x]
    if subtitle:
        spec["subtitle"] = str(subtitle)
    if auto_summary:
        spec["summary"] = str(auto_summary)
    if limit_max is not None:
        spec["limit_max"] = float(limit_max)
    if limit_min is not None:
        spec["limit_min"] = float(limit_min)
    return spec


def line_chart(
    title: str,
    series: dict[str, Sequence[Any]] | Sequence[dict[str, Any]] | Sequence[int | float],
    *,
    x: Sequence[Any] | None = None,
    x_label: str = "",
    unit: str = "",
    subtitle: str = "",
    summary: str = "",
    limit_max: float | None = None,
    limit_min: float | None = None,
) -> dict[str, Any]:
    """构造趋势折线图规格（与 waveform 同构，type='line'）。"""
    return waveform(
        title,
        series,
        x=x,
        x_label=x_label,
        unit=unit,
        subtitle=subtitle,
        summary=summary,
        limit_max=limit_max,
        limit_min=limit_min,
        chart_type="line",
    )


def histogram(
    title: str,
    values: Sequence[int | float],
    *,
    bins: int = 10,
    unit: str = "",
    subtitle: str = "",
    summary: str = "",
) -> dict[str, Any]:
    """构造分布直方图规格（用于 HTML 报告延迟/误差分布展示）。"""
    vals = _clean_floats(values)
    spec: dict[str, Any] = {
        "schema_version": CHART_SCHEMA_VERSION,
        "type": "histogram",
        "title": str(title or "分布直方图"),
        "unit": str(unit or ""),
        "bins": max(4, min(30, int(bins))),
        "values": vals,
    }
    if subtitle:
        spec["subtitle"] = str(subtitle)
    if summary:
        spec["summary"] = str(summary)
    return spec


def bar_compare(
    title: str,
    items: Sequence[dict[str, Any]],
    *,
    unit: str = "",
    subtitle: str = "",
    summary: str = "",
) -> dict[str, Any]:
    """构造基线 vs 当前对比柱状图规格。"""
    spec: dict[str, Any] = {
        "schema_version": CHART_SCHEMA_VERSION,
        "type": "bar",
        "title": str(title or "基线对比"),
        "unit": str(unit or ""),
        "items": [dict(it) for it in items if isinstance(it, dict)],
    }
    if subtitle:
        spec["subtitle"] = str(subtitle)
    if summary:
        spec["summary"] = str(summary)
    return spec


_CHART_VALIDATORS: dict[str, Any] = {}


def register_chart_type(chart_type: str, validator: Any) -> None:
    """注册图表类型校验器（支持第三方插件扩展自定义图表，如眼图、频谱图、时序图）。"""
    ct = str(chart_type or "").strip().lower()
    if not ct:
        raise ValueError("chart_type 不能为空")
    _CHART_VALIDATORS[ct] = validator


def list_chart_types() -> list[str]:
    """返回当前已注册的全部图表类型。"""
    return sorted(_CHART_VALIDATORS.keys())


def _validate_series_chart(spec: dict[str, Any]) -> list[str]:
    issues: list[str] = []
    series = spec.get("series")
    vals = spec.get("values")
    if not (isinstance(series, list) and len(series) > 0) and not (isinstance(vals, list) and len(vals) > 0):
        issues.append("waveform/line 图表至少需要非空 series 或 values")
    elif isinstance(series, list):
        for idx, s in enumerate(series):
            if not isinstance(s, dict):
                issues.append(f"series[{idx}] 必须是 dict")
                continue
            sv = s.get("values") if s.get("values") is not None else s.get("data")
            if not isinstance(sv, list) or len(sv) == 0:
                issues.append(f"series[{idx}] 缺少非空 values 数值列表")
    return issues


def _validate_histogram_chart(spec: dict[str, Any]) -> list[str]:
    if not isinstance(spec.get("values"), list) or len(spec["values"]) == 0:
        return ["histogram 图表缺少非空 values 列表"]
    return []


def _validate_bar_chart(spec: dict[str, Any]) -> list[str]:
    if not isinstance(spec.get("items"), list) or len(spec["items"]) == 0:
        return ["bar 图表缺少非空 items 列表"]
    return []


register_chart_type("waveform", _validate_series_chart)
register_chart_type("line", _validate_series_chart)
register_chart_type("histogram", _validate_histogram_chart)
register_chart_type("bar", _validate_bar_chart)


def validate_chart(spec: Any) -> list[str]:
    """校验图表字典是否符合标准图表协议（按已注册图表类型动态分发），返回问题列表。"""
    issues: list[str] = []
    if not isinstance(spec, dict):
        return ["图表规格必须是 dict"]
    ctype = str(spec.get("type") or "").strip().lower()
    validator = _CHART_VALIDATORS.get(ctype)
    if validator is None:
        supported = " / ".join(list_chart_types())
        issues.append(f"未知图表类型 type={ctype!r}（支持 {supported}）")
    if not str(spec.get("title") or "").strip():
        issues.append("缺少 title 字段")
    if validator is not None:
        issues.extend(validator(spec))
    return issues
