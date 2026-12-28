# -*- coding: utf-8 -*-
"""
@action 装饰器与项目脚本加载器（借鉴 Windmill「代码即积木」理念）：
  - infer_params_schema(fn)      — 从函数签名、类型注解与默认值自动生成 JSON Schema
  - @action("ns.name", ...)      — 将普通 Python 函数包装为标准 StepPlugin，同时保留原函数可直接调用
  - load_project_scripts(dir, reg) — 扫描项目 scripts/*.py 自动加载并注册全部 @action 积木
"""
from __future__ import annotations

import hashlib
import importlib.util
import inspect
import sys
import time
import types
from pathlib import Path
from typing import Any, Callable, Literal, Union, get_args, get_origin, get_type_hints

from ...core.context import RunContext
from ...core.contracts import StepPlugin, StepResult
from ...core.registry import PluginRegistry
from .polyglot import POLYGLOT_SCRIPT_EXTS, SUPPORTED_SCRIPT_EXTS, load_polyglot_script
from .runtime import format_user_error, wrap_return_value


def _annotation_to_schema(ann: Any) -> dict[str, Any]:
    """将 Python 类型注解转为轻量 JSON Schema 字段描述。"""
    if ann is inspect.Parameter.empty or ann is Any:
        return {}
    origin = get_origin(ann)
    args = get_args(ann)

    # Literal["a", "b"] -> enum
    if origin is Literal:
        vals = list(args)
        schema: dict[str, Any] = {"enum": vals}
        if vals and all(isinstance(v, str) for v in vals):
            schema["type"] = "string"
        elif vals and all(isinstance(v, bool) for v in vals):
            schema["type"] = "boolean"
        elif vals and all(isinstance(v, int) and not isinstance(v, bool) for v in vals):
            schema["type"] = "integer"
        return schema

    # Optional[T] / T | None
    if origin is Union or origin is types.UnionType:
        non_none = [a for a in args if a is not type(None)]
        if len(non_none) == 1:
            return _annotation_to_schema(non_none[0])
        return {}

    if ann is bool:
        return {"type": "boolean"}
    if ann is int:
        return {"type": "integer"}
    if ann is float:
        return {"type": "number"}
    if ann is str:
        return {"type": "string"}
    if ann in (list, tuple) or origin in (list, tuple):
        return {"type": "array"}
    if ann is dict or origin is dict:
        return {"type": "object"}
    return {}


def infer_params_schema(fn: Callable[..., Any]) -> dict[str, Any]:
    """从 Python 函数签名与类型注解自动推导标准 params_schema（跳过首参 ctx/context）。"""
    sig = inspect.signature(fn)
    try:
        hints = get_type_hints(fn)
    except Exception:
        hints = getattr(fn, "__annotations__", {}) or {}

    props: dict[str, Any] = {}
    required: list[str] = []
    params_list = list(sig.parameters.values())

    for idx, p in enumerate(params_list):
        if idx == 0 and p.name in ("ctx", "context"):
            continue
        if p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        ann = hints.get(p.name, p.annotation)
        field_schema = _annotation_to_schema(ann)
        field_schema.setdefault("title", p.name)
        if p.default is not inspect.Parameter.empty:
            if isinstance(p.default, (str, int, float, bool, list, dict)) or p.default is None:
                field_schema["default"] = p.default
        else:
            required.append(p.name)
        props[p.name] = field_schema

    out: dict[str, Any] = {"type": "object", "properties": props}
    if required:
        out["required"] = required
    return out


class FunctionStepPlugin(StepPlugin):
    """由 @action 装饰器自动生成的 StepPlugin 包装类。"""

    def __init__(
        self,
        fn: Callable[..., Any],
        action_name: str,
        *,
        label: str = "",
        group: str = "自定义逻辑",
        description: str = "",
        ports: list[str] | None = None,
        required_resource: str | None = None,
        params_schema: dict[str, Any] | None = None,
    ) -> None:
        self._fn = fn
        self.action = action_name
        self.group = group or "自定义逻辑"
        self.label = label or fn.__name__
        doc_first = (inspect.getdoc(fn) or "").splitlines()[0].strip() if inspect.getdoc(fn) else ""
        self.description = description or doc_first
        self.ports = list(ports) if ports else ["out"]
        self.required_resource = required_resource
        self.params_schema = params_schema if params_schema is not None else infer_params_schema(fn)

        sig = inspect.signature(fn)
        p_list = list(sig.parameters.values())
        self._takes_ctx = bool(p_list and p_list[0].name in ("ctx", "context"))
        self._accepts_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in p_list)
        self._param_names = {
            p.name
            for idx, p in enumerate(p_list)
            if not (idx == 0 and self._takes_ctx)
            and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        }

    def execute(self, ctx: RunContext, params: dict[str, Any]) -> StepResult:
        call_kwargs = dict(params) if self._accepts_varkw else {k: v for k, v in params.items() if k in self._param_names}
        t0 = time.perf_counter()
        ctx._begin_sub_steps()
        try:
            ret = self._fn(ctx, **call_kwargs) if self._takes_ctx else self._fn(**call_kwargs)
            sub_steps = ctx._end_sub_steps()
            dur = (time.perf_counter() - t0) * 1000
            return wrap_return_value(ret, sub_steps=sub_steps, duration_ms=dur)
        except Exception as exc:
            sub_steps = ctx._end_sub_steps()
            dur = (time.perf_counter() - t0) * 1000
            return StepResult(
                ok=False,
                error=format_user_error(exc, filename=inspect.getsourcefile(self._fn) or "<action>"),
                duration_ms=round(dur, 2),
                sub_steps=sub_steps,
            )


