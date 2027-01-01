# -*- coding: utf-8 -*-
"""
通用通知通信与桥接插件（notify）。

设计原则：
  - 只负责「统一协议 + 通信传输 + 插件桥接」，不掺杂业务告警策略、报告模板或厂商私有 SDK；
  - 其他插件/节点既可通过 `ctx.call("notify.send", {...})`（或 `ctx.ops.notify.send(...)`）直接发送，
    也可在 Python 层直接调用 `send_notification(ctx, ...)`；
  - 外部扩展插件可通过 `register_transport("<protocol>", MyTransport())` 零修改接入新通道
    （如企业微信/飞书/短信/MQTT/Slack），与内置 smtp / webhook / memory 共享同一套信封与回执协议。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from ...core.contracts import ResourcePlugin, StepPlugin, StepResult
from ...core.registry import PluginRegistry
from .protocol import (
    NOTIFY_SCHEMA_VERSION,
    NotificationMessage,
    NotificationReceipt,
    NotifyTransport,
    get_transport,
    list_transports,
    normalize_recipients,
    redact_config,
    register_transport,
    unregister_transport,
)
from .transports import MailboxTransport, MemoryTransport, SmtpTransport, WebhookTransport

PACK_META = {
    "id": "notify",
    "name": "通知与消息桥接",
    "description": "统一通知通信层与桥接协议（内置 SMTP / Webhook / Memory，可扩展任意外部通道供其他插件与节点调用）",
    "locked": False,
    "order": 32,
}

_BUILTIN_MEMORY_TRANSPORT = MemoryTransport()
_BUILTIN_MAILBOX_TRANSPORT = MailboxTransport()


def _ensure_builtin_transports() -> None:
    if get_transport("smtp") is None:
        register_transport("smtp", SmtpTransport())
    if get_transport("webhook") is None:
        register_transport("webhook", WebhookTransport())
    if get_transport("memory") is None:
        register_transport("memory", _BUILTIN_MEMORY_TRANSPORT)
    if get_transport("mailbox") is None:
        register_transport("mailbox", _BUILTIN_MAILBOX_TRANSPORT)


class NotifyResource(ResourcePlugin):
    """通知通道连接资源（在 environments/*.yaml 中集中配置 SMTP / Webhook / 多通道字典）。"""

    resource_type = "notify"
    display_name = "通知通道资源"
    description = "集中配置通知传输参数（支持单通道 protocol+配置，或 channels 多通道映射）"
    config_schema = {
        "type": "object",
        "properties": {
            "protocol": {
                "type": "string",
                "title": "默认传输协议（如 smtp / webhook / memory）",
            },
            "default_channel": {
                "type": "string",
                "title": "默认命名通道（使用 channels 映射时生效）",
            },
            "host": {"type": "string", "title": "SMTP 主机（单通道模式）"},
            "port": {"type": "integer", "title": "SMTP 端口", "default": 587},
            "username": {"type": "string", "title": "SMTP 账号（可选）"},
            "password": {"type": "string", "title": "SMTP 密码/授权码（可选）"},
            "from_addr": {"type": "string", "title": "发件人地址（可选）"},
            "use_ssl": {"type": "boolean", "title": "SMTP SSL 直连", "default": False},
            "use_tls": {"type": "boolean", "title": "SMTP STARTTLS", "default": True},
            "url": {"type": "string", "title": "Webhook URL（单通道模式）"},
            "signing_secret": {"type": "string", "title": "Webhook HMAC 密钥（可选）"},
            "default_to": {"type": "array", "title": "默认收件人列表（可选）", "items": {"type": "string"}},
            "timeout": {"type": "number", "title": "默认超时(秒)", "default": 15.0},
            "channels": {
                "type": "object",
                "title": "多通道配置字典（可选，键为通道名，值为含 protocol 的配置对象）",
            },
        },
    }

    def __init__(self) -> None:
        self.config: dict[str, Any] = {}
        self.channels: dict[str, dict[str, Any]] = {}
        self.default_channel: str = ""

    def connect(self, config: dict[str, Any]) -> None:
        self.config = dict(config or {})
        raw_channels = self.config.get("channels")
        self.channels = {}
        if isinstance(raw_channels, dict):
            for name, cfg in raw_channels.items():
                if isinstance(cfg, dict):
                    self.channels[str(name).strip()] = dict(cfg)
        self.default_channel = str(self.config.get("default_channel") or "").strip()

    def disconnect(self) -> None:
        pass

    def identity(self) -> dict[str, Any]:
        return {
            "resource_type": "notify",
            "protocol": str(self.config.get("protocol") or ""),
            "default_channel": self.default_channel,
            "channels": sorted(self.channels.keys()),
        }

    def describe_channels(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if self.channels:
            for name, cfg in sorted(self.channels.items()):
                out.append({
                    "name": name,
                    "protocol": str(cfg.get("protocol") or name).strip().lower(),
                    "config": redact_config(cfg),
                })
        elif self.config.get("protocol"):
            proto = str(self.config["protocol"]).strip().lower()
            out.append({
                "name": self.default_channel or proto,
                "protocol": proto,
                "config": redact_config(self.config),
            })
        return out

    def resolve_channel(self, channel_or_protocol: str = "") -> tuple[str, str, dict[str, Any]]:
        """解析 (channel_name, protocol, merged_config)。"""
        req = str(channel_or_protocol or "").strip()
        if req and req in self.channels:
            cfg = dict(self.channels[req])
            proto = str(cfg.get("protocol") or req).strip().lower()
            return req, proto, cfg

        if not req and self.default_channel and self.default_channel in self.channels:
            cfg = dict(self.channels[self.default_channel])
            proto = str(cfg.get("protocol") or self.default_channel).strip().lower()
            return self.default_channel, proto, cfg

        # 单通道资源模式（直接配置在 resource 根对象）
        base_proto = str(self.config.get("protocol") or "").strip().lower()
        if not req and base_proto:
            return base_proto, base_proto, dict(self.config)
        if req and base_proto and req.lower() == base_proto:
            return req, base_proto, dict(self.config)

        # 未匹配命名通道时，允许直接按已注册协议名透传（配置为空或附带 resource 通用超时等）
        if req and get_transport(req.lower()) is not None:
            return req, req.lower(), dict(self.config)

        return req, req.lower(), {}


def _find_notify_resources(ctx: Any, resource_name: str = "") -> list[tuple[str, NotifyResource]]:
    resources = getattr(ctx, "resources", None)
    if not isinstance(resources, dict):
        return []
    if resource_name:
        res = resources.get(resource_name)
        ok = isinstance(res, NotifyResource) or getattr(res, "resource_type", "") == "notify"
        return [(resource_name, res)] if ok else []
    return [
        (k, v)
        for k, v in resources.items()
        if isinstance(v, NotifyResource) or getattr(v, "resource_type", "") == "notify"
    ]


def send_notification(
    ctx: Any,
    message: NotificationMessage | dict[str, Any],
    *,
    channel: str = "",
    protocol: str = "",
    resource: str = "",
    transport_config: dict[str, Any] | None = None,
    timeout_s: float | None = None,
    dry_run: bool = False,
) -> NotificationReceipt:
    """跨插件/跨节点统一桥接发送函数。

    解析优先级：
      1) 显式 transport_config / protocol
      2) ctx.resources 中指定的 NotifyResource（含 channels 多通道映射）
      3) 按 channel 名称直接匹配已注册 NotifyTransport
    """
    _ensure_builtin_transports()
    t0 = time.perf_counter()
    try:
        msg = message if isinstance(message, NotificationMessage) else NotificationMessage.from_dict(message)
    except Exception as exc:
        return NotificationReceipt(
            ok=False,
            channel=channel,
            protocol=protocol,
            error=f"通知消息格式非法: {exc}",
            duration_ms=round((time.perf_counter() - t0) * 1000, 2),
        )

    eff_channel = str(channel or msg.channel or "").strip()
    eff_proto = str(protocol or "").strip().lower()
    merged_cfg: dict[str, Any] = {}

    found_res = _find_notify_resources(ctx, resource)
    if resource and not found_res:
        return NotificationReceipt(
            ok=False,
            channel=eff_channel,
            protocol=eff_proto,
            message_id=msg.message_id,
            error=f"未找到指定的 notify 资源: {resource}",
            duration_ms=round((time.perf_counter() - t0) * 1000, 2),
        )

    if found_res:
        _, nres = found_res[0]
        r_channel, r_proto, r_cfg = nres.resolve_channel(eff_channel or eff_proto)
        if r_cfg:
            merged_cfg.update(r_cfg)
        if not eff_channel:
            eff_channel = r_channel
        if not eff_proto:
            eff_proto = r_proto

    if isinstance(transport_config, dict):
        merged_cfg.update(transport_config)
        if not eff_proto and transport_config.get("protocol"):
            eff_proto = str(transport_config["protocol"]).strip().lower()

    if not eff_proto:
        eff_proto = eff_channel.lower()
    if not eff_channel:
        eff_channel = eff_proto
    if timeout_s is not None:
        merged_cfg["timeout"] = float(timeout_s)

    msg.channel = eff_channel
    transport = get_transport(eff_proto)
    if transport is None:
        available = ", ".join(t["protocol"] for t in list_transports()) or "无"
        return NotificationReceipt(
            ok=False,
            channel=eff_channel,
            protocol=eff_proto,
            message_id=msg.message_id,
            error=f"未注册的通知传输协议: '{eff_proto}'（可用协议: {available}）",
            duration_ms=round((time.perf_counter() - t0) * 1000, 2),
        )

    if dry_run:
        return NotificationReceipt(
            ok=True,
            channel=eff_channel,
            protocol=eff_proto,
            message_id=msg.message_id,
            delivered_to=list(msg.to or normalize_recipients(merged_cfg.get("default_to"))),
            status_code=0,
            response="dry_run",
            dry_run=True,
            duration_ms=round((time.perf_counter() - t0) * 1000, 2),
        )

    cancel_token = getattr(ctx, "cancel_token", None)
    return transport.send(msg, config=merged_cfg, cancel_token=cancel_token)


class NotifySendStep(StepPlugin):
    action = "notify.send"
    label = "发送通知"
    group = "通知与桥接"
    lane = "notify"
    color = "#0284c7"
    ports = ["out", "fail"]
    description = (
        "通过统一通知协议发送消息（仅负责通信层与桥接层，内置 smtp / webhook / memory，"
        "也可调用外部插件注册的任意协议）。其他插件可通过 ctx.call('notify.send', {...}) 直接复用。"
    )

    params_schema = {
        "type": "object",
        "properties": {
            "channel": {
                "type": "string",
                "title": "通知通道或协议名",
                "description": "对应 notify 资源中的 channels 键名，或已注册协议名（smtp / webhook / memory / 自定义）",
            },
            "protocol": {
                "type": "string",
                "title": "显式指定传输协议（可选）",
            },
            "resource": {
                "type": "string",
                "title": "通知资源名（可选，默认自动查找 notify 资源）",
            },
            "to": {
                "type": ["array", "string"],
                "title": "接收方列表（邮箱/URL/目标 ID，支持数组或逗号分隔）",
            },
            "cc": {
                "type": ["array", "string"],
                "title": "抄送列表（可选，SMTP 生效）",
            },
            "bcc": {
                "type": ["array", "string"],
                "title": "密送列表（可选，SMTP 生效）",
            },
            "reply_to": {
                "type": "string",
                "title": "回复地址（可选，SMTP 生效）",
            },
            "subject": {
                "type": "string",
                "title": "消息标题 / 邮件主题",
                "default": "",
            },
            "body": {
                "type": "string",
                "title": "消息正文",
                "default": "",
            },
            "content_type": {
                "type": "string",
                "title": "正文格式",
                "enum": ["text/plain", "text/markdown", "text/html", "application/json"],
                "default": "text/plain",
            },
            "level": {
                "type": "string",
                "title": "通知级别",
                "enum": ["info", "warn", "error", "critical"],
                "default": "info",
            },
            "payload": {
                "type": "object",
                "title": "结构化扩展载荷（可选，供 Webhook/桥接通道消费）",
            },
            "headers": {
                "type": "object",
                "title": "附加请求头/邮件头（可选）",
            },
            "attachments": {
                "type": "array",
                "title": "附件列表（可选，每项含 filename、content_type 及 content/content_base64/path）",
            },
            "source": {
                "type": "string",
                "title": "来源插件/节点标识（可选）",
                "default": "",
            },
            "meta": {
                "type": "object",
                "title": "关联元数据（可选，如 run_id/flow_id）",
            },
            "transport_config": {
                "type": "object",
                "title": "临时覆写传输配置（可选，优先级高于环境资源）",
            },
            "timeout_s": {
                "type": "number",
                "title": "超时时间(秒，可选)",
            },
            "dry_run": {
                "type": "boolean",
                "title": "仅校验与路由演练（不真实发送）",
                "default": False,
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        msg_dict = {
            "to": params.get("to"),
            "cc": params.get("cc"),
            "bcc": params.get("bcc"),
            "reply_to": params.get("reply_to") or "",
            "subject": params.get("subject") or "",
            "body": params.get("body") or "",
            "content_type": params.get("content_type") or "text/plain",
            "level": params.get("level") or "info",
            "channel": params.get("channel") or "",
            "source": params.get("source") or "",
            "payload": params.get("payload") if isinstance(params.get("payload"), dict) else {},
            "headers": params.get("headers") if isinstance(params.get("headers"), dict) else {},
            "attachments": params.get("attachments") if isinstance(params.get("attachments"), list) else [],
            "meta": {
                "run_id": str(getattr(ctx, "run_id", "") or ""),
                **(params.get("meta") if isinstance(params.get("meta"), dict) else {}),
            },
        }
        tcfg = dict(params.get("transport_config")) if isinstance(params.get("transport_config"), dict) else None
        ch_or_proto = str(params.get("protocol") or params.get("channel") or "").strip().lower()
        if ch_or_proto == "mailbox":
            vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
            merged_cfg = dict(tcfg or {})
            if not merged_cfg.get("store_dir"):
                proj_dir = str(vars_map.get("project_dir") or vars_map.get("_workspace_root") or "").strip()
                if proj_dir:
                    merged_cfg["store_dir"] = str(Path(proj_dir) / ".wirek" / "mailbox")
            root_val = str(vars_map.get("root_dir") or "").strip()
            if root_val and not merged_cfg.get("root_dir"):
                merged_cfg["root_dir"] = root_val
            pid_val = str(vars_map.get("project_id") or "").strip()
            if pid_val and not merged_cfg.get("project_id"):
                merged_cfg["project_id"] = pid_val
            if vars_map.get("_event_depth") is not None and "event_depth" not in merged_cfg:
                try:
                    merged_cfg["event_depth"] = int(vars_map.get("_event_depth") or 0)
                except (TypeError, ValueError):
                    pass
            tcfg = merged_cfg
        receipt = send_notification(
            ctx,
            msg_dict,
            channel=str(params.get("channel") or ""),
            protocol=str(params.get("protocol") or ""),
            resource=str(params.get("resource") or ""),
            transport_config=tcfg,
            timeout_s=float(params["timeout_s"]) if params.get("timeout_s") not in (None, "") else None,
            dry_run=bool(params.get("dry_run", False)),
        )
        data = receipt.to_dict()
        return StepResult(
            ok=receipt.ok,
            actual=data,
            output_var=data,
            error=receipt.error,
            duration_ms=receipt.duration_ms,
            next_port="out" if receipt.ok else "fail",
        )


class NotifyChannelsStep(StepPlugin):
    action = "notify.channels"
    label = "查询通知通道"
    group = "通知与桥接"
    lane = "notify"
    color = "#0369a1"
    ports = ["out"]
    description = "列出当前已注册的通知传输协议及环境资源中的命名通道（已自动脱敏，不泄露密码或密钥）"

    params_schema = {
        "type": "object",
        "properties": {
            "resource": {
                "type": "string",
                "title": "指定通知资源名（可选，留空列出全部 notify 资源）",
            },
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _ensure_builtin_transports()
        t0 = time.perf_counter()
        protocols = list_transports()
        configured: list[dict[str, Any]] = []
        for rname, nres in _find_notify_resources(ctx, str(params.get("resource") or "").strip()):
            for ch in nres.describe_channels():
                configured.append({"resource": rname, **ch})
        payload = {
            "schema_version": NOTIFY_SCHEMA_VERSION,
            "protocols": protocols,
            "configured_channels": configured,
        }
        return StepResult(
            ok=True,
            actual=payload,
            output_var=payload,
            duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            next_port="out",
        )



class NotifyReadStep(StepPlugin):
    action = "notify.read"
    label = "读取异步收件箱"
    group = "通知与桥接"
    lane = "notify"
    color = "#0284c7"
    ports = ["out"]
    description = "从 mailbox 异步收件箱按收件人读取未读/历史消息并可选标记已读（复用 notify 统一消息信封）"

    params_schema = {
        "type": "object",
        "properties": {
            "recipient": {"type": "string", "title": "收件人/频道标识（留空或 * 表示全部）", "default": ""},
            "consumer": {"type": "string", "title": "订阅者标识（多 Agent 同听同一频道时用于独立已读游标，留空同 recipient）", "default": ""},
            "unread_only": {"type": "boolean", "title": "仅读取未读消息", "default": True},
            "mark_read": {"type": "boolean", "title": "读取后标记为已读", "default": True},
            "limit": {"type": "integer", "title": "最多返回条数", "default": 20, "minimum": 1},
            "store_dir": {"type": "string", "title": "邮箱目录（可选，默认跟随项目目录 .wirek/mailbox）", "default": ""},
        },
    }

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        _ensure_builtin_transports()
        t0 = time.perf_counter()
        recipient = str(params.get("recipient") or "").strip()
        consumer = str(params.get("consumer") or "").strip()
        unread_only = bool(params.get("unread_only", True))
        mark_read = bool(params.get("mark_read", True))
        limit = max(1, int(params.get("limit") or 20))
        store_dir = str(params.get("store_dir") or "").strip()
        if not store_dir:
            vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
            proj_dir = str(vars_map.get("project_dir") or vars_map.get("_workspace_root") or "").strip()
            if proj_dir:
                store_dir = str(Path(proj_dir) / ".wirek" / "mailbox")
        cfg = {"store_dir": store_dir} if store_dir else {}
        transport = get_transport("mailbox")
        if transport is None or not hasattr(transport, "read_messages"):
            return StepResult(ok=False, error="mailbox 传输层不可用", next_port="out")
        msgs = transport.read_messages(
            recipient=recipient,
            consumer=consumer,
            unread_only=unread_only,
            mark_read=mark_read,
            limit=limit,
            config=cfg,
        )
        payload = {
            "schema_version": NOTIFY_SCHEMA_VERSION,
            "recipient": recipient or "*",
            "consumer": consumer or recipient or "*",
            "unread_only": unread_only,
            "count": len(msgs),
            "messages": msgs,
        }
        return StepResult(
            ok=True,
            actual=payload,
            output_var=payload,
            views=[
                {
                    "schema_version": 1,
                    "kind": "notify_mailbox",
                    "title": f"异步收件箱 ({recipient or '*'})",
                    "data": payload,
                    "fallback": payload,
                }
            ],
            duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            next_port="out",
        )


def register(registry: PluginRegistry) -> None:
    _ensure_builtin_transports()
    registry.register_resource(NotifyResource)
    registry.register_step(NotifySendStep())
    registry.register_step(NotifyChannelsStep())
    registry.register_step(NotifyReadStep())
    registry.catalog.register_mcp_tool(
        "notify_list_channels",
        "列出当前已注册的通知传输协议与统一消息信封 Schema（不返回敏感凭据）",
        {"type": "object", "properties": {}},
        lambda _args, _mcp_ctx: {
            "ok": True,
            "schema_version": NOTIFY_SCHEMA_VERSION,
            "protocols": list_transports(),
        },
    )
    skill_path = Path(__file__).parent / "skills" / "notify-bridge" / "SKILL.md"
    if skill_path.is_file():
        registry.catalog.register_skill(
            "notify-bridge",
            path=skill_path,
            content=skill_path.read_text(encoding="utf-8"),
        )


__all__ = [
    "PACK_META",
    "NOTIFY_SCHEMA_VERSION",
    "NotificationMessage",
    "NotificationReceipt",
    "NotifyTransport",
    "NotifyResource",
    "NotifySendStep",
    "NotifyChannelsStep",
    "NotifyReadStep",
    "SmtpTransport",
    "WebhookTransport",
    "MemoryTransport",
    "MailboxTransport",
    "register_transport",
    "unregister_transport",
    "get_transport",
    "list_transports",
    "send_notification",
    "redact_config",
    "register",
]
