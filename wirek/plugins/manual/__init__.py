# -*- coding: utf-8 -*-
"""
通用人工确认与动态决策步骤插件（manual）：
  - manual.check  — 简单人工确认（pass / fail）
  - manual.decide — 动态选项审批弹窗：支持由上游 Agent（如 agent_control.run）动态传入问题说明与选项列表，
                    Web 工作台运行到此节点时自动挂起（waiting_input）并弹出审批窗口，
                    提交决策后写入 save_as 并按 confirm / reject 端口继续向下执行。
"""
from __future__ import annotations

import json
import sys
from typing import Any

from ...core.contracts import StepPlugin, StepResult
from ...core.registry import PluginRegistry


def _normalize_options(raw: Any) -> list[dict[str, str]]:
    """把任意形式的 options（字符串数组、对象数组、JSON 字符串）统一为 [{value, label, description}]。"""
    if raw is None or raw == "":
        return []
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return []
        try:
            parsed = json.loads(s)
            raw = parsed
        except Exception:
            raw = [line.strip() for line in s.splitlines() if line.strip()]
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    for idx, item in enumerate(raw):
        if isinstance(item, dict):
            val = str(item.get("value") if item.get("value") is not None else item.get("id") or item.get("label") or f"opt_{idx + 1}")
            lbl = str(item.get("label") if item.get("label") is not None else item.get("title") or val)
            desc = str(item.get("description") or item.get("desc") or "")
            out.append({"value": val, "label": lbl, "description": desc})
        else:
            s = str(item).strip()
            if s:
                out.append({"value": s, "label": s, "description": ""})
    return out


