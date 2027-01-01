"""Flow-as-Harness / 能力子流程共用执行器。

让任意一条 wirek 画布 Flow 既可以作为：
- Agent Harness 顶部 `cap` 端口挂载的能力子流程（kit/skill/mcp 入口自动展开为渐进式能力图，普通子流程封装为复合工具）
- `agent_control.run` 的内部 Agent 后端（harness="flow"）

支持显式 `control.output` 优先回传、瘦信封（`envelope`）、超长结果自动转 Artifact 引用以及度量向上冒泡。
"""

from __future__ import annotations

import json
import tempfile
import uuid
from pathlib import Path
from typing import Any

from wirek.workspace import flow_store
from wirek.core.engine import GenericEngine
from wirek.core.registry import PluginRegistry, get_default_registry


def _load_plan(flow_id: str, *, project_id: str, root_dir: Path, inline_flows: dict[str, Any] | None = None) -> dict[str, Any] | None:
    fid = str(flow_id or "").strip()
    if not fid:
        return None
    if isinstance(inline_flows, dict) and fid in inline_flows and isinstance(inline_flows[fid], dict):
        return inline_flows[fid]
    try:
        return flow_store.load_flow(fid, project_id=project_id, root_dir=root_dir)
    except TypeError:
        try:
            return flow_store.load_flow(fid, project_id=project_id)
        except Exception:
            return None
    except Exception:
        return None


def _extract_record_tokens(rec: dict[str, Any]) -> int:
    act = rec.get("actual")
    if isinstance(act, dict):
        usage = act.get("usage")
        if isinstance(usage, dict):
            for k in ("total_tokens", "tokens"):
                if isinstance(usage.get(k), (int, float)):
                    return int(usage[k])
            pt = usage.get("prompt_tokens") or usage.get("input_tokens") or 0
            ct = usage.get("completion_tokens") or usage.get("output_tokens") or 0
            try:
                return int(pt) + int(ct)
            except Exception:
                pass
        if isinstance(act.get("total_tokens"), (int, float)):
            return int(act["total_tokens"])
    metrics = rec.get("metrics")
    if isinstance(metrics, dict) and isinstance(metrics.get("total_tokens"), (int, float)):
        return int(metrics["total_tokens"])
    return 0


def _spill_payload_artifact(raw_text: str, *, flow_id: str, project_dir: str = "") -> str:
    art_id = f"art_{uuid.uuid4().hex[:8]}"
    base_dir = (
        Path(project_dir) / ".wirek" / "artifacts"
        if project_dir
        else Path(tempfile.gettempdir()) / "wirek_harness_artifacts"
    )
    base_dir.mkdir(parents=True, exist_ok=True)
    safe_fid = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in flow_id)[:40] or "flow"
    art_path = base_dir / f"{safe_fid}_{art_id}.txt"
    art_path.write_text(raw_text, encoding="utf-8", errors="replace")
    return art_id


