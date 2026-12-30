# -*- coding: utf-8 -*-
"""
统一通知协议与传输桥接注册表（notify.protocol）。

定位边界：
  - 仅定义通信层消息信封、回执格式、传输适配器抽象（NotifyTransport）与注册桥接函数；
  - 不包含任何业务规则（告警阈值、报告模板、路由策略或厂商私有 SDK）。
  - 其他内置/外部插件只需：
      1) 实现 NotifyTransport 并调用 register_transport("<name>", transport) 接入新通道；或
      2) 调用 ctx.call("notify.send", {...}) / send_notification(ctx, ...) 发送通知。
"""
from __future__ import annotations

import threading
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any

NOTIFY_SCHEMA_VERSION = "1.0"
VALID_CONTENT_TYPES = frozenset({"text/plain", "text/markdown", "text/html", "application/json"})
VALID_LEVELS = frozenset({"info", "warn", "error", "critical"})

_SENSITIVE_KEYS = frozenset({
    "password",
    "pass",
    "passwd",
    "secret",
    "signing_secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "auth",
    "credential",
    "credentials",
})


def redact_config(data: dict[str, Any] | None) -> dict[str, Any]:
    """脱敏连接配置，防止密码/密钥/Token 出现在返回值、报错或渠道列表中。"""
    if not isinstance(data, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in data.items():
        kl = str(k).lower()
        if kl in _SENSITIVE_KEYS or any(s in kl for s in ("password", "secret", "token", "api_key")):
            out[k] = "***" if v else ""
        elif isinstance(v, dict):
            out[k] = redact_config(v)
        else:
            out[k] = v
    return out


def normalize_recipients(value: Any) -> list[str]:
    """将字符串（逗号/分号分隔）或字符串列表统一规范化为去空列表。"""
    if value is None:
        return []
    if isinstance(value, str):
        parts = value.replace(";", ",").split(",")
        return [p.strip() for p in parts if p.strip()]
    if isinstance(value, (list, tuple, set)):
        out: list[str] = []
        for item in value:
            s = str(item or "").strip()
            if s:
                out.append(s)
        return out
    s = str(value).strip()
    return [s] if s else []


@dataclass
class NotificationMessage:
    """标准通知消息信封（跨协议通用）。"""

    to: list[str] = field(default_factory=list)
    subject: str = ""
    body: str = ""
    content_type: str = "text/plain"
    level: str = "info"
    channel: str = ""
    source: str = ""
    cc: list[str] = field(default_factory=list)
    bcc: list[str] = field(default_factory=list)
    reply_to: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    headers: dict[str, str] = field(default_factory=dict)
    attachments: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    message_id: str = field(default_factory=lambda: f"ntf_{uuid.uuid4().hex[:12]}")
    timestamp_ms: int = field(default_factory=lambda: int(time.time() * 1000))
    schema_version: str = NOTIFY_SCHEMA_VERSION

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "NotificationMessage":
        if not isinstance(data, dict):
            raise ValueError("通知消息必须为对象（dict）")
        ctype = str(data.get("content_type") or "text/plain").strip().lower()
        if ctype not in VALID_CONTENT_TYPES:
            raise ValueError(
                f"不支持的 content_type: {ctype}（允许值: {', '.join(sorted(VALID_CONTENT_TYPES))}）"
            )
        level = str(data.get("level") or "info").strip().lower()
        if level not in VALID_LEVELS:
            raise ValueError(
                f"不支持的 level: {level}（允许值: {', '.join(sorted(VALID_LEVELS))}）"
            )
        payload = data.get("payload")
        if payload is None:
            payload = {}
        elif not isinstance(payload, dict):
            raise ValueError("payload 必须为对象（dict）")

        headers_raw = data.get("headers") or {}
        headers = {str(k): str(v) for k, v in headers_raw.items()} if isinstance(headers_raw, dict) else {}

        attachments_raw = data.get("attachments") or []
        attachments = [dict(a) for a in attachments_raw if isinstance(a, dict)] if isinstance(attachments_raw, list) else []

        meta_raw = data.get("meta") or {}
        meta = dict(meta_raw) if isinstance(meta_raw, dict) else {}

        msg_id = str(data.get("message_id") or "").strip() or f"ntf_{uuid.uuid4().hex[:12]}"
        return cls(
            to=normalize_recipients(data.get("to")),
            subject=str(data.get("subject") or ""),
            body=str(data.get("body") or ""),
            content_type=ctype,
            level=level,
            channel=str(data.get("channel") or "").strip(),
            source=str(data.get("source") or "").strip(),
            cc=normalize_recipients(data.get("cc")),
            bcc=normalize_recipients(data.get("bcc")),
            reply_to=str(data.get("reply_to") or "").strip(),
            payload=dict(payload),
            headers=headers,
            attachments=attachments,
            meta=meta,
            message_id=msg_id,
        )

    def to_envelope(self) -> dict[str, Any]:
        """导出为可跨网络/Webhook/队列传递的标准化字典信封。"""
        return asdict(self)


@dataclass
class NotificationReceipt:
    """标准通知发送回执。"""

    ok: bool
    channel: str = ""
    protocol: str = ""
    message_id: str = ""
    delivered_to: list[str] = field(default_factory=list)
    status_code: int | None = None
    response: str = ""
    error: str = ""
    duration_ms: float = 0.0
    dry_run: bool = False
    schema_version: str = NOTIFY_SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class NotifyTransport(ABC):
    """通知传输协议基类（任意外部插件实现此类即可桥接到 notify.send）。"""

    protocol: str = ""
    display_name: str = ""
    description: str = ""
    config_schema: dict[str, Any] = {}

    @abstractmethod
    def send(
        self,
        message: NotificationMessage,
        *,
        config: dict[str, Any],
        cancel_token: Any = None,
    ) -> NotificationReceipt:
        """执行底层协议发送，返回标准化 NotificationReceipt（失败时返回 ok=False + error，不泄露凭据）。"""


_TRANSPORT_LOCK = threading.RLock()
_TRANSPORTS: dict[str, NotifyTransport] = {}


def register_transport(protocol: str, transport: NotifyTransport) -> None:
    """注册或覆写一个通知传输协议实现（供内置与外部插件桥接调用）。"""
    key = str(protocol or getattr(transport, "protocol", "") or "").strip().lower()
    if not key:
        raise ValueError("transport protocol 名称不能为空")
    with _TRANSPORT_LOCK:
        _TRANSPORTS[key] = transport


def unregister_transport(protocol: str) -> None:
    key = str(protocol or "").strip().lower()
    with _TRANSPORT_LOCK:
        _TRANSPORTS.pop(key, None)


def get_transport(protocol: str) -> NotifyTransport | None:
    key = str(protocol or "").strip().lower()
    with _TRANSPORT_LOCK:
        return _TRANSPORTS.get(key)


def list_transports() -> list[dict[str, Any]]:
    with _TRANSPORT_LOCK:
        items = sorted(_TRANSPORTS.items(), key=lambda kv: kv[0])
    return [
        {
            "protocol": name,
            "display_name": str(getattr(tr, "display_name", "") or name),
            "description": str(getattr(tr, "description", "") or ""),
            "config_schema": dict(getattr(tr, "config_schema", {}) or {}),
        }
        for name, tr in items
    ]
