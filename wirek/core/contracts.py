# -*- coding: utf-8 -*-
"""
通用自动化测试微内核契约（融合 Robot Framework 关键字分层 与 OpenTAP 插件模型）

四大标准插件接口：
  1. ResourcePlugin  — 被测资源/仪表/服务连接（支持 snapshot / teardown / reset_on_timeout）
  2. StepPlugin      — 原子步骤/关键字（带 params_schema，供 CLI / Web UI / MCP 共享）
  3. ImporterPlugin  — 接口/能力描述导入器（如 OpenAPI、Excel/JSON、自定义协议 XML/ZIP）
  4. ResultListener  — 生命周期事件监听器（复现包归档、DB、Allure、Webhook 等）

同时预留多项目协作元数据（project_id / version / content_hash / created_by / tags），
便于未来无缝切换到 PostgreSQL + 对象存储的多人协作平台。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import InitVar, asdict, dataclass, field
from typing import Any, Callable


def record_ok(rec: dict[str, Any]) -> bool:
    """判断单条执行记录是否成功。"""
    return bool(rec.get("ok", True))


def classify_execution_status(summary: dict[str, Any] | None) -> str:
    """通用执行状态归类（ok / warn / error）。"""
    s = summary or {}
    if bool(s.get("teardown_error") or s.get("teardown_failed")):
        return "error"
    if s.get("ok") is True:
        return "ok"
    st = str(s.get("exec_status") or "error").lower()
    if st in ("cancelled", "aborted", "truncated"):
        return "warn"
    return "error"


def classify_run_status(summary: dict[str, Any] | None) -> str:
    """测试域状态归类适配（pass / warn / fail），后续随 testing 插件整体迁出。"""
    cls = classify_execution_status(summary)
    return "pass" if cls == "ok" else ("warn" if cls == "warn" else "fail")


@dataclass
class Actor:
    """内核最小身份原语（不绑定具体鉴权/RBAC 实现，仅描述“谁发起了这次执行”）。"""
    id: str = "local"
    kind: str = "human"  # human | agent | trigger | system
    scopes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "scopes": list(self.scopes)}


# 内核扩展原语类型别名：
# - InputHandler(payload, timeout_s) -> response dict
InputHandler = Callable[[dict[str, Any], float], dict[str, Any]]
# - VarReducer(base_val, current_val, branch_val) -> merged_val
VarReducer = Callable[[Any, Any, Any], Any]
# - StepMiddleware(ctx, node, params, call_next) -> StepResult
StepMiddleware = Callable[[Any, dict[str, Any], dict[str, Any], Callable[[Any, dict[str, Any]], "StepResult"]], "StepResult"]


@dataclass
class EntityMeta:
    """协作平台预留元数据（单机模式使用默认值）。"""
    id: str
    name: str
    project_id: str = "default"
    version: str = "1"
    content_hash: str = ""
    created_by: str = "local"
    tags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Metric:
    """统一测量值（借鉴 OpenHTF Measurement，支持任意软硬件指标）。"""
    name: str
    value: float | int | str | bool
    unit: str = ""
    passed: bool | None = None
    limit_min: float | None = None
    limit_max: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Attachment:
    """步骤级附件（原始报文、截图、日志片段、响应体等）。"""
    name: str
    content_type: str
    content: str | bytes

    def to_meta(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "content_type": self.content_type,
            "size": len(self.content),
        }


@dataclass
class StepResult:
    """统一原子步骤执行结果（唯一成功字段 ok）。"""
    ok: bool = True
    actual: Any = ""
    error: str = ""
    duration_ms: float = 0.0
    output_var: Any = None
    next_port: str = "out"
    metrics: dict[str, float | int | str | bool] = field(default_factory=dict)
    measurements: list[Metric] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    views: list[dict[str, Any]] = field(default_factory=list)
    sub_steps: list[dict[str, Any]] = field(default_factory=list)
    # 仅作入参兼容：旧外部插件仍可传 passed=，合并到唯一字段 ok，不存储第二个字段
    passed: InitVar[bool | None] = None

    def __post_init__(self, passed: bool | None) -> None:
        if passed is not None:
            self.ok = bool(self.ok) and bool(passed)
        self.ok = bool(self.ok)

    @property
    def is_ok(self) -> bool:
        """执行成功判定。"""
        return self.ok

    def to_record(
        self,
        step_no: int,
        node_id: str,
        action: str,
        label: str,
        params: dict[str, Any],
        branch: str = "",
    ) -> dict[str, Any]:
        return {
            "step_no": step_no,
            "node_id": node_id,
            "action": action,
            "label": label,
            "branch": branch,
            "params": params,
            "ok": self.ok,
            "actual": self.actual,
            "error": self.error,
            "duration_ms": round(self.duration_ms, 2),
            "next_port": self.next_port,
            "metrics": self.metrics,
            "measurements": [m.to_dict() for m in self.measurements],
            "attachments": [a.to_meta() for a in self.attachments],
            "meta": self.meta,
        }


class ResourcePlugin(ABC):
    """
    被测/协作资源抽象（软硬件平等）：
    - 软件侧：HTTP/REST 服务、gRPC 服务、数据库连接、SSH 主机
    - 硬件/扩展侧（通过独立插件接入）：串口设备、Modbus 从站、电源或私有协议设备
    """
    resource_type: str = ""
    display_name: str = ""
    description: str = ""
    config_schema: dict[str, Any] = {}
    exclusive: bool = False  # True 表示单连接/有状态资源，引擎在并行分支中自动串行化访问

    @abstractmethod
    def connect(self, config: dict[str, Any]) -> None:
        """建立连接或初始化客户端。"""

    @abstractmethod
    def disconnect(self) -> None:
        """释放资源（引擎保证在 finally 中调用）。"""

    def identity(self) -> dict[str, Any]:
        """返回目标身份指纹（机型/固件版本 或 服务名/API版本）。"""
        return {"resource_type": self.resource_type}

    def snapshot(self) -> dict[str, Any]:
        """抓取运行前后状态快照，用于自动 Diff（默认空）。"""
        return {}

    def restore(self, snapshot: dict[str, Any]) -> dict[str, Any]:
        """按快照尽力回滚被测资源状态（默认不支持，子类可按需覆写）。"""
        return {"restored": 0, "failed": [], "unsupported": True}

    def health_check(self) -> bool:
        return True

    def drain_logs(self) -> list[str]:
        """拉取运行期间主动上报的日志（若有）。"""
        return []

    def lock_key(self, config: dict[str, Any] | None = None) -> str:
        """返回跨 Job 互斥锁键（exclusive=True 时由 ResourceLockManager 按该键全局串行化）。"""
        from .resource_locks import derive_resource_lock_key

        return derive_resource_lock_key(self.resource_type, config)

    def reset_on_timeout(self) -> None:
        """步骤超时后的安全清理/断开钩子，防止后续步骤复用已错乱的连接。"""
        pass


def normalize_write_spec(value: Any) -> dict[str, Any]:
    """把 writes 的声明值统一成 {"type": ..., "schema": ...} 形式。

    允许两种写法：
      - "object"                                 仅类型
      - {"type": "object", "schema": {...}}      类型 + 结构（UI 可据此直接渲染表格/卡片）
    """
    if isinstance(value, dict):
        out: dict[str, Any] = {"type": str(value.get("type") or "any")}
        schema = value.get("schema")
        if isinstance(schema, dict) and schema:
            out["schema"] = schema
        return out
    return {"type": str(value or "any")}


class StepPlugin(ABC):
    """
    原子步骤/关键字插件：
    - action: 唯一标识，建议 `<domain>.<verb>`（如 `http.request`、`testing.assert`）
    - params_schema: 标准 JSON Schema，供 CLI 校验 / Web UI 表单 / MCP 工具共用
    """
    action: str = ""
    group: str = "通用"
    label: str = ""
    description: str = ""
    color: str = "#475569"
    lane: str = "default"
    ports: list[str] = ["out"]
    top_ports: list[str] = []
    hidden_in_palette: bool = False
    required_resource: str | None = None
    # 输出契约：该积木会写入哪些变量（键 → 类型或 {"type","schema"}），供变量目录、影响面分析与 Agent 读流程使用。
    # 键名可含 `*` 通配（如 "row.*"），表示由参数/数据动态决定；留空表示未声明。
    writes: dict[str, Any] = {}
    params_schema: dict[str, Any] = {
        "type": "object",
        "properties": {},
    }

    def declared_writes(self, params: dict[str, Any] | None = None) -> dict[str, str]:
        """返回本节点会写入的变量集合；可按 params 动态计算（如 extract 的键）。"""
        return dict(self.writes)

    def describe(self) -> dict[str, Any]:
        out = {
            "action": self.action,
            "group": self.group,
            "label": self.label or self.action,
            "description": self.description,
            "color": self.color,
            "lane": self.lane,
            "ports": list(self.ports),
            "top_ports": list(getattr(self, "top_ports", []) or []),
            "hidden_in_palette": bool(getattr(self, "hidden_in_palette", False)),
            "required_resource": self.required_resource,
            "params_schema": self.params_schema,
        }
        declared = self.declared_writes({})
        if declared:
            out["writes"] = declared
        return out

    @abstractmethod
    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        """执行该原子步骤。"""


class ImporterPlugin(ABC):
    """
    接口/能力描述导入器插件：
    将外部定义（如 OpenAPI JSON/YAML、Excel/CSV、自定义协议描述文件）转为统一接口项列表。
    """
    importer_id: str = ""
    display_name: str = ""
    extensions: list[str] = []

    def can_import(self, filename: str, raw: bytes) -> bool:
        lower = filename.lower()
        return any(lower.endswith(ext.lower()) for ext in self.extensions)

    @abstractmethod
    def parse(self, filename: str, raw: bytes, **options: Any) -> list[dict[str, Any]]:
        """返回统一接口条目列表。"""


class ResultListener(ABC):
    """
    运行生命周期事件监听器（借鉴 OpenTAP ResultListener 与 Allure）：
    执行与存储/渲染彻底解耦，可同时挂载本地复现包、DB、Allure、Webhook 等。
    """
    listener_id: str = ""

    def on_run_start(self, run_id: str, manifest: dict[str, Any], plan_snapshot: dict[str, Any]) -> None:
        pass

    def on_step_start(
        self,
        run_id: str,
        node_id: str,
        action: str,
        label: str,
        branch: str = "",
    ) -> None:
        pass

    def on_step_end(self, run_id: str, record: dict[str, Any]) -> None:
        pass

    def on_metric(self, run_id: str, metric: Metric, step_no: int) -> None:
        pass

    def on_attachment(self, run_id: str, step_no: int, attachment: Attachment) -> str | None:
        """保存步骤附件，返回可选的相对文件路径/标识。"""
        return None

    def on_log(self, run_id: str, channel: str, message: str) -> None:
        pass

    def on_run_end(
        self,
        run_id: str,
        summary: dict[str, Any],
        diff: list[dict[str, Any]],
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        """返回可选的产物元信息（如 repro_dir / report_html）。"""
        return None