def _build_thin_envelope(
    *,
    flow_id: str,
    ok: bool,
    err_msg: str,
    explicit_output: Any,
    has_explicit_output: bool,
    last_agent_actual: dict[str, Any],
    last_actual: dict[str, Any],
    records: list[dict[str, Any]],
    depth: int,
    max_inline_chars: int = 4000,
    project_dir: str = "",
) -> dict[str, Any]:
    """构造递归子流程回传的瘦信封（传摘要 + 轻量数据 + Artifact 引用 + 冒泡度量）。"""
    total_tokens = sum(_extract_record_tokens(r) for r in records if isinstance(r, dict))
    total_duration_ms = round(
        sum(float(r.get("duration_ms") or 0.0) for r in records if isinstance(r, dict)),
        2,
    )
    failed_steps = sum(1 for r in records if isinstance(r, dict) and not r.get("ok", True))

    primary = explicit_output if has_explicit_output else (last_agent_actual or last_actual)
    artifact_refs: list[str] = []
    compact_data: Any = None
    summary_text = ""

    if isinstance(primary, dict):
        # 剥离冗长的 trace / records / messages，保留业务字段
        slim = {
            k: v
            for k, v in primary.items()
            if k not in ("trace", "records", "messages", "thinking", "raw", "context")
        }
        raw_text = str(slim.get("summary") or slim.get("text") or "").strip()
        serialized = json.dumps(slim, ensure_ascii=False, default=str)
        if max_inline_chars > 0 and len(serialized) > max_inline_chars:
            art_id = _spill_payload_artifact(serialized, flow_id=flow_id, project_dir=project_dir)
            artifact_refs.append(art_id)
            preview = raw_text[:400] if raw_text else serialized[:400]
            summary_text = f"{preview}… [已落盘 Artifact: {art_id}，共 {len(serialized)} 字符]"
            compact_data = {"artifact_id": art_id, "chars": len(serialized)}
        else:
            summary_text = raw_text[:400] if raw_text else (
                f"{flow_id} 执行成功" if ok else f"{flow_id} 执行失败: {err_msg}"
            )
            compact_data = slim
    else:
        text_val = str(primary if primary is not None else "")
        if max_inline_chars > 0 and len(text_val) > max_inline_chars:
            art_id = _spill_payload_artifact(text_val, flow_id=flow_id, project_dir=project_dir)
            artifact_refs.append(art_id)
            summary_text = f"{text_val[:400]}… [已落盘 Artifact: {art_id}，共 {len(text_val)} 字符]"
            compact_data = {"artifact_id": art_id, "chars": len(text_val)}
        else:
            summary_text = text_val[:400] if text_val else (
                f"{flow_id} 执行成功" if ok else f"{flow_id} 执行失败: {err_msg}"
            )
            compact_data = primary

    if not ok and err_msg and err_msg not in summary_text:
        summary_text = f"{summary_text} | 错误: {err_msg}" if summary_text else err_msg

    return {
        "schema": "wirek.flow_envelope.v1",
        "flow_id": flow_id,
        "ok": ok,
        "output_source": "control.output" if has_explicit_output else ("last_agent" if last_agent_actual else "last_step"),
        "summary": summary_text,
        "data": compact_data,
        "artifact_refs": artifact_refs,
        "metrics": {
            "depth": depth,
            "step_count": len(records),
            "failed_steps": failed_steps,
            "total_tokens": total_tokens,
            "duration_ms": total_duration_ms,
        },
    }


