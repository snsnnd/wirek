---
name: harness-atomic-design
description: 使用 Agent Harness v2（图原生能力绑定：顶部 cap/hook 端口、harness.agent/model/context/kit 与 Skill/MCP 资产卡）拼装白盒专职 Agent Flow。
---

# Agent Harness v2 编排指南

## 1. 极简节点模型

- **`harness.agent`**：标准一键 Agent Loop，右侧 `out` 输出，顶部提供 `cap`（能力）与 `hook`（钩子）端口。
- **`harness.model`**：单步模型推理；可单次问答、多模型接力，或配合 `control.while` 自建 Loop。`execute_tools: true` 时自动执行本轮工具调用。
- **`harness.context`**：独立上下文/记忆盒；通常放在 Agent/Model **上游**，用于创建/恢复会话、向下游注入历史上下文与共享能力/钩子；按 `session_id` 落盘到 `.harness/sessions/<id>.json`，支持显式压缩与清空历史。Agent 完成后会用最终会话刷新上下文节点输出；放在 Agent 下游只能做最终快照/压缩，不会让 Agent 继承上游上下文。
- **`harness.kit`**：渐进式能力包入口卡；把大量工具 / Skills / MCP 组织在子 Flow 或画布中，启动时只给模型一句话索引。
- **`harness.skill` / `harness.mcp`**：内部资产卡，不在「添加节点」列表常驻；通过画布顶部「MCP / Skills」菜单按插件分类点选生成，再连线到 Agent / Context / Kit 的顶部 `cap` 端口。

## 2. 图原生能力绑定（cap 端口）

1. **并联 = 同时可用**：多条 `cap` 边直连到 Agent / Context / Kit，或同一父节点下的多条出边，会同时暴露给模型。
2. **串联 = 渐进解锁**：
   - `harness.kit` / `harness.skill` 作为上游时，初始只暴露索引，模型调用 `harness_open(id)` 后才解锁下游；
   - 普通工具节点（如 `fs.read`）执行成功后，才自动解锁其串联的下游工具（如 `fs.write` / `fs.edit`）。
3. **Node-as-Tool 参数预填锁定**：画布节点直接在 `cap` 下游即成为 LLM 工具；已填写常量参数会被锁定并对模型隐藏，留空或写 `{{ai}}` / `{{ai:参数说明}}` 的字段才会暴露到模型的 Function Calling Schema。
4. **子流程挂载（`control.call_flow`）**：若目标子流程入口是 `harness.kit` / `harness.skill` / `harness.mcp`，会自动展开为渐进式能力图；普通业务子链或子 Agent Flow 会封装为单个复合工具 / Sub-Agent 工具。
5. **Skills 与 MCP**：通过 `harness.skill` / `harness.mcp` 资产卡连接到 `cap` 端口；当前未注册 MCP 工具时 `harness.mcp` 不产生工具。

## 3. 顶部 hook 端口（流程钩子）

把审批/验收节点直接连到 `hook` 端口即可，无需填写 Flow ID：

- `manual.decide` / `manual.check` 默认在 **工具执行前（`before_tool`）** 触发人工审批，可拦截危险工具；
- `testing.*` / `shell.exec` 默认在 **结束验收（`finish`）** 触发，可把反馈回灌给模型继续修复；
- 需要显式指定时机时，可在节点上设置 `hook_event` 为 `before_model` / `before_tool` / `after_tool` / `finish`。

## 4. 环境配置继承（API 归环境）

节点高级参数中的 `provider` / `model` / `temperature` 等均为可选覆盖项，留空时从项目环境配置继承（环境编辑器的「AI 配置」分组或环境 `vars`）：

