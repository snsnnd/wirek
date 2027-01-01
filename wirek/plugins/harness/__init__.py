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

from .arbitrate import HarnessArbitrateStep
from .coordination import HarnessGoalStep, HarnessSubagentStep, HarnessTodoStep
from .steps import (
    HarnessAgentStep,
    HarnessCompactStep,
    HarnessContextStep,
    HarnessKitStep,
    HarnessMcpStep,
    HarnessMemoryPolicyStep,
    HarnessMemoryStep,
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
    from wirek.adapters.mcp_server import register_builtin_mcp_tools
    from wirek.sdk.views import register_view_type
    from .extensions import build_harness_router, collect_harness_sessions_tree, register_harness_cli

    registry.register_step(HarnessAgentStep())
    registry.register_step(HarnessModelStep())
    registry.register_step(HarnessContextStep())
    registry.register_step(HarnessCompactStep())
    registry.register_step(HarnessGoalStep())
    registry.register_step(HarnessTodoStep())
    registry.register_step(HarnessSubagentStep())
    registry.register_step(HarnessArbitrateStep())
    registry.register_step(HarnessKitStep())
    registry.register_step(HarnessMemoryStep())
    registry.register_step(HarnessMemoryPolicyStep())
    registry.register_step(HarnessSkillStep())
    registry.register_step(HarnessMcpStep())
    register_builtin_mcp_tools(registry, pack_id="harness")
    registry.catalog.register_port_spec("cap", label="能力", position="top", tone="violet", dashed=False, description="挂载能力工具/Skill/MCP")
    register_view_type(
        "harness_chat",
        label="Agent 对话与轨迹",
        description="Harness Agent/Model 的对话回复、思考过程、工具调用轨迹与 Token 用量",
    )
    register_view_type(
        "harness_arbitrate",
        label="多分支仲裁卡片",
        description="并行 Agent / Worktree 分支的通过率、文件冲突检测与裁决结论",
    )
    registry.catalog.register_port_spec("hook", label="钩子", position="top", tone="amber", dashed=True, description="挂载工具执行前/后拦截钩子")
    registry.catalog.register_router_hook("harness_sessions_api", build_harness_router)
    registry.catalog.register_cli_hook("harness_cli", register_harness_cli)
    registry.catalog.register_project_tree_hook("harness_sessions", collect_harness_sessions_tree, pack_id="harness")
    registry.catalog.register_watch_dir_hook("harness_sessions", ".harness/sessions", "*.json", pack_id="harness")


__all__ = [
    "PACK_META",
    "HarnessAgentStep",
    "HarnessModelStep",
    "HarnessContextStep",
    "HarnessCompactStep",
    "HarnessGoalStep",
    "HarnessTodoStep",
    "HarnessSubagentStep",
    "HarnessArbitrateStep",
    "HarnessKitStep",
    "HarnessMemoryPolicyStep",
    "HarnessMemoryStep",
    "HarnessSkillStep",
    "HarnessMcpStep",
    "register",
]
