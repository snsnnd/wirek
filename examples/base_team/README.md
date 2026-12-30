# `base_team` — 多 Agent 协作模板包（Reusable Team Flows）

与 `base_harness` 同级提供的内置 **Team 协作示例与可复用子流程**。wirek 不造黑盒 `team` 插件，而是通过正交原语（`control`、`harness`、`agent_control`、`notify`、`workspace`）编排成 3 套经典协作模式放在 `team_mode/` 下，并由 `team_showcase.yaml` 演示如何通过 `control.call_flow` 一键调用与汇总。

## 目录结构

```text
base_team/
├── team_showcase.yaml           # ★ 示例主流程：通过 control.call_flow 串联调用 3 套 Team 模式并汇总交付
├── team_mode/                   # ★ 可复用 Team 模式子流程（均含显式 control.output）
│   ├── supervisor_review.yaml   # Supervisor / 共享任务板 + 异构三路并行 + majority_pass 仲裁 + depends_on 解锁 + claim_next
│   ├── debate_review.yaml       # Debate / GroupChat 两轮交叉辩论（双端真 resume_session_id 续聊）+ 裁判收敛共识
│   └── handoff_pipeline.yaml    # Handoff Pipeline 异步邮箱角色接力（Architect → Coder → Reviewer → 门禁）
└── README.md
```

## 模式选型建议

| 子流程 ID | 对应业界模式 | 适用场景 | 返回值 (`control.output`) |
| :--- | :--- | :--- | :--- |
| `base_team/team_mode/supervisor_review` | Claude Code Agent Teams / LangGraph Supervisor | 需统筹任务依赖、并行多视角评审、仲裁与冲突检测 | `{pattern, decision, score, summary, cc_resume, oc_review, model_note, claimed_task, arbitrate}` |
| `base_team/team_mode/debate_review` | AutoGen GroupChat / Multi-Agent Debate | 高风险决策 / 架构评审，需要双方互评质询并由裁判收敛 | `{pattern, verdict, cc_round1, oc_round1, cc_round2, oc_round2}` |
| `base_team/team_mode/handoff_pipeline` | OpenAI Agents SDK Handoffs / CrewAI Sequential | 角色分工明确的线性交接（最省 Token、上下文隔离最干净） | `{pattern, target_func, risk_level, patch_summary, review_result, architect_note}` |

## 在上层 Flow 中复用示例

```yaml
- id: run_debate
  action: control.call_flow
  label: 调用辩论评审
  params:
    flow_id: base_team/team_mode/debate_review
    vars:
      review_file: scripts/validate_flows.py
      objective: 收敛最关键的 2 项加固结论
      notify_to: debate_lead
  save_as: debate_res
```

下游节点直接读取 `{{debate_res.result.verdict}}`。详见 `team_showcase.yaml`。

## 前置说明

- 默认使用 `default_env: deepseek`（给内置 `harness.model` 节点使用），外部 CLI 节点按需调用本机 `claude` 与 WSL `opencode`（ACP）。
- 如需在并行改代码场景中启用物理文件隔离，可给并行 `agent_control.run` 节点开启 `git_worktree: true`，并配合 `harness.arbitrate(check_conflicts: true)` 检测跨分支文件重叠冲突。
