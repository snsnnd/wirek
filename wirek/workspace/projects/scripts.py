# -*- coding: utf-8 -*-
"""项目级脚本与脚本文件夹 CRUD + AST 元数据检查（wirek.workspace.projects.scripts）。"""
from __future__ import annotations

import ast
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any

from .meta import build_project_registry, project_subdir

def _safe_rel_path(base: Path, rel: str) -> Path:
    base_resolved = base.resolve()
    target = (base_resolved / rel).resolve()
    if target == base_resolved or not target.is_relative_to(base_resolved):
        raise ValueError(f"非法相对路径: {rel!r}")
    return target


def _resolve_script_path_info(name: str) -> tuple[str, str, str]:
    """解析脚本/文件名称为 (canonical_name, rel_path, ext)。

    规则：
      - .py（或无后缀）保持向后兼容：canonical_name 不带 .py（如 'utils/calc'），rel_path='utils/calc.py'
      - 其他后缀保留：canonical_name='utils/check.sh' / 'notes/readme.md'，rel_path 与 canonical 相同
      - 支持自定义后缀（如 .txt/.md/.json/.log 等任意 1~16 位字母数字下划线横线后缀）
    """
    from ...plugins.logic.polyglot import SUPPORTED_SCRIPT_EXTS

    raw = str(name or "").strip().replace("\\", "/").strip("/")
    if not raw or "\x00" in raw:
        raise ValueError(f"非法脚本名: {name!r}")

    ext = ".py"
    stem_raw = raw
    lower = raw.lower()
    matched = False
    for cand in SUPPORTED_SCRIPT_EXTS:
        if lower.endswith(cand):
            ext = cand
            stem_raw = raw[: -len(cand)]
            matched = True
            break

    if not matched:
        last_seg = raw.rsplit("/", 1)[-1]
        dot_idx = last_seg.rfind(".")
        if dot_idx > 0:
            raw_ext = last_seg[dot_idx:]
            ext_lower = raw_ext.lower()
            if not re.fullmatch(r"\.[0-9A-Za-z][0-9A-Za-z0-9_-]{0,15}", ext_lower):
                raise ValueError(
                    f"非法文件后缀: {raw_ext!r}（仅支持字母、数字、下划线、横线，长度 1~16，如 .txt / .log）"
                )
            ext = ext_lower
            stem_raw = raw[: len(raw) - len(raw_ext)]
        elif dot_idx == 0:
            raise ValueError(f"非法文件名: {raw!r}（文件名不能以点开头）")

    parts = [seg for seg in stem_raw.split("/") if seg != ""]
    if not parts:
        raise ValueError(f"非法脚本名: {name!r}")
    for idx, seg in enumerate(parts):
        is_last = idx == len(parts) - 1
        pattern = r"[0-9A-Za-z_][0-9A-Za-z0-9_.\-]*" if is_last else r"[0-9A-Za-z_][0-9A-Za-z0-9_\-]*"
        if seg in (".", "..", "__pycache__") or ".." in seg or not re.fullmatch(pattern, seg):
            raise ValueError(
                f"路径仅支持字母、数字、下划线、横线（文件名可含点号），且不能包含 .. 或非法字符: {name!r}"
            )
    stem_path = "/".join(parts)
    rel_path = f"{stem_path}{ext}"
    canonical = stem_path if ext == ".py" else rel_path
    return canonical, rel_path, ext

def _normalize_script_name(name: str) -> str:
    canonical, _, _ = _resolve_script_path_info(name)
    return canonical


def _normalize_script_folder(folder: str) -> str:
    raw = str(folder or "").strip().replace("\\", "/").strip("/")
    if not raw or "\x00" in raw:
        raise ValueError(f"非法脚本文件夹名: {folder!r}")
    parts = [seg for seg in raw.split("/") if seg != ""]
    if not parts:
        raise ValueError(f"非法脚本文件夹名: {folder!r}")
    for seg in parts:
        if seg in (".", "..", "__pycache__") or seg.startswith(".") or not re.fullmatch(r"[0-9A-Za-z_][0-9A-Za-z0-9_\-]*", seg):
            raise ValueError(f"文件夹名仅支持字母、数字、下划线与横线: {folder!r}")
    return "/".join(parts)


