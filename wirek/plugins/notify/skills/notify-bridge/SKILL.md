---
name: notify-bridge
description: >-
  wirek 统一通知通信层与桥接协议说明。当需要通过 notify.send 发送通知、
  在环境变量中配置 notify 资源，或在外部插件中注册自定义 NotifyTransport 协议时使用。
---

# notify 统一通知协议与桥接指南

`notify` 插件只负责**协议规范、底层通信传输与桥接注册**，不包含任何业务告警逻辑或厂商私有 SDK。

## 1. 标准节点调用（推荐）

其他插件或 Flow 节点统一通过以下方式调用：

- Flow 画布：连接 `notify.send` 节点（端口 `out` / `fail`）。
- 其他插件内部（Python）：
  ```python
  res = ctx.call("notify.send", {
      "channel": "ops_mail",
      "to": ["dev@example.com"],
      "subject": "构建完成",
      "body": "产物已归档",
      "level": "info",
      "source": "reporters",
      "payload": {"run_id": ctx.run_id},
  })
  ```
- Python 桥接函数：`from wirek.plugins.notify import send_notification`。
- 通道发现：`notify.channels` 节点或 MCP 工具 `notify_list_channels`（自动脱敏）。

## 2. 内置传输协议

- `smtp`：标准 `smtplib`，支持明文 / `STARTTLS` / `SSL`、认证、`cc`/`bcc`/`reply_to`、`text/plain`、`text/html` 与附件。
- `webhook`：标准 `urllib.request`，推送 `schema_version: "1.0"` JSON 信封，支持自定义 `headers` 与可选 HMAC-SHA256 签名（`X-Wirek-Signature-256`）。
- `memory`：进程内记录通道，用于单元测试与无副作用演练。

## 3. 外部插件接入新协议

```python
from wirek.plugins.notify import (
    NotificationMessage,
    NotificationReceipt,
    NotifyTransport,
    register_transport,
)

class CustomImTransport(NotifyTransport):
    protocol = "custom_im"
    display_name = "自定义 IM 通道"

    def send(self, message: NotificationMessage, *, config: dict, cancel_token=None) -> NotificationReceipt:
        ...

register_transport("custom_im", CustomImTransport())
```
