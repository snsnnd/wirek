# -*- coding: utf-8 -*-
"""
数据与文件插件包（data）：
提供开箱即用的结构化数据文件读写与表格筛选节点，避免每次读 CSV / JSON / YAML / XLSX 都写脚本：
  - data.load_file   — 读取 CSV / JSON / YAML / XLSX / 文本文件（支持自动编码检测、快捷筛选与截断）
  - data.write_file  — 将列表/字典/文本写出为 CSV / JSON / YAML / 文本文件（自动生成附件）
  - data.filter_rows — 对内存中的字典行列表进行条件筛选、列裁剪或单列提取（可直接喂给 control.for_each）
"""
from __future__ import annotations

from ...sdk.views import table_view

import csv
import json
from pathlib import Path
from typing import Any

import yaml

from ...core.assertions import eval_condition
from ...core.contracts import Attachment, StepPlugin, StepResult
from ...core.registry import PluginRegistry

_SUPPORTED_READ_FORMATS = ["auto", "csv", "json", "yaml", "xlsx", "text"]
_SUPPORTED_WRITE_FORMATS = ["auto", "csv", "json", "yaml", "text"]
_FILTER_OPS = [
    "eq", "neq", "eq_trim", "neq_trim",
    "contains", "not_contains", "regex",
    "gt", "gte", "lt", "lte",
    "not_empty", "empty",
]

PACK_META = {
    "id": "data",
    "name": "数据与文件",
    "description": "读写 CSV / JSON / YAML / XLSX / 文本数据文件，并对表格行执行筛选、列裁剪与列提取",
    "order": 8,
}


def _infer_format(path: Path, explicit: str = "auto") -> str:
    fmt = str(explicit or "auto").strip().lower()
    if fmt and fmt != "auto":
        return fmt
    ext = path.suffix.lower()
    if ext == ".csv":
        return "csv"
    if ext == ".tsv":
        return "csv"
    if ext == ".json":
        return "json"
    if ext in (".yaml", ".yml"):
        return "yaml"
    if ext == ".xlsx":
        return "xlsx"
    return "text"


def _read_text_auto(path: Path, encoding: str = "auto") -> str:
    enc = str(encoding or "auto").strip()
    if enc and enc.lower() != "auto":
        return path.read_text(encoding=enc)
    for cand in ("utf-8-sig", "gb18030", "utf-8"):
        try:
            return path.read_text(encoding=cand)
        except UnicodeDecodeError:
            continue
    raise ValueError(f"无法识别文件编码: {path}")


def _read_csv_rows(path: Path, encoding: str = "auto", delimiter: str = ",") -> list[dict[str, Any]]:
    delim = "\t" if delimiter in ("\\t", "tab") else (delimiter or ",")
    encs = [encoding] if (encoding and encoding.lower() != "auto") else ["utf-8-sig", "gb18030"]
    last_err: Exception | None = None
    for enc in encs:
        try:
            with path.open("r", encoding=enc, newline="") as f:
                reader = csv.DictReader(f, delimiter=delim)
                return [dict(row) for row in reader]
        except UnicodeDecodeError as exc:
            last_err = exc
            continue
    raise ValueError(f"CSV 编码无法识别 ({path}): {last_err}")


def _read_xlsx_rows(path: Path, sheet: str = "") -> list[dict[str, Any]]:
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb[sheet] if (sheet and sheet in wb.sheetnames) else wb.active
        rows = list(ws.iter_rows(values_only=True))
        if not rows:
            return []
        headers = [
            f"col_{i}" if (h is None or str(h).strip() == "") else str(h)
            for i, h in enumerate(rows[0])
        ]
        out: list[dict[str, Any]] = []
        for r in rows[1:]:
            row_dict: dict[str, Any] = {}
            for i, h in enumerate(headers):
                val = r[i] if i < len(r) else ""
                row_dict[h] = "" if val is None else val
            out.append(row_dict)
        return out
    finally:
        wb.close()


def _resolve_file_path(path_str: str, ctx: Any) -> Path:
    raw = str(path_str or "").strip()
    if not raw:
        raise ValueError("path 不能为空")
    p = Path(raw)
    if p.is_absolute() or p.exists():
        return p
    # 若提供了相对路径且 ctx.vars 中有 project_dir / root_dir，优先尝试相对项目目录解析
    vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
    for base_key in ("project_dir", "root_dir", "workdir"):
        base_val = vars_map.get(base_key)
        if base_val:
            cand = Path(str(base_val)) / p
            if cand.exists():
                return cand
    return p


