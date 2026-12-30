# -*- coding: utf-8 -*-
"""
工作区与文件基础插件包（workspace）：
将工作区路径管理与安全文件读写全部抽象为标准 wirek 节点，既可直接在画布上编排，
也能通过 Node-as-Tool 零适配暴露给 `harness` / `agent_control` 作为 LLM 工具调用：

  - workspace.open — 声明/切换/隔离当前工作区路径（支持可选 git_worktree 隔离）
  - workspace.diff — 查看当前工作区或隔离工作树的 git 变更文件与 diff，并支持清理 worktree
  - fs.list        — 列出工作区目录或 glob 匹配文件
  - fs.read        — 按行范围安全读取工作区文本文件
  - fs.write       — 新建或覆写工作区文本文件
  - fs.edit        — 精准局部文本替换（支持唯一匹配校验或 replace_all）
  - fs.grep        — 正则/关键词检索工作区文本内容
"""
from __future__ import annotations

import fnmatch
import os
import platform
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

_FILE_LOCKS_GUARD = threading.Lock()
_FILE_LOCKS: dict[str, threading.Lock] = {}


def _get_file_lock(path: Path) -> threading.Lock:
    key = str(path.resolve())
    with _FILE_LOCKS_GUARD:
        lk = _FILE_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _FILE_LOCKS[key] = lk
        return lk

_DEFAULT_IGNORE_DIRS = frozenset({
    ".git",
    "__pycache__",
    "node_modules",
    ".venv",
    "venv",
    "dist",
    "build",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".harness",
})


def _load_gitignore_patterns(root: Path) -> list[str]:
    gi = root / ".gitignore"
    if not gi.is_file():
        return []
    pats: list[str] = []
    try:
        for line in gi.read_text(encoding="utf-8", errors="ignore").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or s.startswith("!"):
                continue
            pats.append(s)
    except Exception:
        pass
    return pats


def _is_ignored(rel_posix: str, name: str, is_dir: bool, gi_patterns: list[str]) -> bool:
    if is_dir and name in _DEFAULT_IGNORE_DIRS:
        return True
    parts = rel_posix.split("/")
    if any(p in _DEFAULT_IGNORE_DIRS for p in parts[:-1]):
        return True
    for raw in gi_patterns:
        pat = raw.strip().rstrip("/")
        if raw.endswith("/") and not is_dir:
            continue
        anchored = pat.startswith("/")
        clean_pat = pat.lstrip("/")
        if not clean_pat:
            continue
        if anchored or "/" in clean_pat:
            if fnmatch.fnmatch(rel_posix, clean_pat) or rel_posix.startswith(clean_pat + "/"):
                return True
        else:
            if fnmatch.fnmatch(name, clean_pat):
                return True
    return False


def _collect_project_context(root: Path) -> dict[str, Any]:
    gi = _load_gitignore_patterns(root)
    top_items: list[str] = []
    try:
        for p in sorted(root.iterdir()):
            if _is_ignored(p.name, p.name, p.is_dir(), gi):
                continue
            top_items.append(p.name + ("/" if p.is_dir() else ""))
            if len(top_items) >= 40:
                break
    except Exception:
        pass

    conventions: dict[str, str] = {}
    for fname in ("AGENTS.md", "CLAUDE.md"):
        fp = root / fname
        if fp.is_file():
            try:
                conventions[fname] = fp.read_text(encoding="utf-8", errors="ignore")[:1800]
            except Exception:
                pass

    shell_name = "PowerShell" if os.name == "nt" else Path(os.environ.get("SHELL", "/bin/sh")).name
    summary_lines = [
        f"工作区根目录: {root}",
        f"运行环境: {platform.system()} {platform.release()} · Shell: {shell_name}",
    ]
    if top_items:
        summary_lines.append("顶层结构: " + ", ".join(top_items))
    for fname, body in conventions.items():
        summary_lines.append(f"\n### 项目约定 ({fname})\n{body}")

    return {
        "os": platform.system(),
        "shell": shell_name,
        "top_level": top_items,
        "conventions": list(conventions.keys()),
        "summary": "\n".join(summary_lines),
    }


def _invalidate_read_cache(ctx: Any, target: Path) -> None:
    vars_map = getattr(ctx, "vars", None)
    if not isinstance(vars_map, dict):
        return
    cache = vars_map.get("_fs_read_cache")
    if not isinstance(cache, dict):
        return
    key_prefix = str(target.resolve())
    for k in [k for k in cache.keys() if isinstance(k, tuple) and k and k[0] == key_prefix]:
        cache.pop(k, None)

from ...core.contracts import StepPlugin, StepResult
from ...core.registry import PluginRegistry

PACK_META = {
    "id": "workspace",
    "name": "工作区与文件",
    "description": "工作区路径管理、Git Worktree 隔离以及安全的文件读写/局部编辑/检索积木（可作为普通节点，也可直接暴露为 Agent 工具）",
    "order": 11,
}


def resolve_workspace_root(ctx: Any, override_root: str = "", workspace_alias: str = "") -> Path:
    """解析当前有效工作区根目录：显式 root > 命名工作区 alias > ctx.vars['_workspace_root'] > project_dir > root_dir > cwd。"""
    vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
    raw = str(override_root or "").strip()
    if raw:
        p = Path(raw)
        if p.is_absolute():
            return p.resolve()
        for base_k in ("_workspace_root", "project_dir", "root_dir", "workdir"):
            base_v = vars_map.get(base_k)
            if base_v:
                return (Path(str(base_v)) / p).resolve()
        return p.resolve()

    alias = str(workspace_alias or "").strip()
    if alias and isinstance(vars_map, dict):
        ws_map = vars_map.get("_workspaces")
        if isinstance(ws_map, dict) and ws_map.get(alias):
            return Path(str(ws_map[alias])).resolve()

    for key in ("_workspace_root", "project_dir", "root_dir", "workdir"):
        val = vars_map.get(key)
        if val and Path(str(val)).is_dir():
            return Path(str(val)).resolve()
    return Path.cwd().resolve()


