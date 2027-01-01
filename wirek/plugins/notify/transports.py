# -*- coding: utf-8 -*-
"""
内置零依赖标准库通知传输适配器：
  - SmtpTransport    — 标准 SMTP / STARTTLS / SSL 邮件传输
  - WebhookTransport — 通用 HTTP POST/PUT JSON 信封推送（支持可选 HMAC-SHA256 签名）
  - MemoryTransport  — 内存记录通道（用于单元测试、本地模拟与无副作用演练）
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import smtplib
import ssl
import tempfile
import threading
import time
import urllib.error
import urllib.request
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from .protocol import NotificationMessage, NotificationReceipt, NotifyTransport, normalize_recipients


def _is_cancelled(cancel_token: Any) -> bool:
    return cancel_token is not None and bool(getattr(cancel_token, "cancelled", False))


def _sanitize_error(exc: Exception, secrets: list[str] | None = None) -> str:
    msg = f"{type(exc).__name__}: {exc}"
    for s in secrets or []:
        if s and len(s) >= 2:
            msg = msg.replace(s, "***")
    return msg


class SmtpTransport(NotifyTransport):
    protocol = "smtp"
    display_name = "SMTP 邮件"
    description = "基于标准 smtplib 的 SMTP / STARTTLS / SSL 邮件通信通道（支持纯文本、HTML 与附件）"
    config_schema = {
        "type": "object",
        "properties": {
            "host": {"type": "string", "title": "SMTP 服务器地址"},
            "port": {"type": "integer", "title": "端口", "default": 587},
            "username": {"type": "string", "title": "账号（可选）"},
            "password": {"type": "string", "title": "密码 / 授权码（可选）"},
            "from_addr": {"type": "string", "title": "发件人地址"},
            "use_ssl": {"type": "boolean", "title": "启用 SSL/TLS 直连（如 465）", "default": False},
            "use_tls": {"type": "boolean", "title": "启用 STARTTLS（如 587）", "default": True},
            "timeout": {"type": "number", "title": "超时(秒)", "default": 15.0},
            "verify_ssl": {"type": "boolean", "title": "校验服务端 TLS 证书", "default": True},
        },
        "required": ["host"],
    }

    def send(
        self,
        message: NotificationMessage,
        *,
        config: dict[str, Any],
        cancel_token: Any = None,
    ) -> NotificationReceipt:
        t0 = time.perf_counter()
        if _is_cancelled(cancel_token):
            return NotificationReceipt(
                ok=False,
                channel=message.channel,
                protocol=self.protocol,
                message_id=message.message_id,
                error="任务已取消，未发送邮件",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        host = str(config.get("host") or "").strip()
        if not host:
            return NotificationReceipt(
                ok=False,
                channel=message.channel,
                protocol=self.protocol,
                message_id=message.message_id,
                error="SMTP 配置缺少 host",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        use_ssl = bool(config.get("use_ssl", False))
        default_port = 465 if use_ssl else (587 if config.get("use_tls", True) else 25)
        port = int(config.get("port") or default_port)
        use_tls = False if use_ssl else bool(config.get("use_tls", True))
        timeout = max(0.5, float(config.get("timeout", 15.0)))
        verify_ssl = bool(config.get("verify_ssl", True))
        username = str(config.get("username") or "").strip()
        password = str(config.get("password") or "")
        from_addr = str(config.get("from_addr") or username or "").strip()
        if not from_addr:
            return NotificationReceipt(
                ok=False,
                channel=message.channel,
                protocol=self.protocol,
                message_id=message.message_id,
                error="SMTP 配置缺少 from_addr（或 username）",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        to_list = message.to or normalize_recipients(config.get("default_to"))
        all_rcpts = list(dict.fromkeys([*to_list, *message.cc, *message.bcc]))
        if not all_rcpts:
            return NotificationReceipt(
                ok=False,
                channel=message.channel,
                protocol=self.protocol,
                message_id=message.message_id,
                error="缺少收件人（to / cc / bcc）",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        em = EmailMessage()
        em["From"] = from_addr
        if to_list:
            em["To"] = ", ".join(to_list)
        if message.cc:
            em["Cc"] = ", ".join(message.cc)
        if message.reply_to:
            em["Reply-To"] = message.reply_to
        em["Subject"] = message.subject
        em["Message-ID"] = f"<{message.message_id}@wirek.local>"
        for hk, hv in message.headers.items():
            if hk.lower() not in ("from", "to", "cc", "bcc", "subject", "message-id"):
                em[hk] = hv

        if message.content_type == "text/html":
            em.set_content("请使用支持 HTML 的邮件客户端查看本内容。")
            em.add_alternative(message.body, subtype="html")
        elif message.content_type == "application/json":
            body_text = message.body or json.dumps(message.payload, ensure_ascii=False, indent=2)
            em.set_content(body_text, subtype="plain", charset="utf-8")
        else:
            em.set_content(message.body, subtype="plain", charset="utf-8")

        for att in message.attachments:
            filename = str(att.get("filename") or att.get("name") or "attachment.bin")
            ctype = str(att.get("content_type") or "application/octet-stream")
            maintype, _, subtype = ctype.partition("/")
            if not maintype or not subtype:
                maintype, subtype = "application", "octet-stream"
            if att.get("content_base64") is not None:
                raw_bytes = base64.b64decode(str(att["content_base64"]))
            elif att.get("path"):
                raw_bytes = Path(str(att["path"])).read_bytes()
            elif isinstance(att.get("content"), (bytes, bytearray)):
                raw_bytes = bytes(att["content"])
            else:
                raw_bytes = str(att.get("content") or "").encode("utf-8")
            em.add_attachment(raw_bytes, maintype=maintype, subtype=subtype, filename=filename)

        ssl_ctx = ssl.create_default_context() if verify_ssl else ssl._create_unverified_context()
        try:
            if _is_cancelled(cancel_token):
                return NotificationReceipt(
                    ok=False,
                    channel=message.channel,
                    protocol=self.protocol,
                    message_id=message.message_id,
                    error="任务已取消",
                    duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                )
            if use_ssl:
                client: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=timeout, context=ssl_ctx)
            else:
                client = smtplib.SMTP(host, port, timeout=timeout)
            with client:
                client.ehlo()
                if use_tls:
                    client.starttls(context=ssl_ctx)
                    client.ehlo()
                if username:
                    client.login(username, password)
                if _is_cancelled(cancel_token):
                    return NotificationReceipt(
                        ok=False,
                        channel=message.channel,
                        protocol=self.protocol,
                        message_id=message.message_id,
                        error="任务已取消，已中止邮件投递",
                        duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                    )
                refused = client.send_message(em, from_addr=from_addr, to_addrs=all_rcpts)
            delivered = [r for r in all_rcpts if r not in refused]
            if refused and not delivered:
                return NotificationReceipt(
                    ok=False,
                    channel=message.channel,
                    protocol=self.protocol,
                    message_id=message.message_id,
                    delivered_to=[],
                    status_code=550,
                    error=f"全部收件人被拒收: {', '.join(sorted(refused.keys()))}",
                    duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                )
            if refused:
                return NotificationReceipt(
                    ok=False,
                    channel=message.channel,
                    protocol=self.protocol,
                    message_id=message.message_id,
                    delivered_to=delivered,
                    status_code=250,
                    error=f"部分收件人被拒收: {', '.join(sorted(refused.keys()))}",
                    duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                )
            return NotificationReceipt(
                ok=True,
                channel=message.channel,
                protocol=self.protocol,
                message_id=message.message_id,
                delivered_to=delivered,
                status_code=250,
                response="accepted",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )
        except smtplib.SMTPRecipientsRefused as exc:
            refused_addrs = sorted(exc.recipients.keys())
            return NotificationReceipt(
                ok=False,
                channel=message.channel,
                protocol=self.protocol,
                message_id=message.message_id,
                delivered_to=[],
                status_code=550,
                error=f"全部收件人被拒收: {', '.join(refused_addrs)}",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )
        except Exception as exc:
            return NotificationReceipt(
                ok=False,
                channel=message.channel,
                protocol=self.protocol,
                message_id=message.message_id,
                error=_sanitize_error(exc, secrets=[password]),
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )


class WebhookTransport(NotifyTransport):
    protocol = "webhook"
    display_name = "HTTP Webhook 桥接"
    description = "将标准通知 JSON 信封通过 HTTP POST/PUT 推送到任意外部服务或消息网关（支持可选 HMAC-SHA256 签名）"
    config_schema = {
        "type": "object",
        "properties": {
            "url": {"type": "string", "title": "目标 Webhook URL"},
            "method": {"type": "string", "title": "HTTP 方法", "enum": ["POST", "PUT"], "default": "POST"},
            "headers": {"type": "object", "title": "默认请求头（可选）"},
            "signing_secret": {"type": "string", "title": "HMAC-SHA256 签名密钥（可选）"},
            "timeout": {"type": "number", "title": "超时(秒)", "default": 10.0},
        },
        "required": ["url"],
    }

    def send(
        self,
        message: NotificationMessage,
        *,
        config: dict[str, Any],
        cancel_token: Any = None,
    ) -> NotificationReceipt:
        t0 = time.perf_counter()
        if _is_cancelled(cancel_token):
            return NotificationReceipt(
                ok=False,
                channel=message.channel,
                protocol=self.protocol,
                message_id=message.message_id,
                error="任务已取消，未发送 Webhook",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        url = str(config.get("url") or (message.to[0] if message.to else "")).strip()
        if not url or not url.startswith(("http://", "https://")):
            return NotificationReceipt(
                ok=False,
                channel=message.channel,
                protocol=self.protocol,
                message_id=message.message_id,
                error="Webhook 配置缺少合法 url（需以 http:// 或 https:// 开头）",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        method = str(config.get("method") or "POST").strip().upper()
        if method not in ("POST", "PUT"):
            method = "POST"
        timeout = max(0.5, float(config.get("timeout", 10.0)))
        signing_secret = str(config.get("signing_secret") or "")

        req_headers = {"Content-Type": "application/json; charset=utf-8"}
        cfg_headers = config.get("headers")
        if isinstance(cfg_headers, dict):
            req_headers.update({str(k): str(v) for k, v in cfg_headers.items()})
        req_headers.update(message.headers)

        envelope = message.to_envelope()
        body_bytes = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
        if signing_secret:
            sig = hmac.new(signing_secret.encode("utf-8"), body_bytes, hashlib.sha256).hexdigest()
            req_headers["X-Wirek-Signature-256"] = f"sha256={sig}"

        req = urllib.request.Request(url, data=body_bytes, headers=req_headers, method=method)
        secrets = [signing_secret]
        for hk, hv in req_headers.items():
            if hk.lower() in ("authorization", "x-api-key", "x-token"):
                secrets.append(hv)

        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = int(resp.status)
                raw = resp.read().decode("utf-8", errors="replace")[:500]
            ok = 200 <= status < 300
            return NotificationReceipt(
                ok=ok,
                channel=message.channel,
                protocol=self.protocol,
                message_id=message.message_id,
                delivered_to=[url] if ok else [],
                status_code=status,
                response=raw,
                error="" if ok else f"Webhook 返回非 2xx 状态码: {status}",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            return NotificationReceipt(
                ok=False,
                channel=message.channel,
                protocol=self.protocol,
                message_id=message.message_id,
                status_code=int(exc.code),
                response=err_body,
                error=f"Webhook HTTP 错误 {exc.code}: {err_body or exc.reason}",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )
        except Exception as exc:
            return NotificationReceipt(
                ok=False,
                channel=message.channel,
                protocol=self.protocol,
                message_id=message.message_id,
                error=_sanitize_error(exc, secrets=secrets),
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )


class MemoryTransport(NotifyTransport):
    """内存记录传输（用于单元测试、无外部副作用的演练或跨插件管道检查）。"""

    protocol = "memory"
    display_name = "内存记录（测试/演练）"
    description = "将通知信封保存在进程内环形缓冲区中，不发起真实网络请求"
    config_schema = {
        "type": "object",
        "properties": {
            "max_items": {"type": "integer", "title": "最大保留条数", "default": 200},
        },
    }

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.messages: list[dict[str, Any]] = []

    def clear(self) -> None:
        with self._lock:
            self.messages.clear()

    def send(
        self,
        message: NotificationMessage,
        *,
        config: dict[str, Any],
        cancel_token: Any = None,
    ) -> NotificationReceipt:
        t0 = time.perf_counter()
        if _is_cancelled(cancel_token):
            return NotificationReceipt(
                ok=False,
                channel=message.channel,
                protocol=self.protocol,
                message_id=message.message_id,
                error="任务已取消",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )
        max_items = max(1, int(config.get("max_items") or 200))
        with self._lock:
            self.messages.append(message.to_envelope())
            if len(self.messages) > max_items:
                self.messages = self.messages[-max_items:]
        return NotificationReceipt(
            ok=True,
            channel=message.channel,
            protocol=self.protocol,
            message_id=message.message_id,
            delivered_to=list(message.to or ["memory"]),
            status_code=200,
            response="recorded",
            duration_ms=round((time.perf_counter() - t0) * 1000, 2),
        )


class MailboxTransport(NotifyTransport):
    """本地 JSONL 异步收件箱传输（供多 Agent / 子流程之间复用 notify 统一信封进行定向投递与消费）。"""

    protocol = "mailbox"
    display_name = "异步收件箱（Mailbox）"
    description = "将通知信封持久化写入本地 JSONL 邮箱，支持按收件人/未读状态拉取与已读标记"
    config_schema = {
        "type": "object",
        "properties": {
            "store_dir": {"type": "string", "title": "邮箱落盘目录（留空使用项目目录或临时目录）"},
            "max_items": {"type": "integer", "title": "最大保留条数", "default": 500},
        },
    }

    def __init__(self) -> None:
        self._lock = threading.RLock()

    @staticmethod
    def _resolve_file(config: dict[str, Any] | None = None) -> Path:
        raw_dir = str((config or {}).get("store_dir") or "").strip()
        if raw_dir:
            base = Path(raw_dir)
        else:
            base = Path(tempfile.gettempdir()) / "wirek_mailboxes"
        base.mkdir(parents=True, exist_ok=True)
        return base / "mailbox.jsonl"

    def _load_records(self, path: Path) -> list[dict[str, Any]]:
        if not path.is_file():
            return []
        records: list[dict[str, Any]] = []
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    records.append(obj)
            except Exception:
                continue
        return records

    def _save_records(self, path: Path, records: list[dict[str, Any]]) -> None:
        tmp = path.with_suffix(".jsonl.tmp")
        text = "\n".join(json.dumps(r, ensure_ascii=False) for r in records)
        if text:
            text += "\n"
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)

    def send(
        self,
        message: NotificationMessage,
        *,
        config: dict[str, Any],
        cancel_token: Any = None,
    ) -> NotificationReceipt:
        t0 = time.perf_counter()
        if _is_cancelled(cancel_token):
            return NotificationReceipt(
                ok=False,
                channel=message.channel or self.protocol,
                protocol=self.protocol,
                message_id=message.message_id,
                error="任务已取消",
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
            )
        targets = list(message.to or ["*"])
        max_items = max(1, int(config.get("max_items") or 500))
        path = self._resolve_file(config)
        entry = {
            **message.to_envelope(),
            "to": targets,
            "read_by": [],
        }
        with self._lock:
            records = self._load_records(path)
            records.append(entry)
            if len(records) > max_items:
                records = records[-max_items:]
            self._save_records(path, records)
        # 写入成功后异步通知事件触发器（mailbox:<target>），失败不影响消息投递
        root_dir = config.get("root_dir")
        if root_dir:
            try:
                from ...runtime.triggers import emit_trigger_event

                pid = str(config.get("project_id") or "")
                ev_depth = int(config.get("event_depth") or 0)
                for tgt in dict.fromkeys(targets):
                    emit_trigger_event(
                        Path(str(root_dir)),
                        f"mailbox:{tgt}",
                        payload={
                            "message_id": message.message_id,
                            "to": targets,
                            "subject": message.subject,
                            "source": message.source,
                            "channel": message.channel or self.protocol,
                        },
                        project_id=pid,
                        depth=ev_depth,
                    )
            except Exception:
                pass
        return NotificationReceipt(
            ok=True,
            channel=message.channel or self.protocol,
            protocol=self.protocol,
            message_id=message.message_id,
            delivered_to=targets,
            status_code=200,
            response=f"queued:{len(targets)}",
            duration_ms=round((time.perf_counter() - t0) * 1000, 2),
        )

    def read_messages(
        self,
        *,
        recipient: str = "",
        consumer: str = "",
        unread_only: bool = True,
        mark_read: bool = True,
        limit: int = 20,
        config: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        target = str(recipient or "").strip()
        reader_key = str(consumer or "").strip() or target or "*"
        cap = max(1, int(limit or 20))
        path = self._resolve_file(config)
        matched: list[dict[str, Any]] = []
        dirty = False
        with self._lock:
            records = self._load_records(path)
            for rec in records:
                recipients = [str(r).strip() for r in (rec.get("to") or []) if str(r).strip()]
                is_for_me = (
                    not target
                    or target in ("*", "all")
                    or "*" in recipients
                    or "all" in recipients
                    or target in recipients
                )
                if not is_for_me:
                    continue
                read_by = [str(x) for x in (rec.get("read_by") or [])]
                if unread_only and reader_key in read_by:
                    continue
                matched.append(dict(rec))
                if mark_read and reader_key not in read_by:
                    read_by.append(reader_key)
                    rec["read_by"] = read_by
                    dirty = True
                if len(matched) >= cap:
                    break
            if dirty:
                self._save_records(path, records)
        return matched
