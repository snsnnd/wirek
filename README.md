# TestHub Studio (scptest)

通用插件化自动化测试平台：Python 微内核执行引擎 + React Studio 工作台 + 插件包生态。

## 核心能力

- **项目化工作台**：按 `projects/<project_id>/` 隔离流程、环境、接口库、脚本与运行记录
- **DAG 流程引擎**：支持 `nodes + edges` 图流程、线性 `steps` 流程、分支 / 循环 / 并行 / 子流程、重试与超时
- **插件体系**：内置 `control` / `testing` / `logic` / `http` / `net` / `probe` / `perf` / `desktop` / `human` / `manual` / `shell` / `reporters` / `codegen_c` / `browser`
- **外部插件**：支持 Python `entry_points` 包与任意本地插件目录，可在插件中心配置并热重载
- **接口库**：导入 OpenAPI / JSON / YAML 接口定义，支持接口条目管理、环境绑定与画布「添加接口」
- **执行与报告**：异步任务、SSE 实时进度、离线 HTML 报告、综合汇总与离线 ZIP、复现包归档
- **C 代码生成**：`codegen_c` 可将 Flow 导出为标准 C11（standalone / embedded）
- **MCP 接口**：内置轻量 MCP Server，供 Agent 读写项目/流程/脚本/环境与执行验证

## 目录结构

```text
scptest/            Python 微内核、CLI、Web API 与内置插件
frontend/           React + Vite + TypeScript Studio 前端源码
scptest/web/dist/   前端构建产物（由 frontend/npm run build 生成）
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
uv run scptest ui --host 127.0.0.1 --port 8766
```

或双击 `start_ui.bat`，浏览器打开 http://127.0.0.1:8766 。

## 标准 CLI

```powershell
# 插件与积木
uv run scptest plugin packs --json
uv run scptest plugin list --project <project_id> --json
uv run scptest plugin new <pack_id> --title "插件名称" --json
uv run scptest plugin check <pack_dir> --json

# 流程
uv run scptest flow list --project <project_id> --json
uv run scptest flow run <flow_id> --project <project_id> --env <env> --json

# 报告
uv run scptest report list --project <project_id> --json
uv run scptest report summary --project <project_id> --json

# Flow -> C11
uv run scptest codegen-c projects/<project_id>/flows/<flow>.yaml -o out.c --json

# MCP Server (stdio)
uv run scptest mcp
```

退出码契约：`0` = PASS / COMPLETED，`1` = FAIL，`2` = 环境或参数错误。

## 测试

```powershell
uv run python -m unittest discover -s tests -p "test_*.py"
```