def list_project_script_folders(root_dir: Path, project_id: str) -> list[str]:
    sdir = project_subdir(root_dir, project_id, "scripts")
    if not sdir.is_dir():
        return []
    folders: list[str] = []
    for p in sorted(sdir.rglob("*")):
        if not p.is_dir():
            continue
        rel_parts = p.relative_to(sdir).parts
        if any(part.startswith(".") or part == "__pycache__" for part in rel_parts):
            continue
        folders.append("/".join(rel_parts))
    return folders


def create_project_script_folder(root_dir: Path, project_id: str, folder: str) -> dict[str, Any]:
    rel = _normalize_script_folder(folder)
    sdir = project_subdir(root_dir, project_id, "scripts")
    target = _safe_rel_path(sdir, rel)
    target.mkdir(parents=True, exist_ok=True)
    return {"ok": True, "path": rel}


def delete_project_script_folder(root_dir: Path, project_id: str, folder: str) -> dict[str, Any]:
    """递归删除 scripts/ 下的文件夹及其中的全部文件。"""
    rel = _normalize_script_folder(folder)
    sdir = project_subdir(root_dir, project_id, "scripts").resolve()
    target = _safe_rel_path(sdir, rel)
    if sdir not in target.parents:
        raise ValueError(f"非法文件夹路径: {folder!r}")
    if not target.is_dir():
        raise FileNotFoundError(f"脚本文件夹不存在: {rel}")
    shutil.rmtree(target)
    return {"ok": True, "path": rel}


def _inspect_script_ast(source: str, filename: str) -> tuple[list[str], str]:
    """静态解析 Python 脚本 AST：提取 @action(...) 声明的动作名并检测语法错误（不执行用户代码）。"""
    import ast

    try:
        tree = ast.parse(source, filename=filename)
    except SyntaxError as exc:
        line_no = f"第 {exc.lineno} 行" if exc.lineno else ""
        msg = exc.msg or str(exc)
        return [], f"SyntaxError ({line_no}): {msg}" if line_no else f"SyntaxError: {msg}"

    actions: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for dec in node.decorator_list:
            if not isinstance(dec, ast.Call):
                continue
            func = dec.func
            is_action = (isinstance(func, ast.Name) and func.id == "action") or (
                isinstance(func, ast.Attribute) and func.attr == "action"
            )
            if not is_action:
                continue
            act_name: str | None = None
            if dec.args and isinstance(dec.args[0], ast.Constant) and isinstance(dec.args[0].value, str):
                act_name = dec.args[0].value.strip()
            else:
                for kw in dec.keywords:
                    if kw.arg == "name" and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str):
                        act_name = kw.value.value.strip()
                        break
            if act_name and act_name not in actions:
                actions.append(act_name)
    return actions, ""


def _inspect_script(source: str, filename: str, ext: str) -> tuple[list[str], str]:
    """按脚本语言静态提取 @action 名称并检查声明语法；自定义后缀按普通文本处理。"""
    if ext == ".py":
        return _inspect_script_ast(source, filename)
    from ...plugins.logic.polyglot import SUPPORTED_SCRIPT_EXTS, parse_polyglot_header

    if ext not in SUPPORTED_SCRIPT_EXTS:
        return [], ""
    meta, err = parse_polyglot_header(source, filename)
    if err:
        return [], err
    if meta and meta.get("name"):
        return [str(meta["name"])], ""
    return [], ""


