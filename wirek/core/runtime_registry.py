# -*- coding: utf-8 -*-
"""
运行期最小注册表（RuntimeRegistry）
只保留执行引擎在跑图时真正需要的 4 张表：
  - StepPlugin       （步骤执行器）
  - ResourcePlugin   （资源连接驱动）
  - StepMiddleware   （步骤执行中间件链）
  - VarReducer       （并行分支变量合并策略）

不包含任何 Studio UI、端口样式、CLI/Router 挂载、MCP/Skill 文档或插件自动发现逻辑，
使执行引擎（wirek.core.engine）可以零依赖、轻量化独立运行。
"""
from __future__ import annotations

import threading
from typing import Any, Type

from .contracts import (
    ResourcePlugin,
    StepMiddleware,
    StepPlugin,
    VarReducer,
)


class RuntimeRegistry:
    """内核运行期最小注册表。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._steps: dict[str, StepPlugin] = {}
        self._step_middlewares: dict[str, tuple[int, StepMiddleware]] = {}
        self._var_reducers: dict[str, VarReducer] = {}
        self._resources: dict[str, Type[ResourcePlugin]] = {}
        self._step_conflicts: list[dict[str, str]] = []

    # ---- 注册接口 ----
    def register_step(self, step: StepPlugin, *, override: bool = False) -> None:
        if not step.action:
            raise ValueError(f"StepPlugin 缺少 action: {step}")
        with self._lock:
            prev = self._steps.get(step.action)
            if prev is not None and not override:
                prev_src = f"{type(prev).__module__}.{type(prev).__qualname__}"
                new_src = f"{type(step).__module__}.{type(step).__qualname__}"
                if prev_src != new_src:
                    self._step_conflicts.append({
                        "action": step.action,
                        "existing": prev_src,
                        "incoming": new_src,
                    })
            self._steps[step.action] = step

    def step_conflicts(self) -> list[dict[str, str]]:
        with self._lock:
            return list(self._step_conflicts)

    def declared_writes(self, action: str, params: dict[str, Any] | None = None) -> dict[str, str]:
        with self._lock:
            plugin = self._steps.get(str(action or ""))
        if plugin is None:
            return {}
        try:
            return dict(plugin.declared_writes(params or {}))
        except Exception:
            return {}

    def register_step_middleware(
        self,
        middleware_id: str,
        middleware: StepMiddleware,
        *,
        order: int = 100,
    ) -> None:
        """注册步骤执行中间件（按 order 从小到大包裹 execute），供插件在不改内核的情况下拦截/扩展执行。"""
        mid = str(middleware_id or "").strip()
        if not mid:
            raise ValueError("register_step_middleware 缺少 middleware_id")
        if not callable(middleware):
            raise ValueError(f"register_step_middleware({mid}) middleware 必须可调用")
        with self._lock:
            self._step_middlewares[mid] = (int(order), middleware)

    def get_step_middlewares(self) -> list[StepMiddleware]:
        with self._lock:
            ordered = sorted(self._step_middlewares.items(), key=lambda kv: (kv[1][0], kv[0]))
            return [fn for _, (_, fn) in ordered]

    def register_var_reducer(self, var_name: str, reducer: VarReducer) -> None:
        """注册并行分支变量合并策略，替代内核硬编码特例。"""
        key = str(var_name or "").strip()
        if not key:
            raise ValueError("register_var_reducer 缺少 var_name")
        if not callable(reducer):
            raise ValueError(f"register_var_reducer({key}) reducer 必须可调用")
        with self._lock:
            self._var_reducers[key] = reducer

    def get_var_reducer(self, var_name: str) -> VarReducer | None:
        with self._lock:
            return self._var_reducers.get(str(var_name or "").strip())

    def register_resource(self, resource_cls: Type[ResourcePlugin]) -> None:
        if not resource_cls.resource_type:
            raise ValueError(f"ResourcePlugin 缺少 resource_type: {resource_cls}")
        with self._lock:
            self._resources[resource_cls.resource_type] = resource_cls

    # ---- 查询接口 ----
    def get_step(self, action: str) -> StepPlugin:
        with self._lock:
            if action not in self._steps:
                raise KeyError(f"未注册的步骤插件: {action}")
            return self._steps[action]

    def has_step(self, action: str) -> bool:
        with self._lock:
            return action in self._steps

    def list_steps(self) -> list[dict[str, Any]]:
        with self._lock:
            return [s.describe() for s in self._steps.values()]

    def create_resource(self, resource_type: str) -> ResourcePlugin:
        with self._lock:
            if resource_type not in self._resources:
                raise KeyError(f"未注册的资源插件: {resource_type}")
            cls = self._resources[resource_type]
        return cls()

    def has_resource(self, resource_type: str) -> bool:
        with self._lock:
            return resource_type in self._resources

    def list_resources(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "resource_type": rtype,
                    "display_name": cls.display_name or rtype,
                    "description": cls.description,
                    "exclusive": bool(getattr(cls, "exclusive", False)),
                    "config_schema": cls.config_schema,
                }
                for rtype, cls in self._resources.items()
            ]

    def fork(self) -> RuntimeRegistry:
        """浅克隆当前运行期注册表，用于按次/按项目隔离步骤、中间件与资源。"""
        cloned = RuntimeRegistry()
        with self._lock:
            cloned._steps = dict(self._steps)
            cloned._step_middlewares = dict(self._step_middlewares)
            cloned._var_reducers = dict(self._var_reducers)
            cloned._resources = dict(self._resources)
            cloned._step_conflicts = [dict(c) for c in self._step_conflicts]
        return cloned
