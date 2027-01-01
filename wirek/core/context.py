# -*- coding: utf-8 -*-
"""
运行上下文（RunContext）
统一托管：
  - 变量池与 {{var}} / {{a.b[0].c}} 模板插值（单占位符保留原始类型，支持 strict_vars）
  - 多资源句柄（by name）及资源锁
  - 快照与 Diff 记录
  - CancelToken 线程安全取消令牌（支持 wait() 可中断等待）
  - 事件分发（异常隔离的 ResultListener、Attachment 落盘与实时进度回调）
"""
from __future__ import annotations

import copy
import re
import threading
import time
from typing import Any, Callable

from .contracts import Actor, Attachment, InputHandler, Metric, ResourcePlugin, ResultListener, StepResult
from .expr import safe_eval_expr
from .utils import redact_sensitive, validate_params

_MAX_CALL_DEPTH = 16

# 并行分支合并时按"累计"处理的内置账本变量；其余键沿用"最后写入者获胜 + 冲突上报"
_DEFAULT_VAR_MERGE_POLICIES: dict[str, str] = {
    "_agent_control_usage": "sum_by_key",
    "_agent_budget": "sum_by_key",
}


class _ExecState:
    """单个调用线程的执行状态。

    调用嵌套深度与子步骤帧栈必须按线程隔离：同一 RunContext 上的并发 ctx.call
    （如 harness 节点内部的工具并发）不得互相累加深度或串帧。
    """

    __slots__ = ("depth", "frames")

    def __init__(self) -> None:
        self.depth = 0
        self.frames: list[list[dict[str, Any]]] = []


class _OpsNamespace:
    """点号语法糖代理：ctx.ops.http.request(method='GET', ...) -> ctx.call('http.request', ...)。"""

    def __init__(self, ctx: "RunContext", prefix: str = "") -> None:
        self._ctx = ctx
        self._prefix = prefix

    def __getattr__(self, name: str) -> "_OpsNamespace":
        if name.startswith("_"):
            raise AttributeError(name)
        nxt = f"{self._prefix}.{name}" if self._prefix else name
        return _OpsNamespace(self._ctx, nxt)

    def __call__(self, params: dict[str, Any] | None = None, **kwargs: Any) -> StepResult:
        if not self._prefix:
            raise ValueError("请指定要调用的插件动作，例如 ctx.ops.http.request(...)")
        return self._ctx.call(self._prefix, params, **kwargs)

_VAR_RE = re.compile(r"\{\{\s*([A-Za-z0-9_.\[\]\-\u4e00-\u9fa5]+)\s*\}\}")
_FULL_VAR_RE = re.compile(r"^\{\{\s*([A-Za-z0-9_.\[\]\-\u4e00-\u9fa5]+)\s*\}\}$")
_FULL_EXPR_RE = re.compile(r"^\{\{\s*(?:=|expr:)\s*(.+?)\s*\}\}$", re.DOTALL)
_INLINE_EXPR_RE = re.compile(r"\{\{\s*(?:=|expr:)\s*(.+?)\s*\}\}")
_PATH_SEG_RE = re.compile(r"([^\.\[\]]+)|\[(\d+)\]")
_MISSING = object()


def resolve_var_path(vars_map: dict[str, Any], expr: str) -> Any:
    """支持扁平键优先，其次按点号与数组下标（如 user.roles[0].name）读取嵌套变量。"""
    if expr in vars_map:
        return vars_map[expr]
    cur: Any = vars_map
    for m in _PATH_SEG_RE.finditer(expr):
        key, idx_s = m.group(1), m.group(2)
        if key is not None:
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            else:
                return _MISSING
        elif idx_s is not None:
            idx = int(idx_s)
            if isinstance(cur, (list, tuple)) and 0 <= idx < len(cur):
                cur = cur[idx]
            else:
                return _MISSING
    return cur


