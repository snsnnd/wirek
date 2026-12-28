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

from .core import default_root_dir, normalize_graph, project_subdir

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


def create_flow_folder(folder_path: str, project_id: str = "hub") -> dict[str, Any]:
    fd = flows_dir(project_id).resolve()
    fd.mkdir(parents=True, exist_ok=True)
    safe = _safe_id(folder_path)
    target = (fd / safe).resolve()
    if fd not in target.parents:
        raise ValueError(f"非法文件夹路径: {folder_path!r}")
    target.mkdir(parents=True, exist_ok=True)
    return {"ok": True, "path": safe}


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
    for p in sorted(fd.rglob("*.yaml")):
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
        name = str(d.get("name") or fid)
        desc = str(d.get("description") or "")
        tags = [str(t) for t in (d.get("tags") or []) if t]
        category = infer_category(d, fid, name, tags, rules=cat_rules)
        if ql and ql not in f"{fid} {name} {desc} {category} {' '.join(tags)}".lower():
            continue
        nodes = d.get("nodes") or []
        steps = d.get("steps") or []
        edges = d.get("edges") or []
        node_count = len(nodes) if nodes else len(steps)
        edge_count = len(edges) if nodes else max(0, len(steps) - 1)
        has_branch = any(e.get("port") not in ("", "out", "always", None) for e in edges)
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
    d.setdefault("name", fid)
    d.setdefault("description", "")
    d.setdefault("mode", "once")
    d.setdefault("resources", {})
    was_linear = not d.get("nodes") and bool(d.get("steps"))
    had_legacy_port = any(
        isinstance(e, dict) and str(e.get("port") or "out") == "always"
        for e in (d.get("edges") or [])
    )
    nodes, edges = normalize_graph(d)
    d["nodes"] = nodes
    d["edges"] = edges
    d.pop("steps", None)
    if was_linear or had_legacy_port:
        d["_linear"] = True
    return d


def _next_flow_order(project_id: str, root_dir: Path | None = None) -> int:
    fd = flows_dir(project_id, root_dir=root_dir)
    if not fd.is_dir():
        return 1
    files = list(fd.rglob("*.yaml"))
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
    payload.setdefault("name", fid)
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
    fpath.parent.mkdir(parents=True, exist_ok=True)
    fpath.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return payload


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
    if deleted_order is not None:
        fd = flows_dir(project_id)
        for other in sorted(fd.rglob("*.yaml")):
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
        if p.is_dir() and not p.name.startswith("."):
            out.append(p.relative_to(fd).as_posix())
    return out
