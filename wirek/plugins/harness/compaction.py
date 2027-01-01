# -*- coding: utf-8 -*-
"""Turn 原子边界感知的分级上下文压缩、文件索引折叠、溢出识别与超长工具输出 Artifact 落盘治理。"""

from __future__ import annotations

import re
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from .providers import call_provider
from .state import estimate_context_tokens, normalize_context

_OVERFLOW_PATTERNS = (
    "context_length_exceeded",
    "maximum context length",
    "context window",
    "prompt is too long",
    "input is too long",
    "too many tokens",
    "token limit",
    "max_tokens_exceeded",
    "exceeds the maximum",
    "request too large",
    "上下文长度",
    "超出最大上下文",
)

_FILE_READ_TOOLS = frozenset({"fs.read", "fs_read", "read_file", "harness_read_artifact"})
_FILE_WRITE_TOOLS = frozenset({"fs.write", "fs_write", "fs.patch", "fs_patch", "write_file", "edit_file"})
_PATH_HINT_RE = re.compile(r"""(?:path|file|路径)\s*[:=]\s*['"]?([^\s'",;\]})]+)""", re.IGNORECASE)
_ERR_HINT_RE = re.compile(r"(?:error|exception|traceback|failed|失败|报错|异常)[:：\s]+(.{4,140})", re.IGNORECASE)


def is_context_overflow_error(exc_or_msg: Any) -> bool:
    """判断模型 Provider 报错是否属于上下文窗口/Token 溢出。"""
    text = str(exc_or_msg or "").lower()
    if not text:
        return False
    return any(pat in text for pat in _OVERFLOW_PATTERNS)


