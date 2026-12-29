---
name: workspace-fs-usage
description: 使用 workspace.open / workspace.diff 与 fs.list / fs.read / fs.write / fs.edit / fs.grep 管理工作区隔离、命名工作区与安全文件读写。
---

# 工作区与文件积木使用指南

- 先放置 `workspace.open` 声明目标目录（可开启 `git_worktree: true` 创建独立隔离工作树；通过 `alias` 可同时打开多个命名工作区，如 `default` / `target` / `output`）。下游 `fs.*`、`harness.*`、`agent_control.*` 节点默认继承 `_workspace_root` / `_workspaces`。
- `fs.*` 与 `workspace.diff` 支持通过 `workspace` 参数指定目标工作区别名（默认 `default`），实现跨目录读取与输出。
- `fs.list` / `fs.read` / `fs.grep` 用于只读探索；`fs.write` / `fs.edit` 用于新建或精准局部修改，全部强制受工作区路径越界防护。
- 这些节点可直接在画布上按顺序连线执行，也可以连到 Agent Harness 节点（`harness.agent` / `harness.context` / `harness.kit`）的顶部 `cap` 端口作为 LLM 工具；串联多个工具时前一个执行成功会自动解锁下游，节点上已填写的常量参数会锁定隐藏，留空或 `{{ai}}` / `{{ai:说明}}` 字段才开放给模型填写。
- 结束时可用 `workspace.diff` 采集修改文件清单与 diff，并可选 `cleanup_worktree: true` 自动清理临时工作树。
