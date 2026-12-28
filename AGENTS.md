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
6. **Flow 编排规范（节点优先，拒绝黑盒脚本）**：详见 `.agents/skills/flow-authoring/SKILL.md`：
   - 编排或修改流程前，必须先调用 `list_plugins(project_id)`（或 `scptest plugin list --project <id> --json`）盘点已有积木与 `params_schema`。
   - **三层优先级**：① 优先使用内置/插件积木（设备、网络、控制流 `control.*`、断言 `testing.*`）→ ② 复用子流程（`control.call_flow`）→ ③ 仅在现有积木无法表达的纯计算/解析/胶水逻辑时才写脚本。
   - **脚本边界**：不硬性限制代码行数，核心约束是**步骤可拆分与单一职责**——禁止用单个 `logic.script` 或 `shell.exec` 节点包办整条端到端链路；可复用或复杂的原子计算按领域模块归档到 `scripts/<dir>/<module>.py`，**一个 `.py` 模块可导出多个细粒度 `@action` 积木**并回到画布用 `nodes` + `edges` 连线串联。
   - 多节点流程必须显式提供 `edges`（默认端口 `out`，分支端口 `pass`/`fail`、`true`/`false`），节点间通过 `save_as` 与 `{{var}}` 显式传参。
   - **模块化与简洁命名（详见 `docs/flow-authoring-guide.md`）**：能复用的公共步骤抽到 `flows/common/*.yaml` 用 `control.call_flow` 复用；同骨架不同数据的批量用例用单个 `mode: dataset` Flow + CSV，不要复制粘贴堆一堆重复 Flow；克制拆分（不要把只用一次的 1~2 步强行拆成碎 Flow，也不要把单个 Flow 堆成巨无霸）；节点 `label` 保持 4~10 字的「动词+对象」短标题，简洁易懂。
