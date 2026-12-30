# `base_harness` — Coding Harness 旗舰案例项目

以 **Coding Harness** 为核心主案例，把 `wirek` 的白盒图编排、节点挂载、启动节点隔离、子流程复用、受控 Flow-as-Subagent、`harness.model` 自建循环、二次复核与统一通知桥接完整串联起来。

## 目录结构

```text
base_harness/
├── coding_harness_showcase.yaml     # ★ 主旗舰流程：全能力串联 + 二次复核 + 通知交付 + 孤立临时快速询问节点
├── coding_agent.yaml                # 日常轻量单 Agent 编码闭环（快、省 Token）
├── code_audit.yaml                  # 只读代码审计 + 独立二次复核 Critic
├── toolkits/                        # ★ 可复用能力包目录（上层 Flow 通过 control.call_flow 调用）
│   ├── workspace_fs.yaml            # workspace.open + fs.list/grep/symbols/read/edit/patch/write
│   ├── shell_and_git.yaml           # shell.exec / shell.bg / git.history / workspace.diff
│   ├── web_research.yaml            # web.search / web.fetch / web.providers（含 SSRF 拦截）
│   ├── flow_ops.yaml                # Flow-as-Subagent MCP 编排包（受 depth / readonly / compact 3 道护栏保护）
│   └── notify_bridge.yaml           # notify.channels / notify.send 统一通知桥接协议
└── subflows/                        # ★ 可复用子流程
    ├── custom_model_loop.yaml       # 用 harness.model + control.while 亲手搭的透明白盒 Agent 循环
    ├── code_verifier.yaml           # 独立只读二次复核官（Critic）
    ├── delivery_notify.yaml         # 变更 diff 汇总与 notify.send 安全交付（默认 dry_run）
    └── quick_ask.yaml               # 轻量快速询问子流程（独立单跑 / 挂 cap 口当 subflow_tool）
```

## 关键设计点

1. **启动节点（`start_node: true`）隔离临时节点**：`coding_harness_showcase.yaml` 中 `ws` 标记了 `start_node: true`，因此旁边的孤立节点 `quick_ask_temp`（快速询问）**不会**随整条 Flow 自动执行，需要时直接单独运行它即可。
2. **能力集中声明、上层按需复用**：每个工具包放在 `toolkits/`，既展示 `harness.kit` 能力包，也可被上层 Flow 通过 `control.call_flow` 直接调用。
3. **用 `harness.model` 自建白盒循环**：查看 `subflows/custom_model_loop.yaml`——不需要把 Agent 当黑盒，`harness.model` + `control.while` + `harness.goal` + `harness.todo` 就能组装完全透明的推理循环。
4. **Flow-as-Subagent 安全护栏**：`toolkits/flow_ops.yaml` 挂载的 `run_plan` / `run_flow` 默认开启 `depth` 嵌套熔断、`readonly` 权限只降不升、以及 `compact` 精炼摘要回传。
5. **验证与交付闭环**：`subflows/code_verifier.yaml` 负责源码行号二次核验剔除误报；`subflows/delivery_notify.yaml` 默认 `notify_dry_run: true`，配置好 `notify` 环境资源即可无缝切换到真实 SMTP / Webhook。