- 主模型：`llm_provider`、`llm_model`、`llm_api_key`、`llm_base_url`、`llm_temperature`、`llm_max_tokens`、`llm_timeout_s`
- 上下文：`context_system_prompt`、`context_auto_compact_tokens`、`context_keep_recent`、`context_compact_strategy`、`context_compact_provider`、`context_compact_model`、`context_max_budget_tokens`
- 系统环境变量兜底：`WIREK_LLM_PROVIDER` / `WIREK_LLM_MODEL` / `WIREK_LLM_API_KEY` / `WIREK_LLM_BASE_URL`，以及 `OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`GEMINI_API_KEY` 等。

## 5. 会话、Artifact 与预算

- `harness.context` 输出带 `session_id` 的 `harness.context.v2`；设置 `session_id` 或 `persist: true` 后会自动持久化到项目 `.harness/sessions/<session_id>.json`，Agent/Model 结束时也会自动回写同一会话，无需额外的“保存上下文”节点。上下文输出的「共享工具」仅统计挂在 `harness.context` 自身 `cap` 上的工具，不包含下游 Agent 自带的工具。
- 启用 `harness` 插件后，Web 工作台左侧资源管理器会自动显示「会话记录」分区，并按关联 Flow 分组；打开 Flow 默认作为新会话（不会自动加载历史），每次运行会在项目 `.harness/sessions/` 创建并加载一个新的会话记录；点击具体会话会直接打开对应 Flow，并将该会话历史加载到 Agent/Model 节点输出；右键 Flow 选择「新开会话」可随时清空当前 Agent 对话输出、开启新会话；右键具体会话记录可执行打开会话、重命名或删除操作。
- 过长工具输出会自动转存为 Artifact，模型通过 `harness_read_artifact(artifact_id, start_line, end_line)` 分段读取。
- Agent / Model 节点保持极简配置（`prompt`、`system_prompt`、`max_turns`、`output_schema` 及按需覆盖模型参数），Token 预算与自动压缩阈值统一继承环境配置，工具边界由顶部 `cap` 连线决定。
- 工作区由 `workspace.open` 声明（支持命名 `alias` 与 `git_worktree`），下游 `fs.*`、`harness.*`、`agent_control.*` 自动继承。
- 最后：`harness.agent` / `harness.model` 拼出的任意 Flow 都可作为 `agent_control.run(harness="flow", flow_id="...")` 的后端调度。
- 节点工具暴露给模型时会自动把 action 中的点号等字符替换为下划线（如 `fs.read` → `fs_read`），以满足 DeepSeek/OpenAI/Anthropic 的函数名规范；节点执行时仍使用原始 action。
- 多 Flow 协作时，子流程内 `harness.context(persist: true)` 会为各自 Agent 创建独立会话，并将会话 `flow_id` 记录为当前子流程 ID（如 `multi/analyze_agent`），便于在左侧按 Flow 分类查看。
## 6. 渐进式能力示例（kit + 串联解锁）

```yaml
nodes:
  - id: ctx
    action: harness.context
    params: { persist: true }
  - id: agent
    action: harness.agent
    params:
      prompt: "先调用 harness_open(id='file_kit') 展开能力包，再用 fs_read 读取 draft.txt，然后调用解锁后的 fs_write 写入 uppercase.txt"
  - id: kit
    action: harness.kit
    params: { name: file_kit, description: "文件读写工具包" }
  - id: tool_read
    action: fs.read
    params: { path: "{{ai:要读取的文件路径}}" }
  - id: tool_write
    action: fs.write
    params: { path: "{{ai:写入路径}}", content: "{{ai:写入内容}}" }
edges:
  - { from: ctx, to: agent, port: out }
  - { from: agent, to: kit, port: cap }
  - { from: kit, to: tool_read, port: cap }
  - { from: tool_read, to: tool_write, port: out }
