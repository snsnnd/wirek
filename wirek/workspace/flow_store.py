# -*- coding: utf-8 -*-
"""
项目级流程库（projects/<project_id>/flows/*.yaml）— 直接存储 GenericEngine 原生 Plan/Graph 格式。
零硬件依赖、零旧版兼容层。
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from ..core import default_root_dir, normalize_graph
from .projects import project_subdir

ROOT_DIR = default_root_dir()

# 内置由引擎直接解释执行的控制节点元数据
BUILTIN_NODE_SPECS: list[dict[str, Any]] = [
    {
        "action": "control.loop",
        "group": "控制与断言",
        "label": "循环",
        "description": "图级循环节点（body 循环体 / done 完成后）",
        "color": "#7c3aed",
        "lane": "control",
        "ports": ["body", "done"],
        "required_resource": None,
        "params_schema": {
            "type": "object",
            "properties": {
                "count": {"type": "integer", "title": "循环次数", "default": 3},
                "var": {"type": "string", "title": "循环变量名", "default": "i"},
            },
            "required": ["count"],
        },
    },
    {
        "action": "control.call_flow",
        "group": "控制与断言",
        "label": "调用子流程",
        "description": "复用已有子流程（支持 flow_id 或内联 subflows）",
        "color": "#6366f1",
        "lane": "control",
        "ports": ["pass", "fail"],
        "required_resource": None,
        "params_schema": {
            "type": "object",
            "properties": {
                "flow_id": {"type": "string", "title": "子流程 ID"},
                "env": {"type": "string", "title": "运行环境（留空继承父流程）", "default": ""},
                "isolate_vars": {"type": "boolean", "title": "隔离子流程变量", "default": False},
            },
            "required": ["flow_id"],
        },
    },
    {
        "action": "control.for_each",
        "group": "控制与断言",
        "label": "遍历集合",
        "description": "遍历列表或 JSON 数组（body 循环体 / done 完成后）",
        "color": "#7c3aed",
        "lane": "control",
        "ports": ["body", "done"],
        "required_resource": None,
        "params_schema": {
            "type": "object",
            "properties": {
                "items": {"title": "列表或 {{var}}"},
                "var": {"type": "string", "title": "当前项变量名", "default": "item"},
                "index_var": {"type": "string", "title": "索引变量名(1起)", "default": "index"},
                "max_items": {"type": "integer", "title": "最大遍历数", "default": 200},
            },
            "required": ["items"],
        },
    },
    {
        "action": "control.while",
        "group": "控制与断言",
        "label": "条件循环",
        "description": "当安全表达式为真时重复执行（支持轮询等待，带上限保护）",
        "color": "#6d28d9",
        "lane": "control",
        "ports": ["body", "done"],
        "required_resource": None,
        "params_schema": {
            "type": "object",
            "properties": {
                "condition": {"type": "string", "title": "条件表达式（如 count < 5）"},
                "max_iters": {"type": "integer", "title": "最大次数", "default": 50},
                "var": {"type": "string", "title": "轮次变量名", "default": "i"},
                "interval_ms": {"type": "integer", "title": "轮询间隔(ms)", "default": 0},
            },
            "required": ["condition"],
        },
    },
]

PORT_LABELS: dict[str, str] = {
    "out": "",
    "body": "循环体",
    "done": "完成后",
    "true": "满足",
    "false": "不满足",
    "pass": "通过",
    "fail": "失败",
}


def _safe_segment(seg: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fa5]+", "_", seg.strip()).strip("_")
    if not cleaned or cleaned in (".", ".."):
        raise ValueError(f"非法路径段: {seg!r}")
    return cleaned


def _safe_id(s: str) -> str:
    raw = str(s or "").strip().replace("\\", "/").strip("/")
    if not raw:
        return "flow"
    if raw.lower().endswith((".yaml", ".yml")):
        raw = raw.rsplit(".", 1)[0]
    parts = [p for p in raw.split("/") if p]
    if not parts:
        return "flow"
    return "/".join(_safe_segment(p) for p in parts)


def flows_dir(project_id: str, root_dir: Path | None = None) -> Path:
    return project_subdir(Path(root_dir) if root_dir is not None else ROOT_DIR, project_id, "flows")


def runs_dir(project_id: str) -> Path:
    return project_subdir(ROOT_DIR, project_id, "runs")


def _flow_path(fid: str, project_id: str, root_dir: Path | None = None) -> Path:
    fd = flows_dir(project_id, root_dir=root_dir).resolve()
    safe = _safe_id(fid)
    p = (fd / f"{safe}.yaml").resolve()
    if fd not in p.parents:
        raise ValueError(f"非法流程 ID: {fid!r}")
    return p

NODE_LAYOUT_FIELDS: tuple[str, ...] = ("x", "y", "flip_x", "flip_y")
FLOW_LAYOUT_FIELDS: tuple[str, ...] = ("viewport",)


def _is_layout_file(p: Path) -> bool:
    low = p.name.lower()
    return low.endswith(".layout.yaml") or low.endswith(".layout.yml")


def _iter_flow_yaml_files(fd: Path) -> list[Path]:
    if not fd.is_dir():
        return []
    out: list[Path] = []
    for p in sorted(fd.rglob("*.yaml")):
        if not p.is_file() or _is_layout_file(p):
            continue
        if any(part.startswith(".") for part in p.relative_to(fd).parts):
            continue
        out.append(p)
    return out


LAYOUTS_DIRNAME = ".layouts"


def _layouts_root(project_id: str, root_dir: Path | None = None) -> Path:
    return (flows_dir(project_id, root_dir=root_dir).resolve() / LAYOUTS_DIRNAME).resolve()


def _layout_path(fid: str, project_id: str, root_dir: Path | None = None) -> Path:
    ld = _layouts_root(project_id, root_dir=root_dir)
    safe = _safe_id(fid)
    p = (ld / f"{safe}.layout.yaml").resolve()
    if ld not in p.parents:
        raise ValueError(f"非法流程 ID: {fid!r}")
    return p


def load_flow_layout(fid: str, project_id: str = "hub", root_dir: Path | None = None) -> dict[str, Any]:
    lp = _layout_path(fid, project_id, root_dir=root_dir)
    if not lp.is_file():
        return {}
    try:
        raw = yaml.safe_load(lp.read_text(encoding="utf-8-sig")) or {}
        return raw if isinstance(raw, dict) else {}
    except Exception:
        return {}


def save_flow_layout(fid: str, layout: dict[str, Any], project_id: str = "hub", root_dir: Path | None = None) -> None:
    lp = _layout_path(fid, project_id, root_dir=root_dir)
    nodes_map = layout.get("nodes") if isinstance(layout.get("nodes"), dict) else {}
    extra = {k: layout[k] for k in FLOW_LAYOUT_FIELDS if k in layout and layout[k] is not None}
    if not nodes_map and not extra:
        if lp.is_file():
            lp.unlink()
        return
    doc: dict[str, Any] = {"schema_version": 1, "nodes": nodes_map, **extra}
    lp.parent.mkdir(parents=True, exist_ok=True)
    lp.write_text(yaml.safe_dump(doc, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _extract_layout_from_payload(payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], bool]:
    """剥离节点与顶层的纯 UI 布局字段，返回 (纯逻辑 payload, 布局字典, 是否包含显式节点布局)。"""
    logic = dict(payload)
    layout_nodes: dict[str, dict[str, Any]] = {}
    has_explicit_node_layout = False

    raw_nodes = logic.get("nodes")
    if isinstance(raw_nodes, list):
        clean_nodes: list[Any] = []
        for nd in raw_nodes:
            if not isinstance(nd, dict):
                clean_nodes.append(nd)
                continue
            nd_clean = dict(nd)
            nid = str(nd_clean.get("id") or "").strip()
            nd_layout: dict[str, Any] = {}
            for k in NODE_LAYOUT_FIELDS:
                if k in nd_clean:
                    v = nd_clean.pop(k)
                    if v is not None:
                        nd_layout[k] = v
            if nid and nd_layout:
                layout_nodes[nid] = nd_layout
                has_explicit_node_layout = True
            clean_nodes.append(nd_clean)
        logic["nodes"] = clean_nodes

    layout_extra: dict[str, Any] = {}
    for k in FLOW_LAYOUT_FIELDS:
        if k in logic:
            v = logic.pop(k)
            if v is not None:
                layout_extra[k] = v

    layout_doc: dict[str, Any] = {"nodes": layout_nodes, **layout_extra}
    return logic, layout_doc, has_explicit_node_layout


def _merge_layout_into_flow(flow_doc: dict[str, Any], layout: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(layout, dict) or not layout:
        return flow_doc
    nodes_map = layout.get("nodes") if isinstance(layout.get("nodes"), dict) else {}
    nodes = flow_doc.get("nodes")
    if isinstance(nodes, list) and nodes_map:
        for nd in nodes:
            if not isinstance(nd, dict):
                continue
            nid = str(nd.get("id") or "").strip()
            nd_layout = nodes_map.get(nid)
            if isinstance(nd_layout, dict):
                for k in NODE_LAYOUT_FIELDS:
                    if k in nd_layout and nd_layout[k] is not None:
                        nd[k] = nd_layout[k]
    for k in FLOW_LAYOUT_FIELDS:
        if k in layout and layout[k] is not None:
            flow_doc[k] = layout[k]
    return flow_doc


def create_flow_folder(folder_path: str, project_id: str = "hub") -> dict[str, Any]:
    fd = flows_dir(project_id).resolve()
    fd.mkdir(parents=True, exist_ok=True)
    safe = _safe_id(folder_path)
    target = (fd / safe).resolve()
    if fd not in target.parents:
        raise ValueError(f"非法文件夹路径: {folder_path!r}")
    target.mkdir(parents=True, exist_ok=True)
    return {"ok": True, "path": safe}


def delete_flow_folder(folder_path: str, project_id: str = "hub", root_dir: Path | None = None) -> dict[str, Any]:
    """递归删除流程文件夹及其中的全部流程文件。"""
    fd = flows_dir(project_id, root_dir=root_dir).resolve()
    safe = _safe_id(folder_path)
    target = (fd / safe).resolve()
    if fd not in target.parents:
        raise ValueError(f"非法文件夹路径: {folder_path!r}")
    if not target.is_dir():
        raise FileNotFoundError(f"流程文件夹不存在: {safe}")
    shutil.rmtree(target)
    layout_target = (_layouts_root(project_id, root_dir=root_dir) / safe).resolve()
    if _layouts_root(project_id, root_dir=root_dir) in layout_target.parents and layout_target.is_dir():
        shutil.rmtree(layout_target, ignore_errors=True)
    return {"ok": True, "path": safe}


def propagate_flow_references(
    project_id: str,
    old_id: str,
    new_id: str,
    old_name: str,
    new_name: str,
    *,
    root_dir: Path | None = None,
) -> int:
    """同步更新其他流程中 control.call_flow 节点对该流程的引用与自动标签。"""
    fd = flows_dir(project_id, root_dir=root_dir)
    if not fd.is_dir():
        return 0
    old_name_s = str(old_name or "").strip()
    new_name_s = str(new_name or "").strip()
    changed_files = 0
    skip_ids = {str(new_id or ""), str(old_id or "")}
    for p in _iter_flow_yaml_files(fd):
        if not p.is_file():
            continue
        fid = p.relative_to(fd).with_suffix("").as_posix()
        if fid in skip_ids:
            continue
        try:
            data = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        nodes = data.get("nodes")
        if not isinstance(nodes, list):
            continue
        changed = False
        for node in nodes:
            if not isinstance(node, dict):
                continue
            if str(node.get("action") or "") != "control.call_flow":
                continue
            params = node.get("params")
            if not isinstance(params, dict):
                continue
            cur = str(params.get("flow_id") or "")
            label = str(node.get("label") or "")
            matched = False
            if old_id and new_id and old_id != new_id and cur == old_id:
                params["flow_id"] = new_id
                changed = True
                matched = True
            elif old_id and cur == old_id:
                matched = True
            if matched:
                if old_name_s and new_name_s and old_name_s != new_name_s and label in (old_name_s, old_id, ""):
                    node["label"] = new_name_s
                    if str(node.get("label") or "") != label:
                        changed = True
                elif old_id != new_id and label in (old_id, old_name_s):
                    target_label = new_name_s or new_id
                    if label != target_label:
                        node["label"] = target_label
                        changed = True
        if changed:
            data["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            p.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
            changed_files += 1
    return changed_files


DEFAULT_CATEGORY_ORDER: tuple[str, ...] = ()


def load_project_category_config(project_id: str) -> tuple[list[str], list[dict[str, Any]]]:
    """从项目 project.yaml 读取分类顺序与可选自动归类规则（核心代码零业务关键词硬编码）。"""
    try:
        meta_path = flows_dir(project_id).parent / "project.yaml"
        if not meta_path.is_file():
            return [], []
        meta = yaml.safe_load(meta_path.read_text(encoding="utf-8-sig")) or {}
        cat_order = [str(x).strip() for x in (meta.get("category_order") or []) if str(x).strip()]
        raw_rules = meta.get("category_rules") or []
        rules = [r for r in raw_rules if isinstance(r, dict) and str(r.get("category") or "").strip()]
        return cat_order, rules
    except Exception:
        return [], []



def infer_category(
    d: dict[str, Any],
    fid: str = "",
    name: str = "",
    tags: list[str] | None = None,
    rules: list[dict[str, Any]] | None = None,
) -> str:
    explicit = str(d.get("category") or "").strip()
    if explicit:
        return explicit
    if not rules:
        return "其他"
    tag_list = [str(t) for t in (tags or d.get("tags") or []) if t]
    hay = f"{fid} {name} {' '.join(tag_list)}".lower()
    for rule in rules:
        cat = str(rule.get("category") or "").strip()
        if not cat:
            continue
        rx = str(rule.get("regex") or "").strip()
        if rx and re.search(rx, hay, re.I):
            return cat
        kws = [str(k).strip().lower() for k in (rule.get("keywords") or []) if str(k).strip()]
        if kws and any(k in hay for k in kws):
            return cat
    return "其他"



def _natural_sort_key(text: str) -> list[Any]:
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", str(text or ""))]


def _parse_order(val: Any) -> int | None:
    if val is None or val == "" or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def list_flows(q: str = "", project_id: str = "hub", root_dir: Path | None = None) -> list[dict[str, Any]]:
    fd = flows_dir(project_id, root_dir=root_dir)
    if not fd.is_dir():
        return []
    ql = q.strip().lower()
    cat_order, cat_rules = load_project_category_config(project_id)
    cat_rank = {c: i for i, c in enumerate(cat_order)}

    out: list[dict[str, Any]] = []
    for p in _iter_flow_yaml_files(fd):
        if not p.is_file():
            continue
        try:
            d = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
        except Exception:
            continue
        rel_no_ext = p.relative_to(fd).with_suffix("").as_posix()
        fid = rel_no_ext
        folder = p.relative_to(fd).parent.as_posix()
        if folder == ".":
            folder = ""
        raw_name = str(d.get("name") or fid)
        name = fid
        desc = str(d.get("description") or "")
        tags = [str(t) for t in (d.get("tags") or []) if t]
        category = infer_category(d, fid, raw_name, tags, rules=cat_rules)
        if ql and ql not in f"{fid} {name} {desc} {category} {' '.join(tags)}".lower():
            continue
        nodes = d.get("nodes") or []
        steps = d.get("steps") or []
        edges = d.get("edges") or []
        node_count = len(nodes) if nodes else len(steps)
        edge_count = len(edges) if nodes else max(0, len(steps) - 1)
        has_branch = any(e.get("port") not in ("", "out", None) for e in edges)
        is_destructive = any(str(t).lower() in ("destructive", "danger") for t in tags) or category == "破坏性隔离"
        out.append({
            "id": fid,
            "folder": folder,
            "project_id": project_id,
            "name": name,
            "description": desc,
            "category": category,
            "order": _parse_order(d.get("order")),
            "tags": tags,
            "destructive": is_destructive,
            "node_count": node_count,
            "edge_count": edge_count,
            "has_branch": has_branch,
            "updated_at": d.get("updated_at") or datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        })
    out.sort(key=lambda it: (
        cat_rank.get(it["category"], len(cat_order)),
        it["category"],
        it["order"] if it["order"] is not None else 999999,
        _natural_sort_key(it["name"]),
        _natural_sort_key(it["id"]),
    ))
    return out


def load_flow(fid: str, project_id: str = "hub", root_dir: Path | None = None) -> dict[str, Any]:
    p = _flow_path(fid, project_id, root_dir=root_dir)
    if not p.is_file():
        raise FileNotFoundError(f"项目 {project_id} 中找不到流程: {fid}")
    d = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
    d.setdefault("id", fid)
    d["project_id"] = project_id
    # 流程名称统一等同于文件名 / 流程 ID（避免显示名称与文件名不一致）
    d["name"] = fid
    d.setdefault("description", "")
    d.setdefault("mode", "once")
    d.setdefault("resources", {})
    was_linear = not d.get("nodes") and bool(d.get("steps"))
    nodes, edges = normalize_graph(d)
    d["nodes"] = nodes
    d["edges"] = edges
    d.pop("steps", None)
    if was_linear:
        d["_linear"] = True
    layout = load_flow_layout(fid, project_id=project_id, root_dir=root_dir)
    _merge_layout_into_flow(d, layout)
    return d


def _next_flow_order(project_id: str, root_dir: Path | None = None) -> int:
    fd = flows_dir(project_id, root_dir=root_dir)
    if not fd.is_dir():
        return 1
    files = _iter_flow_yaml_files(fd)
    explicit_orders: list[int] = []
    for p in files:
        try:
            d = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
            ord_v = _parse_order(d.get("order"))
            if ord_v is not None:
                explicit_orders.append(ord_v)
        except Exception:
            continue
    return max(explicit_orders, default=len(files)) + 1


def save_flow(data: dict[str, Any], project_id: str = "hub", root_dir: Path | None = None) -> dict[str, Any]:
    fd = flows_dir(project_id, root_dir=root_dir)
    fd.mkdir(parents=True, exist_ok=True)
    fid = _safe_id(str(data.get("id") or data.get("name") or "flow"))
    fpath = _flow_path(fid, project_id, root_dir=root_dir)
    existed = fpath.is_file()
    old_order: int | None = None
    if existed:
        try:
            old_data = yaml.safe_load(fpath.read_text(encoding="utf-8-sig")) or {}
            old_order = _parse_order(old_data.get("order"))
        except Exception:
            old_order = None

    payload = dict(data)
    payload.pop("_linear", None)
    payload["id"] = fid
    payload["project_id"] = project_id
    payload["name"] = fid
    payload.setdefault("mode", "once")
    payload.setdefault("resources", {})
    payload.setdefault("nodes", [])
    payload.setdefault("edges", [])
    if payload.get("nodes"):
        payload.pop("steps", None)

    req_order = _parse_order(payload.get("order"))
    if req_order is not None:
        payload["order"] = req_order
    elif not existed:
        payload["order"] = _next_flow_order(project_id, root_dir=root_dir)
    elif old_order is not None:
        payload["order"] = old_order
    else:
        payload.pop("order", None)

    payload["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    logic_payload, extracted_layout, has_explicit_node_layout = _extract_layout_from_payload(payload)

    # 若本次保存未携带任何节点坐标（例如 MCP write_flow 或 CLI 纯逻辑修改），保留已有 .layout.yaml 中仍存在节点的排版
    existing_layout = load_flow_layout(fid, project_id=project_id, root_dir=root_dir)
    if has_explicit_node_layout:
        effective_layout = extracted_layout
        if "viewport" not in effective_layout and existing_layout.get("viewport") is not None:
            effective_layout["viewport"] = existing_layout["viewport"]
    else:
        live_ids = {
            str(n.get("id") or "").strip()
            for n in (logic_payload.get("nodes") or [])
            if isinstance(n, dict) and str(n.get("id") or "").strip()
        }
        prev_nodes = existing_layout.get("nodes") if isinstance(existing_layout.get("nodes"), dict) else {}
        kept_nodes = {nid: pos for nid, pos in prev_nodes.items() if nid in live_ids}
        effective_layout = {"nodes": kept_nodes}
        vp = extracted_layout.get("viewport", existing_layout.get("viewport"))
        if vp is not None:
            effective_layout["viewport"] = vp

    fpath.parent.mkdir(parents=True, exist_ok=True)
    fpath.write_text(
        yaml.safe_dump(logic_payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    save_flow_layout(fid, effective_layout, project_id=project_id, root_dir=root_dir)

    returned = dict(logic_payload)
    returned["nodes"] = [dict(n) if isinstance(n, dict) else n for n in (logic_payload.get("nodes") or [])]
    return _merge_layout_into_flow(returned, effective_layout)


def delete_flow(fid: str, project_id: str = "hub") -> bool:
    p = _flow_path(fid, project_id)
    if not p.is_file():
        return False
    deleted_order: int | None = None
    try:
        old_data = yaml.safe_load(p.read_text(encoding="utf-8-sig")) or {}
        deleted_order = _parse_order(old_data.get("order"))
    except Exception:
        deleted_order = None
    p.unlink()
    lp = _layout_path(fid, project_id)
    if lp.is_file():
        lp.unlink()
    if deleted_order is not None:
        fd = flows_dir(project_id)
        for other in _iter_flow_yaml_files(fd):
            try:
                od = yaml.safe_load(other.read_text(encoding="utf-8-sig")) or {}
                cur_ord = _parse_order(od.get("order"))
                if cur_ord is not None and cur_ord > deleted_order:
                    od["order"] = cur_ord - 1
                    other.write_text(
                        yaml.safe_dump(od, allow_unicode=True, sort_keys=False),
                        encoding="utf-8",
                    )
            except Exception:
                continue
    return True


def list_flow_reports(project_id: str = "hub") -> list[dict[str, Any]]:
    rd = runs_dir(project_id)
    if not rd.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for d in sorted(rd.iterdir(), reverse=True):
        if not d.is_dir() or not (d / "manifest.json").is_file():
            continue
        if (d / "results.json").is_file():
            continue
        try:
            m = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
            s = json.loads((d / "summary.json").read_text(encoding="utf-8")) if (d / "summary.json").is_file() else {}
            out.append({
                "run_id": d.name,
                "flow_id": m.get("plan_id", ""),
                "flow_name": m.get("plan_name", d.name),
                "mode": m.get("mode", "once"),
                "finished_at": m.get("started_at", ""),
                "summary": s,
                "has_report": (d / "report.html").is_file(),
            })
        except Exception:
            continue
    return out


def load_flow_report(run_id: str, project_id: str = "hub") -> dict[str, Any] | None:
    rd = runs_dir(project_id)
    d = (rd / run_id).resolve()
    if not d.is_dir() or d.parent != rd.resolve():
        return None
    mp = d / "manifest.json"
    if not mp.is_file():
        return None
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    summary = json.loads((d / "summary.json").read_text(encoding="utf-8")) if (d / "summary.json").is_file() else {}
    diff = json.loads((d / "config_diff.json").read_text(encoding="utf-8")) if (d / "config_diff.json").is_file() else []
    steps: list[dict[str, Any]] = []
    sp = d / "steps.jsonl"
    if sp.is_file():
        for line in sp.read_text(encoding="utf-8").splitlines():
            if line.strip():
                steps.append(json.loads(line))
    return {
        "run_id": run_id,
        "manifest": manifest,
        "summary": summary,
        "config_diff": diff,
        "steps": steps,
        "has_report": (d / "report.html").is_file(),
    }


def delete_flow_report(run_id: str, project_id: str = "hub") -> bool:
    rd = runs_dir(project_id)
    d = (rd / run_id).resolve()
    if not d.is_dir() or d.parent != rd.resolve():
        return False
    shutil.rmtree(d, ignore_errors=True)
    return True


def list_flow_folders(project_id: str = "hub", root_dir: Path | None = None) -> list[str]:
    fd = flows_dir(project_id, root_dir=root_dir)
    if not fd.is_dir():
        return []
    out: list[str] = []
    for p in sorted(fd.rglob("*")):
        if not p.is_dir():
            continue
        rel = p.relative_to(fd)
        if any(part.startswith(".") for part in rel.parts):
            continue
        out.append(rel.as_posix())
    return out