def action(
    name: str,
    *,
    label: str = "",
    group: str = "自定义逻辑",
    description: str = "",
    ports: list[str] | None = None,
    required_resource: str | None = None,
    params_schema: dict[str, Any] | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """装饰器：将普通 Python 函数声明为 TestHub 积木步骤，自动推导 params_schema。"""
    act_name = str(name or "").strip()
    if not act_name:
        raise ValueError("@action 必须指定非空 action 名称（如 'pid.auto_tune'）")

    def _decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        step_obj = FunctionStepPlugin(
            fn,
            act_name,
            label=label,
            group=group,
            description=description,
            ports=ports,
            required_resource=required_resource,
            params_schema=params_schema,
        )
        setattr(fn, "_scptest_step", step_obj)
        return fn

    return _decorator


def load_project_scripts(
    scripts_dir: Path,
    registry: PluginRegistry,
    *,
    pack_id: str = "project_scripts",
    pack_name: str = "项目自定义脚本",
    ignore_errors: bool = True,
) -> list[str]:
    """扫描项目 scripts/（支持 .py 及 .sh/.ps1/.js/.bat/.cmd），自动加载并注册全部 @action 积木。"""
    sdir = Path(scripts_dir)
    if not sdir.is_dir():
        return []
    project_root = sdir.parent
    registered: list[str] = []
    pack_meta = {
        "id": pack_id,
        "name": pack_name,
        "description": "项目 scripts/ 自动注册的业务积木（支持 .py / .sh / .ps1 / .js / .bat / .cmd）",
        "locked": True,
        "order": 15,
    }

    for script_file in sorted(sdir.rglob("*")):
        if not script_file.is_file():
            continue
        ext = script_file.suffix.lower()
        if ext not in SUPPORTED_SCRIPT_EXTS:
            continue
        rel_parts = script_file.relative_to(sdir).parts
        if any(part.startswith("_") or part.startswith(".") or part == "__pycache__" for part in rel_parts):
            continue
        rel_posix = script_file.relative_to(sdir).as_posix()

        file_steps: list[StepPlugin] = []
        if ext == ".py":
            digest = hashlib.sha1(str(script_file.resolve()).encode("utf-8")).hexdigest()[:10]
            mod_name = f"scptest_user_script_{script_file.stem}_{digest}"
            spec = importlib.util.spec_from_file_location(mod_name, script_file)
            if spec is None or spec.loader is None:
                continue
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            try:
                spec.loader.exec_module(mod)
            except Exception as exc:
                sys.modules.pop(mod_name, None)
                if not ignore_errors:
                    raise
                registry.record_load_error(f"project_script:{rel_posix}", f"{type(exc).__name__}: {exc}")
                continue
            for obj in vars(mod).values():
                step_obj = getattr(obj, "_scptest_step", None)
                if isinstance(step_obj, StepPlugin):
                    file_steps.append(step_obj)
        elif ext in POLYGLOT_SCRIPT_EXTS:
            steps, err = load_polyglot_script(script_file, project_root=project_root)
            if err:
                if not ignore_errors:
                    raise ValueError(f"{rel_posix}: {err}")
                registry.record_load_error(f"project_script:{rel_posix}", err)
                continue
            file_steps.extend(steps)

        if file_steps:
            def _reg_fn(r: PluginRegistry, steps: list[StepPlugin] = file_steps) -> None:
                for st in steps:
                    r.register_step(st)

            registry._invoke_register(pack_id, _reg_fn, pack_meta)
            registered.extend(st.action for st in file_steps)
    return registered
