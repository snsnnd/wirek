# -*- coding: utf-8 -*-
"""
通用执行引擎 v3（零硬件/协议耦合、零 Mock 耦合）
能力清单：
  - validate_plan() 静态预检（唯一 ID、环路检测、必填 action、数值配置、边引用、Schema）
  - 同时支持 DAG 节点图（nodes + edges）与线性步骤列表（steps）
  - 3 种通用运行策略：once / repeat / dataset（行间完整变量作用域隔离）
  - setup / teardown 生命周期钩子（即使主流程失败/异常/被取消，teardown 依然保证执行）
  - CancelToken 线程安全取消令牌（穿透 retry / retry_delay / repeat.interval / sleep）
  - on_step_start / on_progress 实时进度回调与异常隔离监听器分发
  - control.call_flow 完整子计划复用（支持子计划 setup/teardown/mode/on_error/vars）
  - control.loop 图级循环节点（严格上限告警、参与汇合去重防重入）
  - join 节点防重复执行（支持 join_mode: any | all）
  - 步骤级超时（timeout_s + 晚写隔离 + reset_on_timeout + 防止重试线程重叠）
  - params_schema 校验（required / type / enum / min / max）与敏感参数脱敏
  - 终态保证：无论任何异常，保证 on_run_end 落盘与 ResourcePlugin disconnect()
"""
from __future__ import annotations

import base64
import json
import mimetypes
import platform
import random
import re
import statistics
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from ..utils import redact_sensitive, validate_params
from ..context import _MISSING, _VAR_RE, CancelToken, RunContext, resolve_var_path
from ..contracts import ResourcePlugin, ResultListener, StepResult, record_ok
from ..env_data import load_dataset_file, load_env_profile, merge_env_into_plan
from ..expr import check_expr_syntax, safe_eval_expr
from ..storage import compute_content_hash

DEFAULT_MAX_STEPS = 500
DEFAULT_MAX_LOOPS = 200
HARD_MAX_LOOPS = 10000
DEFAULT_MAX_CALL_DEPTH = 8
MAX_GRAPH_DEPTH = 40
DEFAULT_MAX_PARALLEL_WORKERS = 16

_VALID_MODES = frozenset({"once", "repeat", "dataset"})
_BUILTIN_ACTIONS = frozenset({"control.loop", "control.for_each", "control.while", "control.call_flow"})


