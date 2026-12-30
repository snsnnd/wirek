# DeepSeek Harness 模板包

将本目录下的 `.json` 导入 Wirek 项目（或直接放入 `projects/<project_id>/flows/`）即可在画布中打开。所有模板均使用标准图结构 `nodes + edges`（端口字段为 `port`）。

## 环境变量配置（DeepSeek OpenAI 兼容协议）

推荐在 Wirek 项目环境配置（`environments/<env>.yaml`）中统一设置：

```yaml
vars:
  llm_provider: openai_compatible
  llm_base_url: https://api.deepseek.com/v1
  llm_api_key: sk-你的DeepSeekKey
```

或设置系统环境变量：

```bash
export WIREK_LLM_PROVIDER="openai_compatible"
export WIREK_LLM_BASE_URL="https://api.deepseek.com/v1"
export WIREK_LLM_API_KEY="sk-你的DeepSeekKey"
# 也兼容 OPENAI_BASE_URL / OPENAI_API_KEY 系统环境变量
```

- `deepseek-chat`：用于高频工具调用、并发调研分支、低延迟执行。
- `deepseek-reasoner`：用于只读评审与终审决策（Wirek 的 OpenAI 兼容 Provider 已原生解析 `reasoning_content` 思考链；模板已为并发/推理节点显式设置 `max_tokens: 2048/4096`）。

## 模板清单

1. `01_deepseek_coder_critic.json`：执行者（`deepseek-chat`）+ 只读分叉评审（`deepseek-reasoner`）+ 批量软断言门禁。
2. `02_deepseek_self_arming_eval.json`：自武装构建者（开箱即用挂载 Wirek 内置 MCP，默认精简摘要避免 Artifact 死循环）+ 热挂载 + 数据集批量评测 + 黄金基线防退化 + 长期记忆沉淀（`mode: store`）。
3. `03_deepseek_parallel_research.json`：三路并行视角（正方收益 / 红队风险 / 历史记忆 `mode: recall`）+ `control.merge` 合流 + 推理终审 + Schema 契约门禁。
4. `04_self_pruning_evolution.json`：**自我做减法（消融剪枝进化实验室）**——搭配 `datasets/triage_cases.csv`，锁定重型流程基线后由剪枝 Agent 自动做减法，通过率不掉且 Token/耗时下降则晋升保留，过度剪枝退化则自动回滚。

## 真实 DeepSeek 实测：自我做减法（Grow → Prune 消融剪枝）对比数据

任务：6 条真实中文工单分诊（`datasets/triage_cases.csv`，含故障/扣款/功能建议/提示词注入/账号解锁/VIP 告警），严格校验 `{category, priority, requires_escalation, reply_summary}` 四字段 JSON 契约与分类准确率。原始记录见 `benchmarks/self_pruning_result.json`。

| 轮次 | 变体说明 | 节点数 | LLM 节点 | 通过率 | 总 Token (6 题) | 单题平均耗时 | 决策 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **v0** | `v0_heavy_7nodes`（记忆 + 初筛 + 反思 + JSON 重写 + Reasoner 终审 + 契约门禁 + 输出） | 7 | 4 | **100.0% (6/6)** | **9,583** | **4,127.5 ms** | `BASELINE` |
| **v1** | `v1_drop_memory`（删去 `mem_recall`） | 6 | 4 | 100.0% (6/6) | 9,675 | 3,487.0 ms | `REJECT & ROLLBACK`（Token 未下降） |
| **v2** | `v2_drop_reflect`（删去自检反思节点） | 5 | 3 | 100.0% (6/6) | 6,300 | 3,453.2 ms | `PROMOTE (PRUNED)` |
| **v3** | `v3_drop_rewrite`（删去二次 JSON 重写节点） | 4 | 2 | 100.0% (6/6) | 4,054 | 2,812.5 ms | `PROMOTE (PRUNED)` |
| **v4** | **`v4_drop_reasoner`（仅保留 `draft + schema_gate + output`）** | **3** | **1** | **100.0% (6/6)** | **1,121** | **716.2 ms** | **`PROMOTE (PRUNED)`** |
| **v5** | `v5_over_pruned_bad`（过度剪枝：连 `schema_gate` 与分类规则都砍掉） | 2 | 1 | **0.0% (0/6)** | 1,564 | 2,138.0 ms | `REJECT & ROLLBACK`（精准拦截退化） |

**帕累托收益（`v0` 重脚手架 → `v4` 剪枝胜出）**：
- 节点数：**`-57.1%`**（7 → 3）
- Token 成本：**`-88.3%`**（9,583 → 1,121）
- 平均耗时：**`-82.6%`**（4,127.5 ms → 716.2 ms）
- 通过率：**`100.0% → 100.0%`（零退化）**
- 过度剪枝安全验证：`v5` 去掉契约门禁后不仅正确率归零，模型自由发挥还导致 Token 反弹至 `1,564`，被评测门禁拦截并自动 `rollback_flow` 回退至 `v4`。
