# -*- coding: utf-8 -*-
"""Agent Harness v2 插件包：极简 4 积木 + 环境配置继承。

核心可见节点（添加节点 → Agent Harness）：
- `harness.agent`   — 标准一键 Agent Loop（横向 in -> out，顶部 cap / hook）
- `harness.model`   — 单步模型推理（单次会话 / 换模型接力 / 配合 control.while 自建 Loop）
- `harness.context` — 独立上下文/记忆盒（默认继承环境配置，支持节点显式覆盖与 .harness/sessions/ 落盘）
- `harness.kit`     — 能力包入口卡（串联/并联渐进式展开）

内部资产卡（hidden_in_palette=True，由顶部「MCP / Skills」菜单点选生成）：
- `harness.skill`   — Skill 资产卡
- `harness.mcp`     — MCP 工具资产卡
"""

from __future__ import annotations

from wirek.core.registry import PluginRegistry

from .steps import (
    HarnessAgentStep,
    HarnessContextStep,
    HarnessKitStep,
    HarnessMcpStep,
    HarnessModelStep,
    HarnessSkillStep,
)

PACK_META = {
    "id": "harness",
    "name": "Agent Harness",
    "description": "白盒 Agent 极简编排积木：Agent Loop / 单步 Model / 独立上下文盒 / 渐进式能力包 Kit",
    "order": 13,
}


def register(registry: PluginRegistry) -> None:
    registry.register_step(HarnessAgentStep())
    registry.register_step(HarnessModelStep())
    registry.register_step(HarnessContextStep())
    registry.register_step(HarnessKitStep())
    registry.register_step(HarnessSkillStep())
    registry.register_step(HarnessMcpStep())


__all__ = [
    "PACK_META",
    "HarnessAgentStep",
    "HarnessModelStep",
    "HarnessContextStep",
    "HarnessKitStep",
    "HarnessSkillStep",
    "HarnessMcpStep",
    "register",
]