def _diff_snapshots(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    diff = []
    for k in sorted(set(before.keys()) | set(after.keys())):
        if before.get(k) != after.get(k):
            diff.append({"key": k, "before": before.get(k), "after": after.get(k)})
    return diff


def _find_undefined_vars(obj: Any, vars_map: dict[str, Any]) -> list[str]:
    missing: list[str] = []
    seen: set[str] = set()

    def _scan(val: Any) -> None:
        if isinstance(val, str) and "{{" in val:
            for m in _VAR_RE.finditer(val):
                expr = m.group(1).strip()
                if not expr or expr.startswith(("=", "expr:")) or expr in seen:
                    continue
                if resolve_var_path(vars_map, expr) is _MISSING:
                    seen.add(expr)
                    missing.append(expr)
        elif isinstance(val, list):
            for x in val:
                _scan(x)
        elif isinstance(val, dict):
            for x in val.values():
                _scan(x)

    _scan(obj)
    return missing


def _is_template(val: Any) -> bool:
    return isinstance(val, str) and "{{" in val and "}}" in val



_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
_MAX_INLINE_IMAGE_BYTES = 8 * 1024 * 1024


def _guess_image_mime(name: str, content_type: str = "") -> str:
    ct = (content_type or "").strip().lower()
    if ct.startswith("image/"):
        return ct
    ext = Path(str(name or "")).suffix.lower()
    if ext in _IMAGE_EXTS:
        guessed, _ = mimetypes.guess_type(f"x{ext}")
        return guessed or f"image/{ext.lstrip('.')}"
    return ""


def _enrich_image_previews(
    rec: dict[str, Any],
    attachments: list[Any],
    per_att_saved: list[str],
) -> None:
    """为图片类附件补齐 data_url 与 saved_file，便于前端画布/输出面板即时预览。"""
    att_metas = rec.get("attachments")
    if not isinstance(att_metas, list):
        att_metas = []
        rec["attachments"] = att_metas

    has_image = False
    for idx, att in enumerate(attachments):
        meta_item = att_metas[idx] if idx < len(att_metas) and isinstance(att_metas[idx], dict) else None
        if meta_item is None:
            continue
        if idx < len(per_att_saved) and per_att_saved[idx]:
            meta_item["saved_file"] = per_att_saved[idx]
        ct = _guess_image_mime(getattr(att, "name", ""), getattr(att, "content_type", ""))
        if not ct:
            continue
        content = getattr(att, "content", None)
        if isinstance(content, (bytes, bytearray)) and 0 < len(content) <= _MAX_INLINE_IMAGE_BYTES:
            b64 = base64.b64encode(bytes(content)).decode("ascii")
            meta_item["content_type"] = ct
            meta_item["data_url"] = f"data:{ct};base64,{b64}"
            has_image = True
        elif isinstance(content, str) and content.startswith("data:image/"):
            meta_item["content_type"] = ct
            meta_item["data_url"] = content
            has_image = True

    if has_image:
        return

    # 兜底：若外部插件把本地图片路径写在 meta（如 image_path / saved_path / path / images）中，自动读取生成预览
    meta = rec.get("meta")
    if not isinstance(meta, dict):
        return
    candidate_paths: list[str] = []
    for k in ("image_path", "saved_path", "screenshot_path", "file_path", "output_path", "path"):
        v = meta.get(k)
        if isinstance(v, str) and v.strip():
            candidate_paths.append(v.strip())
    imgs = meta.get("images")
    if isinstance(imgs, list):
        for item in imgs:
            if isinstance(item, str) and item.strip():
                candidate_paths.append(item.strip())
            elif isinstance(item, dict):
                for k in ("path", "image_path", "file_path", "saved_path"):
                    v = item.get(k)
                    if isinstance(v, str) and v.strip():
                        candidate_paths.append(v.strip())
    seen: set[str] = set()
    for raw_p in candidate_paths:
        if raw_p in seen:
            continue
        seen.add(raw_p)
        ct = _guess_image_mime(raw_p)
        if not ct:
            continue
        try:
            fp = Path(raw_p)
            if not fp.is_file():
                continue
            size = fp.stat().st_size
            if 0 < size <= _MAX_INLINE_IMAGE_BYTES:
                b64 = base64.b64encode(fp.read_bytes()).decode("ascii")
                att_metas.append({
                    "name": fp.name,
                    "content_type": ct,
                    "size": size,
                    "path": raw_p,
                    "data_url": f"data:{ct};base64,{b64}",
                })
        except OSError:
            continue


def normalize_graph(plan: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """统一将线性 steps 转换为 nodes + edges（容错缺失 action/id，由 validate_plan 报错）。"""
    if plan.get("nodes"):
        return list(plan["nodes"]), list(plan.get("edges") or [])
    steps = plan.get("steps") or []
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, str]] = []
    prev_id = ""
    for i, st in enumerate(steps, 1):
        if not isinstance(st, dict):
            nodes.append({"id": f"n{i}", "action": "", "label": f"n{i}", "params": {}})
            continue
        nid = str(st.get("id") or f"n{i}")
        action = str(st.get("action") or "")
        node: dict[str, Any] = {
            "id": nid,
            "action": action,
            "label": st.get("label") or action or nid,
            "params": st.get("params") or {},
            "save_as": st.get("save_as") or "",
            "resource": st.get("resource") or "",
        }
        for k in ("timeout_s", "retry", "retry_delay_ms", "retry_backoff", "retry_max_delay_ms", "retry_jitter", "retry_on_status", "on_error", "join", "join_mode", "parallel", "max_workers", "when", "skip_if_undefined"):
            if k in st:
                node[k] = st[k]
        nodes.append(node)
        if prev_id:
            edges.append({"from": prev_id, "to": nid, "port": "out"})
        prev_id = nid
    return nodes, edges



def _detect_cycles(node_ids: list[str], out_edges: dict[str, dict[str, list[str]]]) -> list[str]:
    """3 色 DFS 检测全部有向环（含孤立环）。"""
    color: dict[str, int] = {nid: 0 for nid in node_ids}  # 0=white, 1=gray, 2=black
    cycles: list[str] = []

    def _dfs(u: str) -> None:
        color[u] = 1
        for tgts in out_edges.get(u, {}).values():
            for v in tgts:
                if v not in color:
                    continue
                if color[v] == 1:
                    cycles.append(f"{u} -> {v}")
                elif color[v] == 0:
                    _dfs(v)
        color[u] = 2

    for nid in node_ids:
        if color[nid] == 0:
            _dfs(nid)
    return cycles


def _nearest_rank_percentile(values: list[float], percentile: int) -> float:
    """Nearest-rank 百分位：返回排序后第 ceil(p/100 * N) 个样本。"""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, (int(percentile) * len(ordered) + 99) // 100)
    return ordered[min(len(ordered) - 1, rank - 1)]