```

初始仅暴露能力包索引 `file_kit`；模型调用 `harness_open(id="file_kit")` 后才解锁 `fs_read`，`fs_read` 执行成功后再自动解锁串联的 `fs_write`。

## 7. 节点 save_as 变量的用途

`harness.agent` / `harness.model` 设置 `save_as: agent_out` 后，下游节点可通过 `{{agent_out.text}}`（最终回复）、`{{agent_out.data}}`（结构化输出）、`{{agent_out.session_id}}`、`{{agent_out.usage}}`、`{{agent_out.has_tool_calls}}` 等引用结果，常用于 `control.branch`、`control.while`、`testing.assert`、`manual.decide` 或传递给下一个 Agent；没有下游引用时可留空，不影响运行。

## 8. 引擎关键特殊机制（编排必读）

1. **启动节点（`start_node: true`）与孤立临时节点隔离**：
   - 只要画布上**任意节点**标记了 `start_node: true`，整条 Flow 运行时**只从这些启动节点出发执行**；所有不在其连通路径上的孤立/临时节点（例如旁边的快速询问 `quick_ask` 节点、调试草稿节点）**不会自动执行**，平时直接单独点运行那个节点即可。
   - 若整张画布**没有任何** `start_node: true`，引擎才会退回到把所有入度为 0 的节点都当起点执行。因此画布内放临时节点时，务必给主入口标上 `start_node: true`。
2. **压缩免疫状态盒（`harness.goal` / `harness.todo`）与隔离子 Agent（`harness.subagent`）**：
   - `harness.goal`（共享目标/验收标准/约束）与 `harness.todo`（任务清单）存储在消息历史之外，通过 `extra_system` 注入，**自动压缩绝不丢失**，且同 Flow 内多个 Agent 与复核节点天然共享。
   - `harness.subagent` 派生空白独立上下文的只读子 Agent，只把精炼结论返回主上下文。
3. **用 `harness.model` + `control.while` 自建白盒 Loop**：
   - `context` 参数同时接受 `string` 与 `object`（`dict`）；循环内传 `context: "{{loop_ctx.context}}"`、`save_as: loop_ctx`，首轮后清空 `turn_prompt` 并用 `loop_continue = {{loop_ctx.has_tool_calls}}` 控制退出（完整示例见 `base_harness/subflows/custom_model_loop.yaml`）。
4. **子 Flow 挂载展开规则与 Flow-as-Subagent 安全护栏**：
   - 将 `control.call_flow` 连到 Agent `cap` 口时，引擎自动区分两种模式：
     - **纯能力包（入口为 `harness.kit` / `harness.skill` / `harness.mcp`，如 `base_harness/toolkits/*.yaml`）**：自动展开为渐进式能力图（不要在入口前放 `workspace.open`，否则会被判定为普通子流程）。
     - **业务/子 Agent 子流程（如 `subflows/quick_ask`）**：暴露为单个 `subflow_tool`（无需先进入子流程）。
   - **同源上下文侧问**：主 `harness.context` 开启 `persist: true` + 固定 `session_id` 后，其他节点/子流程指向同一 `session_id` 即可共享会话；`readonly: true` 只读旁路询问不污染主会话，`readonly: false` 会把问答写回同一会话 JSON。
   - MCP 工具 `run_plan` / `run_flow` 默认启用 3 道护栏：`depth` 嵌套熔断（默认 `max_depth=2`）、`readonly` 权限只降不升（父级只读时拦截副作用节点且子级无法提权）、`compact: true` 精炼回传（完整详情走 `inspect_run`）。
5. **Coding 可靠性内置机制**：
   - 喂给模型的 `fs_read` 自动带 1-indexed 行号前缀，并按 `.gitignore`（含 `/out/` 等根锚定规则）裁剪扫描；自动压缩时自动清空 `_fs_read_cache`。
   - 连续同参重复调用（`>= 3` 次，即使 `ok=True`）自动注入打断提示；`max_turns >= 6` 时倒数第 2 轮自动注入收尾提示。
   - 多处/跨文件修改优先用 `fs.patch`（两阶段原子提交 + 失败回滚），大文件或跨文件调研优先配合 `fs.symbols` / `git.history` / `shell.bg`。
7. **简洁节点命名规范（防止卡片截断）**：
   - 卡片宽度 `220~260px`，节点 `label` 必须控制在 **4~8 个汉字**（如 `打开工作区`、`工作区包`、`符号索引`、`二次复核`、`汇总交付`、`临时侧问`），禁止塞入 `工具包：...`、括号长注释或模板变量。
6. **2D 分层布局与对称翻转规范（避免拉成一条直线）**：
   - 节点卡片宽约 `220~260px`；推荐列距 `300~320px`、行距 `135~160px`，显式写 `x` / `y` 坐标：
     - **上方/下方垂直分支层（按端口方向 `top`/`bottom` 自动归类）**：按**列优先**排成 `2~3` 列网格（列距 `~68px` 留出总线通道），采用 **PCB 零穿卡总线翻转规则**——`>= 2` 列时**前几列保持 `flip_x: false`**（左/通道总线），**最右列设 `flip_x: true`**（右外侧总线），彻底消除连线穿透卡片。
     - **中间主干（左 → 右）**：可并行的准备节点（如 `harness.goal` / `harness.todo`）从入口 `parallel: true` 扇出，下游用 `join: true, join_mode: all` 汇合进 `ctx -> agent -> control.branch -> [verify / skip] -> deliver (join_mode: any)`。
     - **左下孤立临时区**：把 `quick_ask` 等临时侧问/草稿节点单独放左下角不连线，配合主入口 `start_node: true` 隔离执行。

