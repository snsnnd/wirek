# -*- coding: utf-8 -*-
"""图原生能力绑定器（Graph-Native Capability Binder）。

核心拓扑语义：
1. 并联（同级直连顶部 `cap` 口或同一父节点的多条出边）= 同时暴露给模型；
2. 串联（A -> B）= 渐进式披露 / 阶段解锁：
   - A 是 `harness.kit` 或 `harness.skill`：初始只暴露索引，模型调用 `harness_open(id)` 后才解锁下游并联层；
   - A 是普通工具节点（如 `fs.read`）：执行成功后自动解锁下游串联的工具节点（如 `fs.edit`）；
3. 参数预填锁定（Partial Binding）：
   - 节点面板里已填的常量参数对 LLM 隐藏且锁定；
   - 留空参数或 `{{ai}}` / `{{ai:说明}}` 占位符自动生成 LLM Function Calling JSON Schema；
4. 子流程自动区分（`control.call_flow`）：
   - 目标子流程若以 `harness.kit` / `harness.skill` / `harness.mcp` 为入口 -> 展开为渐进式能力图；
   - 否则（普通业务子链或子 Agent Flow）-> 封装为单个复合工具 / Sub-Agent 工具；
5. 实时画布高亮：调用挂载在画布上的真实工具/钩子节点时，向 `on_progress` 推送该节点 `node_id` 的 start/end。
"""

from __future__ import annotations

import copy
import json
import re
import time
from pathlib import Path
from typing import Any

from wirek.core.contracts import StepResult
from wirek.core.engine import normalize_graph
from wirek.core.utils import validate_params

from .flow_runner import _load_plan, run_flow_by_id
from .hooks import (
    execute_hook_chain,
    has_matching_tool_hooks as _has_matching_tool_hooks,
    resolve_hook_spec,
)
from .state import append_system_block

_AI_SLOT_RE = re.compile(r"^\{\{\s*ai(?:\s*:\s*(.*?))?\s*\}\}$", re.DOTALL)
_CAP_ACTIONS = frozenset({"harness.kit", "harness.skill", "harness.mcp"})

OPEN_TOOL_DEF: dict[str, Any] = {
    "name": "harness_open",
    "description": "按 id 渐进式展开索引目录中的能力包（kit）或 Skill 规范文档，解锁其下游挂载的工具/子能力包。",
    "parameters": {
        "type": "object",
        "properties": {
            "id": {"type": "string", "description": "索引目录中列出的 kit 或 skill 的精确 id"},
        },
        "required": ["id"],
    },
    "source": "builtin",
}

READ_ARTIFACT_TOOL_DEF: dict[str, Any] = {
    "name": "harness_read_artifact",
    "description": "按行号范围分段读取转存的 Artifact。大文件请先用 harness_search_artifact 定位行号，避免盲翻多页。",
    "parameters": {
        "type": "object",
        "properties": {
            "artifact_id": {"type": "string", "description": "Artifact ID（如 art_xxxxxxxx）"},
            "start_line": {"type": "integer", "description": "起始行号（从 1 开始，默认 1）"},
            "end_line": {"type": "integer", "description": "结束行号（默认 start_line + 119）"},
        },
        "required": ["artifact_id"],
    },
    "source": "builtin",
}

SEARCH_ARTIFACT_TOOL_DEF: dict[str, Any] = {
    "name": "harness_search_artifact",
    "description": "在转存的超长 Artifact 文件中按关键词或正则搜索命中行及上下文（推荐在大日志/大 JSON 上先搜后读，节省 Token）。",
    "parameters": {
        "type": "object",
        "properties": {
            "artifact_id": {"type": "string", "description": "Artifact ID（如 art_xxxxxxxx）"},
            "pattern": {"type": "string", "description": "搜索关键词或正则表达式"},
            "regex": {"type": "boolean", "description": "是否按正则表达式匹配（默认 false，纯子串忽略大小写）", "default": False},
            "context_lines": {"type": "integer", "description": "每处命中附带的上下行数（默认 1，最大 5）", "default": 1},
            "max_matches": {"type": "integer", "description": "最多返回命中数（默认 20，最大 50）", "default": 20},
        },
        "required": ["artifact_id", "pattern"],
    },
    "source": "builtin",
}

MOUNT_FLOW_TOOL_DEF: dict[str, Any] = {
    "name": "harness_mount_flow",
    "description": "将已保存的项目子流程（如刚用 write_flow 创建的流程）热挂载为当前 Agent 的原生工具，下一轮即可直接调用。返回值来自子流程的 control.output 节点。",
    "parameters": {
        "type": "object",
        "properties": {
            "flow_id": {"type": "string", "description": "已保存的子流程 ID（不含 .yaml 后缀）"},
            "tool_name": {"type": "string", "description": "可选工具名（仅限 [A-Za-z0-9_-]，留空自动生成 flow_<id>）"},
            "description": {"type": "string", "description": "可选工具描述（留空自动读取流程 description）"},
        },
        "required": ["flow_id"],
    },
    "source": "builtin",
}


