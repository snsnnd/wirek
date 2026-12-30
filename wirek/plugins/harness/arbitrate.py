# -*- coding: utf-8 -*-
"""多分支汇总仲裁节点（harness.arbitrate）。

接在并行分支或 control.merge 之后，用于对多个 Agent / Worktree 分支的产出做确定性仲裁：
- 支持 `all_pass` / `first_pass` / `majority_pass` / `best_score` 四种裁决策略；
- 自动检测多分支 `worktree.changed_files` 文件重叠冲突；
- 汇总 Token 消耗、通过/失败统计与结构化裁决报告，端口分流 `pass` / `fail`。
"""

from __future__ import annotations

import re
import time
from typing import Any

from wirek.core.contracts import StepPlugin, StepResult

_VALID_STRATEGIES = ("all_pass", "first_pass", "majority_pass", "best_score")
_VALID_ON_CONFLICT = ("fail", "warn")
_GIT_STATUS_PREFIX_RE = re.compile(r"^[MADRCU?!]{1,2}\s+")


def _extract_changed_files(item: dict[str, Any]) -> list[str]:
    wt = item.get("worktree") if isinstance(item.get("worktree"), dict) else {}
    raw = wt.get("changed_files")
    if raw is None:
        raw = item.get("changed_files")
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for entry in raw:
        s = str(entry or "").strip()
        if not s:
            continue
        # 兼容 git status --short 行（如 "M  src/a.py" 或 "?? new.py"）
        s = _GIT_STATUS_PREFIX_RE.sub("", s).strip()
        if " -> " in s:
            s = s.split(" -> ", 1)[1].strip()
        if s:
            out.append(s.replace("\\", "/"))
    return list(dict.fromkeys(out))


def _extract_tokens(item: dict[str, Any]) -> int:
    usage = item.get("usage")
    if not isinstance(usage, dict):
        return 0
    for key in ("total_tokens", "tokens"):
        val = usage.get(key)
        if isinstance(val, (int, float)):
            return int(val)
    pt = usage.get("prompt_tokens") or usage.get("input_tokens") or 0
    ct = usage.get("completion_tokens") or usage.get("output_tokens") or 0
    try:
        return int(pt) + int(ct)
    except Exception:
        return 0


def _normalize_candidate(raw: Any, idx: int) -> dict[str, Any]:
    if isinstance(raw, dict):
        name = str(raw.get("name") or raw.get("id") or raw.get("harness") or f"branch_{idx + 1}").strip()
        if "ok" in raw:
            ok = bool(raw.get("ok"))
        elif "exit_code" in raw and raw.get("exit_code") is not None:
            ok = int(raw.get("exit_code")) == 0
        else:
            ok = not bool(raw.get("error"))
        score_raw = raw.get("score")
        score = float(score_raw) if isinstance(score_raw, (int, float)) else None
        text = str(raw.get("text") if raw.get("text") is not None else raw.get("summary") or "")
        return {
            "name": name,
            "ok": ok,
            "score": score,
            "text": text,
            "error": str(raw.get("error") or ""),
            "tokens": _extract_tokens(raw),
            "duration_ms": int(raw.get("duration_ms") or 0),
            "changed_files": _extract_changed_files(raw),
            "raw": raw,
        }
    return {
        "name": f"branch_{idx + 1}",
        "ok": raw is not None and raw != "",
        "score": None,
        "text": str(raw or ""),
        "error": "",
        "tokens": 0,
        "duration_ms": 0,
        "changed_files": [],
        "raw": raw,
    }


