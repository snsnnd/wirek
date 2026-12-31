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


def node_isolation_spec(node: dict[str, Any], plan: dict[str, Any]) -> dict[str, Any] | None:
    """解析节点级隔离声明；节点未声明时继承流程级默认，都没有则不隔离。

    支持三种写法：`workspace_isolation: auto|always|never`、`true/false`、
    或 `{workspace_isolation: auto, workspace_provider: git_worktree}`。
    """
    raw = node.get("workspace_isolation") if isinstance(node, dict) else None
    if raw is None and isinstance(node, dict) and isinstance(node.get("params"), dict):
        raw = node["params"].get("workspace_isolation")
    if raw is None and isinstance(plan, dict):
        raw = plan.get("workspace_isolation")
    if raw is None or raw is False or raw == "":
        return None
    spec: dict[str, Any] = dict(raw) if isinstance(raw, dict) else {"workspace_isolation": raw}
    sources = [node, node.get("params") if isinstance(node, dict) else None, plan]
    for key in ("workspace_provider", "keep_workspace"):
        if key in spec:
            continue
        for src in sources:
            if isinstance(src, dict) and src.get(key) not in (None, ""):
                spec[key] = src[key]
                break
    return spec


def open_isolation(
    spec: dict[str, Any],
    ctx: Any,
    base_dir: Path,
) -> tuple[WorkspaceHandle | None, dict[str, Any]]:
    """按声明开启隔离域；失败时安全降级为"不隔离"，不阻断节点执行。"""
    enabled, mode = resolve_isolation(spec, ctx, base_dir)
    info: dict[str, Any] = {"mode": mode, "opened": False}
    if not enabled:
        return None, info
    provider = get_workspace_provider(str(spec.get("workspace_provider") or _DEFAULT_PROVIDER))
    if provider is None:
        info["error"] = "provider 未注册"
        return None, info
    handle, err = provider.create(base_dir, spec)
    if handle is None:
        info["error"] = err or "创建隔离工作区失败"
        return None, info
    info.update({
        "opened": True,
        "provider": handle.provider,
        "path": str(handle.path),
        "base_commit": handle.base_commit,
        "base_tree": handle.base_tree,
        "baseline": handle.baseline,
    })
    return handle, info


def close_isolation(
    handle: WorkspaceHandle,
    info: dict[str, Any],
    *,
    keep: bool = False,
) -> dict[str, Any]:
    """采集隔离域改动并释放；采集失败不抛出，避免影响步骤本身的结论。"""
    provider = get_workspace_provider(handle.provider)
    if provider is not None:
        try:
            diff = provider.collect_diff(handle)
            if isinstance(diff, dict):
                info["changed_files"] = diff.get("changed_files") or []
                info["diff"] = str(diff.get("diff") or "")
        except Exception as exc:
            info["collect_error"] = str(exc)
        try:
            provider.release(handle, keep=keep)
        except Exception as exc:
            info["release_error"] = str(exc)
    info["kept"] = bool(keep)
    return info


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
