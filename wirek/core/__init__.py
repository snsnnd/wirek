# -*- coding: utf-8 -*-
"""wirek 通用自动化微内核包（仅暴露内核原语、上下文、最小注册表与执行引擎）。"""
from .assertions import eval_condition
from .context import CancelToken, RunContext
from .contracts import (
    Actor,
    Attachment,
    EntityMeta,
    ImporterPlugin,
    InputHandler,
    Metric,
    ResourcePlugin,
    ResultListener,
    StepMiddleware,
    StepPlugin,
    StepResult,
    VarReducer,
    classify_execution_status,
    classify_run_status,
    record_ok,
)
from .engine import GenericEngine, normalize_graph
from .expr import check_expr_syntax, safe_eval_expr
from .proc_exec import ManagedProcResult, kill_process_tree, run_subprocess_managed
from .registry import (
    PluginRegistry,
    RuntimeRegistry,
    get_default_registry,
    load_plugin_dirs,
    reload_default_registry,
    save_plugin_dirs,
)
from .resource_locks import ResourceLockManager, derive_resource_lock_key, get_resource_lock_manager
from .storage import LocalFileStorage, StorageBackend
from .utils import default_root_dir, redact_sensitive, redact_text, validate_json_schema, validate_params

__all__ = [
    "Actor",
    "Attachment",
    "CancelToken",
    "EntityMeta",
    "GenericEngine",
    "ImporterPlugin",
    "InputHandler",
    "LocalFileStorage",
    "ManagedProcResult",
    "Metric",
    "PluginRegistry",
    "ResourceLockManager",
    "ResourcePlugin",
    "ResultListener",
    "RunContext",
    "RuntimeRegistry",
    "StepMiddleware",
    "StepPlugin",
    "StepResult",
    "StorageBackend",
    "VarReducer",
    "check_expr_syntax",
    "classify_execution_status",
    "classify_run_status",
    "default_root_dir",
    "derive_resource_lock_key",
    "eval_condition",
    "get_default_registry",
    "get_resource_lock_manager",
    "kill_process_tree",
    "load_plugin_dirs",
    "normalize_graph",
    "record_ok",
    "redact_sensitive",
    "redact_text",
    "reload_default_registry",
    "run_subprocess_managed",
    "safe_eval_expr",
    "save_plugin_dirs",
    "validate_json_schema",
    "validate_params",
]
