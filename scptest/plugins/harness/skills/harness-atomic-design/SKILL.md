---
name: harness-atomic-design
description: 使用原生 harness 插件（画布节点注入 Skills/MCP/Node-as-Tool/Flow-Hook、harness.loop 与原子节点）以及 workspace 插件拼装白盒专职 Agent Flow。
---

# Agent Harness 原生编排指南

1. **工作区即节点**：用 `workspace.open` 声明工作区（可开 `git_worktree: true`），下游所有 `fs.*`（`fs.list` / `fs.read` / `fs.write` / `fs.edit` / `fs.grep`）与 `harness.*` 自动继承 `_workspace_root`。
2. **上下文由节点流式注入（画布连线）**：不再在 `harness.context` / `harness.loop` 里堆叠 Skills、MCP、工具和钩子参数，而是按顺序连线：
   - `harness.context`：创建上下文，设置 System 规则与用户消息；
   - `harness.skill`：注入一个 Skill（`progressive: true` 时仅注入索引并挂载 `harness.load_skill` 工具）；
   - `harness.mcp`：挂载一个已注册 MCP 工具；
   - `harness.tool`：把一个或多个画布节点 action（或 `preset: workspace` / `workspace_read`）暴露为 Node-as-Tool；
   - `harness.hook`：把任意子流程绑定为 `before_model` / `before_tool` / `after_tool` / `finish` 生命周期钩子；
   - 下游 `harness.loop` / `harness.model` 留空 `context` 即可自动继承上一步输出的 harness 上下文。
3. **Flow 即钩子（Flow-as-Hook）**：用 `harness.hook` 节点绑定生命周期子流程：
   - `before_model`：每轮推理前检查或中止；
   - `before_tool`：拦截危险工具（如 `fs.write`）走 `manual.decide` 审批或改写参数；
   - `after_tool`：工具结果脱敏、审计或改写；
   - `finish`：结束前跑验收测试 Flow，未通过时自动把反馈回灌给模型继续修复。
4. **API 配置归环境**：`harness.loop` / `harness.model` / `harness.compact` 不再重复填写 `api_key` / `base_url`，统一从环境配置或系统环境变量读取：
   - 流程/环境变量：`harness_provider`、`harness_model`、`harness_api_key`、`harness_base_url`（摘要模型可用 `harness_summary_*` 覆盖）；
   - 系统环境变量：`TESTHUB_LLM_PROVIDER` / `TESTHUB_LLM_MODEL` / `TESTHUB_LLM_API_KEY` / `TESTHUB_LLM_BASE_URL`，以及各 provider 标准变量如 `OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`GEMINI_API_KEY`；
   - 节点上的 `provider` / `model` 仅作为可选覆盖项（mock 调试时填写 `mock` 即可）。
5. **Agent Flow 即 Harness**：用 `harness` 拼好的任意专职 Flow 都可直接在 `agent_control.run(harness="flow", flow_id="...")` 中被当作标准 Agent 后端调用，与外部 Claude/Gemini/Codex CLI 混编团队。
