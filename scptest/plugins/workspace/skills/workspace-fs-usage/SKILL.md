---
name: workspace-fs-usage
description: 使用 workspace.open / workspace.diff 与 fs.list / fs.read / fs.write / fs.edit / fs.grep 管理工作区隔离与安全文件读写。
---

# 工作区与文件积木使用指南

- 先放置 `workspace.open` 声明目标目录（可开启 `git_worktree: true` 创建独立隔离工作树），下游所有 `fs.*`、`harness.*`、`agent_control.*` 节点会自动继承 `_workspace_root`。
- `fs.list` / `fs.read` / `fs.grep` 用于只读探索；`fs.write` / `fs.edit` 用于新建或精准局部修改，全部强制受工作区路径越界防护。
- 这些节点既可以直接在画布上连线执行，也可以通过 `harness.context` / `harness.loop` 的 `step_tools` 或 `include_workspace_tools: true` 直接作为 LLM 工具暴露给模型调用。
- 结束时可用 `workspace.diff` 采集修改文件清单与 diff，并可选 `cleanup_worktree: true` 自动清理临时工作树。