def _safe_path(root: Path, rel_path: str) -> tuple[Path | None, str]:
    """路径越界防护：确保目标路径严格位于工作区根目录内。"""
    base = root.resolve()
    raw = str(rel_path or ".").strip() or "."
    cand = Path(raw)
    target = cand.resolve() if cand.is_absolute() else (base / cand).resolve()
    if target != base and base not in target.parents:
        return None, f"路径越界被拒绝: {rel_path}（允许范围: {base}）"
    return target, ""


def _git_run(cwd: Path, args: list[str], timeout: float = 20.0) -> tuple[int, str, str]:
    try:
        cp = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
        return cp.returncode, cp.stdout, cp.stderr
    except Exception as exc:
        return -1, "", str(exc)


# ───────────────────────── 1. workspace.open ─────────────────────────

class WorkspaceOpenStep(StepPlugin):
    action = "workspace.open"
    label = "打开/切换工作区"
    group = "工作区与文件"
    lane = "workspace"
    color = "#0f766e"
    ports = ["out", "fail"]
    description = "声明或切换当前流程的工作区根目录（写入 _workspace_root 供下游 fs.* / harness.* / agent_control.* 自动继承），支持可选 Git Worktree 隔离"

    params_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "title": "工作区路径",
                "description": "绝对路径或相对项目根目录的路径；留空则使用当前项目/工作目录",
                "x_widget": "dir_picker",
            },
            "alias": {
                "type": "string",
                "title": "工作区别名 (可选，默认 default；如 target / output)",
                "description": "可同时打开多个命名工作区实现跨目录读写（如看 default 写 output）",
                "default": "default",
            },
            "create_if_missing": {
                "type": "boolean",
                "title": "目录不存在时自动创建",
                "default": False,
            },
            "git_worktree": {
                "type": "boolean",
                "title": "启用 Git Worktree 独立隔离",
                "default": False,
                "description": "若路径是 Git 仓库，自动创建临时隔离工作树，避免并行 Agent 互相覆盖",
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        target = resolve_workspace_root(ctx, str(params.get("path") or ""))
        if not target.exists():
            if bool(params.get("create_if_missing")):
                target.mkdir(parents=True, exist_ok=True)
            else:
                return StepResult(
                    ok=False,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    next_port="fail",
                    error=f"工作区路径不存在: {target}",
                )
        if not target.is_dir():
            return StepResult(
                ok=False,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="fail",
                error=f"工作区路径不是目录: {target}",
            )

        effective_root = target
        is_worktree = False
        base_repo = ""
        branch = ""

        if bool(params.get("git_worktree")):
            rc, out, _ = _git_run(target, ["rev-parse", "--show-toplevel"])
            if rc != 0 or not out.strip():
                return StepResult(
                    ok=False,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    next_port="fail",
                    error=f"git_worktree=true 要求目标是有效 Git 仓库: {target}",
                )
            repo_root = Path(out.strip())
            wt_dir = Path(tempfile.mkdtemp(prefix="wirek_ws_wt_"))
            rc2, _, err2 = _git_run(repo_root, ["worktree", "add", "--detach", str(wt_dir), "HEAD"])
            if rc2 != 0:
                shutil.rmtree(wt_dir, ignore_errors=True)
                return StepResult(
                    ok=False,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    next_port="fail",
                    error=f"创建 Git Worktree 失败: {err2.strip()}",
                )
            effective_root = wt_dir.resolve()
            is_worktree = True
            base_repo = str(repo_root.resolve())
            _, br_out, _ = _git_run(repo_root, ["rev-parse", "--abbrev-ref", "HEAD"])
            branch = br_out.strip()

        alias = str(params.get("alias") or "default").strip() or "default"
        proj_ctx = _collect_project_context(effective_root) if bool(params.get("inject_context", True)) else None
        vars_map = getattr(ctx, "vars", None)
        if isinstance(vars_map, dict):
            ws_map = vars_map.get("_workspaces")
            if not isinstance(ws_map, dict):
                ws_map = {}
                vars_map["_workspaces"] = ws_map
            ws_map[alias] = str(effective_root)
            if alias == "default" or "_workspace_root" not in vars_map:
                vars_map["_workspace_root"] = str(effective_root)
                vars_map["_workspace_meta"] = {
                    "root": str(effective_root),
                    "is_worktree": is_worktree,
                    "base_repo": base_repo,
                    "branch": branch,
                }
                if proj_ctx is not None:
                    vars_map["_workspace_context"] = proj_ctx["summary"]

        actual: dict[str, Any] = {
            "alias": alias,
            "root": str(effective_root),
            "is_worktree": is_worktree,
            "base_repo": base_repo,
            "branch": branch,
        }
        if proj_ctx is not None:
            actual["project_context"] = proj_ctx

        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out",
            actual=actual,
        )


# ───────────────────────── 2. workspace.diff ─────────────────────────

