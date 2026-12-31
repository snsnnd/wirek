# -*- coding: utf-8 -*-
"""Harness v2 状态与会话模型（零历史包袱，彻底解耦上下文与模型）。"""

from __future__ import annotations

import copy
import json
import math
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

CONTEXT_SCHEMA = "harness.context.v2"


def new_session_id() -> str:
    return f"hses_{uuid.uuid4().hex[:12]}"


def empty_context(session_id: str = "") -> dict[str, Any]:
    return {
        "schema": CONTEXT_SCHEMA,
        "session_id": session_id or new_session_id(),
        "system": [],       # list[{"text": str, "source": str, "cache": bool}]
        "messages": [],     # list[dict]: role in (user, assistant, tool)
        "artifacts": {},    # artifact_id -> {"path": str, "summary": str, "chars": int, "tool": str}
        "capabilities": {
            "active_tools": [],       # list[dict] LLM tool defs
            "unlocked_nodes": [],     # list[str] unlocked capability node keys
            "opened_kits": [],        # list[str] opened kit/skill IDs
            "loaded_skills": [],      # list[str]
            "hooks": {                # event -> list[dict] (chained hooks!)
                "before_model": [],
                "before_tool": [],
                "after_tool": [],
                "finish": [],
                "task_completed": [],
            },
            "graph_bindings": [],     # list[dict] bound graph descriptors (for inheritance across context -> agent)
        },
        "meta": {
            "turns": 0,
            "compactions": 0,
            "estimated_tokens": 0,
            "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cached_tokens": 0},
        },
    }


def looks_like_context(obj: Any) -> bool:
    if not isinstance(obj, dict):
        return False
    if obj.get("schema") == CONTEXT_SCHEMA:
        return True
    inner = obj.get("context")
    return isinstance(inner, dict) and inner.get("schema") == CONTEXT_SCHEMA


def normalize_context(raw: Any) -> dict[str, Any]:
    """将上游传入的 context（或 harness.agent / harness.context 输出）标准化为 harness.context.v2。"""
    if isinstance(raw, dict):
        if raw.get("schema") == CONTEXT_SCHEMA:
            hctx = copy.deepcopy(raw)
        elif isinstance(raw.get("context"), dict):
            hctx = normalize_context(raw["context"])
        else:
            hctx = empty_context(str(raw.get("session_id") or ""))
            for s in raw.get("system") or []:
                if isinstance(s, dict) and str(s.get("text") or "").strip():
                    hctx["system"].append({
                        "text": str(s["text"]).strip(),
                        "source": str(s.get("source") or "user"),
                        "cache": bool(s.get("cache", True)),
                    })
                elif isinstance(s, str) and s.strip():
                    hctx["system"].append({"text": s.strip(), "source": "user", "cache": True})
            if isinstance(raw.get("messages"), list):
                hctx["messages"] = copy.deepcopy(raw["messages"])
    else:
        hctx = empty_context()

    hctx["schema"] = CONTEXT_SCHEMA
    hctx.setdefault("session_id", new_session_id())
    hctx.setdefault("system", [])
    hctx.setdefault("messages", [])
    hctx.setdefault("artifacts", {})
    caps = hctx.setdefault("capabilities", {})
    caps.setdefault("active_tools", [])
    caps.setdefault("unlocked_nodes", [])
    caps.setdefault("opened_kits", [])
    caps.setdefault("loaded_skills", [])
    hooks = caps.setdefault("hooks", {})
    for ev in ("before_model", "before_tool", "after_tool", "finish", "task_completed"):
        hooks.setdefault(ev, [])
    caps.setdefault("graph_bindings", [])

    meta = hctx.setdefault("meta", {})
    meta.setdefault("turns", 0)
    meta.setdefault("compactions", 0)
    usage = meta.setdefault("usage", {})
    for k in ("input_tokens", "output_tokens", "total_tokens", "cached_tokens"):
        usage.setdefault(k, 0)
    meta["estimated_tokens"] = estimate_context_tokens(hctx)
    return hctx


def append_system_block(hctx: dict[str, Any], text: str, *, source: str = "system", cache: bool = True) -> None:
    cleaned = str(text or "").strip()
    if not cleaned:
        return
    for blk in hctx["system"]:
        if isinstance(blk, dict) and blk.get("text") == cleaned:
            return
    hctx["system"].append({"text": cleaned, "source": source, "cache": cache})