class _GuardedVars(dict):
    """超时后阻止孤儿线程继续写入 ctx.vars。"""

    def __init__(self, backing: dict[str, Any], expired: threading.Event) -> None:
        super().__init__(backing)
        self._backing = backing
        self._expired = expired

    def __setitem__(self, key: Any, value: Any) -> None:
        if not self._expired.is_set():
            super().__setitem__(key, value)
            self._backing[key] = value

    def __delitem__(self, key: Any) -> None:
        if self._expired.is_set():
            return
        if key in self:
            super().__delitem__(key)
        self._backing.pop(key, None)

    def pop(self, key: Any, *args: Any) -> Any:
        if self._expired.is_set():
            return args[0] if args else None
        super().pop(key, None)
        return self._backing.pop(key, *args)

    def clear(self) -> None:
        if self._expired.is_set():
            return
        super().clear()
        self._backing.clear()

    def setdefault(self, key: Any, default: Any = None) -> Any:
        if key in self:
            return self[key]
        if self._expired.is_set():
            return default
        self[key] = default
        return default

    def update(self, *args: Any, **kwargs: Any) -> None:
        if not self._expired.is_set():
            super().update(*args, **kwargs)
            self._backing.update(*args, **kwargs)

    def popitem(self) -> tuple[Any, Any]:
        if self._expired.is_set():
            raise KeyError("step context expired")
        item = super().popitem()
        self._backing.pop(item[0], None)
        return item


class _GuardedCtx:
    """超时后阻止孤儿线程继续写入 ctx.vars / 日志 / 副作用的代理。"""

    def __init__(self, real: RunContext, expired: threading.Event, cancel_token: CancelToken | None = None) -> None:
        object.__setattr__(self, "_real", real)
        object.__setattr__(self, "_expired", expired)
        object.__setattr__(self, "vars", _GuardedVars(real.vars, expired))
        object.__setattr__(self, "cancel_token", cancel_token if cancel_token is not None else real.cancel_token)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name in ("current_node_id", "current_branch"):
            if not self._expired.is_set():
                setattr(self._real, name, value)
            return
        object.__setattr__(self, name, value)

    def log(self, channel: str, message: str | None = None) -> None:
        if not self._expired.is_set():
            self._real.log(channel, message)

    def call(self, action: str, params: dict[str, Any] | None = None, **kwargs: Any) -> StepResult:
        if self._expired.is_set():
            return StepResult(ok=False, error="步骤已超时，已拦截孤儿线程的 ctx.call 调用")
        return self._real.call(action, params, **kwargs)

    def emit_event(self, name: str, payload: Any = None) -> int:
        if self._expired.is_set():
            return 0
        return self._real.emit_event(name, payload)

    def record_node_output(self, node_id: str, value: Any) -> None:
        if not self._expired.is_set():
            self._real.record_node_output(node_id, value)

    def emit_stream(self, channel: str, payload: Any = None, *, kind: str = "stream", **extra: Any) -> None:
        if not self._expired.is_set():
            self._real.emit_stream(channel, payload, kind=kind, **extra)

    def request_input(self, payload: dict[str, Any], *, timeout_s: float = 0.0) -> dict[str, Any]:
        if self._expired.is_set():
            return {"timed_out": True}
        return self._real.request_input(payload, timeout_s=timeout_s)


def _exec_with_timeout(
    ctx: RunContext,
    fn: Callable[[Any], StepResult],
    timeout_s: float | None,
) -> tuple[StepResult, bool, threading.Thread | None]:
    """执行单步；返回 (result, timed_out, live_thread_if_timed_out)。"""
    if not timeout_s or timeout_s <= 0:
        return fn(ctx), False, None
    done = threading.Event()
    expired = threading.Event()
    step_cancel = ctx.cancel_token.derive()
    guarded = _GuardedCtx(ctx, expired, cancel_token=step_cancel)
    box: dict[str, Any] = {}

    def _runner() -> None:
        try:
            box["result"] = fn(guarded)
        except Exception as exc:
            box["error"] = exc
        finally:
            done.set()

    t = threading.Thread(target=_runner, daemon=True, name="wirek-step-timeout")
    t.start()
    try:
        if not done.wait(timeout=timeout_s):
            step_cancel.cancel(f"步骤执行超时 (>{timeout_s}s)")
            expired.set()
            return (
                StepResult(
                    ok=False,
                    error=f"步骤执行超时 (>{timeout_s}s)",
                    meta={"timed_out": True},
                ),
                True,
                t,
            )
        if "error" in box:
            raise box["error"]
        return box["result"], False, None
    finally:
        step_cancel.detach()