def run_flow_by_id(
    flow_id: str,
    *,
    ctx: Any = None,
    root_dir: Path | None = None,
    project_id: str = "",
    registry: PluginRegistry | None = None,
    extra_vars: dict[str, Any] | None = None,
    depth_limit: int = 6,
    max_inline_chars: int = 4000,
) -> dict[str, Any]:
    """按 flow_id 加载并运行一条 wirek Flow，返回标准化结果与瘦信封（envelope）。"""
    vars_map = getattr(ctx, "vars", {}) if ctx is not None and isinstance(getattr(ctx, "vars", None), dict) else {}
    cur_depth = int(vars_map.get("_harness_flow_depth") or 0)
    if cur_depth >= depth_limit:
        err = f"Flow 递归调用深度超过上限 ({depth_limit}): {flow_id}"
        return {
            "ok": False,
            "error": err,
            "records": [],
            "last_actual": {},
            "last_agent_actual": {},
            "explicit_output": None,
            "envelope": {
                "schema": "wirek.flow_envelope.v1",
                "flow_id": flow_id,
                "ok": False,
                "output_source": "error",
                "summary": err,
                "data": None,
                "artifact_refs": [],
                "metrics": {"depth": cur_depth + 1, "step_count": 0, "failed_steps": 1, "total_tokens": 0, "duration_ms": 0.0},
            },
        }

    eff_root = root_dir or Path(str(vars_map.get("root_dir") or Path.cwd()))
    eff_pid = project_id or str(vars_map.get("project_id") or "")
    inline_flows = vars_map.get("_inline_flows") if isinstance(vars_map.get("_inline_flows"), dict) else None

    plan = _load_plan(flow_id, project_id=eff_pid, root_dir=eff_root, inline_flows=inline_flows)
    if plan is None:
        err = f"未找到指定 Flow: {flow_id}"
        return {
            "ok": False,
            "error": err,
            "records": [],
            "last_actual": {},
            "last_agent_actual": {},
            "explicit_output": None,
            "envelope": {
                "schema": "wirek.flow_envelope.v1",
                "flow_id": flow_id,
                "ok": False,
                "output_source": "error",
                "summary": err,
                "data": None,
                "artifact_refs": [],
                "metrics": {"depth": cur_depth + 1, "step_count": 0, "failed_steps": 1, "total_tokens": 0, "duration_ms": 0.0},
            },
        }

    reg = registry or get_default_registry(auto_discover=True, root_dir=eff_root)
    init_vars: dict[str, Any] = {}
    for k in ("root_dir", "project_dir", "project_id", "_workspace_root", "_workspace_meta", "_inline_flows"):
        if k in vars_map:
            init_vars[k] = vars_map[k]
    next_depth = cur_depth + 1
    init_vars["_harness_flow_depth"] = next_depth
    if extra_vars:
        init_vars.update(extra_vars)

    def _loader(fid: str) -> dict[str, Any]:
        loaded = _load_plan(fid, project_id=eff_pid, root_dir=eff_root, inline_flows=inline_flows)
        if loaded is None:
            raise FileNotFoundError(f"未找到子流程: {fid}")
        return loaded

    engine = GenericEngine(reg, flow_loader=_loader)
    res = engine.run(
        plan,
        initial_vars=init_vars,
        cancel_token=getattr(ctx, "cancel_token", None),
        on_progress=getattr(ctx, "on_progress", None),
        root_dir=eff_root,
        origin="agent",
    )

    raw_steps = res.get("steps") if isinstance(res.get("steps"), list) else res.get("records")
    records = raw_steps if isinstance(raw_steps, list) else []
    last_actual: dict[str, Any] = {}
    last_agent_actual: dict[str, Any] = {}
    has_explicit_output = False
    explicit_output: Any = None

    res_vars = res.get("vars") if isinstance(res.get("vars"), dict) else {}
    if "__flow_output" in res_vars:
        has_explicit_output = True
        explicit_output = res_vars["__flow_output"]

    for rec in records:
        if not isinstance(rec, dict):
            continue
        meta = rec.get("meta") if isinstance(rec.get("meta"), dict) else {}
        if meta.get("parent_node"):
            continue
        if str(rec.get("action") or "") == "control.output" and rec.get("ok", True):
            has_explicit_output = True
            explicit_output = rec.get("actual")
        act = rec.get("actual")
        if isinstance(act, dict):
            last_actual = act
            if isinstance(act.get("harness"), str) or isinstance(act.get("text"), str) or isinstance(act.get("trace"), list):
                last_agent_actual = act

    summary = res.get("summary") if isinstance(res.get("summary"), dict) else {}
    ok = bool(summary.get("ok", res.get("ok", False)))
    err_msg = str(res.get("error") or "")
    if not ok and not err_msg:
        for rec in reversed(records):
            if isinstance(rec, dict) and not rec.get("ok") and rec.get("error"):
                err_msg = str(rec["error"])
                break

    proj_dir = str(vars_map.get("project_dir") or vars_map.get("_workspace_root") or "").strip()
    envelope = _build_thin_envelope(
        flow_id=flow_id,
        ok=ok,
        err_msg=err_msg,
        explicit_output=explicit_output,
        has_explicit_output=has_explicit_output,
        last_agent_actual=last_agent_actual,
        last_actual=last_actual,
        records=records,
        depth=next_depth,
        max_inline_chars=max_inline_chars,
        project_dir=proj_dir,
    )

    # 度量向上冒泡累加到父上下文账本
    if isinstance(vars_map, dict):
        ledger = vars_map.setdefault(
            "_harness_bubbled_metrics",
            {"calls": 0, "total_tokens": 0, "duration_ms": 0.0, "max_depth": 0},
        )
        if isinstance(ledger, dict):
            ledger["calls"] = int(ledger.get("calls") or 0) + 1
            ledger["total_tokens"] = int(ledger.get("total_tokens") or 0) + int(envelope["metrics"]["total_tokens"])
            ledger["duration_ms"] = round(float(ledger.get("duration_ms") or 0.0) + float(envelope["metrics"]["duration_ms"]), 2)
            ledger["max_depth"] = max(int(ledger.get("max_depth") or 0), next_depth)

    return {
        "ok": ok,
        "error": err_msg,
        "summary": summary,
        "records": records,
        "last_actual": last_actual,
        "last_agent_actual": last_agent_actual,
        "explicit_output": explicit_output if has_explicit_output else None,
        "envelope": envelope,
    }