class WorkspaceDiffStep(StepPlugin):
    action = "workspace.diff"
    label = "工作区 Git 变更与清理"
    group = "工作区与文件"
    lane = "workspace"
    color = "#0f766e"
    ports = ["out"]
    description = "采集当前工作区（或隔离工作树）的 Git 变更文件与 diff，可选自动清理临时 worktree"

    params_schema = {
        "type": "object",
        "properties": {
            "root": {
                "type": "string",
                "title": "指定工作区路径 (可选)",
            },
            "max_diff_chars": {
                "type": "integer",
                "title": "Diff 最大字符数",
                "default": 12000,
            },
            "cleanup_worktree": {
                "type": "boolean",
                "title": "采集后清理临时 Worktree",
                "default": False,
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        root = resolve_workspace_root(ctx, str(params.get("root") or ""), str(params.get("workspace") or ""))
        max_chars = int(params.get("max_diff_chars") or 12000)

        rc_st, st_out, _ = _git_run(root, ["status", "--porcelain"])
        changed_files: list[str] = []
        if rc_st == 0:
            for line in st_out.splitlines():
                if len(line) >= 4:
                    changed_files.append(line[3:].strip())

        rc_df, df_out, _ = _git_run(root, ["diff", "HEAD"])
        diff_text = df_out[:max_chars] if rc_df == 0 else ""

        cleaned = False
        vars_map = getattr(ctx, "vars", None)
        ws_meta = vars_map.get("_workspace_meta") if isinstance(vars_map, dict) else None
        if bool(params.get("cleanup_worktree")) and isinstance(ws_meta, dict) and ws_meta.get("is_worktree"):
            base_repo = Path(str(ws_meta.get("base_repo") or ""))
            wt_root = Path(str(ws_meta.get("root") or ""))
            if base_repo.is_dir() and wt_root.exists():
                _git_run(base_repo, ["worktree", "remove", "--force", str(wt_root)])
                shutil.rmtree(wt_root, ignore_errors=True)
                cleaned = True
                vars_map["_workspace_root"] = str(base_repo)
                ws_meta["is_worktree"] = False

        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out",
            actual={
                "root": str(root),
                "changed_files": changed_files,
                "changed_count": len(changed_files),
                "diff": diff_text,
                "cleaned_worktree": cleaned,
            },
        )


# ───────────────────────── 3. fs.list ─────────────────────────

class FsListStep(StepPlugin):
    action = "fs.list"
    label = "列出工作区文件"
    group = "工作区与文件"
    lane = "workspace"
    color = "#0d9488"
    ports = ["out", "fail"]
    description = "列出当前工作区指定目录或 glob 通配匹配的文件与子目录（受工作区路径防护）"

    params_schema = {
        "type": "object",
        "properties": {
            "path": {
                "type": "string",
                "title": "相对目录路径",
                "default": ".",
            },
            "glob": {
                "type": "string",
                "title": "通配符过滤 (可选)",
                "description": "如 *.py 或 **/*.ts，留空则列出当前目录一层",
            },
            "max_entries": {
                "type": "integer",
                "title": "最大返回条数",
                "default": 200,
            },
            "workspace": {
                "type": "string",
                "title": "目标工作区别名 (可选，默认 default)",
            },
            "root": {
                "type": "string",
                "title": "覆写工作区根路径 (可选)",
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        root = resolve_workspace_root(ctx, str(params.get("root") or ""), str(params.get("workspace") or ""))
        target, err = _safe_path(root, str(params.get("path") or "."))
        if err or target is None:
            return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=err)
        if not target.is_dir():
            return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=f"目录不存在: {target}")

        pattern = str(params.get("glob") or "").strip()
        max_entries = max(1, int(params.get("max_entries") or 200))
        gi_patterns = _load_gitignore_patterns(root)
        items: list[dict[str, Any]] = []
        if pattern:
            for dirpath, dirnames, filenames in os.walk(target):
                dp = Path(dirpath)
                dirnames[:] = sorted(
                    d for d in dirnames
                    if not _is_ignored((dp / d).relative_to(root).as_posix(), d, True, gi_patterns)
                )
                for fn in sorted(filenames):
                    fp = dp / fn
                    rel = fp.relative_to(root).as_posix()
                    if _is_ignored(rel, fn, False, gi_patterns):
                        continue
                    rel_from_target = fp.relative_to(target).as_posix()
                    if fnmatch.fnmatch(rel_from_target, pattern) or fnmatch.fnmatch(fn, pattern):
                        items.append({"path": rel, "name": fn, "type": "file", "size": fp.stat().st_size})
                        if len(items) >= max_entries:
                            break
                if len(items) >= max_entries:
                    break
        else:
            for p in sorted(target.iterdir()):
                rel = p.relative_to(root).as_posix()
                if _is_ignored(rel, p.name, p.is_dir(), gi_patterns):
                    continue
                items.append({
                    "path": rel,
                    "name": p.name,
                    "type": "dir" if p.is_dir() else "file",
                    "size": p.stat().st_size if p.is_file() else 0,
                })
                if len(items) >= max_entries:
                    break

        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out",
            actual={"root": str(root), "count": len(items), "entries": items},
        )


# ───────────────────────── 4. fs.read ─────────────────────────

class FsReadStep(StepPlugin):
    action = "fs.read"
    label = "读取工作区文件"
    group = "工作区与文件"
    lane = "workspace"
    color = "#0d9488"
    ports = ["out", "fail"]
    description = "读取工作区内的文本文件内容，支持按起止行号分页读取（受工作区路径防护）"

    params_schema = {
        "type": "object",
        "required": ["path"],
        "properties": {
            "path": {
                "type": "string",
                "title": "文件路径",
                "description": "相对当前工作区根目录的文件路径",
            },
            "start_line": {
                "type": "integer",
                "title": "起始行号 (1-indexed, 可选)",
                "default": 1,
            },
            "end_line": {
                "type": "integer",
                "title": "结束行号 (可选，0=到末尾)",
                "default": 0,
            },
            "max_chars": {
                "type": "integer",
                "title": "最大返回字符数",
                "default": 12000,
            },
            "force": {
                "type": "boolean",
                "title": "强制重读（忽略未变更去重）",
                "default": False,
            },
            "line_numbers": {
                "type": "boolean",
                "title": "为每行添加行号前缀 (1-indexed)",
                "default": False,
            },
            "workspace": {
                "type": "string",
                "title": "目标工作区别名 (可选，默认 default)",
            },
            "root": {
                "type": "string",
                "title": "覆写工作区根路径 (可选)",
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        root = resolve_workspace_root(ctx, str(params.get("root") or ""), str(params.get("workspace") or ""))
        rel_path = str(params.get("path") or "").strip()
        target, err = _safe_path(root, rel_path)
        if err or target is None:
            return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=err)
        if not target.is_file():
            return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=f"文件不存在: {rel_path}")

        start_line = max(1, int(params.get("start_line") or 1))
        end_line_raw = int(params.get("end_line") or 0)
        force = bool(params.get("force", False))
        st = target.stat()
        sig = (st.st_mtime_ns, st.st_size)
        cache_key = (str(target.resolve()), start_line, end_line_raw)
        vars_map = getattr(ctx, "vars", None)
        if not force and isinstance(vars_map, dict):
            rc = vars_map.get("_fs_read_cache")
            if isinstance(rc, dict) and rc.get(cache_key) == sig:
                return StepResult(
                    ok=True,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    next_port="out",
                    actual={
                        "path": target.relative_to(root).as_posix(),
                        "unchanged": True,
                        "start_line": start_line,
                        "end_line": end_line_raw,
                        "note": "文件自上次读取后未变更（内容已在当前上下文中），如需强制重读请传 force=true。",
                    },
                )

        text = target.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        total_lines = len(lines)
        end_line = total_lines if end_line_raw <= 0 else min(total_lines, end_line_raw)
        line_numbers = bool(params.get("line_numbers", False))
        selected = lines[start_line - 1 : end_line]
        if line_numbers:
            sliced = "\n".join(f"{start_line + i}: {ln}" for i, ln in enumerate(selected))
        else:
            sliced = "\n".join(selected)

        max_chars = max(100, int(params.get("max_chars") or 12000))
        truncated = len(sliced) > max_chars
        content = sliced[:max_chars]

        if isinstance(vars_map, dict) and not truncated:
            rc = vars_map.get("_fs_read_cache")
            if not isinstance(rc, dict):
                rc = {}
                vars_map["_fs_read_cache"] = rc
            rc[cache_key] = sig

        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out",
            actual={
                "path": target.relative_to(root).as_posix(),
                "content": content,
                "start_line": start_line,
                "end_line": end_line,
                "total_lines": total_lines,
                "truncated": truncated,
                "line_numbers": line_numbers,
            },
        )


# ───────────────────────── 5. fs.write ─────────────────────────

class FsWriteStep(StepPlugin):
    action = "fs.write"
    label = "写入工作区文件"
    group = "工作区与文件"
    lane = "workspace"
    color = "#d97706"
    ports = ["out", "fail"]
    description = "在当前工作区内新建或覆写文本文件（自动创建父目录，受工作区路径防护）"

    params_schema = {
        "type": "object",
        "required": ["path", "content"],
        "properties": {
            "path": {
                "type": "string",
                "title": "文件路径",
            },
            "content": {
                "type": "string",
                "title": "写入内容",
            },
            "append": {
                "type": "boolean",
                "title": "追加模式",
                "default": False,
            },
            "workspace": {
                "type": "string",
                "title": "目标工作区别名 (可选，默认 default)",
            },
            "root": {
                "type": "string",
                "title": "覆写工作区根路径 (可选)",
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        root = resolve_workspace_root(ctx, str(params.get("root") or ""), str(params.get("workspace") or ""))
        rel_path = str(params.get("path") or "").strip()
        target, err = _safe_path(root, rel_path)
        if err or target is None:
            return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=err)

        content = str(params.get("content") or "")
        target.parent.mkdir(parents=True, exist_ok=True)
        with _get_file_lock(target):
            if bool(params.get("append")) and target.exists():
                with target.open("a", encoding="utf-8") as f:
                    f.write(content)
            else:
                target.write_text(content, encoding="utf-8")
            _invalidate_read_cache(ctx, target)

        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out",
            actual={
                "path": target.relative_to(root).as_posix(),
                "bytes_written": len(content.encode("utf-8")),
                "append": bool(params.get("append")),
            },
        )


# ───────────────────────── 6. fs.edit ─────────────────────────

class FsEditStep(StepPlugin):
    action = "fs.edit"
    label = "精准编辑工作区文件"
    group = "工作区与文件"
    lane = "workspace"
    color = "#d97706"
    ports = ["out", "fail"]
    description = "对工作区内文本文件执行精准局部替换（old_text -> new_text），默认校验唯一匹配防止误改"

    params_schema = {
        "type": "object",
        "required": ["path", "old_text", "new_text"],
        "properties": {
            "path": {
                "type": "string",
                "title": "文件路径",
            },
            "old_text": {
                "type": "string",
                "title": "待替换原文本",
            },
            "new_text": {
                "type": "string",
                "title": "替换为新文本",
            },
            "replace_all": {
                "type": "boolean",
                "title": "替换全部匹配",
                "default": False,
            },
            "workspace": {
                "type": "string",
                "title": "目标工作区别名 (可选，默认 default)",
            },
            "root": {
                "type": "string",
                "title": "覆写工作区根路径 (可选)",
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        root = resolve_workspace_root(ctx, str(params.get("root") or ""), str(params.get("workspace") or ""))
        rel_path = str(params.get("path") or "").strip()
        target, err = _safe_path(root, rel_path)
        if err or target is None:
            return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=err)
        if not target.is_file():
            return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=f"文件不存在: {rel_path}")

        old_text = str(params.get("old_text") or "")
        new_text = str(params.get("new_text") or "")
        if not old_text:
            return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error="old_text 不能为空")

        with _get_file_lock(target):
            raw_bytes = target.read_bytes()
            had_crlf = b"\r\n" in raw_bytes
            raw = raw_bytes.decode("utf-8", errors="replace")
            replace_all = bool(params.get("replace_all"))
            match_mode = "exact"

            count = raw.count(old_text)
            if count > 0:
                if count > 1 and not replace_all:
                    return StepResult(
                        ok=False,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        next_port="fail",
                        error=f"在 {rel_path} 中找到 {count} 处匹配，请提供更多上下文确保唯一性，或设置 replace_all=true",
                    )
                updated = raw.replace(old_text, new_text) if replace_all else raw.replace(old_text, new_text, 1)
                replacements = count if replace_all else 1
            else:
                # Fallback 1: EOL-normalized match (\r\n -> \n)
                norm_raw = raw.replace("\r\n", "\n")
                norm_old = old_text.replace("\r\n", "\n")
                norm_new = new_text.replace("\r\n", "\n")
                ec = norm_raw.count(norm_old)
                if ec > 0:
                    if ec > 1 and not replace_all:
                        return StepResult(
                            ok=False,
                            duration_ms=int((time.monotonic() - t0) * 1000),
                            next_port="fail",
                            error=f"在 {rel_path} 中找到 {ec} 处匹配（换行归一化后），请提供更多上下文或设 replace_all=true",
                        )
                    updated_norm = norm_raw.replace(norm_old, norm_new) if replace_all else norm_raw.replace(norm_old, norm_new, 1)
                    updated = updated_norm.replace("\n", "\r\n") if had_crlf else updated_norm
                    replacements = ec if replace_all else 1
                    match_mode = "eol_normalized"
                else:
                    # Fallback 2: whitespace-tolerant line-sequence match (ignoring trailing/leading whitespace per line)
                    src_lines = norm_raw.split("\n")
                    old_lines = [ln.strip() for ln in norm_old.split("\n")]
                    while old_lines and old_lines[0] == "":
                        old_lines.pop(0)
                    while old_lines and old_lines[-1] == "":
                        old_lines.pop()
                    m = len(old_lines)
                    hit_indices: list[int] = []
                    if m > 0:
                        for i in range(len(src_lines) - m + 1):
                            if all(src_lines[i + j].strip() == old_lines[j] for j in range(m)):
                                hit_indices.append(i)
                    if not hit_indices:
                        return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=f"在 {rel_path} 中未找到匹配片段（已尝试换行与空白容错）")
                    if len(hit_indices) > 1 and not replace_all:
                        return StepResult(
                            ok=False,
                            duration_ms=int((time.monotonic() - t0) * 1000),
                            next_port="fail",
                            error=f"在 {rel_path} 中找到 {len(hit_indices)} 处空白容错匹配，请提供更多上下文或设 replace_all=true",
                        )
                    chosen = hit_indices if replace_all else [hit_indices[0]]
                    new_lines_list = norm_new.split("\n")
                    out_lines = list(src_lines)
                    for idx in reversed(chosen):
                        out_lines[idx : idx + m] = new_lines_list
                    updated_norm = "\n".join(out_lines)
                    updated = updated_norm.replace("\n", "\r\n") if had_crlf else updated_norm
                    replacements = len(chosen)
                    match_mode = "whitespace_tolerant"

            target.write_text(updated, encoding="utf-8", newline="")
            _invalidate_read_cache(ctx, target)

        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out",
            actual={
                "path": target.relative_to(root).as_posix(),
                "replacements": replacements,
                "match_mode": match_mode,
            },
        )


# ───────────────────────── 7. fs.grep ─────────────────────────

class FsGrepStep(StepPlugin):
    action = "fs.grep"
    label = "检索工作区内容"
    group = "工作区与文件"
    lane = "workspace"
    color = "#0d9488"
    ports = ["out", "fail"]
    description = "在当前工作区内按关键词或正则表达式检索文件内容，返回匹配文件、行号与上下文片段"

    params_schema = {
        "type": "object",
        "required": ["pattern"],
        "properties": {
            "pattern": {
                "type": "string",
                "title": "检索关键词或正则",
            },
            "path": {
                "type": "string",
                "title": "检索子目录 (可选)",
                "default": ".",
            },
            "include": {
                "type": "string",
                "title": "文件名通配过滤 (如 *.py)",
            },
            "case_sensitive": {
                "type": "boolean",
                "title": "区分大小写",
                "default": False,
            },
            "max_matches": {
                "type": "integer",
                "title": "最大返回匹配数",
                "default": 50,
            },
            "workspace": {
                "type": "string",
                "title": "目标工作区别名 (可选，默认 default)",
            },
            "root": {
                "type": "string",
                "title": "覆写工作区根路径 (可选)",
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        root = resolve_workspace_root(ctx, str(params.get("root") or ""), str(params.get("workspace") or ""))
        target, err = _safe_path(root, str(params.get("path") or "."))
        if err or target is None:
            return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=err)

        pat = str(params.get("pattern") or "")
        flags = 0 if bool(params.get("case_sensitive")) else re.IGNORECASE
        try:
            rx = re.compile(pat, flags)
        except re.error as exc:
            return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=f"正则表达式无效: {exc}")

        include_glob = str(params.get("include") or "").strip()
        max_matches = max(1, int(params.get("max_matches") or 50))
        matches: list[dict[str, Any]] = []

        gi_patterns = _load_gitignore_patterns(root)
        files: list[Path] = []
        if target.is_file():
            files.append(target)
        else:
            for dirpath, dirnames, filenames in os.walk(target):
                dp = Path(dirpath)
                dirnames[:] = sorted(
                    d for d in dirnames
                    if not _is_ignored((dp / d).relative_to(root).as_posix(), d, True, gi_patterns)
                )
                for fn in sorted(filenames):
                    fp = dp / fn
                    rel_f = fp.relative_to(root).as_posix()
                    if _is_ignored(rel_f, fn, False, gi_patterns):
                        continue
                    files.append(fp)

        for fp in files:
            rel = fp.relative_to(root).as_posix()
            if include_glob:
                norm_glob = include_glob.replace("\\", "/")
                target_str = rel if "/" in norm_glob else fp.name
                if not fnmatch.fnmatch(target_str, norm_glob):
                    continue
            try:
                if fp.stat().st_size > 2 * 1024 * 1024:
                    continue
                content = fp.read_text(encoding="utf-8", errors="ignore")
            except Exception:
                continue
            for lineno, line in enumerate(content.splitlines(), start=1):
                if rx.search(line):
                    matches.append({"path": rel, "line": lineno, "text": line[:240]})
                    if len(matches) >= max_matches:
                        break
            if len(matches) >= max_matches:
                break

        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out",
            actual={"pattern": pat, "count": len(matches), "matches": matches},
        )


# ───────────────────────── 8. workspace.output ─────────────────────────

class WorkspaceOutputStep(StepPlugin):
    action = "workspace.output"
    label = "输出产物到目录"
    group = "工作区与文件"
    lane = "workspace"
    color = "#0369a1"
    ports = ["out", "fail"]
    description = (
        "将上游 Agent/Model 结果或指定内容安全写入独立输出目录（支持指定 output_dir 或命名工作区 alias）；"
        "既可接在流程末尾归档报告/代码，也可挂在 Agent 顶部 cap 口作为锁死目标目录的专用写入工具"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "output_dir": {
                "type": "string",
                "title": "输出目录或工作区别名 (可选，留空用当前工作区)",
                "description": "可填目录路径（如 ./outputs）或已打开的工作区别名（如 output）",
                "default": "",
            },
            "filename": {
                "type": "string",
                "title": "输出文件名 (可选；挂在顶部 cap 时留空可由 Agent 自主决定)",
                "description": "接在下游留空时自动生成 output_<run_id>.md",
                "default": "",
            },
            "content": {
                "type": "string",
                "title": "输出内容 (留空自动取上游节点的 text 或结果)",
                "x_widget": "textarea",
                "default": "",
            },
            "append": {
                "type": "boolean",
                "title": "追加写入而非覆盖",
                "x_advanced": True,
                "default": False,
            },
            "create_dirs": {
                "type": "boolean",
                "title": "自动创建输出目录",
                "x_advanced": True,
                "default": True,
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        import json as _json

        t0 = time.monotonic()
        out_dir_raw = str(params.get("output_dir") or "").strip()
        ws_alias = str(params.get("workspace") or "").strip()
        vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
        ws_map = vars_map.get("_workspaces") if isinstance(vars_map, dict) else None
        # 如果 output_dir 恰好是已注册的工作区别名，则按别名解析
        if out_dir_raw and not ws_alias and isinstance(ws_map, dict) and out_dir_raw in ws_map:
            ws_alias = out_dir_raw
            out_dir_raw = ""
        root = resolve_workspace_root(ctx, out_dir_raw, ws_alias)
        if bool(params.get("create_dirs", True)):
            root.mkdir(parents=True, exist_ok=True)
        if not root.is_dir():
            return StepResult(
                ok=False,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="fail",
                error=f"输出目录不存在: {root}",
            )

        rel_file = str(params.get("filename") or "").strip()
        if not rel_file:
            run_id = str(getattr(ctx, "run_id", "") or "").strip()
            rel_file = f"output_{run_id or int(time.time())}.md"
        target, err = _safe_path(root, rel_file)
        if err or target is None:
            return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=err)

        raw_content = params.get("content")
        if raw_content in (None, ""):
            vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
            last = vars_map.get("last") if isinstance(vars_map, dict) else None
            if isinstance(last, dict):
                if isinstance(last.get("text"), str) and last.get("text"):
                    content_str = last["text"]
                else:
                    content_str = _json.dumps(last, ensure_ascii=False, indent=2, default=str)
            elif last is not None:
                content_str = str(last)
            else:
                content_str = ""
        elif isinstance(raw_content, str):
            content_str = raw_content
        else:
            content_str = _json.dumps(raw_content, ensure_ascii=False, indent=2, default=str)

        if bool(params.get("create_dirs", True)):
            target.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if bool(params.get("append")) else "w"
        with target.open(mode, encoding="utf-8") as fh:
            fh.write(content_str)

        return StepResult(
            ok=True,
            duration_ms=int((time.monotonic() - t0) * 1000),
            next_port="out",
            actual={
                "output_dir": str(root),
                "path": target.relative_to(root).as_posix(),
                "abs_path": str(target),
                "bytes": len(content_str.encode("utf-8")),
                "append": bool(params.get("append")),
            },
        )


def _apply_single_hunk(
    raw: str,
    had_crlf: bool,
    old_text: str,
    new_text: str,
    replace_all: bool,
    rel_path: str,
) -> tuple[str | None, int, str, str]:
    """应用单个替换 hunk（精确 → 换行归一化 → 空白容错），返回 (updated, replacements, match_mode, error)。"""
    if not old_text:
        return None, 0, "", "old_text 不能为空"

    count = raw.count(old_text)
    if count > 0:
        if count > 1 and not replace_all:
            return None, 0, "", f"在 {rel_path} 中找到 {count} 处匹配，请提供更多上下文确保唯一性，或设置 replace_all=true"
        updated = raw.replace(old_text, new_text) if replace_all else raw.replace(old_text, new_text, 1)
        return updated, (count if replace_all else 1), "exact", ""

    norm_raw = raw.replace("\r\n", "\n")
    norm_old = old_text.replace("\r\n", "\n")
    norm_new = new_text.replace("\r\n", "\n")
    ec = norm_raw.count(norm_old)
    if ec > 0:
        if ec > 1 and not replace_all:
            return None, 0, "", f"在 {rel_path} 中找到 {ec} 处匹配（换行归一化后），请提供更多上下文或设 replace_all=true"
        updated_norm = norm_raw.replace(norm_old, norm_new) if replace_all else norm_raw.replace(norm_old, norm_new, 1)
        updated = updated_norm.replace("\n", "\r\n") if had_crlf else updated_norm
        return updated, (ec if replace_all else 1), "eol_normalized", ""

    src_lines = norm_raw.split("\n")
    old_lines = [ln.strip() for ln in norm_old.split("\n")]
    while old_lines and old_lines[0] == "":
        old_lines.pop(0)
    while old_lines and old_lines[-1] == "":
        old_lines.pop()
    m = len(old_lines)
    hit_indices: list[int] = []
    if m > 0:
        for i in range(len(src_lines) - m + 1):
            if all(src_lines[i + j].strip() == old_lines[j] for j in range(m)):
                hit_indices.append(i)
    if not hit_indices:
        return None, 0, "", f"在 {rel_path} 中未找到匹配片段（已尝试换行与空白容错）"
    if len(hit_indices) > 1 and not replace_all:
        return None, 0, "", f"在 {rel_path} 中找到 {len(hit_indices)} 处空白容错匹配，请提供更多上下文或设 replace_all=true"
    chosen = hit_indices if replace_all else [hit_indices[0]]
    new_lines_list = norm_new.split("\n")
    out_lines = list(src_lines)
    for idx in reversed(chosen):
        out_lines[idx : idx + m] = new_lines_list
    updated_norm = "\n".join(out_lines)
    updated = updated_norm.replace("\n", "\r\n") if had_crlf else updated_norm
    return updated, len(chosen), "whitespace_tolerant", ""


def _invalidate_read_cache(ctx: Any, target: Path) -> None:
    vars_map = getattr(ctx, "vars", None)
    if isinstance(vars_map, dict) and isinstance(vars_map.get("_fs_read_cache"), dict):
        abs_t = str(target.resolve())
        for k in [k for k in vars_map["_fs_read_cache"] if isinstance(k, tuple) and k and k[0] == abs_t]:
            vars_map["_fs_read_cache"].pop(k, None)


class FsPatchStep(StepPlugin):
    action = "fs.patch"
    label = "原子多处补丁"
    group = "工作区与文件"
    lane = "workspace"
    color = "#0f766e"
    ports = ["out", "fail"]
    description = (
        "原子多 hunk / 多文件补丁（两阶段提交）：先在内存中校验全部替换块，"
        "只要有任意一处匹配失败便拒绝写入并保留原文件不变；提交中断时自动回滚已写入文件。"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "title": "单文件补丁路径（与 hunks 搭配）"},
            "hunks": {
                "type": "array",
                "title": "单文件多处替换列表 [{old_text, new_text, replace_all?}]",
                "items": {"type": "object"},
            },
            "patches": {
                "type": "array",
                "title": "多文件补丁列表 [{path, old_text, new_text, replace_all?}]",
                "items": {"type": "object"},
            },
            "workspace": {"type": "string", "title": "目标工作区别名 (可选，默认 default)"},
            "root": {"type": "string", "title": "覆写工作区根路径 (可选)"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        root = resolve_workspace_root(ctx, str(params.get("root") or ""), str(params.get("workspace") or ""))

        ops: list[dict[str, Any]] = []
        raw_patches = params.get("patches")
        if isinstance(raw_patches, list) and raw_patches:
            for item in raw_patches:
                if not isinstance(item, dict):
                    return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error="patches 元素必须为对象")
                ops.append(item)
        else:
            single_path = str(params.get("path") or "").strip()
            raw_hunks = params.get("hunks")
            if not single_path or not isinstance(raw_hunks, list) or not raw_hunks:
                return StepResult(
                    ok=False,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    next_port="fail",
                    error="请提供 patches 列表，或同时提供 path 与非空 hunks 列表",
                )
            for item in raw_hunks:
                if not isinstance(item, dict):
                    return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error="hunks 元素必须为对象")
                ops.append({"path": single_path, **item})

        # 按文件解析路径并加排序锁，避免跨文件死锁
        resolved_ops: list[tuple[int, Path, str, str, str, bool]] = []
        unique_targets: dict[str, Path] = {}
        for idx, op in enumerate(ops):
            rel = str(op.get("path") or "").strip()
            target, err = _safe_path(root, rel)
            if err or target is None:
                return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=f"hunk #{idx}: {err}")
            if not target.is_file():
                return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=f"hunk #{idx}: 文件不存在: {rel}")
            key = str(target.resolve())
            unique_targets[key] = target
            resolved_ops.append((
                idx,
                target,
                target.relative_to(root).as_posix(),
                str(op.get("old_text") or ""),
                str(op.get("new_text") or ""),
                bool(op.get("replace_all", False)),
            ))

        sorted_keys = sorted(unique_targets.keys())
        locks = [_get_file_lock(unique_targets[k]) for k in sorted_keys]
        acquired: list[threading.Lock] = []
        try:
            for lk in locks:
                lk.acquire()
                acquired.append(lk)

            # Phase 1: 内存预演全部 hunk，任意失败零副作用返回
            backups: dict[str, bytes] = {}
            staged_text: dict[str, tuple[str, bool]] = {}
            rel_by_key: dict[str, str] = {}
            hunk_reports: list[dict[str, Any]] = []
            for k in sorted_keys:
                raw_bytes = unique_targets[k].read_bytes()
                backups[k] = raw_bytes
                had_crlf = b"\r\n" in raw_bytes
                staged_text[k] = (raw_bytes.decode("utf-8", errors="replace"), had_crlf)

            for idx, target, rel, old_text, new_text, replace_all in resolved_ops:
                key = str(target.resolve())
                cur_text, had_crlf = staged_text[key]
                updated, count, mode, err = _apply_single_hunk(cur_text, had_crlf, old_text, new_text, replace_all, rel)
                if err or updated is None:
                    return StepResult(
                        ok=False,
                        duration_ms=int((time.monotonic() - t0) * 1000),
                        next_port="fail",
                        error=f"原子补丁已全部中止（hunk #{idx} 失败）: {err}",
                        actual={"failed_hunk": idx, "path": rel, "applied_files": []},
                    )
                staged_text[key] = (updated, had_crlf)
                rel_by_key[key] = rel
                hunk_reports.append({"hunk": idx, "path": rel, "replacements": count, "match_mode": mode})

            # Phase 2: 原子落盘，任一写入失败即回滚已写入文件
            written: list[str] = []
            try:
                for k in sorted_keys:
                    new_bytes = staged_text[k][0].encode("utf-8")
                    if new_bytes == backups[k]:
                        continue
                    unique_targets[k].write_bytes(new_bytes)
                    written.append(k)
            except Exception as exc:
                for wk in reversed(written):
                    try:
                        unique_targets[wk].write_bytes(backups[wk])
                    except Exception:
                        pass
                return StepResult(
                    ok=False,
                    duration_ms=int((time.monotonic() - t0) * 1000),
                    next_port="fail",
                    error=f"写入补丁失败并已回滚已写文件: {exc}",
                )

            for wk in written:
                _invalidate_read_cache(ctx, unique_targets[wk])

            changed_files = [rel_by_key.get(k, unique_targets[k].relative_to(root).as_posix()) for k in written]
            return StepResult(
                ok=True,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="out",
                actual={
                    "changed_files": changed_files,
                    "changed_count": len(changed_files),
                    "hunk_count": len(hunk_reports),
                    "hunks": hunk_reports,
                },
            )
        finally:
            for lk in reversed(acquired):
                lk.release()


