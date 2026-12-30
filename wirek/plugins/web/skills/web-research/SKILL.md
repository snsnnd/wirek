---
name: web-research
description: >-
  wirek 联网搜索与网页抓取工具指南。需要检索最新外部文档、API 规范、报错方案，
  或抓取指定 URL 的正文内容时使用。
---

# web 联网搜索与抓取指南

- `web.search`：输入 `query`（与可选 `max_results`、`provider`），返回 `[{title, url, snippet}]`。
  - 未显式指定 `provider` 时，自动优先使用已配置 Key 的 `tavily` / `serper`，否则回退免 Key 的 `duckduckgo`。
  - 如遇反爬或人机验证，工具会直接返回 `ok=False` 停止，请勿重试绕过。
- `web.fetch`：输入 `url`（默认启用 SSRF 内网/回环拦截），自动把 HTML 提取为纯文本并按 `max_chars` 截断。
- `web.providers` / MCP `web_list_providers`：查看可用搜索引擎与 Key 是否已配置（不暴露密钥）。
- 外部插件可通过 `register_search_provider("<name>", MyProvider())` 接入任意搜索服务。