def load_skill_doc(name: str, reg: Any, root_dir: Path, project_id: str = "") -> dict[str, str] | None:
    if project_id:
        proj_file = root_dir / "projects" / project_id / "skills" / name / "SKILL.md"
        if proj_file.is_file():
            try:
                raw = proj_file.read_text(encoding="utf-8-sig")
                return {"name": name, "source": f"project:{project_id}", "description": "", "content": raw}
            except Exception:
                pass
    found = reg.catalog.get_skill(name)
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


def _sanitize_tool_name(raw: str) -> str:
    """转换为模型提供商兼容的工具名（DeepSeek/OpenAI 仅允许 [A-Za-z0-9_-]）。"""
    s = re.sub(r"[^A-Za-z0-9_\-]", "_", str(raw or "").strip())
    return s[:64] if s else "tool"


def _progress_actual(
    value: Any,
    *,
    depth: int = 0,
    max_chars: int = 20000,
    max_items: int = 80,
) -> Any:
    """将工具/钩子实际结果转换为适合进度事件传输的结构化 JSON 值。"""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        if len(value) > max_chars:
            return value[:max_chars] + f"… [已截断，共 {len(value)} 字符]"
        return value
    if depth >= 6:
        return str(value)[:max_chars]
    if isinstance(value, dict):
        items = list(value.items())
        out: dict[str, Any] = {}
        for k, v in items[:max_items]:
            out[str(k)] = _progress_actual(
                v, depth=depth + 1, max_chars=max_chars, max_items=max_items
            )
        if len(items) > max_items:
            out["…"] = f"还有 {len(items) - max_items} 项"
        return out
    if isinstance(value, (list, tuple)):
        arr = [
            _progress_actual(v, depth=depth + 1, max_chars=max_chars, max_items=max_items)
            for v in list(value)[:max_items]
        ]
        if len(value) > max_items:
            arr.append(f"… 还有 {len(value) - max_items} 项")
        return arr
    return str(value)[:max_chars]