class GitHistoryStep(StepPlugin):
    action = "git.history"
    label = "查看 Git 历史"
    group = "工作区与文件"
    lane = "workspace"
    color = "#0369a1"
    ports = ["out", "fail"]
    description = "安全只读查询 Git 提交历史（log / show / blame），不经过 Shell 拼接，防止命令注入。"

    params_schema = {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "title": "查询模式", "enum": ["log", "show", "blame"], "default": "log"},
            "path": {"type": "string", "title": "可选相对文件路径（blame 必填）"},
            "ref": {"type": "string", "title": "提交引用/Hash（show 用，默认 HEAD）", "default": "HEAD"},
            "max_count": {"type": "integer", "title": "log 最大条数", "default": 15},
            "start_line": {"type": "integer", "title": "blame 起始行号 (可选)", "default": 1},
            "end_line": {"type": "integer", "title": "blame 结束行号 (可选，0=默认最多 120 行)", "default": 0},
            "workspace": {"type": "string", "title": "目标工作区别名 (可选，默认 default)"},
            "root": {"type": "string", "title": "覆写工作区根路径 (可选)"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        root = resolve_workspace_root(ctx, str(params.get("root") or ""), str(params.get("workspace") or ""))
        mode = str(params.get("mode") or "log").strip().lower()
        rel_path = str(params.get("path") or "").strip()
        target_rel = ""
        if rel_path:
            tgt, err = _safe_path(root, rel_path)
            if err or tgt is None:
                return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=err)
            target_rel = tgt.relative_to(root).as_posix()

        if mode == "log":
            n = max(1, min(100, int(params.get("max_count") or 15)))
            args = ["log", f"-n{n}", "--pretty=format:%h\t%ad\t%an\t%s", "--date=short"]
            if target_rel:
                args.extend(["--", target_rel])
            rc, out, err_s = _git_run(root, args)
            if rc != 0:
                return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=err_s.strip() or "git log 执行失败")
            commits = []
            for ln in out.splitlines():
                parts = ln.split("\t", 3)
                if len(parts) == 4:
                    commits.append({"hash": parts[0], "date": parts[1], "author": parts[2], "subject": parts[3]})
            return StepResult(
                ok=True,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="out",
                actual={"mode": "log", "path": target_rel, "count": len(commits), "commits": commits},
            )

        if mode == "show":
            ref = str(params.get("ref") or "HEAD").strip()
            if not ref or ref.startswith("-"):
                return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error="非法的 Git ref")
            args = ["show", "--stat", "--patch", ref]
            if target_rel:
                args.extend(["--", target_rel])
            rc, out, err_s = _git_run(root, args)
            if rc != 0:
                return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=err_s.strip() or "git show 执行失败")
            return StepResult(
                ok=True,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="out",
                actual={"mode": "show", "ref": ref, "path": target_rel, "content": out[:12000], "truncated": len(out) > 12000},
            )

        if mode == "blame":
            if not target_rel:
                return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error="git blame 需要指定 path")
            start = max(1, int(params.get("start_line") or 1))
            end_raw = int(params.get("end_line") or 0)
            end = end_raw if end_raw >= start else (start + 119)
            args = ["blame", "-L", f"{start},{end}", target_rel]
            rc, out, err_s = _git_run(root, args)
            if rc != 0:
                return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=err_s.strip() or "git blame 执行失败")
            return StepResult(
                ok=True,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="out",
                actual={"mode": "blame", "path": target_rel, "start_line": start, "end_line": end, "content": out[:12000], "truncated": len(out) > 12000},
            )

        return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=f"不支持的 git.history mode: {mode}")


from .symbols import FsSymbolsStep, extract_file_symbols


def register(registry: PluginRegistry) -> None:
    registry.register_step(WorkspaceOpenStep())
    registry.register_step(WorkspaceDiffStep())
    registry.register_step(WorkspaceOutputStep())
    registry.register_step(FsListStep())
    registry.register_step(FsReadStep())
    registry.register_step(FsWriteStep())
    registry.register_step(FsEditStep())
    registry.register_step(FsPatchStep())
    registry.register_step(FsGrepStep())
    registry.register_step(FsSymbolsStep())
    registry.register_step(GitHistoryStep())


__all__ = [
    "PACK_META",
    "WorkspaceOpenStep",
    "WorkspaceDiffStep",
    "WorkspaceOutputStep",
    "FsListStep",
    "FsReadStep",
    "FsWriteStep",
    "FsEditStep",
    "FsPatchStep",
    "FsGrepStep",
    "FsSymbolsStep",
    "GitHistoryStep",
    "extract_file_symbols",
    "resolve_workspace_root",
    "register",
]