def list_project_scripts(root_dir: Path, project_id: str) -> list[dict[str, Any]]:
    from ...plugins.logic.polyglot import SCRIPT_LANGUAGE_MAP, SUPPORTED_SCRIPT_EXTS

    sdir = project_subdir(root_dir, project_id, "scripts")
    if not sdir.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for p in sorted(sdir.rglob("*")):
        if not p.is_file():
            continue
        ext = p.suffix.lower()
        if not ext:
            continue
        rel_parts = p.relative_to(sdir).parts
        if any(part.startswith(".") or part == "__pycache__" for part in rel_parts):
            continue
        rel_posix = p.relative_to(sdir).as_posix()
        canonical_name = p.relative_to(sdir).with_suffix("").as_posix() if ext == ".py" else rel_posix
        folder = "/".join(rel_parts[:-1]) if len(rel_parts) > 1 else ""
        try:
            content = p.read_text(encoding="utf-8-sig", errors="replace")
        except Exception:
            content = ""
        actions, syntax_err = _inspect_script(content, p.name, ext)
        st = p.stat()
        is_script = ext in SUPPORTED_SCRIPT_EXTS
        items.append({
            "name": canonical_name,
            "rel_path": rel_posix,
            "filename": p.name,
            "ext": ext,
            "language": SCRIPT_LANGUAGE_MAP.get(ext, "text"),
            "folder": folder,
            "autoload": is_script and not any(part.startswith("_") for part in rel_parts),
            "actions": actions,
            "syntax_error": syntax_err,
            "size": st.st_size,
            "updated_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
        })
    return items


def load_project_script(root_dir: Path, project_id: str, name: str) -> dict[str, Any]:
    from ...plugins.logic.polyglot import SCRIPT_LANGUAGE_MAP, SUPPORTED_SCRIPT_EXTS

    canonical, rel_path, ext = _resolve_script_path_info(name)
    sdir = project_subdir(root_dir, project_id, "scripts")
    p = _safe_rel_path(sdir, rel_path)
    if not p.is_file():
        raise FileNotFoundError(f"项目 {project_id} 中未找到脚本: {rel_path}")
    content = p.read_text(encoding="utf-8-sig")
    actions, syntax_err = _inspect_script(content, p.name, ext)
    st = p.stat()
    rel_parts = p.relative_to(sdir).parts
    return {
        "name": canonical,
        "rel_path": rel_path,
        "filename": p.name,
        "ext": ext,
        "language": SCRIPT_LANGUAGE_MAP.get(ext, "text"),
        "autoload": ext in SUPPORTED_SCRIPT_EXTS and not any(part.startswith("_") for part in rel_parts),
        "content": content,
        "actions": actions,
        "syntax_error": syntax_err,
        "size": st.st_size,
        "updated_at": datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
    }


def save_project_script(
    root_dir: Path,
    project_id: str,
    name: str,
    content: str,
    *,
    validate_syntax: bool = True,
) -> dict[str, Any]:
    canonical, rel_path, ext = _resolve_script_path_info(name)
    text = str(content if content is not None else "")
    actions, syntax_err = _inspect_script(text, Path(rel_path).name, ext)
    if validate_syntax and syntax_err:
        label = "Python 语法校验未通过" if ext == ".py" else "脚本 @action 元数据校验未通过"
        raise ValueError(f"{label}: {syntax_err}")

    sdir = project_subdir(root_dir, project_id, "scripts")
    p = _safe_rel_path(sdir, rel_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")

    out = load_project_script(root_dir, project_id, canonical)
    # 若为自动加载脚本且无语法错误，尝试加载以返回最新推导出的动作 Schema 与运行时加载错误
    if out["autoload"] and not out["syntax_error"]:
        reg = build_project_registry(root_dir, project_id)
        out["load_errors"] = [
            e for e in reg.catalog.list_load_errors()
            if e.get("source") in (f"project_script:{rel_path}", f"project_script:{p.name}")
        ]
        out["actions_meta"] = [reg.get_step(a).describe() for a in actions if reg.has_step(a)]
    else:
        out["load_errors"] = []
        out["actions_meta"] = []
    return out


def delete_project_script(root_dir: Path, project_id: str, name: str) -> bool:
    _, rel_path, _ = _resolve_script_path_info(name)
    sdir = project_subdir(root_dir, project_id, "scripts")
    p = _safe_rel_path(sdir, rel_path)
    if not p.is_file():
        return False
    p.unlink()
    return True
