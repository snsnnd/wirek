# AGENTS.md — `scptest` CLI 调用规范

当操作 TestHub Studio / SCP 读码器测试项目、新增回归用例或分析失败原因时，请遵循：

1. **一律加 `--json` 调用**：
   - `uv run scptest plugin list --project <project_id> --json`
   - `uv run scptest flow list --project <project_id> --json`
   - `uv run scptest flow run <flow_id> --project <project_id> [--env <env>] --json`
   - `uv run scptest report list --project <project_id> --json`
   - `uv run scptest report summary --project <project_id> --json`
   - `uv run scptest codegen-c <flow.yaml> [-o out.c] --json`
2. **退出码契约**：
   - `0` = PASS / COMPLETED
   - `1` = FAIL / 预检未通过
   - `2` = 环境 / 连接 / 参数错误
3. **失败定位流程**：打开 `repro_dir` 下的 `summary.json`、`config_diff.json`、`steps.jsonl`、`device_logs.log` 与 `extra_data.json`，结合证据输出 6 要素 Bug 单（标题/环境版本/复现率/步骤/期望 vs 实际/证据路径）。
4. **新增链路测试**：直接编写或修改项目 `projects/<project_id>/flows/*.yaml`（不要修改引擎代码），再执行 `scptest flow run`。
5. **插件边界**：通用能力放 `scptest/plugins/<name>/`；产品/硬件专用插件放独立插件包并通过 `entry_points` 或外部插件目录加载。
