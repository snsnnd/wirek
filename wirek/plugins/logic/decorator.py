# -*- coding: utf-8 -*-
"""项目脚本自动发现与加载器（load_project_scripts）。"""
from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path
from typing import Any

from ...core.contracts import StepPlugin
from ...core.registry import PluginRegistry
from ...sdk.action import FunctionStepPlugin
from .polyglot import POLYGLOT_SCRIPT_EXTS, SUPPORTED_SCRIPT_EXTS, load_polyglot_script


def load_project_scripts(
    scripts_dir: Path,
    registry: PluginRegistry,
    *,
    pack_id: str = "project_scripts",
    pack_name: str = "项目自定义脚本",
    ignore_errors: bool = True,
) -> list[str]:
    """扫描项目 scripts/（支持 .py 及 .sh/.ps1/.js/.bat/.cmd），自动加载并注册全部 @action 积木。"""
    sdir = Path(scripts_dir)
    if not sdir.is_dir():
        return []
    project_root = sdir.parent
    registered: list[str] = []
    pack_meta = {
        "id": pack_id,
        "name": pack_name,
        "description": "项目 scripts/ 自动注册的业务积木（支持 .py / .sh / .ps1 / .js / .bat / .cmd）",
        "locked": True,
        "order": 15,
    }

    for script_file in sorted(sdir.rglob("*")):
        if not script_file.is_file():
            continue
        ext = script_file.suffix.lower()
        if ext not in SUPPORTED_SCRIPT_EXTS:
            continue
        rel_parts = script_file.relative_to(sdir).parts
        if any(part.startswith("_") or part.startswith(".") or part == "__pycache__" for part in rel_parts):
            continue
        rel_posix = script_file.relative_to(sdir).as_posix()

        file_steps: list[StepPlugin] = []
        if ext == ".py":
            digest = hashlib.sha1(str(script_file.resolve()).encode("utf-8")).hexdigest()[:10]
            mod_name = f"wirek_user_script_{script_file.stem}_{digest}"
            spec = importlib.util.spec_from_file_location(mod_name, script_file)
            if spec is None or spec.loader is None:
                continue
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            try:
                spec.loader.exec_module(mod)
            except Exception as exc:
                sys.modules.pop(mod_name, None)
                if not ignore_errors:
                    raise
                registry.catalog.record_load_error(f"project_script:{rel_posix}", f"{type(exc).__name__}: {exc}")
                continue
            for obj in vars(mod).values():
                step_obj = getattr(obj, "_wirek_step", None)
                if isinstance(step_obj, StepPlugin):
                    file_steps.append(step_obj)
        elif ext in POLYGLOT_SCRIPT_EXTS:
            steps, err = load_polyglot_script(script_file, project_root=project_root)
            if err:
                if not ignore_errors:
                    raise ValueError(f"{rel_posix}: {err}")
                registry.catalog.record_load_error(f"project_script:{rel_posix}", err)
                continue
            file_steps.extend(steps)

        if file_steps:
            def _reg_fn(r: PluginRegistry, steps: list[StepPlugin] = file_steps) -> None:
                for st in steps:
                    r.register_step(st)

            registry._invoke_register(pack_id, _reg_fn, pack_meta)
            registered.extend(st.action for st in file_steps)
    return registered