class DataLoadFileStep(StepPlugin):
    action = "data.load_file"
    group = "数据与文件"
    label = "读取数据文件"
    description = "读取 CSV / JSON / YAML / XLSX / 文本文件为结构化数据，可直接对接 control.for_each 或 data.filter_rows。"
    color = "#0284c7"
    lane = "data"
    params_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "title": "文件路径（支持绝对路径或相对路径）"},
            "format": {
                "type": "string",
                "title": "文件格式",
                "default": "auto",
                "enum": _SUPPORTED_READ_FORMATS,
            },
            "encoding": {"type": "string", "title": "文本编码（auto 自动识别 UTF-8 / GB18030）", "default": "auto"},
            "delimiter": {"type": "string", "title": "CSV 分隔符", "default": ","},
            "sheet": {"type": "string", "title": "Excel 工作表名（留空读首个 Sheet）", "default": ""},
            "filter_col": {"type": "string", "title": "快捷筛选列名（可选）", "default": ""},
            "filter_val": {"type": "string", "title": "快捷筛选匹配值（可选）", "default": ""},
            "limit": {"type": "integer", "title": "最多返回行数（0 表示不限）", "default": 0},
        },
        "required": ["path"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        try:
            p = _resolve_file_path(str(params.get("path") or ""), ctx)
            if not p.is_file():
                return StepResult(ok=False, error=f"未找到文件: {p}")

            fmt = _infer_format(p, str(params.get("format") or "auto"))
            encoding = str(params.get("encoding") or "auto")
            delimiter = str(params.get("delimiter") or ",")
            sheet = str(params.get("sheet") or "").strip()

            if fmt == "csv":
                if p.suffix.lower() == ".tsv" and "delimiter" not in params:
                    delimiter = "\t"
                data: Any = _read_csv_rows(p, encoding=encoding, delimiter=delimiter)
            elif fmt == "xlsx":
                data = _read_xlsx_rows(p, sheet=sheet)
            elif fmt == "json":
                data = json.loads(_read_text_auto(p, encoding=encoding))
            elif fmt == "yaml":
                data = yaml.safe_load(_read_text_auto(p, encoding=encoding))
            else:
                data = _read_text_auto(p, encoding=encoding)

            filter_col = str(params.get("filter_col") or "").strip()
            filter_val = params.get("filter_val")
            if filter_col and isinstance(data, list):
                data = [
                    r for r in data
                    if isinstance(r, dict) and str(r.get(filter_col, "")).strip() == str(filter_val or "").strip()
                ]

            limit = int(params.get("limit") or 0)
            if limit > 0 and isinstance(data, list):
                data = data[:limit]

            columns: list[str] = []
            metrics: dict[str, Any] = {}
            if isinstance(data, list):
                metrics["rows"] = len(data)
                if data and isinstance(data[0], dict):
                    columns = list(data[0].keys())
                # 防止超大 CSV 把前端展示压垮：actual 超过 200 行时给摘要 + 预览，但 output_var 始终保留全量数据
                if len(data) > 200:
                    actual: Any = {
                        "path": str(p),
                        "format": fmt,
                        "total_rows": len(data),
                        "columns": columns,
                        "preview": data[:50],
                    }
                else:
                    actual = data
            else:
                actual = data

            views = (
                [table_view(data[:200], columns=columns if 'columns' in locals() else None, title=p.name, total=len(data))]
                if isinstance(data, list) and data and isinstance(data[0], dict)
                else []
            )
            return StepResult(
                ok=True,
                actual=actual,
                output_var=data,
                views=views,
                metrics=metrics,
                meta={"path": str(p), "format": fmt, "columns": columns},
            )
        except Exception as exc:
            return StepResult(ok=False, error=f"读取数据文件失败: {exc}")


class DataWriteFileStep(StepPlugin):
    action = "data.write_file"
    group = "数据与文件"
    label = "写入数据文件"
    description = "将列表、字典或文本写入 CSV / JSON / YAML / 文本文件，并自动挂载为步骤附件。"
    color = "#0369a1"
    lane = "data"
    params_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "title": "输出文件路径"},
            "data": {"title": "要写入的数据（支持 {{var}}）"},
            "format": {
                "type": "string",
                "title": "输出格式",
                "default": "auto",
                "enum": _SUPPORTED_WRITE_FORMATS,
            },
            "columns": {
                "type": "array",
                "title": "CSV 列顺序（可选，留空自动推断）",
                "items": {"type": "string"},
                "default": [],
            },
            "encoding": {"type": "string", "title": "文件编码（留空自动：CSV 用 utf-8-sig，其他用 utf-8）", "default": ""},
        },
        "required": ["path", "data"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        try:
            raw_path = str(params.get("path") or "").strip()
            if not raw_path:
                return StepResult(ok=False, error="path 不能为空")
            p = Path(raw_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            fmt = _infer_format(p, str(params.get("format") or "auto"))
            payload = params.get("data")
            enc_in = str(params.get("encoding") or "").strip()

            row_count = 0
            if fmt == "csv":
                enc = enc_in or "utf-8-sig"
                rows = payload if isinstance(payload, list) else ([payload] if isinstance(payload, dict) else [])
                explicit_cols = [str(c) for c in (params.get("columns") or []) if str(c)]
                if explicit_cols:
                    fieldnames = explicit_cols
                else:
                    seen: list[str] = []
                    for r in rows:
                        if isinstance(r, dict):
                            for k in r.keys():
                                ks = str(k)
                                if ks not in seen:
                                    seen.append(ks)
                    fieldnames = seen
                with p.open("w", encoding=enc, newline="") as f:
                    if fieldnames:
                        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
                        writer.writeheader()
                        for r in rows:
                            if isinstance(r, dict):
                                writer.writerow(r)
                    else:
                        w = csv.writer(f)
                        for r in rows:
                            w.writerow(r if isinstance(r, (list, tuple)) else [r])
                row_count = len(rows)
                mime = "text/csv"
            elif fmt == "json":
                enc = enc_in or "utf-8"
                p.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding=enc)
                row_count = len(payload) if isinstance(payload, (list, dict)) else 1
                mime = "application/json"
            elif fmt == "yaml":
                enc = enc_in or "utf-8"
                p.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding=enc)
                row_count = len(payload) if isinstance(payload, (list, dict)) else 1
                mime = "text/yaml"
            else:
                enc = enc_in or "utf-8"
                text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False, default=str)
                p.write_text(text, encoding=enc)
                row_count = len(text.splitlines())
                mime = "text/plain"

            size_bytes = p.stat().st_size
            resolved = str(p.resolve())
            info = {"path": resolved, "format": fmt, "rows": row_count, "size_bytes": size_bytes}
            atts = [Attachment(name=p.name, content_type=mime, content=p.read_bytes())] if size_bytes <= 2 * 1024 * 1024 else []
            return StepResult(
                ok=True,
                actual=info,
                output_var=info,
                metrics={"rows": row_count, "size_bytes": size_bytes},
                meta={"file_path": resolved, "format": fmt},
                attachments=atts,
            )
        except Exception as exc:
            return StepResult(ok=False, error=f"写入数据文件失败: {exc}")