def prepare_cache_friendly_context(
    hctx: dict[str, Any],
    *,
    extra_system: list[dict[str, Any]] | None = None,
    tools: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]] | None]:
    """按 Prompt Caching 友好顺序整理上下文与工具：
    - 静态可缓存 system 块（cache=True）稳定前置，动态块（cache=False，如渐进目录/轮前注入）后置；
    - tools 按名称字典序稳定排序，避免跨轮抖动破坏 KV Prefix Cache。
    """
    raw_sys = list(hctx.get("system") or [])
    if extra_system:
        raw_sys.extend(extra_system)
    static_blocks: list[Any] = []
    dynamic_blocks: list[Any] = []
    for blk in raw_sys:
        if isinstance(blk, dict):
            if blk.get("cache", True):
                static_blocks.append(blk)
            else:
                dynamic_blocks.append(blk)
        elif isinstance(blk, str) and blk.strip():
            static_blocks.append({"text": blk.strip(), "source": "system", "cache": True})
    ordered_sys = static_blocks + dynamic_blocks
    call_ctx = {**hctx, "system": ordered_sys}
    ordered_tools = (
        sorted(tools, key=lambda t: str((t or {}).get("name") or ""))
        if isinstance(tools, list)
        else tools
    )
    return call_ctx, ordered_tools


def get_system_texts(hctx: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for blk in hctx.get("system") or []:
        if isinstance(blk, dict):
            t = str(blk.get("text") or "").strip()
            if t:
                out.append(t)
        elif isinstance(blk, str) and blk.strip():
            out.append(blk.strip())
    return out


def estimate_text_tokens(text: str) -> int:
    """轻量中英文混合 token 估算（零外部依赖）。"""
    if not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii = len(text) - ascii_chars
    return int(math.ceil(ascii_chars / 4.0 + non_ascii * 1.5))


def estimate_context_tokens(hctx: dict[str, Any], extra_tools: list[dict[str, Any]] | None = None) -> int:
    total = 0
    for s in get_system_texts(hctx):
        total += estimate_text_tokens(s) + 4
    for m in hctx.get("messages") or []:
        if not isinstance(m, dict):
            continue
        total += 6
        total += estimate_text_tokens(str(m.get("content") or ""))
        if m.get("thinking"):
            total += estimate_text_tokens(str(m.get("thinking")))
        if m.get("tool_calls"):
            total += estimate_text_tokens(json.dumps(m["tool_calls"], ensure_ascii=False))
    tools = extra_tools if extra_tools is not None else (hctx.get("capabilities", {}).get("active_tools") or [])
    for t in tools:
        total += estimate_text_tokens(json.dumps(t, ensure_ascii=False))
    return total


def extract_total_tokens(usage: dict[str, Any] | None) -> int:
    if not isinstance(usage, dict):
        return 0
    if isinstance(usage.get("total_tokens"), (int, float)) and usage["total_tokens"] > 0:
        return int(usage["total_tokens"])
    return int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0) + int(
        usage.get("output_tokens") or usage.get("completion_tokens") or 0
    )


