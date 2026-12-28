"""新版 Harness 原子节点插件的标准上下文协议、Node-as-Tool 转换与统一工具分发器。

核心理念：
1. 上下文（`harness.context.v1`）与模型彻底解耦；
2. 节点即工具（Node-as-Tool）：TestHub 任意已注册节点（如 `fs.read`、`fs.write`、`fs.edit`、`fs.list`、`fs.grep`、`http.request`、项目 `@action` 脚本）
   都可直接零适配转为 LLM Tool 定义并由引擎执行；
3. Skills 支持全量注入或渐进式按需加载（`harness.load_skill`）。
"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path
from typing import Any

CONTEXT_SCHEMA = "harness.context.v1"

WORKSPACE_STEP_TOOLS = ["fs.list", "fs.read", "fs.write", "fs.edit", "fs.grep"]

LOAD_SKILL_TOOL_DEF: dict[str, Any] = {
    "name": "harness.load_skill",
    "description": "按名称渐进式加载指定 Skill 的完整使用文档（SKILL.md）。当系统提示中的 Skill 索引满足当前任务需要时调用。",
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "要加载的 Skill 名称"},
        },
        "required": ["name"],
    },
    "source": "builtin",
}


def empty_context() -> dict[str, Any]:
    return {
        "schema": CONTEXT_SCHEMA,
        "system": [],
        "messages": [],
        "tools": [],
        "skills": [],
        "meta": {
            "estimated_tokens": 0,
            "turns": 0,
            "compactions": 0,
        },
    }


def normalize_context(raw: Any) -> dict[str, Any]:
    """将上游传入的 context（或 model_output / tool_exec / loop 输出）标准化为 harness.context.v1。"""
    if isinstance(raw, dict):
        if raw.get("schema") == CONTEXT_SCHEMA:
            ctx = copy.deepcopy(raw)
        elif isinstance(raw.get("context"), dict):
            ctx = normalize_context(raw["context"])
        else:
            ctx = empty_context()
            if isinstance(raw.get("system"), list):
                ctx["system"] = [str(s) for s in raw["system"] if str(s).strip()]
            elif isinstance(raw.get("system"), str) and raw["system"].strip():
                ctx["system"] = [raw["system"].strip()]
            if isinstance(raw.get("messages"), list):
                ctx["messages"] = copy.deepcopy(raw["messages"])
            if isinstance(raw.get("tools"), list):
                ctx["tools"] = copy.deepcopy(raw["tools"])
            if isinstance(raw.get("skills"), list):
                ctx["skills"] = [str(s) for s in raw["skills"] if str(s).strip()]
    else:
        ctx = empty_context()

    ctx.setdefault("schema", CONTEXT_SCHEMA)
    ctx.setdefault("system", [])
    ctx.setdefault("messages", [])
    ctx.setdefault("tools", [])
    ctx.setdefault("skills", [])
    meta = ctx.setdefault("meta", {})
    meta.setdefault("turns", 0)
    meta.setdefault("compactions", 0)
    meta["estimated_tokens"] = estimate_context_tokens(ctx)
    return ctx


def estimate_text_tokens(text: str) -> int:
    """轻量 token 估算（兼顾中英文，无需 tiktoken 依赖）。"""
    if not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii = len(text) - ascii_chars
    return int(math.ceil(ascii_chars / 4.0 + non_ascii * 1.5))


def estimate_context_tokens(ctx: dict[str, Any]) -> int:
    total = 0
    for s in ctx.get("system") or []:
        total += estimate_text_tokens(str(s)) + 4
    for m in ctx.get("messages") or []:
        if not isinstance(m, dict):
            continue
        total += 6
        total += estimate_text_tokens(str(m.get("content") or ""))
        if m.get("thinking"):
            total += estimate_text_tokens(str(m.get("thinking")))
        if m.get("tool_calls"):
            total += estimate_text_tokens(json.dumps(m["tool_calls"], ensure_ascii=False))
    for t in ctx.get("tools") or []:
        total += estimate_text_tokens(json.dumps(t, ensure_ascii=False))
    return total


def dedupe_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for t in tools:
        if not isinstance(t, dict):
            continue
        name = str(t.get("name") or "").strip()
        if not name:
            continue
        seen[name] = {
            "name": name,
            "description": str(t.get("description") or ""),
            "parameters": t.get("parameters")
            if isinstance(t.get("parameters"), dict)
            else {"type": "object", "properties": {}},
            "source": str(t.get("source") or "custom"),
        }
    return list(seen.values())


def step_to_tool_def(step: Any) -> dict[str, Any]:
    """Node-as-Tool：将任意 TestHub StepPlugin 直接转为标准 LLM Function Calling Tool 定义。"""
    raw_schema = getattr(step, "params_schema", None)
    if isinstance(raw_schema, dict):
        props = {}
        for k, v in (raw_schema.get("properties") or {}).items():
            if not isinstance(v, dict):
                continue
            cleaned = {kk: vv for kk, vv in v.items() if not str(kk).startswith("x_")}
            props[k] = cleaned
        params_schema: dict[str, Any] = {"type": "object", "properties": props}
        if isinstance(raw_schema.get("required"), list) and raw_schema["required"]:
            params_schema["required"] = list(raw_schema["required"])
    else:
        params_schema = {"type": "object", "properties": {}}

    desc = str(getattr(step, "description", "") or getattr(step, "label", "") or getattr(step, "action", ""))
    return {
        "name": str(getattr(step, "action", "")),
        "description": desc,
        "parameters": params_schema,
        "source": "step",
    }


def collect_step_tools(action_names: list[str], reg: Any) -> tuple[list[dict[str, Any]], list[str]]:
    """从 PluginRegistry 收集指定 action 的节点并转为 LLM 工具定义。"""
    picked: list[dict[str, Any]] = []
    missing: list[str] = []
    for name in action_names:
        step = reg.get_step(name) if hasattr(reg, "get_step") else reg._steps.get(name)
        if step is not None:
            picked.append(step_to_tool_def(step))
        else:
            missing.append(name)
    return picked, missing


def load_skill_doc(name: str, reg: Any, root_dir: Path) -> dict[str, str] | None:
    found = reg.get_skill(name)
    if found and found.get("content"):
        return {
            "name": name,
            "source": f"plugin:{found.get('pack_id', '')}",
            "description": str(found.get("description") or ""),
            "content": str(found["content"]),
        }
    core_file = root_dir / ".agents" / "skills" / name / "SKILL.md"
    if core_file.is_file():
        return {
            "name": name,
            "source": "core",
            "description": "",
            "content": core_file.read_text(encoding="utf-8", errors="replace"),
        }
    return None


def dispatch_tool_call(
    tname: str,
    targs: dict[str, Any],
    *,
    ctx: Any,
    reg: Any,
    reg_root: Path,
    project_id: str = "",
    allowed: set[str] | None = None,
    blocked: set[str] | None = None,
    max_chars: int = 6000,
) -> tuple[bool, str, Any]:
    """统一工具分发器：
    1. 白黑名单校验；
    2. 内置渐进式 Skill 加载（harness.load_skill）；
    3. 已注册 MCP 工具（reg.get_mcp_tool）；
    4. Node-as-Tool：任意已注册 TestHub StepPlugin（如 fs.read / fs.write / fs.edit / http.request / @action 脚本）；
    5. 兼容旧版 builtin.list_dir / builtin.read_file（自动映射到 fs.list / fs.read）。
    """
    if (blocked and tname in blocked) or (allowed and tname not in allowed):
        obj: Any = {"ok": False, "error": f"工具 `{tname}` 被安全策略拒绝执行"}
        return False, json.dumps(obj, ensure_ascii=False), obj

    # 1. Progressive skill loader
    if tname == "harness.load_skill":
        sname = str(targs.get("name") or "").strip()
        doc = load_skill_doc(sname, reg, reg_root)
        if doc:
            obj = {"ok": True, "name": sname, "source": doc["source"], "content": doc["content"]}
            ok_flag = True
        else:
            obj = {"ok": False, "error": f"未找到 Skill: {sname}"}
            ok_flag = False
    else:
        # Legacy alias mapping
        eff_name = {"builtin.list_dir": "fs.list", "builtin.read_file": "fs.read"}.get(tname, tname)

        # 2. Registered MCP tool
        mcp_tool = reg.get_mcp_tool(eff_name)
        if mcp_tool is not None and callable(mcp_tool.get("handler")):
            try:
                obj = mcp_tool["handler"](
                    targs,
                    {"root_dir": str(reg_root), "project_id": project_id, "registry": reg},
                )
                ok_flag = True
            except Exception as exc:
                obj = {"ok": False, "error": f"MCP 工具 `{eff_name}` 执行异常: {exc}"}
                ok_flag = False
        else:
            # 3. Node-as-Tool: any registered TestHub StepPlugin
            step = reg.get_step(eff_name) if hasattr(reg, "get_step") else reg._steps.get(eff_name)
            if step is not None:
                try:
                    sres = step.execute(ctx, targs)
                    ok_flag = bool(sres.ok)
                    if ok_flag:
                        obj = sres.actual if sres.actual is not None else {"ok": True}
                    else:
                        obj = {"ok": False, "error": sres.error or f"节点 `{eff_name}` 执行失败", "actual": sres.actual}
                except Exception as exc:
                    obj = {"ok": False, "error": f"节点工具 `{eff_name}` 执行异常: {exc}"}
                    ok_flag = False
            else:
                obj = {"ok": False, "error": f"未找到可执行的工具或节点 `{tname}`"}
                ok_flag = False

    raw_text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)
    if len(raw_text) > max_chars:
        raw_text = raw_text[:max_chars] + f"\n... [已截断，总长 {len(raw_text)} 字符]"
    return ok_flag, raw_text, obj


def build_trace_from_context(ctx: dict[str, Any]) -> tuple[list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    """从 context.messages 提取兼容 AgentOutputPanel 的 thinking / actions / trace。"""
    thinking_list: list[str] = []
    actions_list: list[dict[str, Any]] = []
    trace_list: list[dict[str, Any]] = []
    tool_outputs: dict[str, str] = {}

    for m in ctx.get("messages") or []:
        if isinstance(m, dict) and m.get("role") == "tool" and m.get("tool_call_id"):
            tool_outputs[str(m["tool_call_id"])] = str(m.get("content") or "")

    for m in ctx.get("messages") or []:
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
            act = {
                "id": tc_id,
                "tool": str(tc.get("name") or "tool"),
                "status": "done" if tc_id in tool_outputs else "pending",
                "input": tc.get("arguments") or {},
                "output": tool_outputs.get(tc_id, ""),
            }
            actions_list.append(act)
            trace_list.append({"type": "action", "action": act})

    return thinking_list, actions_list, trace_list