class CancelToken:
    """线程安全的运行取消令牌（供 CLI Ctrl+C、Web UI 停止按钮、超时控制器使用）。"""

    def __init__(self, _parent: "CancelToken | None" = None) -> None:
        self._ev = threading.Event()
        self._lock = threading.Lock()
        self._children: list[CancelToken] = []
        self._parent: CancelToken | None = _parent
        self.reason: str = ""

    def cancel(self, reason: str = "用户取消") -> None:
        with self._lock:
            if not self.reason:
                self.reason = reason
            self._ev.set()
            children = list(self._children)
        for child in children:
            child.cancel(self.reason)

    def derive(self) -> "CancelToken":
        """派生子取消令牌：父级取消自动级联到子级，子级取消不影响父级。"""
        child = CancelToken(_parent=self)
        with self._lock:
            if self._ev.is_set():
                child.cancel(self.reason)
            else:
                self._children.append(child)
        return child

    def detach(self) -> None:
        """从父令牌解绑（释放引用，防止长周期流程累积子令牌）。"""
        parent = self._parent
        if parent is None:
            return
        self._parent = None
        with parent._lock:
            try:
                parent._children.remove(self)
            except ValueError:
                pass

    def wait(self, timeout_s: float) -> bool:
        """可中断等待；若等待期间被取消立即返回 True，超时返回 False。"""
        if timeout_s <= 0:
            return self._ev.is_set()
        return self._ev.wait(timeout=timeout_s)

    @property
    def cancelled(self) -> bool:
        return self._ev.is_set()


class _VarBus(dict):
    """变量总线：在写入时回调，用于观测「哪个节点写了哪些变量」。

    只做观测，不做校验——写入依然宽松（保持零样板的编排体验）。
    """

    def __init__(self, initial: dict[str, Any] | None = None, *, recorder: Callable[[Any], None] | None = None) -> None:
        super().__init__(initial or {})
        self._recorder = recorder

    def _record(self, key: Any) -> None:
        if self._recorder is None:
            return
        try:
            self._recorder(key)
        except Exception:
            pass

    def __setitem__(self, key: Any, value: Any) -> None:
        super().__setitem__(key, value)
        self._record(key)

    def setdefault(self, key: Any, default: Any = None) -> Any:
        if key not in self:
            self[key] = default
        return self[key]

    def update(self, *args: Any, **kwargs: Any) -> None:  # type: ignore[override]
        for k, v in dict(*args, **kwargs).items():
            self[k] = v


