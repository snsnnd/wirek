# -*- coding: utf-8 -*-
"""通用微内核执行引擎包（graph / validator / runner），保持原有公共入口 100% 兼容。"""
from __future__ import annotations

from .graph import (
    DEFAULT_MAX_LOOPS,
    DEFAULT_MAX_PARALLEL_WORKERS,
    DEFAULT_MAX_STEPS,
    _BUILTIN_ACTIONS,
    _detect_cycles,
    _diff_snapshots,
    _enrich_image_previews,
    _exec_with_timeout,
    _find_undefined_vars,
    _nearest_rank_percentile,
    _GuardedVars,
    normalize_graph,
)
from .runner import EXTERNAL_ORIGINS, RUN_ORIGINS, GenericEngine, normalize_run_origin
from .validator import validate_plan_graph

__all__ = [
    "DEFAULT_MAX_LOOPS",
    "DEFAULT_MAX_PARALLEL_WORKERS",
    "DEFAULT_MAX_STEPS",
    "EXTERNAL_ORIGINS",
    "GenericEngine",
    "RUN_ORIGINS",
    "normalize_graph",
    "normalize_run_origin",
    "validate_plan_graph",
]
