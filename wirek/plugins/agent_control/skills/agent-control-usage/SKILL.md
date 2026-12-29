---
name: agent-control-usage
description: Use when building or editing Flows that control external CLI Agents (Claude Code, Gemini/Antigravity CLI, Codex, or custom CLIs) via agent_control.context and agent_control.run steps.
---

# Agent 控制插件使用规范

`agent_control` 插件用于编排外部 CLI Agent，提供两个积木：

1. **`agent_control.context`（装配 Agent 上下文）**：可视化勾选核心/插件 Skills 与 MCP 工具，输出可复用上下文对象给下游多个 `agent_control.run` 节点。
2. **`agent_control.run`（运行外部 CLI Agent）**：流式无头运行 `claude` / `gemini` / `codex` / `custom`，自动提取按真实时序交错的 `trace`（思考 ↔ 动作）和最终 Markdown 回复 `text`。

## 关键特性

- **实时流式进度**：逐行解析 `stream-json` 并通过 `on_progress` 实时推送思考与动作事件；若本机旧版 CLI 不支持 `stream-json`，自动降级纯文本重试。
- **MCP 注入**：`claude`/`custom` 走原生 `--mcp-config`；`gemini`/`codex` 自动降级为提示词级能力注入。
- **并行防冲突**：多 Agent 并行改代码时开启 `git_worktree: true`，自动在独立临时工作树运行并返回 `worktree.changed_files` 与 `worktree.diff`。
- **预算熔断**：通过 `max_budget_tokens` 与 `max_runs_per_flow` 限制单次 Flow 的累计消耗，防循环失控。
- **会话续聊**：将上游 `{{step1.session_id}}` 填入下游 `resume_session_id` 即可沿用同一上下文继续对话。
