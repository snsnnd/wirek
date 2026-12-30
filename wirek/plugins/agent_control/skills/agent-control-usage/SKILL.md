---
name: agent-control-usage
description: Use when building or editing Flows that control external CLI Agents (Claude Code, OpenCode/ACP, Gemini/Antigravity CLI, Codex, or custom CLIs) via agent_control.run with top cap port capability mounting.
---

# Agent 控制插件使用规范

`agent_control` 插件用于编排外部 CLI Agent，统一提供单个节点：

- **`agent_control.run`（运行外部 CLI Agent）**：流式无头运行 `claude` / `opencode` / `acp` / `gemini` / `codex` / `custom`，自动提取按真实时序交错的 `trace`（思考 ↔ 动作）和最终 Markdown 回复 `text`。
  - **能力挂载**：统一通过顶部 **`cap`** 端口挂载 `harness.skill` / `harness.mcp` / `harness.kit` / `control.call_flow` 工具包节点（不再提供独立 `agent_control.context` 或属性级 `skills` 字段）。
  - **上下文复用**：上游可直接接入 `harness.context`，并自动注入共享 `harness.goal` 与 `harness.todo`。

## 关键特性

- **实时流式进度**：逐行解析 `stream-json` 并通过 `on_progress` 实时推送思考与动作事件；若本机旧版 CLI 不支持 `stream-json`，自动降级纯文本重试。
- **MCP 注入**：`claude`/`custom` 走原生 `--mcp-config`；`gemini`/`codex` 自动降级为提示词级能力注入。
- **并行防冲突**：多 Agent 并行改代码时开启 `git_worktree: true`，自动在独立临时工作树运行并返回 `worktree.changed_files` 与 `worktree.diff`。
- **预算熔断**：通过 `max_budget_tokens` 与 `max_runs_per_flow` 限制单次 Flow 的累计消耗，防循环失控。
- **会话续聊**：将上游 `{{step1.session_id}}` 填入下游 `resume_session_id` 即可沿用同一上下文继续对话。
