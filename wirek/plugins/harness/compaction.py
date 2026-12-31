# -*- coding: utf-8 -*-
"""Turn 原子边界感知的三段式上下文压缩与超长工具输出 Artifact 落盘治理。"""

from __future__ import annotations

import tempfile
import uuid
from pathlib import Path
from typing import Any

from .providers import call_provider
from .state import estimate_context_tokens, normalize_context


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
    # 1. 如果 cut 落在 tool 消息上，往前退直到越过对应的 assistant(tool_calls)
    while cut > 0 and messages[cut].get("role") == "tool":
        cut -= 1
    # 2. 如果 cut-1 是带 tool_calls 的 assistant，而 cut 是它的 tool 结果（或被拆开），也回退
    if cut > 0 and messages[cut - 1].get("role") == "assistant" and messages[cut - 1].get("tool_calls"):
        cut -= 1
    return max(0, cut)


def _fold_older_tool_outputs(messages: list[dict[str, Any]], cut: int, max_chars: int = 240) -> bool:
    """将切分点之前的超长 tool 输出原地折叠为紧凑预览，用于 hybrid 策略先降本。"""
    changed = False
    for m in messages[:cut]:
        if m.get("role") != "tool":
            continue
        raw = str(m.get("content") or "")
        if len(raw) > max_chars:
            lines = raw.count("\n") + 1
            m["content"] = f"{raw[:max_chars]}... [已折叠，原 {len(raw)} 字符 / {lines} 行]"
            changed = True
    return changed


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
    """三段式安全压缩：
    1. 折叠早期超长 tool 消息内容为紧凑预览（hybrid 策略下若已降到阈值以下则直接跳过 LLM）；
    2. 严格按 Turn 原子边界切分 older / recent，绝不拆散 tool_calls 与 tool_result；
    3. rule（零成本规则）/ hybrid（先折叠再按需 LLM）/ llm（直接 LLM 结构化摘要）。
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

    # Stage 1: 先确定原子边界切分点；hybrid 模式下先折叠早期超长工具输出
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

    lines = ["[历史对话压缩摘要]"]
    for m in older:
        role = str(m.get("role") or "user")
        text = str(m.get("content") or "").strip().replace("\n", " ")
        if len(text) > 180:
            text = text[:180] + "..."
        if role == "tool":
            lines.append(f"- tool({m.get('name', 'tool')}): {text}")
        elif role == "assistant" and m.get("tool_calls"):
            tnames = ", ".join(str(tc.get("name") or "") for tc in m["tool_calls"])
            lines.append(f"- assistant 调用工具 [{tnames}]: {text}")
        else:
            lines.append(f"- {role}: {text}")
    summary_text = "\n".join(lines)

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
    return {
        "compacted": True,
        "strategy_used": strategy_used,
        "before_tokens": before_tokens,
        "after_tokens": after_tokens,
        "dropped_messages": len(older),
        "summary": summary_text,
    }
