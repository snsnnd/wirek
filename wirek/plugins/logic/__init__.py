# -*- coding: utf-8 -*-
"""
业务逻辑插件包（logic）：
  - logic.script          — 行内 Python 业务逻辑节点（支持 ctx.call / ctx.ops / port / fail）
  - polyglot              — 支持 .sh / .ps1 / .js / .bat / .cmd 通过头部 @action JSON + stdio JSON 协议自动注册为积木
  - load_project_scripts  — 扫描项目 scripts/ 下全部受支持脚本自动注册业务积木
"""
from __future__ import annotations

from ...core.registry import PluginRegistry
from .decorator import load_project_scripts
from .polyglot import (
    POLYGLOT_SCRIPT_EXTS,
    SCRIPT_LANGUAGE_MAP,
    SUPPORTED_SCRIPT_EXTS,
    PolyglotScriptStepPlugin,
    load_polyglot_script,
    parse_polyglot_header,
)
from .runtime import LogicScriptStep

PACK_META = {
    "id": "logic",
    "name": "业务逻辑与脚本",
    "description": "编写 Python 业务逻辑（@action）与多语言脚本（.sh / .ps1 / .js / .bat / .cmd），通过统一协议自动注册为流程积木",
    "order": 5,
}


def register(registry: PluginRegistry) -> None:
    registry.register_step(LogicScriptStep())


__all__ = [
    "LogicScriptStep",
    "PACK_META",
    "POLYGLOT_SCRIPT_EXTS",
    "PolyglotScriptStepPlugin",
    "SCRIPT_LANGUAGE_MAP",
    "SUPPORTED_SCRIPT_EXTS",
    "load_polyglot_script",
    "load_project_scripts",
    "parse_polyglot_header",
    "register",
]
