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
- `deepseek-reasoner`：用于只读评审与终审决策（Wirek 的 OpenAI 兼容 Provider 已原生解析 `reasoning_content` 思考链）。

## 模板清单

1. `01_deepseek_coder_critic.json`：执行者（`deepseek-chat`）+ 只读分叉评审（`deepseek-reasoner`）+ 批量软断言门禁。
2. `02_deepseek_self_arming_eval.json`：自武装构建者（开箱即用挂载 Wirek 内置 MCP，默认精简摘要避免 Artifact 死循环）+ 热挂载 + 数据集批量评测 + 黄金基线防退化 + 长期记忆沉淀（`mode: store`）。
3. `03_deepseek_parallel_research.json`：三路并行视角（正方收益 / 红队风险 / 历史记忆 `mode: recall`）+ `control.merge` 合流 + 推理终审 + Schema 契约门禁。