def spill_tool_output_if_needed(
    hctx: dict[str, Any],
    *,
    tool_name: str,
    raw_output: str,
    max_inline_chars: int = 4000,
    artifact_dir: Path | None = None,
) -> str:
    """若单条工具输出超过阈值，自动落盘为 Artifact 文件，仅把精简预览 + artifact_id 喂给模型。"""
    if max_inline_chars <= 0 or len(raw_output) <= max_inline_chars:
        return raw_output

    art_id = f"art_{uuid.uuid4().hex[:8]}"
    base_dir = artifact_dir or (Path(tempfile.gettempdir()) / "wirek_harness_artifacts")
    base_dir.mkdir(parents=True, exist_ok=True)
    art_path = base_dir / f"{hctx.get('session_id', 'ses')}_{art_id}.txt"
    art_path.write_text(raw_output, encoding="utf-8", errors="replace")

    total_lines = raw_output.count("\n") + 1
    head = raw_output[: min(1200, max_inline_chars // 2)]
    tail = raw_output[-min(600, max_inline_chars // 4):]
    hctx.setdefault("artifacts", {})[art_id] = {
        "path": str(art_path),
        "tool": tool_name,
        "chars": len(raw_output),
        "lines": total_lines,
    }
    return (
        f"[输出过长已自动转存 Artifact: `{art_id}`，共 {len(raw_output)} 字符 / {total_lines} 行。"
        f"如需查找关键词请先调用 `harness_search_artifact(artifact_id='{art_id}', pattern='关键词')`，"
        f"或按行读取 `harness_read_artifact(artifact_id='{art_id}', start_line=1, end_line=120)`]\n"
        f"--- 开头预览 ---\n{head}\n"
        f"--- 结尾预览 ---\n{tail}"
    )


def _find_safe_cut_index(messages: list[dict[str, Any]], keep_recent: int) -> int:
    """找到不拆散 assistant(tool_calls) 与对应 tool(tool_result) 原子组的切分点。"""
    n = len(messages)
    if n <= keep_recent:
        return 0
    cut = n - keep_recent
    while cut > 0 and messages[cut].get("role") == "tool":
        cut -= 1
    if cut > 0 and messages[cut - 1].get("role") == "assistant" and messages[cut - 1].get("tool_calls"):
        cut -= 1
    return max(0, cut)


def _extract_path_from_tool_msg(m: dict[str, Any], prev_call_args: dict[str, Any] | None = None) -> str:
    if isinstance(prev_call_args, dict):
        for k in ("path", "file_path", "filename", "file"):
            v = prev_call_args.get(k)
            if isinstance(v, str) and v.strip():
                return v.strip()
    raw = str(m.get("content") or "")
    hit = _PATH_HINT_RE.search(raw[:400])
    return hit.group(1) if hit else ""


def _build_call_arg_index(messages: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    idx: dict[str, dict[str, Any]] = {}
    for m in messages:
        if m.get("role") == "assistant" and isinstance(m.get("tool_calls"), list):
            for tc in m["tool_calls"]:
                if isinstance(tc, dict) and tc.get("id"):
                    args = tc.get("arguments")
                    if isinstance(args, dict):
                        idx[str(tc["id"])] = args
    return idx


def _fold_older_tool_outputs(messages: list[dict[str, Any]], cut: int, max_chars: int = 240) -> bool:
    """将切分点之前的超长 tool 输出原地折叠：
    - 文件读取类工具保留路径与行数索引，避免占用上下文且方便随时重读；
    - 其余工具保留紧凑前缀预览与原体积提示。
    """
    changed = False
    call_args = _build_call_arg_index(messages[:cut])
    for m in messages[:cut]:
        if m.get("role") != "tool":
            continue
        raw = str(m.get("content") or "")
        if len(raw) <= max_chars:
            continue
        tname = str(m.get("name") or "").strip().lower()
        lines = raw.count("\n") + 1
        tc_id = str(m.get("tool_call_id") or "")
        if tname in _FILE_READ_TOOLS:
            fpath = _extract_path_from_tool_msg(m, call_args.get(tc_id))
            if fpath:
                m["content"] = f"[已折叠文件读取: {fpath}（原 {len(raw)} 字符 / {lines} 行），需要时可重新读取]"
            else:
                m["content"] = f"[已折叠文件读取输出（原 {len(raw)} 字符 / {lines} 行），需要时可重新读取]"
            changed = True
        else:
            m["content"] = f"{raw[:max_chars]}... [已折叠，原 {len(raw)} 字符 / {lines} 行]"
            changed = True
    return changed


def _build_structured_rule_summary(older: list[dict[str, Any]]) -> str:
    """构造结构化零成本规则摘要：提取已修改/涉及文件、未决报错与精简对话要点。"""
    call_args = _build_call_arg_index(older)
    modified_files: list[str] = []
    read_files: list[str] = []
    errors: list[str] = []
    timeline: list[str] = []

    for m in older:
        role = str(m.get("role") or "user")
        raw = str(m.get("content") or "").strip()
        one_line = raw.replace("\n", " ")
        if role == "assistant" and isinstance(m.get("tool_calls"), list) and m["tool_calls"]:
            tnames = []
            for tc in m["tool_calls"]:
                if not isinstance(tc, dict):
                    continue
                tn = str(tc.get("name") or "")
                tnames.append(tn)
                args = tc.get("arguments") if isinstance(tc.get("arguments"), dict) else {}
                fpath = _extract_path_from_tool_msg({}, args)
                if fpath:
                    if tn.lower() in _FILE_WRITE_TOOLS and fpath not in modified_files:
                        modified_files.append(fpath)
                    elif tn.lower() in _FILE_READ_TOOLS and fpath not in read_files:
                        read_files.append(fpath)
            preview = one_line[:140] + ("..." if len(one_line) > 140 else "")
            timeline.append(f"- assistant 调用工具 [{', '.join(tnames)}]: {preview}")
        elif role == "tool":
            tn = str(m.get("name") or "tool")
            tc_id = str(m.get("tool_call_id") or "")
            fpath = _extract_path_from_tool_msg(m, call_args.get(tc_id))
            if fpath and tn.lower() in _FILE_WRITE_TOOLS and fpath not in modified_files:
                modified_files.append(fpath)
            em = _ERR_HINT_RE.search(raw[:600])
            if em:
                err_item = f"{tn}: {em.group(1).strip()}"
                if err_item not in errors and len(errors) < 6:
                    errors.append(err_item)
            if tn.lower() in _FILE_READ_TOOLS and fpath:
                timeline.append(f"- tool({tn}): 已读取 {fpath}")
            else:
                preview = one_line[:140] + ("..." if len(one_line) > 140 else "")
                timeline.append(f"- tool({tn}): {preview}")
        else:
            preview = one_line[:180] + ("..." if len(one_line) > 180 else "")
            timeline.append(f"- {role}: {preview}")

    sections = ["[历史对话结构化压缩摘要]"]
    if modified_files:
        sections.append("已修改文件: " + ", ".join(modified_files[:12]))
    if read_files:
        sections.append("已查阅文件: " + ", ".join(read_files[:12]))
    if errors:
        sections.append("近期报错/异常:\n" + "\n".join(f"  * {e}" for e in errors))
    sections.append("关键轨迹:\n" + "\n".join(timeline))
    return "\n".join(sections)


def _record_compaction_snapshot(
    hctx: dict[str, Any],
    *,
    strategy_used: str,
    before_tokens: int,
    after_tokens: int,
    dropped_messages: int,
    summary_preview: str = "",
) -> None:
    meta = hctx.setdefault("meta", {})
    hist = meta.setdefault("compaction_history", [])
    if not isinstance(hist, list):
        hist = []
        meta["compaction_history"] = hist
    hist.append({
        "ts": round(time.time(), 3),
        "strategy": strategy_used,
        "before_tokens": before_tokens,
        "after_tokens": after_tokens,
        "dropped_messages": dropped_messages,
        "summary_preview": summary_preview[:240],
    })
    if len(hist) > 10:
        del hist[:-10]


def compact_context_in_place(
    hctx: dict[str, Any],
    *,
    max_tokens_threshold: int = 16000,
    max_messages: int = 40,
    keep_recent: int = 6,
    strategy: str = "rule",
    summary_prompt: str = "",
    summary_provider: str = "openai",
    summary_model: str = "",
    api_key: str = "",
    base_url: str = "",
    force: bool = False,
) -> dict[str, Any]:
    """分级安全压缩：
    1. 折叠早期超长工具输出（文件读取保留路径索引）；hybrid 策略若已降到阈值以下则直接完成；
    2. 严格按 Turn 原子边界切分 older / recent，绝不拆散 tool_calls 与 tool_result；
    3. rule（零成本结构化摘要）/ hybrid（先折叠再按需 LLM）/ llm（直接 LLM 结构化摘要），并记录压缩快照历史。
    """
    eff_strategy = str(strategy or "rule").strip().lower()
    if eff_strategy not in ("rule", "hybrid", "llm"):
        eff_strategy = "rule"
    before_tokens = estimate_context_tokens(hctx)
    messages = list(hctx.get("messages") or [])
    need_compact = force or (before_tokens > max_tokens_threshold or len(messages) > max_messages)
    if not need_compact or len(messages) <= keep_recent:
        return {
            "compacted": False,
            "strategy_used": "none",
            "before_tokens": before_tokens,
            "after_tokens": before_tokens,
            "dropped_messages": 0,
        }

    cut = _find_safe_cut_index(messages, keep_recent)
    if cut == 0:
        return {
            "compacted": False,
            "strategy_used": "none",
            "before_tokens": before_tokens,
            "after_tokens": before_tokens,
            "dropped_messages": 0,
        }

    if eff_strategy == "hybrid" and not force:
        folded = _fold_older_tool_outputs(messages, cut, max_chars=240)
        if folded:
            hctx["messages"] = messages
            mid_tokens = estimate_context_tokens(hctx)
            if mid_tokens <= max_tokens_threshold and len(messages) <= max_messages:
                hctx["meta"]["compactions"] = int(hctx["meta"].get("compactions") or 0) + 1
                hctx["meta"]["estimated_tokens"] = mid_tokens
                _record_compaction_snapshot(
                    hctx,
                    strategy_used="hybrid_fold",
                    before_tokens=before_tokens,
                    after_tokens=mid_tokens,
                    dropped_messages=0,
                    summary_preview="[已折叠早期超长工具输出，未调用 LLM]",
                )
                return {
                    "compacted": True,
                    "strategy_used": "hybrid_fold",
                    "before_tokens": before_tokens,
                    "after_tokens": mid_tokens,
                    "dropped_messages": 0,
                    "summary": "[已折叠早期超长工具输出，未调用 LLM]",
                }

    older = messages[:cut]
    recent = messages[cut:]
    strategy_used = "rule"
    summary_text = _build_structured_rule_summary(older)

    if eff_strategy in ("llm", "hybrid"):
        try:
            sys_prompt = str(summary_prompt or "").strip() or (
                "你是上下文压缩助手。请将以下早期对话和工具输出压缩为简明、保留关键事实、已修改文件和未决问题的结构化要点摘要。"
            )
            sum_ctx = normalize_context({
                "system": [sys_prompt],
                "messages": [{"role": "user", "content": summary_text}],
            })
            res = call_provider(
                provider=summary_provider,
                model=summary_model,
                hctx=sum_ctx,
                tools=[],
                api_key=api_key,
                base_url=base_url,
                max_tokens=800,
                timeout_s=60.0,
                stream=False,
            )
            if res.text.strip():
                tag = "hybrid" if eff_strategy == "hybrid" else "llm"
                summary_text = f"[历史对话 {tag.upper()} 压缩摘要]\n" + res.text.strip()
                strategy_used = tag
        except Exception:
            strategy_used = "rule_fallback"

    hctx["messages"] = [{"role": "user", "content": summary_text}] + recent
    hctx["meta"]["compactions"] = int(hctx["meta"].get("compactions") or 0) + 1
    after_tokens = estimate_context_tokens(hctx)
    hctx["meta"]["estimated_tokens"] = after_tokens
    _record_compaction_snapshot(
        hctx,
        strategy_used=strategy_used,
        before_tokens=before_tokens,
        after_tokens=after_tokens,
        dropped_messages=len(older),
        summary_preview=summary_text,
    )
    return {
        "compacted": True,
        "strategy_used": strategy_used,
        "before_tokens": before_tokens,
        "after_tokens": after_tokens,
        "dropped_messages": len(older),
        "summary": summary_text,
    }
