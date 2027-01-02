# wirek

可插件化的通用工作流与自动化基座平台：Python 微内核执行引擎 + React Studio 可视化工作台 + 插件包生态。

> **定位说明**：`wirek` 本身是轻量的插件化执行与编排基座，具体领域能力均以插件形式挂载。其中 **`wirek harness`（Agent Harness 插件分支）** 是基于该基座构建的白盒 Agent 编排、渐进式能力绑定与自武装评测能力模块。

## 核心能力

- **项目化工作台**：按 `projects/<project_id>/` 隔离流程、环境、接口库、脚本与运行记录
- **DAG 流程引擎**：支持 `nodes + edges` 图流程、线性 `steps` 流程、分支 / 循环 / 并行 / 子流程、重试与超时
- **插件体系**：内置 `control` / `reporters` / `logic` / `data` / `http` / `workspace` / `agent_control` / `testing` / `harness` / `shell` / `net` / `probe` / `perf` / `human` / `manual` / `desktop` / `browser`
- **Agent Harness 分支（`harness` 插件）**：基于基座的图原生能力绑定，`harness.agent` / `harness.model` / `harness.context` / `harness.kit` / `harness.memory` 通过顶部 `cap` / `hook` 端口直连工具、Skills、MCP 与审批/验收钩子；模型 API 配置统一归属环境配置
- **多语言脚本**：项目 `scripts/` 支持 `.py` / `.sh` / `.ps1` / `.js` / `.bat` / `.cmd` 自动注册为流程积木
- **外部插件**：支持 Python `entry_points`（`wirek.plugins`）包与任意本地插件目录，可在插件中心配置并热重载
- **接口库**：导入 OpenAPI / JSON / YAML 接口定义，支持接口条目管理、环境绑定与画布「添加接口」
- **执行与报告**：异步任务、SSE 实时进度、离线 HTML 报告、综合汇总与离线 ZIP、复现包归档
- **MCP 接口**：内置轻量 MCP Server，供 Agent 读写项目/流程/脚本/环境与执行验证

## 目录结构

```text
wirek/              Python 微内核、CLI、Web API 与内置插件
frontend/           React + Vite + TypeScript Studio 前端源码
wirek/web/dist/     前端构建产物（由 frontend/npm run build 生成）
tests/              单元测试（unittest）
projects/           本地项目数据（不入库）
```

## 启动工作台

```powershell
# 前端源码变更后重新构建
cd frontend
npm ci
npm run build
cd ..

# 启动后端并托管前端
uv run wirek ui --host 127.0.0.1 --port 8766
```

或双击 `start_ui.bat`，浏览器打开 http://127.0.0.1:8766 。

## 标准 CLI

```powershell
# 插件与积木
uv run wirek plugin packs --json
uv run wirek plugin list --project <project_id> --json
uv run wirek plugin new <pack_id> --title "插件名称" --json
uv run wirek plugin check <pack_dir> --json

# 流程
uv run wirek flow list --project <project_id> --json
uv run wirek flow new <flow_id> --project <project_id> --template while-fix --json
uv run wirek flow validate <flow_id> --project <project_id> --env <env> --json
uv run wirek flow run <flow_id> --project <project_id> --env <env> --json

# 环境配置（environments/<env>.yaml）
uv run wirek env init <env> --project <project_id> --json
uv run wirek env set <env> host=192.168.1.10 port=8080 --project <project_id> --json

# 报告
uv run wirek report list --project <project_id> --json
uv run wirek report summary --project <project_id> --json

# MCP Server (stdio)
uv run wirek mcp
```

退出码契约：`0` = PASS / COMPLETED，`1` = FAIL，`2` = 环境或参数错误。

## 测试

```powershell
uv run python -m unittest discover -s tests -p "test_*.py"
```
