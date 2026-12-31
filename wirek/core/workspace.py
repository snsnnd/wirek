# -*- coding: utf-8 -*-
"""工作区隔离域（内核能力）。

并行执行时，同一个工作区被多路同时改写会互相覆盖。内核为此定义一个通用的
隔离域扩展点：由 provider 负责「创建隔离工作区 / 采集改动 / 释放」，
内核只负责在合适的时机解析策略并把隔离目录注入运行上下文。

契约与实现分离：
  - 内核：本模块（协议、注册表、并行判定），不认识 git、容器或任何具体技术
  - 插件：注册具体 provider（如 git worktree），供任意节点复用

这样任何插件（shell、脚本、文件读写……）都能在并行分支里获得隔离，
而不是每个插件各写一套。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ISOLATION_MODES = ("auto", "always", "never")
_DEFAULT_PROVIDER = "git_worktree"


@dataclass
class WorkspaceHandle:
    """一个隔离工作区的句柄，由 provider 创建并负责释放。"""

    provider: str
    path: Path
    base_commit: str = ""
    base_tree: str = ""
    baseline: str = ""
    meta: dict[str, Any] = field(default_factory=dict)


class WorkspaceProvider(ABC):
    """隔离域 provider 契约。内核只依赖这四个方法。"""

    name: str = ""
    label: str = ""

    @abstractmethod
    def available(self, repo_dir: Path) -> tuple[bool, str]:
        """当前目录能否用该 provider 隔离，返回 (可用, 原因)。"""

    @abstractmethod
    def create(self, repo_dir: Path, params: dict[str, Any] | None = None) -> tuple[WorkspaceHandle | None, str]:
        """创建隔离工作区，返回 (句柄, 错误)。"""

    @abstractmethod
    def collect_diff(self, handle: WorkspaceHandle) -> dict[str, Any]:
        """采集隔离工作区相对基线的改动（changed_files / diff / 指纹）。"""

    @abstractmethod
    def release(self, handle: WorkspaceHandle, *, keep: bool = False) -> None:
        """释放隔离工作区；keep=True 表示保留目录供人工检查。"""


_PROVIDERS: dict[str, WorkspaceProvider] = {}
_PROVIDER_FACTORIES: dict[str, Callable[[], WorkspaceProvider | None]] = {}


def register_workspace_provider(provider: WorkspaceProvider) -> None:
    _PROVIDERS[str(provider.name)] = provider


def register_workspace_provider_factory(name: str, factory: Callable[[], WorkspaceProvider | None]) -> None:
    """延迟加载 provider（避免内核启动时强依赖某个插件包）。"""
    _PROVIDER_FACTORIES[str(name)] = factory


def get_workspace_provider(name: str = "") -> WorkspaceProvider | None:
    key = str(name or _DEFAULT_PROVIDER).strip() or _DEFAULT_PROVIDER
    provider = _PROVIDERS.get(key)
    if provider is not None:
        return provider
    factory = _PROVIDER_FACTORIES.get(key)
    if factory is None:
        return None
    try:
        provider = factory()
    except Exception:
        return None
    if provider is not None:
        _PROVIDERS[key] = provider
    return provider


def list_workspace_providers() -> list[dict[str, str]]:
    out = []
    for name, provider in _PROVIDERS.items():
        out.append({"name": name, "label": provider.label or name})
    return out


def resolve_isolation(params: dict[str, Any], ctx: Any, base_dir: Path) -> tuple[bool, str]:
    """决定本次是否启用隔离域：auto 时按「是否处于并行上下文」判定。

    auto 判定顺序：目录可隔离 → 当前处于并行分支 → 流程存在并行扇出。
    串行执行时不引入额外开销，这是"auto"和"always"的关键区别。
    """
    raw = params.get("workspace_isolation", params.get("git_worktree", "auto"))
    if isinstance(raw, bool):
        mode = "always" if raw else "never"
    else:
        mode = str(raw or "auto").strip().lower() or "auto"
    if mode not in ISOLATION_MODES:
        mode = "auto"
    if mode != "auto":
        return mode == "always", mode

    provider = get_workspace_provider(str(params.get("workspace_provider") or _DEFAULT_PROVIDER))
    if provider is None:
        return False, "auto:no_provider"
    ok, why = provider.available(base_dir)
    if not ok:
        return False, f"auto:{why}"

    branch = str(getattr(ctx, "current_branch", "") or "").strip()
    if branch:
        return True, f"auto:branch({branch})"

    graph = getattr(ctx, "graph", {}) or {}
    nodes = graph.get("nodes") if isinstance(graph, dict) else None
    if isinstance(nodes, dict):
        for nd in nodes.values():
            if isinstance(nd, dict) and nd.get("parallel"):
                return True, "auto:parallel_graph"
    return False, "auto:serial"