def _compile_partial_tool_schema(step: Any, preset_params: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """根据节点的 params_schema 与画布预填参数，拆分出：
    - locked_params: 已在画布写死的常量参数（对 LLM 隐藏且不可覆盖）
    - llm_schema: 仅包含留空字段或 {{ai}} / {{ai:说明}} 槽位的 JSON Schema
    """
    raw_schema = getattr(step, "params_schema", None)
    props_def = (raw_schema.get("properties") or {}) if isinstance(raw_schema, dict) else {}
    req_def = set(raw_schema.get("required") or []) if isinstance(raw_schema, dict) else set()

    locked: dict[str, Any] = {}
    llm_props: dict[str, Any] = {}
    llm_required: list[str] = []

    # 1. 遍历 schema 中声明的字段
    for key, spec in props_def.items():
        if not isinstance(spec, dict):
            continue
        cleaned_spec = {k: v for k, v in spec.items() if not str(k).startswith("x_")}
        has_val = key in preset_params and preset_params[key] not in (None, "")
        if has_val:
            val = preset_params[key]
            if isinstance(val, str):
                m = _AI_SLOT_RE.match(val.strip())
                if m:
                    hint = (m.group(1) or "").strip()
                    if hint:
                        cleaned_spec["description"] = hint
                    llm_props[key] = cleaned_spec
                    llm_required.append(key)
                    continue
            # 已有非空预设值 -> 锁定并隐藏
            locked[key] = val
        else:
            llm_props[key] = cleaned_spec
            if key in req_def:
                llm_required.append(key)

    # 2. 画布里额外写的非 schema 字段（如有 {{ai}} 也暴露，否则锁定）
    for key, val in preset_params.items():
        if key in props_def:
            continue
        if isinstance(val, str):
            m = _AI_SLOT_RE.match(val.strip())
            if m:
                llm_props[key] = {"type": "string", "description": (m.group(1) or key).strip()}
                llm_required.append(key)
                continue
        if val not in (None, ""):
            locked[key] = val

    schema: dict[str, Any] = {"type": "object", "properties": llm_props}
    if llm_required:
        schema["required"] = list(dict.fromkeys(llm_required))
    return locked, schema


def _infer_hook_event(node: dict[str, Any], edge_meta: dict[str, Any] | None = None) -> str:
    """解析挂在 hook 端口上的节点对应的钩子时机（委托 hooks.resolve_hook_spec）。"""
    return str(resolve_hook_spec(node, edge_meta)["event"])


class CapabilityGraphRuntime:
    """管理画布挂载的能力图：初始暴露并联入口层，运行时按串联拓扑动态解锁下游。"""

    def __init__(
        self,
        *,
        ctx: Any,
        reg: Any,
        root_dir: Path,
        project_id: str,
        hctx: dict[str, Any],
    ) -> None:
        self.ctx = ctx
        self.reg = reg
        self.root_dir = root_dir
        self.project_id = project_id
        self.hctx = hctx

        # key -> CapabilityEntry dict
        self.entries: dict[str, dict[str, Any]] = {}
        # parent_key -> list[child_key] (串联下游)
        self.children: dict[str, list[str]] = {}
        # 顶层（并联入口）keys
        self.root_keys: list[str] = []
        # 当前已激活的 LLM 工具：tool_name -> entry_key
        self.active_tool_map: dict[str, str] = {}
        self.active_tool_defs: list[dict[str, Any]] = []
        # 当前在渐进目录中可见、尚未展开的 kit / skill：open_id -> entry_key
        self.openable_map: dict[str, str] = {}
        # 钩子链：event -> list[dict]
        self.hooks: dict[str, list[dict[str, Any]]] = {
            "before_model": [],
            "before_tool": [],
            "after_tool": [],
            "finish": [],
            "task_completed": [],
        }

    def bind_from_context_and_graph(self, owner_node_id: str, graph: dict[str, Any]) -> None:
        """先恢复上游 context 继承的绑定，再叠加当前节点的顶部 `cap` / `hook` 挂载。"""
        caps = self.hctx.setdefault("capabilities", {})
        saved_bindings = list(caps.get("graph_bindings") or [])
        for b in saved_bindings:
            if isinstance(b, dict) and b.get("owner_node_id") and isinstance(b.get("graph"), dict):
                self._ingest_owner(str(b["owner_node_id"]), b["graph"], prefix=f"inh_{len(self.entries)}:")

        if owner_node_id and isinstance(graph, dict) and graph.get("nodes"):
            self._ingest_owner(owner_node_id, graph, prefix="")
            # 记录供下游节点继承
            if not any(b.get("owner_node_id") == owner_node_id for b in saved_bindings if isinstance(b, dict)):
                saved_bindings.append({"owner_node_id": owner_node_id, "graph": graph})
                caps["graph_bindings"] = saved_bindings

        # 激活全部入口节点（以及上下文中已解锁过的历史节点）
        previously_unlocked = set(caps.get("unlocked_nodes") or [])
        for rk in self.root_keys:
            self._activate_entry(rk)
        for uk in previously_unlocked:
            if uk in self.entries:
                self._activate_entry(uk)

        self._sync_to_hctx()

    def _ingest_owner(self, owner_nid: str, graph: dict[str, Any], *, prefix: str) -> None:
        nodes = graph.get("nodes") or {}
        out_edges = graph.get("out_edges") or {}
        raw_edges = graph.get("edges") or []
        owner_out = out_edges.get(owner_nid) or {}

        # 1. 顶部 `cap` 端口（并联入口）
        cap_targets = list(owner_out.get("cap") or [])
        for tid in cap_targets:
            self._register_subtree(tid, nodes, out_edges, prefix=prefix, is_root=True, visited=set())

        # 2. 顶部 `hook` 端口（链式钩子）
        hook_targets = list(owner_out.get("hook") or [])
        edge_lookup: dict[tuple[str, str], dict[str, Any]] = {}
        for e in raw_edges:
            if isinstance(e, dict):
                edge_lookup[(str(e.get("from") or ""), str(e.get("to") or ""))] = e
        for tid in hook_targets:
            nd = nodes.get(tid)
            if not isinstance(nd, dict):
                continue
            spec = resolve_hook_spec(nd, edge_lookup.get((owner_nid, tid)))
            ev = spec["event"]
            hook_item = {
                "node_id": tid,
                "action": str(nd.get("action") or ""),
                "label": str(nd.get("label") or nd.get("action") or tid),
                "params": spec["params"],
                "event": ev,
                "event_source": spec["event_source"],
                "match_tools": spec["match_tools"],
                "owner_node_id": owner_nid,
                "owner_action": str((nodes.get(owner_nid) or {}).get("action") or ""),
            }
            if not any(h["node_id"] == tid and h["event"] == ev for h in self.hooks[ev]):
                self.hooks[ev].append(hook_item)

    def _is_capability_subflow(self, plan: dict[str, Any]) -> bool:
        nodes, edges = normalize_graph(plan)
        if not nodes:
            return False
        in_deg: dict[str, int] = {str(n.get("id") or ""): 0 for n in nodes if isinstance(n, dict)}
        for e in edges:
            if isinstance(e, dict) and e.get("to") in in_deg:
                in_deg[str(e["to"])] += 1
        roots = [n for n in nodes if isinstance(n, dict) and in_deg.get(str(n.get("id") or ""), 0) == 0]
        if not roots:
            roots = [n for n in nodes if isinstance(n, dict)]
        return any(str(r.get("action") or "") in _CAP_ACTIONS for r in roots)

    def _register_subtree(
        self,
        nid: str,
        nodes: dict[str, Any],
        out_edges: dict[str, dict[str, list[str]]],
        *,
        prefix: str,
        is_root: bool,
        visited: set[str],
    ) -> list[str]:
        if nid in visited or nid not in nodes:
            return []
        visited = visited | {nid}
        nd = nodes[nid]
        if not isinstance(nd, dict):
            return []

        action = str(nd.get("action") or "").strip()
        params = copy.deepcopy(nd.get("params") or {})
        label = str(nd.get("label") or action or nid).strip()
        key = f"{prefix}{nid}"

        # 特殊处理：挂载了 control.call_flow 子流程
        if action == "control.call_flow":
            flow_id = str(params.get("flow_id") or "").strip()
            vars_map = getattr(self.ctx, "vars", {}) if isinstance(getattr(self.ctx, "vars", None), dict) else {}
            inline_flows = vars_map.get("_inline_flows") if isinstance(vars_map.get("_inline_flows"), dict) else None
            sub_plan = _load_plan(flow_id, project_id=self.project_id, root_dir=self.root_dir, inline_flows=inline_flows)
            if sub_plan is not None and self._is_capability_subflow(sub_plan):
                # 展开为渐进式能力图！
                snodes, sedges = normalize_graph(sub_plan)
                s_map = {str(n["id"]): n for n in snodes if isinstance(n, dict) and n.get("id")}
                s_out: dict[str, dict[str, list[str]]] = {}
                s_in: dict[str, int] = {k: 0 for k in s_map}
                for e in sedges:
                    if not isinstance(e, dict):
                        continue
                    fr, to, p = str(e.get("from") or ""), str(e.get("to") or ""), str(e.get("port") or "out")
                    if fr in s_map and to in s_map:
                        s_out.setdefault(fr, {}).setdefault(p, []).append(to)
                        s_in[to] = s_in.get(to, 0) + 1
                s_roots = [k for k, deg in s_in.items() if deg == 0] or (list(s_map.keys())[:1] if s_map else [])
                expanded_keys: list[str] = []
                for sr in s_roots:
                    expanded_keys.extend(
                        self._register_subtree(
                            sr, s_map, s_out, prefix=f"{key}::", is_root=is_root, visited=set()
                        )
                    )
                return expanded_keys

        entry: dict[str, Any] = {
            "key": key,
            "node_id": nid if not prefix else "",  # 仅当前画布节点触发前端高亮
            "action": action,
            "label": label,
            "params": params,
            "kind": self._classify_kind(action),
        }
        self.entries[key] = entry
        if is_root and key not in self.root_keys:
            self.root_keys.append(key)

        # 收集该节点的串联下游（out / pass / cap 出边均视为渐进下游）
        child_nids: list[str] = []
        for port_name, tgts in (out_edges.get(nid) or {}).items():
            if port_name in ("out", "pass", "cap"):
                for t in tgts:
                    if t not in child_nids:
                        child_nids.append(t)

        child_keys: list[str] = []
        for cid in child_nids:
            child_keys.extend(
                self._register_subtree(cid, nodes, out_edges, prefix=prefix, is_root=False, visited=visited)
            )
        if child_keys:
            self.children[key] = child_keys
        return [key]

    @staticmethod
    def _classify_kind(action: str) -> str:
        if action == "harness.kit":
            return "kit"
        if action == "harness.skill":
            return "skill"
        if action == "harness.mcp":
            return "mcp"
        if action == "control.call_flow":
            return "subflow_tool"
        return "node_tool"

    def _activate_entry(self, key: str) -> list[str]:
        """激活一个能力节点（进入当前可见层），返回新激活的可读描述列表。"""
        entry = self.entries.get(key)
        if not entry:
            return []
        unlocked = self.hctx["capabilities"].setdefault("unlocked_nodes", [])
        if key not in unlocked:
            unlocked.append(key)

        kind = entry["kind"]
        params = entry["params"]
        activated_names: list[str] = []

        if kind == "kit":
            kit_id = str(params.get("id") or params.get("name") or entry["label"] or key).strip()
            entry["open_id"] = kit_id
            opened = self.hctx["capabilities"].setdefault("opened_kits", [])
            if kit_id in opened:
                for ck in self.children.get(key, []):
                    activated_names.extend(self._activate_entry(ck))
            else:
                self.openable_map[kit_id] = key
                activated_names.append(f"kit:{kit_id}")
            return activated_names

        if kind == "skill":
            sname = str(params.get("name") or entry["label"]).strip()
            entry["open_id"] = sname
            progressive = bool(params.get("progressive", True))
            has_children = bool(self.children.get(key))
            loaded = self.hctx["capabilities"].setdefault("loaded_skills", [])
            if not progressive and not has_children:
                doc = load_skill_doc(sname, self.reg, self.root_dir)
                if doc:
                    append_system_block(self.hctx, f"## Skill: {sname}\n\n{doc['content'].strip()}", source=f"skill:{sname}")
                    if sname not in loaded:
                        loaded.append(sname)
                    activated_names.append(f"skill:{sname}")
            else:
                if sname in loaded:
                    for ck in self.children.get(key, []):
                        activated_names.extend(self._activate_entry(ck))
                else:
                    self.openable_map[sname] = key
                    activated_names.append(f"skill_index:{sname}")
            return activated_names

        if kind == "mcp":
            tool_name = str(params.get("tool") or "").strip()
            include_all = bool(params.get("include_all"))
            all_mcp = self.reg.catalog.list_mcp_tools()
            targets = all_mcp if include_all else [t for t in all_mcp if t.get("name") == tool_name]
            for meta in targets:
                tname = str(meta.get("name") or "").strip()
                if not tname:
                    continue
                tdef = {
                    "name": tname,
                    "description": str(meta.get("description") or ""),
                    "parameters": meta.get("inputSchema")
                    if isinstance(meta.get("inputSchema"), dict)
                    else {"type": "object", "properties": {}},
                    "source": "mcp",
                }
                self._register_active_tool(tname, tdef, key)
                activated_names.append(tname)
            return activated_names

        if kind == "subflow_tool":
            flow_id = str(params.get("flow_id") or "").strip()
            tname = _sanitize_tool_name(params.get("tool_name") or entry["label"] or f"flow.{flow_id}")
            desc = str(params.get("description") or f"调用子流程 {flow_id}").strip()
            tdef = {
                "name": tname,
                "description": desc,
                "parameters": {
                    "type": "object",
                    "properties": {
                        "prompt": {"type": "string", "description": "传给子流程的任务说明或输入"},
                        "vars": {"type": "object", "description": "附加给子流程的变量字典（可选）"},
                    },
                },
                "source": "subflow",
            }
            self._register_active_tool(tname, tdef, key)
            activated_names.append(tname)
            return activated_names

        # 普通 wirek 节点 -> Node-as-Tool（带参数预填锁定）
        action = entry["action"]
        if not self.reg.has_step(action):
            return []
        step = self.reg.get_step(action)
        locked, llm_schema = _compile_partial_tool_schema(step, params)
        entry["locked_params"] = locked
        entry["llm_schema"] = llm_schema
        # 若同 action 挂了多个不同配置的节点，按 label 区分工具名
        base_name = _sanitize_tool_name(action)
        if base_name in self.active_tool_map and self.active_tool_map[base_name] != key:
            base_name = _sanitize_tool_name(f"{action}__{entry['label']}")
        desc_base = str(getattr(step, "description", "") or getattr(step, "label", "") or action)
        desc = f"{entry['label']}: {desc_base}" if entry["label"] and entry["label"] != action else desc_base
        if self.children.get(key):
            desc += "（执行成功后将自动解锁下游工具）"
        tdef = {
            "name": base_name,
            "description": desc,
            "parameters": llm_schema,
            "source": "node",
        }
        self._register_active_tool(base_name, tdef, key)
        activated_names.append(base_name)
        return activated_names

    def _register_active_tool(self, tname: str, tdef: dict[str, Any], entry_key: str) -> None:
        self.active_tool_map[tname] = entry_key
        self.active_tool_defs = [t for t in self.active_tool_defs if t.get("name") != tname]
        self.active_tool_defs.append(tdef)

    def open_progressive(self, open_id: str) -> tuple[bool, dict[str, Any]]:
        """模型调用 `harness_open(id)`：展开 kit 或 skill 并解锁其串联下游层。"""
        oid = str(open_id or "").strip()
        key = self.openable_map.get(oid)
        if not key:
            # 允许直接按 skill 名称回退加载注册表中的 skill
            doc = load_skill_doc(oid, self.reg, self.root_dir)
            if doc:
                loaded = self.hctx["capabilities"].setdefault("loaded_skills", [])
                if oid not in loaded:
                    loaded.append(oid)
                return True, {"ok": True, "id": oid, "kind": "skill", "content": doc["content"]}
            return False, {"ok": False, "error": f"未找到可展开的能力包或 Skill: {oid}"}

        entry = self.entries[key]
        kind = entry["kind"]
        newly_unlocked: list[str] = []
        payload: dict[str, Any] = {"ok": True, "id": oid, "kind": kind}

        if kind == "skill":
            doc = load_skill_doc(oid, self.reg, self.root_dir)
            if doc:
                payload["content"] = doc["content"]
            loaded = self.hctx["capabilities"].setdefault("loaded_skills", [])
            if oid not in loaded:
                loaded.append(oid)
        elif kind == "kit":
            opened = self.hctx["capabilities"].setdefault("opened_kits", [])
            if oid not in opened:
                opened.append(oid)
            desc = str(entry["params"].get("description") or "").strip()
            if desc:
                payload["description"] = desc

        self.openable_map.pop(oid, None)
        for ck in self.children.get(key, []):
            newly_unlocked.extend(self._activate_entry(ck))

        payload["unlocked"] = newly_unlocked
        self._sync_to_hctx()
        return True, payload

    def unlock_downstream_of_tool(self, tool_name: str) -> list[str]:
        """当某个普通工具节点执行成功后，自动解锁其串联下游节点。"""
        key = self.active_tool_map.get(tool_name)
        if not key or key not in self.children:
            return []
        newly: list[str] = []
        for ck in self.children[key]:
            newly.extend(self._activate_entry(ck))
        if newly:
            self._sync_to_hctx()
        return newly

    def mount_flow_tool(
        self,
        flow_id: str,
        *,
        tool_name: str = "",
        description: str = "",
    ) -> tuple[bool, dict[str, Any]]:
        """运行时将指定子流程热挂载为当前 Agent 的原生 subflow_tool。"""
        from wirek.workspace.flow_store import load_flow

        fid = str(flow_id or "").strip()
        if not fid:
            return False, {"ok": False, "error": "flow_id 不能为空"}
        try:
            flow_obj = load_flow(fid, project_id=self.project_id or "default", root_dir=self.root_dir)
        except Exception as exc:
            return False, {"ok": False, "error": f"加载子流程 {fid!r} 失败: {exc}"}

        raw_name = str(tool_name or "").strip() or f"flow_{fid}"
        tname = re.sub(r"[^A-Za-z0-9_]+", "_", raw_name).strip("_") or "flow_tool"
        desc = str(description or flow_obj.get("description") or flow_obj.get("name") or f"调用子流程 {fid}").strip()
        entry_key = f"dynamic_flow::{tname}"
        tool_def: dict[str, Any] = {
            "name": tname,
            "description": desc,
            "parameters": {
                "type": "object",
                "properties": {
                    "vars": {"type": "object", "description": "传入子流程的变量键值对（可选）"},
                },
            },
            "source": f"dynamic_flow:{fid}",
        }
        self.entries[entry_key] = {
            "key": entry_key,
            "kind": "subflow_tool",
            "node_id": f"dyn_{tname}",
            "action": "control.call_flow",
            "label": str(flow_obj.get("name") or fid),
            "params": {"flow_id": fid},
            "tool_name": tname,
            "tool_def": tool_def,
        }
        self.active_tool_map[tname] = entry_key
        self.active_tool_defs = [d for d in self.active_tool_defs if d.get("name") != tname]
        self.active_tool_defs.append(tool_def)
        self._sync_to_hctx()
        return True, {"ok": True, "flow_id": fid, "tool_name": tname, "description": desc, "unlocked": [tname]}

    def get_effective_tools(self) -> list[dict[str, Any]]:
        tools = list(self.active_tool_defs)
        if self.openable_map:
            tools.append(OPEN_TOOL_DEF)
        if self.hctx.get("artifacts"):
            tools.append(READ_ARTIFACT_TOOL_DEF)
            tools.append(SEARCH_ARTIFACT_TOOL_DEF)
        if (
            "write_flow" in self.active_tool_map
            or "run_flow" in self.active_tool_map
            or self.hctx.get("capabilities", {}).get("dynamic_mount_enabled")
        ):
            tools.append(MOUNT_FLOW_TOOL_DEF)
        return tools

    def build_directory_prompt(self) -> str:
        """构建当前可渐进展开的精简索引目录（只占极少 Token）。"""
        if not self.openable_map:
            return ""
        lines = ["## 可按需展开的能力包与 Skills（调用 `harness_open(id=...)` 展开）"]
        for oid, key in self.openable_map.items():
            entry = self.entries[key]
            if entry["kind"] == "kit":
                desc = str(entry["params"].get("description") or "点击展开查看工具与规范").strip()
                lines.append(f"- kit `{oid}`: {desc}")
            else:
                doc = load_skill_doc(oid, self.reg, self.root_dir)
                desc = (doc.get("description") if doc else "") or str(entry["params"].get("description") or "领域规范文档")
                lines.append(f"- skill `{oid}`: {desc}")
        return "\n".join(lines)

    def _sync_to_hctx(self) -> None:
        self.hctx["capabilities"]["active_tools"] = self.get_effective_tools()
        self.hctx["capabilities"]["hooks"] = {k: list(v) for k, v in self.hooks.items()}

    def execute_tool(
        self,
        tname: str,
        targs: dict[str, Any],
        *,
        allowed: set[str] | None = None,
        blocked: set[str] | None = None,
    ) -> tuple[bool, Any, list[str]]:
        """执行工具（内置 / MCP / Node-as-Tool / SubFlow-Tool），触发画布节点实时高亮与串联解锁。"""
        if (blocked and tname in blocked) or (allowed and tname not in allowed):
            return False, {"ok": False, "error": f"工具 `{tname}` 被安全策略拒绝执行"}, []

        if tname == "harness_open":
            ok, obj = self.open_progressive(str(targs.get("id") or targs.get("name") or ""))
            return ok, obj, obj.get("unlocked", []) if isinstance(obj, dict) else []

        if tname == "harness_read_artifact":
            return self._exec_read_artifact(targs)

        if tname == "harness_search_artifact":
            return self._exec_search_artifact(targs)

        if tname == "harness_mount_flow":
            ok, obj = self.mount_flow_tool(
                str(targs.get("flow_id") or ""),
                tool_name=str(targs.get("tool_name") or ""),
                description=str(targs.get("description") or ""),
            )
            return ok, obj, obj.get("unlocked", []) if isinstance(obj, dict) else []

        entry_key = self.active_tool_map.get(tname)
        if not entry_key or entry_key not in self.entries:
            # 检查是否直接是已注册 MCP 工具
            mcp_meta = self.reg.catalog.get_mcp_tool(tname)
            if mcp_meta and callable(mcp_meta.get("handler")):
                try:
                    res_obj = mcp_meta["handler"](
                        targs, {"root_dir": str(self.root_dir), "project_id": self.project_id, "registry": self.reg}
                    )
                    return True, res_obj, []
                except Exception as exc:
                    return False, {"ok": False, "error": f"MCP 工具 `{tname}` 执行异常: {exc}"}, []
            return False, {"ok": False, "error": f"工具 `{tname}` 未挂载或尚未解锁"}, []

        entry = self.entries[entry_key]
        kind = entry["kind"]
        node_id = entry.get("node_id") or ""
        label = entry.get("label") or tname
        action = entry.get("action") or tname

        self._emit_node_progress(node_id, "start", action=action, label=label)
        t0 = time.perf_counter()
        ok_flag = False
        result_obj: Any = None
        try:
            if kind == "mcp":
                mcp_meta = self.reg.catalog.get_mcp_tool(tname)
                if not mcp_meta or not callable(mcp_meta.get("handler")):
                    result_obj = {"ok": False, "error": f"未找到 MCP 工具 `{tname}`"}
                else:
                    result_obj = mcp_meta["handler"](
                        targs, {"root_dir": str(self.root_dir), "project_id": self.project_id, "registry": self.reg}
                    )
                    ok_flag = True
            elif kind == "subflow_tool":
                flow_id = str(entry["params"].get("flow_id") or "").strip()
                extra_v: dict[str, Any] = {}
                if isinstance(targs.get("vars"), dict):
                    extra_v.update(targs["vars"])
                if targs.get("prompt") is not None:
                    extra_v["prompt"] = str(targs["prompt"])
                fres = run_flow_by_id(
                    flow_id,
                    ctx=self.ctx,
                    root_dir=self.root_dir,
                    project_id=self.project_id,
                    registry=self.reg,
                    extra_vars=extra_v,
                )
                ok_flag = bool(fres.get("ok"))
                result_obj = fres.get("last_agent_actual") or fres.get("last_actual") or {"ok": ok_flag, "error": fres.get("error", "")}
            else:
                # Node-as-Tool：合并锁定参数 + LLM 参数，并做 Schema 校验（报错返给模型自愈）
                locked = entry.get("locked_params") or {}
                merged = dict(targs or {})
                # 锁定参数优先级更高，防止 LLM 覆盖鉴权/路径等预设值
                merged.update(locked)
                if hasattr(self.ctx, "interpolate"):
                    try:
                        merged = self.ctx.interpolate(merged)
                    except Exception:
                        pass
                step = self.reg.get_step(action)
                val_err = validate_params(step.params_schema, merged)
                if val_err:
                    ok_flag = False
                    result_obj = {"ok": False, "error": f"参数校验失败（请修正参数后重试）: {val_err}"}
                else:
                    if hasattr(self.ctx, "call") and getattr(self.ctx, "registry", None) is not None:
                        sres = self.ctx.call(action, merged)
                    else:
                        sres = step.execute(self.ctx, merged)
                    ok_flag = bool(sres.ok)
                    if ok_flag:
                        result_obj = sres.actual if sres.actual is not None else {"ok": True}
                    else:
                        result_obj = {"ok": False, "error": sres.error or f"节点 `{action}` 执行失败", "actual": sres.actual}
        except Exception as exc:
            ok_flag = False
            result_obj = {"ok": False, "error": f"工具 `{tname}` 执行异常: {exc}"}
        finally:
            dur_ms = round((time.perf_counter() - t0) * 1000, 2)
            self._emit_node_progress(
                node_id,
                "end",
                action=action,
                label=label,
                ok=ok_flag,
                duration_ms=dur_ms,
                actual=result_obj,
            )

        unlocked = self.unlock_downstream_of_tool(tname) if ok_flag else []
        return ok_flag, result_obj, unlocked

    def has_matching_tool_hooks(self, tool_names: list[str], *, event: str | None = None) -> bool:
        """检查给定工具列表中是否存在至少一个命中 before_tool/after_tool 钩子的工具。"""
        return _has_matching_tool_hooks(self.hooks, tool_names, event=event)

    def run_hooks(self, event: str, extra_vars: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
        """顺序执行挂在 `hook` 端口下对应事件的所有钩子节点/子流程（工具钩子按 match_tools 选择性触发）。"""
        return execute_hook_chain(
            self.hooks.get(event) or [],
            event,
            extra_vars,
            ctx=self.ctx,
            reg=self.reg,
            root_dir=self.root_dir,
            project_id=self.project_id,
            emit_progress=self._emit_node_progress,
        )

    def _exec_search_artifact(self, targs: dict[str, Any]) -> tuple[bool, Any, list[str]]:
        art_id = str(targs.get("artifact_id") or "").strip()
        pattern = str(targs.get("pattern") or "")
        if not pattern:
            return False, {"ok": False, "error": "pattern 不能为空"}, []
        meta = (self.hctx.get("artifacts") or {}).get(art_id)
        if not isinstance(meta, dict) or not meta.get("path"):
            return False, {"ok": False, "error": f"未找到 Artifact: {art_id}"}, []
        fp = Path(str(meta["path"]))
        if not fp.is_file():
            return False, {"ok": False, "error": f"Artifact 文件不存在: {art_id}"}, []

        use_regex = bool(targs.get("regex", False))
        ctx_lines = max(0, min(5, int(targs.get("context_lines") if targs.get("context_lines") is not None else 1)))
        max_matches = max(1, min(50, int(targs.get("max_matches") or 20)))

        try:
            compiled = re.compile(pattern, re.IGNORECASE) if use_regex else None
        except re.error as exc:
            return False, {"ok": False, "error": f"正则表达式非法: {exc}"}, []

        lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        needle = pattern.lower()
        matches: list[dict[str, Any]] = []
        total_hits = 0
        for idx, line in enumerate(lines):
            hit = bool(compiled.search(line)) if compiled is not None else (needle in line.lower())
            if not hit:
                continue
            total_hits += 1
            if len(matches) < max_matches:
                lo = max(0, idx - ctx_lines)
                hi = min(len(lines), idx + ctx_lines + 1)
                snippet = "\n".join(
                    f"{j + 1}: {lines[j][:240] + ('...' if len(lines[j]) > 240 else '')}"
                    for j in range(lo, hi)
                )
                matches.append({"line": idx + 1, "snippet": snippet})

        return True, {
            "ok": True,
            "artifact_id": art_id,
            "pattern": pattern,
            "total_lines": len(lines),
            "total_matches": total_hits,
            "returned": len(matches),
            "truncated": total_hits > len(matches),
            "matches": matches,
        }, []

    def _exec_read_artifact(self, targs: dict[str, Any]) -> tuple[bool, Any, list[str]]:
        art_id = str(targs.get("artifact_id") or "").strip()
        meta = (self.hctx.get("artifacts") or {}).get(art_id)
        if not isinstance(meta, dict) or not meta.get("path"):
            return False, {"ok": False, "error": f"未找到 Artifact: {art_id}"}, []
        fp = Path(str(meta["path"]))
        if not fp.is_file():
            return False, {"ok": False, "error": f"Artifact 文件不存在: {art_id}"}, []
        start = max(1, int(targs.get("start_line") or 1))
        end = max(start, int(targs.get("end_line") or (start + 119)))
        max_chars = max(500, min(16000, int(targs.get("max_chars") or 8000)))
        lines = fp.read_text(encoding="utf-8", errors="replace").splitlines()
        sliced = lines[start - 1 : end]
        text = "\n".join(sliced)
        truncated = False
        next_start_line: int | None = None
        if len(text) > max_chars:
            text = text[:max_chars]
            truncated = True
            consumed = text.count("\n") + 1
            actual_end = min(len(lines), start + consumed - 1)
            if actual_end < len(lines):
                next_start_line = actual_end + 1
        else:
            actual_end = min(end, len(lines))
            if actual_end < len(lines):
                next_start_line = actual_end + 1
        res: dict[str, Any] = {
            "ok": True,
            "artifact_id": art_id,
            "start_line": start,
            "end_line": actual_end,
            "total_lines": len(lines),
            "truncated": truncated,
            "content": text,
        }
        if next_start_line is not None:
            res["next_start_line"] = next_start_line
        return True, res, []

    def _emit_node_progress(
        self,
        node_id: str,
        phase: str,
        *,
        action: str,
        label: str,
        ok: bool = True,
        duration_ms: float = 0.0,
        actual: Any = "",
    ) -> None:
        if not node_id:
            return
        on_progress = getattr(self.ctx, "on_progress", None)
        if not callable(on_progress):
            return
        try:
            ev: dict[str, Any] = {
                "phase": phase,
                "node_id": node_id,
                "action": action,
                "label": label,
            }
            if phase == "end":
                ev["ok"] = ok
                ev["duration_ms"] = duration_ms
                # 保留结构化对象供前端按树/表格渲染，避免 str(dict) 产生 Python repr 文本
                ev["actual"] = _progress_actual(actual)
            on_progress(ev)
        except Exception:
            pass