class DataFilterRowsStep(StepPlugin):
    action = "data.filter_rows"
    group = "数据与文件"
    label = "表格筛选与提取"
    description = "对字典行列表按列条件筛选、裁剪列或提取单列为数组（可直接接入 control.for_each）。"
    color = "#0ea5e9"
    lane = "data"
    params_schema = {
        "type": "object",
        "properties": {
            "rows": {"type": "array", "title": "输入行列表（如 {{csv_rows}}）"},
            "column": {"type": "string", "title": "筛选列名（留空则不筛选）", "default": ""},
            "op": {
                "type": "string",
                "title": "比较符",
                "default": "eq",
                "enum": _FILTER_OPS,
            },
            "value": {"title": "比较目标值", "default": ""},
            "select_columns": {
                "type": "array",
                "title": "仅保留指定列（可选）",
                "items": {"type": "string"},
                "default": [],
            },
            "pluck_column": {
                "type": "string",
                "title": "提取单列为扁平列表（可选，如参数名列）",
                "default": "",
            },
            "limit": {"type": "integer", "title": "最多返回条数（0 表示不限）", "default": 0},
        },
        "required": ["rows"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        raw_rows = params.get("rows")
        if not isinstance(raw_rows, list):
            return StepResult(ok=False, error="rows 必须是数组（list）")

        col = str(params.get("column") or "").strip()
        op = str(params.get("op") or "eq")
        val = params.get("value") if params.get("value") is not None else ""
        select_cols = [str(c) for c in (params.get("select_columns") or []) if str(c)]
        pluck_col = str(params.get("pluck_column") or "").strip()
        limit = int(params.get("limit") or 0)

        matched: list[Any] = []
        for r in raw_rows:
            if not isinstance(r, dict):
                continue
            if col:
                cell = r.get(col, "")
                ok_row, _ = eval_condition(op, val, cell, ok=True, strip=True)
                if not ok_row:
                    continue
            if pluck_col:
                matched.append(r.get(pluck_col))
            elif select_cols:
                matched.append({c: r.get(c) for c in select_cols})
            else:
                matched.append(r)
            if limit > 0 and len(matched) >= limit:
                break

        actual: Any = (
            {"total": len(raw_rows), "matched": len(matched), "preview": matched[:50]}
            if len(matched) > 200
            else matched
        )
        return StepResult(
            ok=True,
            actual=actual,
            output_var=matched,
            metrics={"total": len(raw_rows), "matched": len(matched)},
        )


def register(registry: PluginRegistry) -> None:
    registry.register_step(DataLoadFileStep())
    registry.register_step(DataWriteFileStep())
    registry.register_step(DataFilterRowsStep())


__all__ = [
    "DataFilterRowsStep",
    "DataLoadFileStep",
    "DataWriteFileStep",
    "PACK_META",
    "register",
]
