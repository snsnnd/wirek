# -*- coding: utf-8 -*-
"""
多语言项目脚本协议（Polyglot Script Protocol）：
支持在项目 scripts/ 目录下编写 .sh / .ps1 / .js / .bat / .cmd 脚本，
通过文件头部注释中的 @action JSON 元数据自动注册为 wirek 积木节点。

头部声明格式（单行或多行均可）：
  Shell / PowerShell (.sh / .ps1):
      # @action {"name": "net.ping", "label": "Ping 检测", "params": {"host": {"type": "string", "required": true}}}
  JavaScript (.js):
      // @action {"name": "parse.csv", "label": "解析 CSV", "params": {"text": {"type": "string", "required": true}}}
  Windows Batch (.bat / .cmd):
      :: @action {"name": "win.service", "label": "服务检查", "params": {"name": {"type": "string", "required": true}}}

运行时数据契约（复用 SubprocessStepPlugin）：
  - 输入：stdin 传入 JSON {"action": ..., "params": {...}, "vars": {...}}；
          同时注入环境变量 WIREK_ACTION / WIREK_PARAMS_JSON / WIREK_VARS_JSON / WIREK_PARAM_<KEY>
  - 输出：stdout 打印完整协议 JSON 或纯业务 JSON 对象（或普通文本），退出码非 0 视为失败。
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
from pathlib import Path
from typing import Any

from ...core.contracts import StepPlugin
from ...sdk.subprocess_step import SubprocessStepPlugin

POLYGLOT_SCRIPT_EXTS: tuple[str, ...] = (".sh", ".ps1", ".js", ".bat", ".cmd")
SUPPORTED_SCRIPT_EXTS: tuple[str, ...] = (".py",) + POLYGLOT_SCRIPT_EXTS

SCRIPT_LANGUAGE_MAP: dict[str, str] = {
    ".py": "python",
    ".sh": "shell",
    ".ps1": "powershell",
    ".js": "javascript",
    ".bat": "batch",
    ".cmd": "batch",
}

_COMMENT_LINE_RE = re.compile(r"^\s*(?:#|//|::|rem\b)\s?(.*)$", re.IGNORECASE)
_ACTION_MARKER_RE = re.compile(r"^@action\b\s*(.*)$", re.IGNORECASE)
_ENV_KEY_SANITIZE_RE = re.compile(r"[^0-9A-Za-z_]+")


def _strip_comment_prefix(line: str) -> str | None:
    m = _COMMENT_LINE_RE.match(line)
    if not m:
        return None
    return m.group(1)


def _normalize_params_schema(meta: dict[str, Any]) -> dict[str, Any]:
    """将 @action 中的 params_schema 或简写 params 规范化为标准 JSON Schema。"""
    if isinstance(meta.get("params_schema"), dict):
        schema = dict(meta["params_schema"])
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        return schema

    raw_params = meta.get("params")
    if not isinstance(raw_params, dict):
        return {"type": "object", "properties": {}}

    props: dict[str, Any] = {}
    required: list[str] = []
    for key, spec in raw_params.items():
        pname = str(key or "").strip()
        if not pname:
            continue
        if isinstance(spec, str):
            props[pname] = {"type": spec.strip() or "string", "title": pname}
            required.append(pname)
        elif isinstance(spec, dict):
            field = dict(spec)
            is_req = bool(field.pop("required", False))
            field.setdefault("title", pname)
            props[pname] = field
            if is_req and pname not in required:
                required.append(pname)
        else:
            props[pname] = {"title": pname, "default": spec}

    out: dict[str, Any] = {"type": "object", "properties": props}
    if required:
        out["required"] = required
    return out


def parse_polyglot_header(source: str, filename: str = "") -> tuple[dict[str, Any] | None, str]:
    """解析非 Python 脚本头部注释中的 @action JSON 元数据。

    返回 (meta_dict | None, error_message)：
      - 若脚本不包含 @action 声明，返回 (None, "")（视为普通辅助脚本，不报错）。
      - 若包含 @action 但 JSON 格式错误或缺少 name，返回 (None, 错误说明)。
    """
    lines = (source or "").splitlines()
    # 扫描前 80 行头部区域（跳过 shebang / 空行 / 前置注释）
    scan_limit = min(len(lines), 80)
    idx = 0
    while idx < scan_limit:
        raw_line = lines[idx]
        stripped_comment = _strip_comment_prefix(raw_line)
        if stripped_comment is None:
            idx += 1
            continue
        marker = _ACTION_MARKER_RE.match(stripped_comment.strip())
        if not marker:
            idx += 1
            continue

        # 找到 @action 声明，收集单行或多行注释中的 JSON 片段
        chunks: list[str] = []
        first_rest = marker.group(1).strip()
        if first_rest:
            chunks.append(first_rest)

        cursor = idx + 1
        while cursor < len(lines):
            # 尝试解析当前已收集片段
            candidate = "\n".join(chunks).strip()
            if candidate:
                try:
                    parsed = json.loads(candidate)
                    return _validate_action_meta(parsed, filename)
                except json.JSONDecodeError:
                    pass
            next_comment = _strip_comment_prefix(lines[cursor])
            if next_comment is None:
                break
            chunks.append(next_comment)
            cursor += 1

        candidate = "\n".join(chunks).strip()
        if not candidate:
            return None, "@action 声明缺少 JSON 元数据对象"
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError as exc:
            return None, f"@action 元数据 JSON 语法错误 (第 {idx + 1} 行附近): {exc.msg}"
        return _validate_action_meta(parsed, filename)

    return None, ""


def _validate_action_meta(parsed: Any, filename: str) -> tuple[dict[str, Any] | None, str]:
    if not isinstance(parsed, dict):
        return None, "@action 元数据必须是 JSON 对象"
    act_name = str(parsed.get("name") or "").strip()
    if not act_name:
        return None, "@action 元数据缺少必填字段 'name'（例如 \"ops.ping\"）"

    stem = Path(filename).stem if filename else act_name.split(".")[-1]
    ports_raw = parsed.get("ports")
    ports = [str(p).strip() for p in ports_raw if str(p).strip()] if isinstance(ports_raw, list) else ["out"]
    if not ports:
        ports = ["out"]

    timeout_raw = parsed.get("timeout_s", 30.0)
    try:
        timeout_s = float(timeout_raw)
    except (TypeError, ValueError):
        return None, f"@action 元数据 timeout_s 必须是数字: {timeout_raw!r}"

    meta: dict[str, Any] = {
        "name": act_name,
        "label": str(parsed.get("label") or stem).strip() or stem,
        "group": str(parsed.get("group") or "自定义逻辑").strip() or "自定义逻辑",
        "description": str(parsed.get("description") or "").strip(),
        "ports": ports,
        "timeout_s": max(0.1, timeout_s),
        "params_schema": _normalize_params_schema(parsed),
    }
    if "interpreter" in parsed and parsed["interpreter"]:
        meta["interpreter"] = parsed["interpreter"]
    return meta, ""


def resolve_script_command(script_path: Path, interpreter: Any = None) -> list[str]:
    """根据脚本后缀或自定义 interpreter 构造跨平台执行命令。"""
    target = str(script_path.resolve())
    if interpreter:
        if isinstance(interpreter, list):
            parts = [str(x).strip() for x in interpreter if str(x).strip()]
            if parts:
                return parts + [target]
        elif isinstance(interpreter, str) and interpreter.strip():
            return shlex.split(interpreter.strip()) + [target]

    ext = script_path.suffix.lower()
    if ext == ".sh":
        runner = shutil.which("bash") or shutil.which("sh") or "bash"
        if os.name == "nt":
            # Prefer Git Bash if available alongside git.exe
            git_exe = shutil.which("git")
            if git_exe:
                git_root = Path(git_exe).resolve().parent.parent
                for cand in (git_root / "bin" / "bash.exe", git_root / "usr" / "bin" / "bash.exe"):
                    if cand.is_file():
                        runner = str(cand)
                        break
            low_runner = runner.lower().replace("/", "\\")
            if "\\system32\\bash.exe" in low_runner or "\\windowsapps\\bash.exe" in low_runner:
                # WSL bash expects /mnt/<drive>/... paths rather than Windows backslashes
                resolved = script_path.resolve()
                drive = resolved.drive.rstrip(":").lower()
                if drive:
                    rel_posix = "/".join(resolved.parts[1:])
                    target = f"/mnt/{drive}/{rel_posix}"
            else:
                target = script_path.resolve().as_posix()
        return [runner, target]
    if ext == ".js":
        runner = shutil.which("node") or "node"
        return [runner, target]
    if ext == ".ps1":
        runner = shutil.which("pwsh") or shutil.which("powershell") or "pwsh"
        return [runner, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", target]
    if ext in (".bat", ".cmd"):
        if os.name == "nt":
            return ["cmd", "/c", target]
        return ["cmd", "/c", target]
    return [target]


class PolyglotScriptStepPlugin(SubprocessStepPlugin):
    """由项目 scripts/ 下的非 Python 脚本自动生成的 StepPlugin。"""

    def __init__(
        self,
        script_path: Path,
        meta: dict[str, Any],
        *,
        project_root: Path | None = None,
    ) -> None:
        self._script_path = Path(script_path).resolve()
        self._interpreter = meta.get("interpreter")
        self.action = str(meta["name"])
        self.label = str(meta.get("label") or self._script_path.stem)
        self.group = str(meta.get("group") or "自定义逻辑")
        self.description = str(meta.get("description") or "")
        self.ports = list(meta.get("ports") or ["out"])
        self.params_schema = dict(meta.get("params_schema") or {"type": "object", "properties": {}})
        self.timeout_s = float(meta.get("timeout_s") or 30.0)
        self.cwd = str(project_root.resolve()) if project_root is not None else str(self._script_path.parent)
        self.command = resolve_script_command(self._script_path, self._interpreter)

    def build_command(self, ctx: Any, params: dict[str, Any]) -> list[str]:
        return resolve_script_command(self._script_path, self._interpreter)

    def build_env(self, ctx: Any, params: dict[str, Any]) -> dict[str, str]:
        env = dict(os.environ)
        vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
        env["WIREK_ACTION"] = self.action
        env["WIREK_PARAMS_JSON"] = json.dumps(params or {}, ensure_ascii=False, default=str)
        env["WIREK_VARS_JSON"] = json.dumps(vars_map, ensure_ascii=False, default=str)
        env["WIREK_SCRIPT_DIR"] = str(self._script_path.parent)
        for k, v in (params or {}).items():
            if isinstance(v, (str, int, float, bool)):
                safe_key = _ENV_KEY_SANITIZE_RE.sub("_", str(k).strip()).upper().strip("_")
                if safe_key:
                    env[f"WIREK_PARAM_{safe_key}"] = "true" if v is True else ("false" if v is False else str(v))
        return env


def load_polyglot_script(
    script_path: Path,
    *,
    project_root: Path | None = None,
) -> tuple[list[StepPlugin], str]:
    """解析单个非 Python 脚本并返回 (StepPlugin 列表, 错误信息)。"""
    p = Path(script_path)
    try:
        source = p.read_text(encoding="utf-8-sig")
    except Exception as exc:
        return [], f"读取脚本失败: {exc}"
    meta, err = parse_polyglot_header(source, p.name)
    if err:
        return [], err
    if meta is None:
        return [], ""
    return [PolyglotScriptStepPlugin(p, meta, project_root=project_root)], ""
