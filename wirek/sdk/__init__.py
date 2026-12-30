# -*- coding: utf-8 -*-
"""
wirek Plugin SDK 公共入口

面向插件作者与项目脚本作者的统一稳定接口（严格单向依赖：plugins -> sdk -> core）：
  - 核心契约：StepPlugin, ResourcePlugin, ImporterPlugin, ResultListener, StepResult, Metric, Attachment, RunContext, CancelToken
  - 函数积木与逻辑原语：action, port, fail, PortReturn, LogicFailError
  - 断言、校验与图工具：eval_condition, validate_params, validate_json_schema, resolve_var_path, normalize_graph
  - 标准图表/波形/卡片协议：waveform, line_chart, histogram, bar_compare, validate_chart, card, badge
  - 交互与运行复用工具：request_input, normalize_options, ok, err, metric, retry, run_with_timeout, poll_until, require_params
  - 跨语言桥接与脚手架：SubprocessStepPlugin, create_plugin_scaffold, check_plugin_pack
"""
from __future__ import annotations

from ..core.assertions import eval_condition
from ..core.context import CancelToken, RunContext, resolve_var_path
from ..core.contracts import (
    Attachment,
    EntityMeta,
    ImporterPlugin,
    Metric,
    ResourcePlugin,
    ResultListener,
    StepPlugin,
    StepResult,
)
from ..core.engine import normalize_graph
from ..core.registry import PluginRegistry
from ..core.utils import validate_json_schema, validate_params
from .action import (
    FunctionStepPlugin,
    LogicFailError,
    PortReturn,
    action,
    fail,
    infer_params_schema,
    port,
)
from .views import (
    VIEW_SCHEMA_VERSION,
    agent_view,
    chart_view,
    code_view,
    json_view,
    kv_view,
    list_view_types,
    markdown_view,
    media_view,
    register_view_type,
    render_view_html,
    table_view,
    validate_view,
    view,
)
from .charts import (
    list_chart_types,
    register_chart_type,
    CHART_SCHEMA_VERSION,
    bar_compare,
    histogram,
    line_chart,
    validate_chart,
    waveform,
)
from .helpers import (
    badge,
    card,
    err,
    metric,
    normalize_options,
    ok,
    poll_until,
    request_input,
    require_params,
    retry,
    run_with_timeout,
)
from .scaffold import check_plugin_pack, create_plugin_scaffold
from .subprocess_step import SubprocessStepPlugin

__all__ = [
    "CHART_SCHEMA_VERSION",
    "Attachment",
    "CancelToken",
    "EntityMeta",
    "FunctionStepPlugin",
    "ImporterPlugin",
    "LogicFailError",
    "Metric",
    "PluginRegistry",
    "PortReturn",
    "ResourcePlugin",
    "ResultListener",
    "RunContext",
    "StepPlugin",
    "StepResult",
    "SubprocessStepPlugin",
    "action",
    "badge",
    "bar_compare",
    "card",
    "check_plugin_pack",
    "create_plugin_scaffold",
    "err",
    "eval_condition",
    "fail",
    "histogram",
    "infer_params_schema",
    "line_chart",
    "metric",
    "normalize_graph",
    "normalize_options",
    "ok",
    "poll_until",
    "port",
    "request_input",
    "require_params",
    "resolve_var_path",
    "retry",
    "run_with_timeout",
    "VIEW_SCHEMA_VERSION",
    "agent_view",
    "chart_view",
    "code_view",
    "json_view",
    "kv_view",
    "list_chart_types",
    "list_view_types",
    "markdown_view",
    "media_view",
    "register_chart_type",
    "register_view_type",
    "render_view_html",
    "table_view",
    "validate_chart",
    "validate_view",
    "view",
    "validate_json_schema",
    "validate_params",
    "waveform",
]