def detect_file_conflicts(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    owners: dict[str, list[str]] = {}
    for cand in candidates:
        for fpath in cand.get("changed_files") or []:
            owners.setdefault(fpath, []).append(cand["name"])
    conflicts: list[dict[str, Any]] = []
    for fpath, branches in sorted(owners.items()):
        uniq = list(dict.fromkeys(branches))
        if len(uniq) > 1:
            conflicts.append({"file": fpath, "branches": uniq})
    return conflicts


class HarnessArbitrateStep(StepPlugin):
    action = "harness.arbitrate"
    label = "多分支汇总仲裁"
    group = "Agent Harness"
    lane = "agent"
    color = "#6d28d9"
    ports = ["pass", "fail"]
    description = (
        "汇总多个并行 Agent / Worktree 分支结果，执行文件冲突检测并按策略（全过/首个通过/多数通过/最高分）"
        "输出结构化裁决与合并建议。"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "candidates": {
                "type": "array",
                "title": "待仲裁分支结果列表（支持 {{var}}）",
            },
            "strategy": {
                "type": "string",
                "title": "裁决策略",
                "default": "all_pass",
                "enum": list(_VALID_STRATEGIES),
            },
            "min_pass": {
                "type": "integer",
                "title": "majority_pass 最少通过数（0 表示严格过半）",
                "default": 0,
                "minimum": 0,
            },
            "check_conflicts": {
                "type": "boolean",
                "title": "检测跨分支工作区文件修改冲突",
                "default": True,
            },
            "on_conflict": {
                "type": "string",
                "title": "冲突处理方式",
                "default": "fail",
                "enum": list(_VALID_ON_CONFLICT),
            },
        },
        "required": ["candidates"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.perf_counter()
        raw_list = params.get("candidates")
        if not isinstance(raw_list, list) or not raw_list:
            return StepResult(
                ok=False,
                error="candidates 必须为非空列表",
                next_port="fail",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        strategy = str(params.get("strategy") or "all_pass").strip().lower()
        if strategy not in _VALID_STRATEGIES:
            return StepResult(
                ok=False,
                error=f"不支持的仲裁策略: {strategy}（允许值: {', '.join(_VALID_STRATEGIES)}）",
                next_port="fail",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        on_conflict = str(params.get("on_conflict") or "fail").strip().lower()
        if on_conflict not in _VALID_ON_CONFLICT:
            on_conflict = "fail"
        check_conflicts = bool(params.get("check_conflicts", True))
        min_pass = max(0, int(params.get("min_pass") or 0))

        candidates = [_normalize_candidate(item, i) for i, item in enumerate(raw_list)]
        passed = [c for c in candidates if c["ok"]]
        failed = [c for c in candidates if not c["ok"]]
        total_tokens = sum(c["tokens"] for c in candidates)
        conflicts = detect_file_conflicts(candidates) if check_conflicts else []
        has_conflicts = len(conflicts) > 0

        selected: dict[str, Any] | None = None
        decision_ok = False
        reason = ""

        if strategy == "all_pass":
            decision_ok = len(failed) == 0
            selected = passed[0] if (decision_ok and passed) else None
            reason = "全部通过" if decision_ok else f"存在 {len(failed)} 个失败分支"
        elif strategy == "first_pass":
            decision_ok = len(passed) > 0
            selected = passed[0] if decision_ok else None
            reason = f"选中首个通过分支: {selected['name']}" if selected else "无通过分支"
        elif strategy == "majority_pass":
            required = min_pass if min_pass > 0 else (len(candidates) // 2 + 1)
            decision_ok = len(passed) >= required
            selected = passed[0] if passed else None
            reason = f"通过 {len(passed)}/{len(candidates)}（阈值 {required}）"
        elif strategy == "best_score":
            pool = passed if passed else candidates
            selected = max(
                pool,
                key=lambda c: (
                    1 if c["ok"] else 0,
                    c["score"] if c["score"] is not None else -1e9,
                    -c["tokens"],
                    -c["duration_ms"],
                ),
            )
            decision_ok = bool(selected["ok"])
            score_desc = f"{selected['score']}" if selected["score"] is not None else "N/A"
            reason = f"最高分分支: {selected['name']}（score={score_desc}）"

        if has_conflicts and on_conflict == "fail":
            decision_ok = False
            conflict_files = ", ".join(c["file"] for c in conflicts[:5])
            reason = f"{reason}；检测到 {len(conflicts)} 个文件冲突（{conflict_files}）"
        elif has_conflicts:
            reason = f"{reason}；警告：检测到 {len(conflicts)} 个文件冲突"

        verdict = {
            "strategy": strategy,
            "decision": "pass" if decision_ok else "fail",
            "reason": reason,
            "passed_count": len(passed),
            "failed_count": len(failed),
            "total_count": len(candidates),
            "passed_branches": [c["name"] for c in passed],
            "failed_branches": [c["name"] for c in failed],
            "selected": (
                {
                    "name": selected["name"],
                    "ok": selected["ok"],
                    "score": selected["score"],
                    "text": selected["text"],
                    "changed_files": selected["changed_files"],
                }
                if selected is not None
                else None
            ),
            "conflicts": conflicts,
            "has_conflicts": has_conflicts,
            "total_tokens": total_tokens,
            "summary": (
                f"[{strategy}] {'PASS' if decision_ok else 'FAIL'} | "
                f"通过 {len(passed)}/{len(candidates)} | 冲突 {len(conflicts)} | Token {total_tokens} | {reason}"
            ),
        }

        return StepResult(
            ok=decision_ok,
            actual=verdict,
            output_var=verdict,
            error="" if decision_ok else reason,
            meta={
                "views": [
                    {
                        "schema_version": 1,
                        "kind": "harness_arbitrate",
                        "title": f"多分支仲裁 ({strategy})",
                        "data": verdict,
                        "fallback": verdict,
                    }
                ]
            },
            metrics={
                "passed_count": len(passed),
                "failed_count": len(failed),
                "conflict_count": len(conflicts),
                "total_tokens": total_tokens,
            },
            duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            next_port="pass" if decision_ok else "fail",
        )