class RunContext:
    def __init__(
        self,
        run_id: str,
        resources: dict[str, ResourcePlugin] | None = None,
        listeners: list[ResultListener] | None = None,
        initial_vars: dict[str, Any] | None = None,
        interface_items: list[dict[str, Any]] | None = None,
        cancel_token: CancelToken | None = None,
        on_progress: Callable[[dict[str, Any]], None] | None = None,
        strict_vars: bool = False,
        env: str = "",
        registry: Any | None = None,
        actor: Actor | None = None,
        input_handler: InputHandler | None = None,
    ) -> None:
        self.run_id = run_id
        self.env = str(env or "").strip()
        self.registry: Any | None = registry
        self.resources: dict[str, ResourcePlugin] = dict(resources or {})
        self.resource_locks: dict[str, threading.RLock] = {
            name: threading.RLock() for name in self.resources
        }
        self.listeners: list[ResultListener] = list(listeners or [])
        self._state_lock = threading.RLock()
        # 写入来源观测：node_id -> 写过的变量名（用于与 StepPlugin.writes 声明对账）
        self.var_writes: dict[str, set[str]] = {}
        self.vars: dict[str, Any] = _VarBus({"last": ""}, recorder=self._record_var_write)
        if initial_vars:
            self.vars.update(initial_vars)
        self.interface_items: list[dict[str, Any]] = list(interface_items or [])
        self.snapshots: dict[str, dict[str, Any]] = {}
        self.last_ok: bool = True
        self.cancel_token = cancel_token or CancelToken()
        self.on_progress = on_progress
        self.strict_vars = strict_vars
        self.actor: Actor = actor if actor is not None else Actor()
        self.input_handler: InputHandler | None = input_handler
        self.listener_errors: list[str] = []
        self._emit_lock = threading.RLock()
        self._events_cond = threading.Condition()
        self._events: dict[str, dict[str, Any]] = {}
        self._exec_local = threading.local()
        # 并行分支合并策略：key -> "last_write"(默认) | "sum_by_key"(累计账本)
        self._var_merge_policies: dict[str, str] = dict(_DEFAULT_VAR_MERGE_POLICIES)
        # 已解析的明文密钥（用于输出擦除）；分支共享同一份，便于统一脱敏
        self._secret_values: set[str] = set()
        self.current_node_id: str = ""
        self.current_branch: str = ""
        self.graph: dict[str, Any] = {}
        self.node_outputs: dict[str, Any] = {}

    def spawn_branch(self) -> "RunContext":
        """为并行 fan-out 分支创建独立变量作用域（深拷贝可变容器，共享资源/监听器/取消令牌与锁）。"""
        cloned_vars: dict[str, Any] = {}
        for k, v in self.vars.items():
            try:
                cloned_vars[k] = copy.deepcopy(v)
            except Exception:
                cloned_vars[k] = v
        child = RunContext(
            run_id=self.run_id,
            resources=self.resources,
            listeners=self.listeners,
            initial_vars=cloned_vars,
            interface_items=self.interface_items,
            cancel_token=self.cancel_token,
            on_progress=self.on_progress,
            strict_vars=self.strict_vars,
            env=self.env,
            registry=self.registry,
            actor=self.actor,
            input_handler=self.input_handler,
        )
        child.resource_locks = self.resource_locks
        child.snapshots = self.snapshots
        child.listener_errors = self.listener_errors
        child._emit_lock = self._emit_lock
        child._state_lock = self._state_lock
        child._events_cond = self._events_cond
        child._events = self._events
        child.last_ok = self.last_ok
        child.current_node_id = self.current_node_id
        child.current_branch = self.current_branch
        child.graph = self.graph
        child.node_outputs = self.node_outputs
        child._var_merge_policies = self._var_merge_policies
        child._secret_values = self._secret_values
        child.var_writes = self.var_writes
        return child

    def register_var_merge(self, key: str, strategy: str = "sum_by_key") -> None:
        """声明某个变量在并行分支合并时的策略（默认 last_write）。"""
        k = str(key or "").strip()
        if k:
            self._var_merge_policies[k] = str(strategy or "sum_by_key")

    def var_merge_policy(self, key: str) -> str:
        return self._var_merge_policies.get(str(key or ""), "last_write")

    def _record_var_write(self, key: Any) -> None:
        """记录当前节点写入了哪个变量；节点外（如初始化）的写入不计入。"""
        nid = str(getattr(self, "current_node_id", "") or "")
        if not nid:
            return
        with self._state_lock:
            self.var_writes.setdefault(nid, set()).add(str(key))

    def node_writes(self, node_id: str) -> list[str]:
        """返回某个节点实际写入过的变量名（排序后）。"""
        with self._state_lock:
            return sorted(self.var_writes.get(str(node_id or ""), set()))

    def note_secret(self, plaintext: str) -> None:
        """登记一份已解析的明文密钥，供输出脱敏统一擦除。"""
        val = str(plaintext or "")
        if not val:
            return
        with self._state_lock:
            self._secret_values.add(val)

    def scrub_secrets(self, text: str) -> str:
        """把已登记的明文密钥从任意文本中擦除（可叠加通用脱敏规则）。"""
        from .utils import redact_text

        out = redact_text(str(text or ""))
        with self._state_lock:
            known = list(self._secret_values)
        for val in known:
            if val and val in out:
                out = out.replace(val, "***")
        return out

    def resolve_secrets(self, value: Any) -> Any:
        """在边界解析 `secret://` 引用（返回新结构，入参保持引用不变）。"""
        from .secrets import resolve_secret_refs

        return resolve_secret_refs(value, ctx=self)

    def record_node_output(self, node_id: str, value: Any) -> None:
        """线程安全地记录节点最近一次输出，供下游 control.merge 等汇合节点自动读取。"""
        nid = str(node_id or "").strip()
        if not nid:
            return
        with self._state_lock:
            self.node_outputs[nid] = value

    @property
    def cancelled(self) -> bool:
        """快捷判断当前运行是否已被请求取消。"""
        return self.cancel_token.cancelled

    @property
    def ops(self) -> _OpsNamespace:
        """点号语法糖总线：ctx.ops.http.request(...)。"""
        return _OpsNamespace(self)

    def res(self, name: str | None = None) -> ResourcePlugin:
        """get_resource 的简短别名。"""
        return self.get_resource(name)

    def emit_event(self, name: str, payload: Any = None) -> int:
        """触发运行内命名事件，唤醒所有等待该事件的并行分支，返回事件版本号。"""
        key = str(name or "").strip()
        if not key:
            raise ValueError("事件名不能为空")
        with self._events_cond:
            entry = self._events.get(key)
            ver = (int(entry["version"]) + 1) if entry else 1
            self._events[key] = {"set": True, "version": ver, "payload": payload}
            self._events_cond.notify_all()
            return ver

    def wait_event(
        self,
        name: str,
        timeout_s: float = 10.0,
        *,
        reset: bool = False,
        cancel_token: CancelToken | None = None,
    ) -> tuple[bool, Any]:
        """等待运行内命名事件；支持超时与 CancelToken 即时中断，返回 (received, payload)。"""
        key = str(name or "").strip()
        if not key:
            raise ValueError("事件名不能为空")
        tok = cancel_token or self.cancel_token
        deadline = time.perf_counter() + max(0.0, float(timeout_s))
        with self._events_cond:
            while True:
                entry = self._events.get(key)
                if entry and entry.get("set"):
                    payload = entry.get("payload")
                    if reset:
                        entry["set"] = False
                    return True, payload
                if tok.cancelled:
                    return False, None
                remaining = deadline - time.perf_counter()
                if remaining <= 0:
                    return False, None
                self._events_cond.wait(timeout=min(remaining, 0.05))

    def _exec_state(self) -> _ExecState:
        st = getattr(self._exec_local, "state", None)
        if st is None:
            st = _ExecState()
            self._exec_local.state = st
        return st

    @property
    def _call_depth(self) -> int:
        """当前线程的调用嵌套深度（线程隔离，并发调用不再互相累加）。"""
        return self._exec_state().depth

    def _begin_sub_steps(self) -> None:
        self._exec_state().frames.append([])

    def _end_sub_steps(self) -> list[dict[str, Any]]:
        st = self._exec_state()
        return st.frames.pop() if st.frames else []

    def call(self, action: str, params: dict[str, Any] | None = None, **kwargs: Any) -> StepResult:
        """统一插件调用总线：按名称调用任意已注册 StepPlugin，自动完成校验、资源加锁与子步骤追踪。"""
        act = str(action or "").strip()
        if not act:
            return StepResult(ok=False, error="ctx.call 缺少 action 名称")
        if self.registry is None:
            return StepResult(ok=False, error="当前 RunContext 未绑定 PluginRegistry，无法执行 ctx.call")
        if self.cancel_token.cancelled:
            return StepResult(ok=False, error=f"任务已取消: {self.cancel_token.reason}")
        st = self._exec_state()
        if st.depth >= _MAX_CALL_DEPTH:
            return StepResult(ok=False, error=f"ctx.call 递归调用深度超过上限 ({_MAX_CALL_DEPTH}): {act}")

        merged: dict[str, Any] = {}
        if isinstance(params, dict):
            merged.update(params)
        merged.update(kwargs)

        t0 = time.perf_counter()
        st.depth += 1
        try:
            try:
                plugin = self.registry.get_step(act)
            except KeyError as exc:
                res = StepResult(ok=False, error=str(exc))
            else:
                val_err = validate_params(plugin.params_schema, merged)
                if val_err:
                    res = StepResult(ok=False, error=val_err)
                else:
                    lock_to_use: threading.RLock | None = None
                    res_key = str(merged.get("resource") or "")
                    if not res_key and len(self.resources) == 1:
                        res_key = next(iter(self.resources))
                    elif not res_key and "default" in self.resources:
                        res_key = "default"
                    target_res = self.resources.get(res_key) if res_key else None
                    if target_res is not None and bool(getattr(target_res, "exclusive", False)):
                        lock_to_use = self.resource_locks.get(res_key)

                    try:
                        if lock_to_use is not None:
                            with lock_to_use:
                                res = plugin.execute(self, merged)
                        else:
                            res = plugin.execute(self, merged)
                    except Exception as exc:
                        res = StepResult(ok=False, error=f"{type(exc).__name__}: {exc}")

            if not res.duration_ms:
                res.duration_ms = round((time.perf_counter() - t0) * 1000, 2)
            if st.frames:
                st.frames[-1].append({
                    "action": act,
                    "params": redact_sensitive(merged),
                    "ok": res.ok,
                    "actual": redact_sensitive(res.actual),
                    "error": redact_sensitive(res.error) if res.error else "",
                    "duration_ms": round(float(res.duration_ms), 2),
                })
            return res
        finally:
            st.depth -= 1

    def get_resource(self, name: str | None = None) -> ResourcePlugin:
        if name and name in self.resources:
            return self.resources[name]
        if not name:
            if "default" in self.resources:
                return self.resources["default"]
            if len(self.resources) == 1:
                return next(iter(self.resources.values()))
            if len(self.resources) > 1:
                names = ", ".join(sorted(self.resources))
                raise KeyError(f"存在多个资源（{names}）且无 'default'，请在节点显式指定 resource")
        raise KeyError(f"运行上下文中未找到资源: {name or 'default'}")

    def interpolate(self, value: Any) -> Any:
        """递归替换字符串 / 列表 / 字典中的 {{var}} 与 {{= expr}} 占位符。"""
        if isinstance(value, str):
            if "{{" not in value:
                return value
            m_expr = _FULL_EXPR_RE.match(value)
            if m_expr:
                return safe_eval_expr(m_expr.group(1), self.vars, strict=self.strict_vars)
            m_full = _FULL_VAR_RE.match(value)
            if m_full:
                resolved = resolve_var_path(self.vars, m_full.group(1))
                if resolved is _MISSING:
                    if self.strict_vars:
                        raise KeyError(f"未定义变量: {m_full.group(1)}")
                    return value
                return resolved

            def _repl_expr(m: re.Match[str]) -> str:
                return str(safe_eval_expr(m.group(1), self.vars, strict=self.strict_vars))

            def _repl(m: re.Match[str]) -> str:
                expr = m.group(1)
                resolved = resolve_var_path(self.vars, expr)
                if resolved is _MISSING:
                    if self.strict_vars:
                        raise KeyError(f"未定义变量: {expr}")
                    return m.group(0)
                return str(resolved)

            tmp = _INLINE_EXPR_RE.sub(_repl_expr, value)
            return _VAR_RE.sub(_repl, tmp)
        if isinstance(value, list):
            return [self.interpolate(v) for v in value]
        if isinstance(value, dict):
            return {k: self.interpolate(v) for k, v in value.items()}
        return value

    def _safe_notify(self, lis: ResultListener, hook: str, fn: Callable[[], Any]) -> Any:
        with self._emit_lock:
            try:
                return fn()
            except Exception as exc:
                lid = getattr(lis, "listener_id", "") or type(lis).__name__
                self.listener_errors.append(f"{lid}.{hook}: {exc}")
                return None

    def request_input(
        self,
        payload: dict[str, Any],
        *,
        timeout_s: float = 0.0,
    ) -> dict[str, Any]:
        """通用节点级人工交互挂起接口：优先走显式注入的 InputHandler，兼容历史 cancel_token 挂载。"""
        data = dict(payload or {})
        if self.current_node_id and not data.get("node_id"):
            data["node_id"] = self.current_node_id
        if callable(self.input_handler):
            return self.input_handler(data, timeout_s=float(timeout_s or 0.0))
        req_fn = getattr(self.cancel_token, "_request_input", None)
        if not callable(req_fn):
            return {"unsupported": True}
        return req_fn(data, timeout_s=float(timeout_s or 0.0))

    def emit_stream(
        self,
        channel: str,
        payload: Any = None,
        *,
        kind: str = "stream",
        **extra: Any,
    ) -> None:
        """通用节点级流式推送接口（SSE phase=stream），供日志流、串口帧、采样点或 Agent 吐字复用。"""
        if self.on_progress is None:
            return
        ev: dict[str, Any] = {
            "phase": "stream",
            "run_id": self.run_id,
            "node_id": self.current_node_id,
            "channel": str(channel or "default"),
            "kind": str(kind or "stream"),
            "payload": payload,
            **extra,
        }
        with self._emit_lock:
            try:
                self.on_progress(ev)
            except Exception:
                pass

    def log(self, channel: str, message: str | None = None) -> None:
        if message is None:
            ch, msg = "logic", str(channel)
        else:
            ch, msg = str(channel), str(message)
        for lis in self.listeners:
            self._safe_notify(lis, "on_log", lambda l=lis: l.on_log(self.run_id, ch, msg))

    def emit_step_start(
        self,
        node_id: str,
        action: str,
        label: str,
        branch: str = "",
    ) -> None:
        for lis in self.listeners:
            self._safe_notify(
                lis,
                "on_step_start",
                lambda l=lis: l.on_step_start(self.run_id, node_id, action, label, branch),
            )

    def emit_step(self, record: dict[str, Any]) -> None:
        for lis in self.listeners:
            self._safe_notify(lis, "on_step_end", lambda l=lis: l.on_step_end(self.run_id, record))
        if self.on_progress is not None:
            meta = record.get("meta") or {}
            with self._emit_lock:
                try:
                    self.on_progress({
                        "phase": "end",
                        "run_id": self.run_id,
                        "step_no": record.get("step_no"),
                        "node_id": record.get("node_id"),
                        "action": record.get("action"),
                        "label": record.get("label", ""),
                        "branch": record.get("branch", ""),
                        "ok": record.get("ok"),
                        "skipped": bool(isinstance(meta, dict) and meta.get("skipped")),
                        "duration_ms": record.get("duration_ms"),
                        "actual": str(record.get("actual", ""))[:300],
                        "error": str(record.get("error", ""))[:300],
                    })
                except Exception:
                    pass

    def emit_metric(self, metric: Metric, step_no: int) -> None:
        for lis in self.listeners:
            self._safe_notify(lis, "on_metric", lambda l=lis: l.on_metric(self.run_id, metric, step_no))

    def emit_attachment(self, attachment: Attachment, step_no: int) -> list[str]:
        saved: list[str] = []
        for lis in self.listeners:
            out = self._safe_notify(
                lis, "on_attachment", lambda l=lis: l.on_attachment(self.run_id, step_no, attachment)
            )
            if out:
                saved.append(out)
        return saved

    def emit_start(self, manifest: dict[str, Any], plan_snapshot: dict[str, Any]) -> None:
        for lis in self.listeners:
            self._safe_notify(
                lis, "on_run_start", lambda l=lis: l.on_run_start(self.run_id, manifest, plan_snapshot)
            )

    def emit_end(
        self,
        summary: dict[str, Any],
        diff: list[dict[str, Any]],
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        outputs: dict[str, Any] = {}
        for lis in self.listeners:
            res = self._safe_notify(
                lis, "on_run_end", lambda l=lis: l.on_run_end(self.run_id, summary, diff, extra)
            )
            if isinstance(res, dict):
                outputs.update(res)
        return outputs
