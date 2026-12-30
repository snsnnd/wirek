# -*- coding: utf-8 -*-
"""
零依赖 AST / 结构化符号索引模块（workspace.symbols）。

支持：
  - Python (`.py`)：基于标准库 `ast` 精准提取类、方法、函数（含 async）、参数签名与起止行号；
  - C/C++ / TypeScript / JavaScript / Go / Rust / Java / C#：基于结构化正则提取类/结构体/枚举/接口/函数/组件与行号；
  - 支持单文件 `outline` 与工作区级 `search`（自动复用 `.gitignore` 与默认忽略目录裁剪）。
"""
from __future__ import annotations

import ast
import os
import re
import time
from pathlib import Path
from typing import Any

from wirek.core.contracts import StepPlugin, StepResult

_PY_EXTS = frozenset({".py", ".pyi"})
_CODE_EXTS = _PY_EXTS | frozenset({
    ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs",
    ".cpp", ".cc", ".cxx", ".c", ".h", ".hpp", ".hh",
    ".go", ".rs", ".java", ".cs",
})

_TS_PATTERNS = [
    ("interface", re.compile(r"^\s*(?:export\s+)?(?:default\s+)?interface\s+([A-Za-z_]\w*)")),
    ("type", re.compile(r"^\s*(?:export\s+)?type\s+([A-Za-z_]\w*)\s*=")),
    ("enum", re.compile(r"^\s*(?:export\s+)?(?:const\s+)?enum\s+([A-Za-z_]\w*)")),
    ("class", re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_]\w*)")),
    ("function", re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s+([A-Za-z_]\w*)\s*\(")),
    ("const_fn", re.compile(r"^\s*(?:export\s+)?const\s+([A-Za-z_]\w*)\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_]\w*)\s*=>")),
    ("const_obj", re.compile(r"^\s*(?:export\s+)?const\s+([A-Za-z_]\w*(?:Api|Client|Store|Service|Config|Routes))\s*=")),
]

_CPP_PATTERNS = [
    ("namespace", re.compile(r"^\s*namespace\s+([A-Za-z_][\w:]*)\s*\{")),
    ("class", re.compile(r"^\s*(?:class|struct)\s+(?:[A-Za-z_]\w*\s+)?([A-Za-z_]\w*)\s*(?:final\s*)?(?::|\{)")),
    ("enum", re.compile(r"^\s*enum\s+(?:class\s+)?([A-Za-z_]\w*)\s*(?::|\{)")),
    ("method", re.compile(r"^\s*(?:[\w:<>*&\s]+?\s+)?([A-Za-z_]\w*::[A-Za-z_~]\w*)\s*\([^;]*$")),
    ("function", re.compile(r"^\s*(?:static\s+|inline\s+|virtual\s+|constexpr\s+|explicit\s+)*(?:[\w:<>*&]+\s+)+([A-Za-z_]\w*)\s*\([^;]*\{?\s*$")),
]

_GENERIC_PATTERNS = {
    ".go": [
        ("struct", re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+(?:struct|interface)\b")),
        ("function", re.compile(r"^\s*func\s+(?:\([^)]+\)\s*)?([A-Za-z_]\w*)\s*\(")),
    ],
    ".rs": [
        ("struct", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait)\s+([A-Za-z_]\w*)")),
        ("impl", re.compile(r"^\s*impl(?:<[^>]+>)?\s+([A-Za-z_][\w:<>]*)")),
        ("function", re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)\s*[<(]")),
    ],
    ".java": [
        ("class", re.compile(r"^\s*(?:public|private|protected)?\s*(?:abstract\s+|final\s+)?(?:class|interface|enum|record)\s+([A-Za-z_]\w*)")),
        ("method", re.compile(r"^\s*(?:public|private|protected)\s+(?:static\s+|final\s+|synchronized\s+)*[\w<>\[\]]+\s+([A-Za-z_]\w*)\s*\(")),
    ],
    ".cs": [
        ("class", re.compile(r"^\s*(?:public|private|protected|internal)?\s*(?:abstract\s+|sealed\s+|static\s+|partial\s+)*(?:class|interface|struct|enum|record)\s+([A-Za-z_]\w*)")),
        ("method", re.compile(r"^\s*(?:public|private|protected|internal)\s+(?:static\s+|async\s+|virtual\s+|override\s+)*[\w<>\[\]?]+\s+([A-Za-z_]\w*)\s*\(")),
    ],
}

_CPP_KEYWORDS = frozenset({"if", "for", "while", "switch", "catch", "return", "sizeof", "alignof", "else"})


def _extract_python_symbols(text: str) -> list[dict[str, Any]]:
    symbols: list[dict[str, Any]] = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return symbols

    def _visit(nodes: list[ast.stmt], parent: str = "") -> None:
        for node in nodes:
            if isinstance(node, ast.ClassDef):
                qname = f"{parent}.{node.name}" if parent else node.name
                symbols.append({
                    "kind": "class",
                    "name": node.name,
                    "qualified_name": qname,
                    "line": node.lineno,
                    "end_line": getattr(node, "end_lineno", node.lineno),
                    "signature": f"class {node.name}",
                })
                _visit(node.body, qname)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qname = f"{parent}.{node.name}" if parent else node.name
                kind = "method" if parent else "function"
                prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
                args = [a.arg for a in node.args.args]
                sig = f"{prefix} {node.name}({', '.join(args[:8])}{'...' if len(args) > 8 else ''})"
                symbols.append({
                    "kind": kind,
                    "name": node.name,
                    "qualified_name": qname,
                    "line": node.lineno,
                    "end_line": getattr(node, "end_lineno", node.lineno),
                    "signature": sig,
                })

    _visit(tree.body)
    return symbols


def extract_file_symbols(fp: Path) -> list[dict[str, Any]]:
    ext = fp.suffix.lower()
    if ext not in _CODE_EXTS:
        return []
    try:
        if fp.stat().st_size > 2 * 1024 * 1024:
            return []
        text = fp.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return []

    if ext in _PY_EXTS:
        return _extract_python_symbols(text)

    if ext in (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"):
        pats = _TS_PATTERNS
    elif ext in (".cpp", ".cc", ".cxx", ".c", ".h", ".hpp", ".hh"):
        pats = _CPP_PATTERNS
    else:
        pats = _GENERIC_PATTERNS.get(ext, [])

    out: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith(("//", "/*", "*", "#")):
            continue
        for kind, rx in pats:
            m = rx.match(line)
            if not m:
                continue
            name = m.group(1)
            if name in _CPP_KEYWORDS or (kind == "function" and name in ("if", "else", "for", "while", "switch")):
                continue
            key = (lineno, name)
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "kind": kind,
                "name": name,
                "qualified_name": name,
                "line": lineno,
                "end_line": lineno,
                "signature": stripped[:140],
            })
            break
    return out


class FsSymbolsStep(StepPlugin):
    action = "fs.symbols"
    label = "提取代码符号索引"
    group = "工作区与文件"
    lane = "workspace"
    color = "#0d9488"
    ports = ["out", "fail"]
    description = (
        "零依赖 AST / 结构化代码符号索引：mode=outline 列出单个文件的类/函数/方法/接口及行号；"
        "mode=search 在工作区（自动遵循 .gitignore）按符号名快速定位定义位置。"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "mode": {
                "type": "string",
                "title": "查询模式",
                "enum": ["outline", "search"],
                "default": "outline",
            },
            "path": {"type": "string", "title": "目标文件或子目录（默认 .）", "default": "."},
            "query": {"type": "string", "title": "符号名关键词或正则（mode=search 必填）"},
            "kind": {"type": "string", "title": "可选类型过滤（class / function / method / interface / struct）"},
            "max_results": {"type": "integer", "title": "最大返回符号数", "default": 80},
            "workspace": {"type": "string", "title": "目标工作区别名 (可选，默认 default)"},
            "root": {"type": "string", "title": "覆写工作区根路径 (可选)"},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        from . import _is_ignored, _load_gitignore_patterns, _safe_path, resolve_workspace_root

        t0 = time.monotonic()
        root = resolve_workspace_root(ctx, str(params.get("root") or ""), str(params.get("workspace") or ""))
        mode = str(params.get("mode") or "outline").strip().lower()
        rel_path = str(params.get("path") or ".").strip() or "."
        target, err = _safe_path(root, rel_path)
        if err or target is None:
            return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=err)
        if not target.exists():
            return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=f"路径不存在: {rel_path}")

        kind_filter = str(params.get("kind") or "").strip().lower()
        max_results = max(1, min(300, int(params.get("max_results") or 80)))

        if mode == "outline":
            if not target.is_file():
                return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error="outline 模式需要指定具体文件路径")
            syms = extract_file_symbols(target)
            if kind_filter:
                syms = [s for s in syms if s["kind"].lower() == kind_filter]
            syms = syms[:max_results]
            rel_f = target.relative_to(root).as_posix()
            return StepResult(
                ok=True,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="out",
                actual={"mode": "outline", "path": rel_f, "count": len(syms), "symbols": syms},
            )

        if mode == "search":
            query = str(params.get("query") or "").strip()
            if not query:
                return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error="search 模式需要提供 query")
            try:
                rx = re.compile(query, re.IGNORECASE)
            except re.error as exc:
                return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=f"正则表达式非法: {exc}")

            gi_patterns = _load_gitignore_patterns(root)
            matches: list[dict[str, Any]] = []
            files: list[Path] = [target] if target.is_file() else []
            if target.is_dir():
                for dirpath, dirnames, filenames in os.walk(target):
                    dp = Path(dirpath)
                    dirnames[:] = sorted(
                        d for d in dirnames
                        if not _is_ignored((dp / d).relative_to(root).as_posix(), d, True, gi_patterns)
                    )
                    for fn in sorted(filenames):
                        fp = dp / fn
                        if fp.suffix.lower() not in _CODE_EXTS:
                            continue
                        rel_f = fp.relative_to(root).as_posix()
                        if _is_ignored(rel_f, fn, False, gi_patterns):
                            continue
                        files.append(fp)

            for fp in files:
                rel_f = fp.relative_to(root).as_posix()
                for sym in extract_file_symbols(fp):
                    if kind_filter and sym["kind"].lower() != kind_filter:
                        continue
                    if rx.search(sym["name"]) or rx.search(sym["qualified_name"]):
                        matches.append({"path": rel_f, **sym})
                        if len(matches) >= max_results:
                            break
                if len(matches) >= max_results:
                    break

            return StepResult(
                ok=True,
                duration_ms=int((time.monotonic() - t0) * 1000),
                next_port="out",
                actual={"mode": "search", "query": query, "count": len(matches), "symbols": matches},
            )

        return StepResult(ok=False, duration_ms=int((time.monotonic() - t0) * 1000), next_port="fail", error=f"不支持的 fs.symbols mode: {mode}")
