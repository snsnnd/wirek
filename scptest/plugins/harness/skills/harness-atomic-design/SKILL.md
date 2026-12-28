---
name: harness-atomic-design
description: 使用原生 harness 插件（Node-as-Tool、Flow-as-Hook、harness.loop 与原子节点）以及 workspace 插件拼装白盒专职 Agent Flow。
---

# Agent Harness 原生编排指南

1. **工作区即节点**：用 `workspace.open` 声明工作区（可开 `git_worktree: true`），下游所有 `fs.*`（`fs.list` / `fs.read` / `fs.write` / `fs.edit` / `fs.grep`）与 `harness.*` 自动继承 `_workspace_root`。
2. **节点即工具（Node-as-Tool）**：在 `harness.context` 或 `harness.loop` 里通过 `step_tools` / `include_workspace_tools` / `mcp_tools` / `skills`（支持 `progressive_skills: true` 按需 `harness.load_skill`）直接暴露任意 TestHub 节点与 MCP 工具给模型。
3. **Flow 即钩子（Flow-as-Hook）**：`harness.loop` 支持挂载 4 个生命周期子流程：
   - `on_before_model`：每轮推理前检查或中止；
   - `on_before_tool`：拦截危险工具（如 `fs.write`）走 `manual.decide` 审批或改写参数；
   - `on_after_tool`：工具结果脱敏、审计或改写；
   - `on_finish`：结束前跑验收测试 Flow，未通过时自动把反馈回灌给模型继续修复。
4. **Agent Flow 即 Harness**：用 `harness` 拼好的任意专职 Flow 都可直接在 `agent_control.run(harness="flow", flow_id="...")` 中被当作标准 Agent 后端调用，与外部 Claude/Gemini/Codex CLI 混编团队。
