# -*- coding: utf-8 -*-
"""
业务逻辑插件包（logic）：
  - logic.script          — 行内 Python 业务逻辑节点（支持 ctx.call / ctx.ops / port / fail）
  - @action(...)          — 将普通 Python 函数自动转为带 JSON Schema 的积木步骤
  - load_project_scripts  — 扫描项目 scripts/*.py 自动注册业务积木
"""
from __future__ import annotations

from ...core.registry import PluginRegistry
from .decorator import FunctionStepPlugin, action, infer_params_schema, load_project_scripts
from .runtime import LogicFailError, LogicScriptStep, PortReturn, fail, port, wrap_return_value

PACK_META = {
    "id": "logic",
    "name": "业务逻辑与脚本",
    "description": "直接编写 Python 业务逻辑、通过 ctx.call / ctx.ops 调用任意插件，并用 @action 将函数自动注册为积木",
    "order": 5,
}


def register(registry: PluginRegistry) -> None:
    registry.register_step(LogicScriptStep())


__all__ = [
    "FunctionStepPlugin",
    "LogicFailError",
    "LogicScriptStep",
    "PACK_META",
    "PortReturn",
    "action",
    "fail",
    "infer_params_schema",
    "load_project_scripts",
    "port",
    "register",
    "wrap_return_value",
]
