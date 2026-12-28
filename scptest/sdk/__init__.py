# -*- coding: utf-8 -*-
"""
TestHub Plugin SDK 公共入口

面向插件作者与项目脚本作者的轻量工具包（全部按需选用，零强制约束）：
  - 核心契约：StepPlugin, ResourcePlugin, ImporterPlugin, ResultListener, StepResult, Metric, Attachment
  - 逻辑原语：port, fail
  - 标准图表/波形协议：waveform, line_chart, histogram, bar_compare, validate_chart
  - 复用工具：ok, err, metric, retry, run_with_timeout, poll_until, require_params
  - 跨语言桥接：SubprocessStepPlugin（C/C++/Rust/Go/C#/Node.js 等 stdio JSON 插件）
"""
from __future__ import annotations

from ..core.contracts import (
    Attachment,
    ImporterPlugin,
    Metric,
    ResourcePlugin,
    ResultListener,
    StepPlugin,
    StepResult,
)
from ..core.registry import PluginRegistry
from ..plugins.logic.runtime import fail, port
from .charts import (
    CHART_SCHEMA_VERSION,
    bar_compare,
    histogram,
    line_chart,
    validate_chart,
    waveform,
)
from .helpers import (
    err,
    metric,
    ok,
    poll_until,
    require_params,
    retry,
    run_with_timeout,
)
from .scaffold import check_plugin_pack, create_plugin_scaffold
from .subprocess_step import SubprocessStepPlugin

__all__ = [
    "CHART_SCHEMA_VERSION",
    "Attachment",
    "ImporterPlugin",
    "Metric",
    "PluginRegistry",
    "ResourcePlugin",
    "ResultListener",
    "StepPlugin",
    "StepResult",
    "SubprocessStepPlugin",
    "bar_compare",
    "check_plugin_pack",
    "create_plugin_scaffold",
    "err",
    "fail",
    "histogram",
    "line_chart",
    "metric",
    "ok",
    "poll_until",
    "port",
    "require_params",
    "retry",
    "run_with_timeout",
    "validate_chart",
    "waveform",
]