class ManualCheckStep(StepPlugin):
    action = "manual.check"
    group = "人工走查"
    label = "人工确认"
    color = "#d97706"
    lane = "manual"
    ports = ["pass", "fail"]
    params_schema = {
        "type": "object",
        "properties": {
            "prompt": {"type": "string", "title": "检查项说明"},
            "auto_result": {"type": "string", "title": "非交互模式默认结果（可选）", "enum": ["", "pass", "fail"]},
        },
        "required": ["prompt"],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        prompt = str(params.get("prompt") or "请确认当前状态是否符合预期")
        auto_result = str(params.get("auto_result") or "").strip().lower()

        if auto_result in ("pass", "fail"):
            passed = auto_result == "pass"
            return StepResult(
                ok=passed,
                actual=f"auto:{auto_result}",
                error="" if passed else f"人工检查预设未通过: {prompt}",
                next_port="pass" if passed else "fail",
                meta={"prompt": prompt, "mode": "auto"},
            )

        if not sys.stdin.isatty():
            return StepResult(
                ok=False,
                actual="non-interactive",
                error=f"需要人工确认但当前为非交互环境: {prompt}",
                next_port="fail",
                meta={"prompt": prompt, "mode": "non-interactive"},
            )

        ans = input(f"[人工确认] {prompt} (y/n): ").strip().lower()
        passed = ans in ("y", "yes", "ok", "1", "pass")
        return StepResult(
            ok=passed,
            actual=ans,
            error="" if passed else "人工判定未通过",
            next_port="pass" if passed else "fail",
            meta={"prompt": prompt, "mode": "interactive"},
        )


class ManualDecideStep(StepPlugin):
    action = "manual.decide"
    group = "人工走查"
    label = "人工决策弹窗"
    description = "挂起流程并弹出审批/选择窗口（支持直接接入上游 Agent 给出的 options 与说明），提交后按 confirm / reject 继续执行。"
    color = "#b45309"
    lane = "manual"
    ports = ["confirm", "reject"]
    params_schema = {
        "type": "object",
        "properties": {
            "title": {
                "type": "string",
                "title": "弹窗标题",
                "default": "需要人工决策",
            },
            "message": {
                "type": "string",
                "title": "说明/上下文（支持 {{agent.text}} 或 {{agent.data.question}}）",
                "default": "",
            },
            "options": {
                "title": "选项列表（支持数组或 {{agent.data.options}}）",
                "default": [],
            },
            "allow_input": {
                "type": "boolean",
                "title": "允许填写补充意见/指令",
                "default": True,
            },
            "input_placeholder": {
                "type": "string",
                "title": "补充输入框提示文案",
                "default": "可选：输入补充意见或修改要求，将传给下游节点...",
            },
            "confirm_label": {
                "type": "string",
                "title": "确认按钮文案",
                "default": "确认继续",
            },
            "reject_label": {
                "type": "string",
                "title": "驳回按钮文案",
                "default": "驳回 / 打回",
            },
            "auto_choice": {
                "type": "string",
                "title": "CI/无头自动选择值（留空则等待人工；填 __reject__ 自动驳回）",
                "default": "",
            },
            "timeout_s": {
                "type": "integer",
                "title": "等待超时秒数（0 表示无限等待）",
                "default": 0,
            },
        },
        "required": [],
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        title = str(params.get("title") or "需要人工决策").strip()
        message = str(params.get("message") or "").strip()
        options = _normalize_options(params.get("options"))
        allow_input = bool(params.get("allow_input", True))
        input_placeholder = str(params.get("input_placeholder") or "可选：输入补充意见或修改要求...")
        confirm_label = str(params.get("confirm_label") or "确认继续")
        reject_label = str(params.get("reject_label") or "驳回 / 打回")
        auto_choice = str(params.get("auto_choice") or "").strip()
        timeout_s = max(0, int(params.get("timeout_s") or 0))

        def _find_label(val: str) -> str:
            for opt in options:
                if opt["value"] == val:
                    return opt["label"]
            return val

        # 1. 无头/CI 自动决策模式
        if auto_choice:
            if auto_choice == "__reject__":
                out = {"approved": False, "action": "reject", "choice": "", "label": "", "comment": "auto_reject"}
                return StepResult(ok=True, actual=out, output_var=out, next_port="reject", meta={"mode": "auto"})
            out = {
                "approved": True,
                "action": "confirm",
                "choice": auto_choice,
                "label": _find_label(auto_choice),
                "comment": "",
            }
            return StepResult(ok=True, actual=out, output_var=out, next_port="confirm", meta={"mode": "auto"})

        # 2. Web 工作台挂起等待弹窗（通过 JobManager 注入到 cancel_token._request_input）
        cancel_tok = getattr(ctx, "cancel_token", None)
        req_fn = getattr(cancel_tok, "_request_input", None) if cancel_tok is not None else None
        if callable(req_fn):
            resp = req_fn(
                {
                    "kind": "manual.decide",
                    "title": title,
                    "message": message,
                    "options": options,
                    "allow_input": allow_input,
                    "input_placeholder": input_placeholder,
                    "confirm_label": confirm_label,
                    "reject_label": reject_label,
                },
                timeout_s=float(timeout_s),
            )
            if not isinstance(resp, dict) or resp.get("cancelled"):
                return StepResult(
                    ok=False,
                    error="用户已停止运行",
                    next_port="reject",
                    actual={"cancelled": True},
                )
            if resp.get("timed_out"):
                return StepResult(
                    ok=False,
                    error=f"等待人工决策超时（>{timeout_s}s）",
                    next_port="reject",
                    actual={"timed_out": True},
                )

            action = str(resp.get("action") or "confirm").strip().lower()
            choice = str(resp.get("choice") if resp.get("choice") is not None else "")
            comment = str(resp.get("comment") or "")
            approved = action != "reject"
            out = {
                "approved": approved,
                "action": "confirm" if approved else "reject",
                "choice": choice,
                "label": _find_label(choice) if choice else "",
                "comment": comment,
            }
            return StepResult(
                ok=True,
                actual=out,
                output_var=out,
                next_port="confirm" if approved else "reject",
                meta={"mode": "web_modal", "title": title},
            )

        # 3. 终端交互兜底
        if not sys.stdin.isatty():
            return StepResult(
                ok=False,
                error=f"需要人工决策但当前为非交互环境: {title}",
                next_port="reject",
                meta={"mode": "non-interactive"},
            )

        print(f"\n[人工决策] {title}")
        if message:
            print(message)
        for i, opt in enumerate(options, 1):
            desc = f" — {opt['description']}" if opt["description"] else ""
            print(f"  {i}. {opt['label']} ({opt['value']}){desc}")
        raw_ans = input("请输入选项编号/值（输入 r 驳回）: ").strip()
        if raw_ans.lower() in ("r", "reject", "n", "no"):
            out = {"approved": False, "action": "reject", "choice": "", "label": "", "comment": ""}
            return StepResult(ok=True, actual=out, output_var=out, next_port="reject", meta={"mode": "cli"})
        chosen = raw_ans
        if raw_ans.isdigit() and 1 <= int(raw_ans) <= len(options):
            chosen = options[int(raw_ans) - 1]["value"]
        out = {
            "approved": True,
            "action": "confirm",
            "choice": chosen,
            "label": _find_label(chosen),
            "comment": "",
        }
        return StepResult(ok=True, actual=out, output_var=out, next_port="confirm", meta={"mode": "cli"})


PACK_META = {
    "id": "manual",
    "name": "人工走查",
    "description": "人工确认与动态选项审批弹窗，支持在 Web 工作台中挂起流程等待决策并继续执行",
    "order": 60,
}


def register(registry: PluginRegistry) -> None:
    registry.register_step(ManualCheckStep())
    registry.register_step(ManualDecideStep())