def build_trace_from_context(hctx: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    """从上下文消息构建兼容前端 AgentOutputPanel 的 thinking / actions / trace。"""
    thinking_list: list[str] = []
    actions_list: list[dict[str, Any]] = []
    trace_list: list[dict[str, Any]] = []
    tool_outputs: dict[str, tuple[str, bool]] = {}

    for m in hctx.get("messages") or []:
        if isinstance(m, dict) and m.get("role") == "tool" and m.get("tool_call_id"):
            tool_outputs[str(m["tool_call_id"])] = (str(m.get("content") or ""), bool(m.get("is_error", False)))

    for m in hctx.get("messages") or []:
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        th = str(m.get("thinking") or "").strip()
        if th:
            thinking_list.append(th)
            trace_list.append({"type": "thinking", "text": th})
        for tc in m.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            tc_id = str(tc.get("id") or "")
            out_str, is_err = tool_outputs.get(tc_id, ("", False))
            act = {
                "id": tc_id,
                "tool": str(tc.get("name") or "tool"),
                "status": ("error" if is_err else "done") if tc_id in tool_outputs else "pending",
                "is_error": is_err,
                "input": tc.get("arguments") or {},
                "output": out_str,
            }
            actions_list.append(act)
            trace_list.append({"type": "action", "action": act})

    return thinking_list, actions_list, trace_list
def _safe_session_name(session_id: str) -> str:
    raw = str(session_id or "").strip()
    cleaned = "".join(ch if (ch.isalnum() or ch in ("_", "-", ".")) else "_" for ch in raw).strip("._")
    return cleaned or new_session_id()


def resolve_harness_storage_dir(root_dir: Path, project_id: str = "") -> Path:
    """解析运行时会话与 Artifact 的独立存储根目录（与 flows/*.yaml 彻底分离）。

    目录约定：
    - `<root>/projects/<project_id>/.harness/sessions/<session_id>.json`
    - `<root>/projects/<project_id>/.harness/artifacts/<session_id>/<art_id>.txt`
    """
    base = Path(root_dir).resolve()
    pid = str(project_id or "").strip()
    if pid and (base / "projects" / pid).is_dir():
        return base / "projects" / pid / ".harness"
    return base / ".harness"


def _atomic_write_json(fp: Path, data: dict[str, Any]) -> None:
    """原子写入 JSON（临时文件 + os.replace），防止并发或中断导致会话文件半写损坏。"""
    fp.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2)
    fd, tmp_path = tempfile.mkstemp(prefix=f".{fp.stem}_", suffix=".tmp", dir=str(fp.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp_path, fp)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _session_store_pair(storage_dir: Path) -> tuple[Any, str] | None:
    """从 storage_dir 反推 (内核会话存储, project_id)。

    约定布局：`<root>/projects/<project_id>/.harness`；无法识别时返回 None，
    调用方退回旧的直接落盘逻辑（保持向后兼容）。
    """
    try:
        base = Path(storage_dir).resolve()
    except Exception:
        return None
    if base.name != ".harness" or base.parent.parent.name != "projects":
        return None
    project_id = base.parent.name
    root = base.parent.parent.parent
    if not project_id:
        return None
    from ...core.session_store import FileSessionStore

    return FileSessionStore(root, subdir=".harness/sessions"), project_id


def _read_session_file(fp: Path) -> dict[str, Any] | None:
    """读取会话文件并还原成 hctx（只认内核信封格式）。

    早期版本的会话文件是裸 hctx（无 payload 信封），这里直接视为过期数据跳过，
    不再做双格式兼容——需要保留时请手工迁移。
    """
    try:
        raw = json.loads(Path(fp).read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(raw, dict):
        return None
    payload = raw.get("payload")
    return payload if isinstance(payload, dict) else None


def _session_envelope(session_id: str, payload: dict[str, Any], project_id: str = "") -> dict[str, Any]:
    """构造与内核存储一致的信封，供无法识别项目布局时直接落盘（保持自洽可读）。"""
    from ...core.session_store import SessionRecord

    meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
    return SessionRecord(
        session_id=session_id,
        project_id=project_id or "_local",
        payload=payload,
        flow_id=str(meta.get("flow_id") or ""),
        run_id=str(meta.get("run_id") or ""),
    ).to_dict()


def _write_session_payload(storage_dir: Path, session_id: str, payload: dict[str, Any]) -> Path:
    """统一写入口：优先内核会话存储（带版本与原子写），不可用时退回直接落盘。"""
    pair = _session_store_pair(storage_dir)
    if pair is not None:
        store, project_id = pair
        try:
            from ...core.session_store import SessionRecord

            meta = payload.get("meta") if isinstance(payload.get("meta"), dict) else {}
            store.save(
                SessionRecord(
                    session_id=session_id,
                    project_id=project_id,
                    payload=payload,
                    flow_id=str(meta.get("flow_id") or ""),
                    run_id=str(meta.get("run_id") or ""),
                )
            )
            return Path(storage_dir) / "sessions" / f"{session_id}.json"
        except Exception:
            pass
    fp = Path(storage_dir) / "sessions" / f"{session_id}.json"
    _atomic_write_json(fp, _session_envelope(session_id, payload))
    return fp


def save_session_context(hctx: dict[str, Any], storage_dir: Path) -> Path:
    """将运行时上下文原子序列化到会话文件（优先走内核会话存储）。"""
    sid = _safe_session_name(str(hctx.get("session_id") or ""))
    sessions_dir = Path(storage_dir) / "sessions"
    snap = copy.deepcopy(hctx)
    # 图拓扑绑定属于画布静态信息，无需持久化到会话 JSON
    if isinstance(snap.get("capabilities"), dict):
        snap["capabilities"]["graph_bindings"] = []
    fp = sessions_dir / f"{sid}.json"

    pair = _session_store_pair(storage_dir)
    if pair is not None:
        store, project_id = pair
        meta = snap.get("meta") if isinstance(snap.get("meta"), dict) else {}
        try:
            from ...core.session_store import SessionRecord

            store.save(
                SessionRecord(
                    session_id=sid,
                    project_id=project_id,
                    payload=snap,
                    flow_id=str(meta.get("flow_id") or ""),
                    run_id=str(meta.get("run_id") or ""),
                )
            )
            return fp
        except Exception:
            # 内核存储不可用（权限/版本）时退回旧路径，保证会话不丢
            pass
    _atomic_write_json(fp, _session_envelope(sid, snap))
    return fp


def load_session_context(session_id: str, storage_dir: Path) -> dict[str, Any] | None:
    """从会话文件恢复历史上下文（兼容内核信封与旧版格式）。"""
    sid = _safe_session_name(session_id)
    fp = Path(storage_dir) / "sessions" / f"{sid}.json"
    if not fp.is_file():
        return None
    raw = _read_session_file(fp)
    if isinstance(raw, dict):
        return normalize_context(raw)
    return None

def _session_search_dirs(root_dir: Path, project_id: str = "") -> list[Path]:
    """返回项目会话文件目录。"""
    return [resolve_harness_storage_dir(Path(root_dir).resolve(), project_id) / "sessions"]


def _session_summary_from_file(fp: Path) -> dict[str, Any] | None:
    raw = _read_session_file(fp)
    if raw is None:
        return None
    sid = str(raw.get("session_id") or fp.stem)
    messages = raw.get("messages") if isinstance(raw.get("messages"), list) else []
    meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
    usage = meta.get("usage") if isinstance(meta.get("usage"), dict) else {}
    title = ""
    preview = ""
    for m in messages:
        if not isinstance(m, dict):
            continue
        content = str(m.get("content") or "").strip()
        role = str(m.get("role") or "")
        if content and role == "user" and not title:
            title = content.splitlines()[0][:80]
        if content:
            preview = content.replace("\n", " ")[:160]
    if not title:
        title = sid
    try:
        mtime = fp.stat().st_mtime
    except OSError:
        mtime = 0.0
    from datetime import datetime
    updated_at = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M:%S") if mtime else ""
    return {
        "session_id": sid,
        "id": sid,
        "title": title,
        "preview": preview,
        "messages_count": len(messages),
        "turns": int(meta.get("turns") or 0),
        "flow_id": str(meta.get("flow_id") or ""),
        "parent_session_id": str(meta.get("parent_session_id") or ""),
        "role_label": str(meta.get("role_label") or ""),
        "env_override": str(meta.get("env_override") or ""),
        "vars_override": dict(meta.get("vars_override")) if isinstance(meta.get("vars_override"), dict) else {},
        "has_flow_override": isinstance(meta.get("flow_override"), dict) and bool(meta.get("flow_override")),
        "usage": usage,
        "updated_at": updated_at,
        "mtime": mtime,
    }


def list_session_summaries(root_dir: Path, project_id: str = "") -> list[dict[str, Any]]:
    """列出项目全部 Harness 会话摘要。"""
    found: dict[str, dict[str, Any]] = {}
    for sdir in _session_search_dirs(root_dir, project_id):
        if not sdir.is_dir():
            continue
        for fp in sorted(sdir.glob("*.json")):
            if not fp.is_file():
                continue
            summary = _session_summary_from_file(fp)
            if summary is None:
                continue
            sid = summary["session_id"]
            # 项目目录中的会话覆盖旧版根目录同名会话
            if sid not in found:
                found[sid] = summary
    return sorted(found.values(), key=lambda x: float(x.get("mtime") or 0), reverse=True)


def load_session_detail(root_dir: Path, project_id: str, session_id: str) -> dict[str, Any] | None:
    """读取单个 Harness 会话完整内容。"""
    raw_id = str(session_id or "").strip()
    if not raw_id or "/" in raw_id or "\\" in raw_id or "\x00" in raw_id:
        return None
    sid = _safe_session_name(raw_id)
    target: Path | None = None
    for sdir in _session_search_dirs(root_dir, project_id):
        cand = sdir / f"{sid}.json"
        if cand.is_file():
            target = cand
            break
    if target is None:
        return None
    raw = _read_session_file(target)
    if raw is None:
        return None
    ctx = normalize_context(raw)
    summary = _session_summary_from_file(target) or {}
    return {
        "session_id": ctx.get("session_id") or sid,
        "title": summary.get("title") or sid,
        "updated_at": summary.get("updated_at") or "",
        "messages_count": len(ctx.get("messages") or []),
        "turns": int((ctx.get("meta") or {}).get("turns") or 0),
        "flow_id": str((ctx.get("meta") or {}).get("flow_id") or summary.get("flow_id") or ""),
        "parent_session_id": str((ctx.get("meta") or {}).get("parent_session_id") or summary.get("parent_session_id") or ""),
        "role_label": str((ctx.get("meta") or {}).get("role_label") or summary.get("role_label") or ""),
        "env_override": str((ctx.get("meta") or {}).get("env_override") or summary.get("env_override") or ""),
        "vars_override": (
            dict((ctx.get("meta") or {}).get("vars_override"))
            if isinstance((ctx.get("meta") or {}).get("vars_override"), dict)
            else dict(summary.get("vars_override") or {})
        ),
        "has_flow_override": isinstance((ctx.get("meta") or {}).get("flow_override"), dict) and bool((ctx.get("meta") or {}).get("flow_override")),
        "flow_override": (
            dict((ctx.get("meta") or {}).get("flow_override"))
            if isinstance((ctx.get("meta") or {}).get("flow_override"), dict) and (ctx.get("meta") or {}).get("flow_override")
            else None
        ),
        "usage": (ctx.get("meta") or {}).get("usage") or {},
        "system": ctx.get("system") or [],
        "messages": ctx.get("messages") or [],
        "artifacts": ctx.get("artifacts") or {},
        "capabilities": ctx.get("capabilities") or {},
        "context": ctx,
    }

def _validate_session_name(raw: str) -> str:
    s = str(raw or "").strip()
    if not s or s in (".", "..") or "/" in s or "\\" in s or "\x00" in s:
        raise ValueError(f"非法会话 ID: {raw!r}")
    if not all(ch.isalnum() or ch in ("_", "-", ".") for ch in s):
        raise ValueError(f"会话 ID 仅支持字母、数字、下划线、横线与点: {raw!r}")
    return s


def delete_session(
    root_dir: Path,
    project_id: str,
    session_id: str,
    *,
    cascade_children: bool = False,
) -> bool:
    """删除指定 Harness 会话记录文件；cascade_children=True 时一并清理挂载的子会话。"""
    try:
        sid = _validate_session_name(session_id)
    except ValueError:
        return False
    base = resolve_harness_storage_dir(Path(root_dir).resolve(), project_id) / "sessions"
    fp = base / f"{sid}.json"
    if not fp.is_file():
        return False
    fp.unlink()
    if cascade_children and base.is_dir():
        queue = [sid]
        visited = {sid}
        while queue:
            parent_id = queue.pop(0)
            for child_fp in list(base.glob("*.json")):
                if not child_fp.is_file():
                    continue
                raw = _read_session_file(child_fp)
                if raw is None:
                    continue
                meta = raw.get("meta") if isinstance(raw.get("meta"), dict) else {}
                if str(meta.get("parent_session_id") or "") == parent_id:
                    cid = str(raw.get("session_id") or child_fp.stem)
                    child_fp.unlink(missing_ok=True)
                    if cid not in visited:
                        visited.add(cid)
                        queue.append(cid)
    return True


def rename_session(root_dir: Path, project_id: str, old_id: str, new_id: str) -> dict[str, Any] | None:
    """重命名 Harness 会话（重命名文件并同步 session_id 字段）。"""
    old_sid = _validate_session_name(old_id)
    new_sid = _validate_session_name(new_id)
    base = resolve_harness_storage_dir(Path(root_dir).resolve(), project_id) / "sessions"
    old_fp = base / f"{old_sid}.json"
    if not old_fp.is_file():
        return None
    if old_sid != new_sid and (base / f"{new_sid}.json").exists():
        raise ValueError(f"会话 ID 已存在: {new_sid}")
    raw = _read_session_file(old_fp)
    if raw is None:
        raise ValueError("会话文件解析失败")
    raw["session_id"] = new_sid
    if isinstance(raw.get("context"), dict):
        raw["context"]["session_id"] = new_sid
    storage_dir = resolve_harness_storage_dir(Path(root_dir).resolve(), project_id)
    new_fp = _write_session_payload(storage_dir, new_sid, raw)
    if new_fp != old_fp:
        old_fp.unlink(missing_ok=True)
    return {"old_id": old_sid, "new_id": new_sid, "session_id": new_sid}


class _UnsetType:
    _wirek_unset = True


_UNSET = _UnsetType()


def _is_unset(value: Any) -> bool:
    """按标记判断哨兵，避免模块热重载后 `is` 判定失效。"""
    return bool(getattr(value, "_wirek_unset", False))


def update_session_overrides(
    root_dir: Path,
    project_id: str,
    session_id: str,
    *,
    env_override: str | None = None,
    vars_override: dict[str, Any] | None = None,
    flow_override: Any = _UNSET,
) -> dict[str, Any] | None:
    """仅更新会话级 env_override / vars_override / flow_override（不触碰 messages 与 Flow YAML）。"""
    sid = _validate_session_name(session_id)
    target: Path | None = None
    for sdir in _session_search_dirs(root_dir, project_id):
        cand = sdir / f"{sid}.json"
        if cand.is_file():
            target = cand
            break
    if target is None:
        return None
    raw = _read_session_file(target)
    if raw is None:
        raise ValueError("会话文件解析失败")
    meta = raw.setdefault("meta", {})
    if not isinstance(meta, dict):
        meta = {}
        raw["meta"] = meta
    if env_override is not None:
        clean_env = str(env_override).strip()
        if clean_env:
            meta["env_override"] = clean_env
        else:
            meta.pop("env_override", None)
    if vars_override is not None:
        if not isinstance(vars_override, dict):
            raise ValueError("vars_override 必须是 JSON 对象")
        if vars_override:
            meta["vars_override"] = dict(vars_override)
        else:
            meta.pop("vars_override", None)
    if not _is_unset(flow_override):
        if flow_override is None or flow_override == {}:
            meta.pop("flow_override", None)
        elif isinstance(flow_override, dict):
            meta["flow_override"] = dict(flow_override)
        else:
            raise ValueError("flow_override 必须是 JSON 对象或 null")
    if isinstance(raw.get("context"), dict):
        cmeta = raw["context"].setdefault("meta", {})
        if isinstance(cmeta, dict):
            if env_override is not None:
                clean_env = str(env_override).strip()
                if clean_env:
                    cmeta["env_override"] = clean_env
                else:
                    cmeta.pop("env_override", None)
            if vars_override is not None:
                if vars_override:
                    cmeta["vars_override"] = dict(vars_override)
                else:
                    cmeta.pop("vars_override", None)
            if not _is_unset(flow_override):
                if flow_override is None or flow_override == {}:
                    cmeta.pop("flow_override", None)
                elif isinstance(flow_override, dict):
                    cmeta["flow_override"] = dict(flow_override)
    _write_session_payload(resolve_harness_storage_dir(Path(root_dir).resolve(), project_id), sid, raw)
    return {
        "session_id": str(raw.get("session_id") or sid),
        "env_override": str(meta.get("env_override") or ""),
        "vars_override": dict(meta.get("vars_override")) if isinstance(meta.get("vars_override"), dict) else {},
        "has_flow_override": isinstance(meta.get("flow_override"), dict) and bool(meta.get("flow_override")),
        "flow_override": dict(meta["flow_override"]) if isinstance(meta.get("flow_override"), dict) and meta.get("flow_override") else None,
    }

