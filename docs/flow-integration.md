# wirek Flow 接入面与拓扑用法

这份文档回答两个问题：**Flow 在系统里能被谁、以什么身份用**，以及**画布上的拓扑到底能表达什么**。
编写规范（模块化、命名、拆分粒度）见 [flow-authoring-guide.md](./flow-authoring-guide.md)，本文只讲结构。

---

## 1. 心智模型

一条 Flow = **节点**（`action` + `params` + 声明属性）+ **拓扑**（`edges` / `parallel` / `join_mode`）+ **变量**（`save_as` / `{{var}}`）+ **策略**（`mode` / `on_error` / `timeout_s`）。

关键认知：

- **并行不是一种拓扑类型，而是拓扑的运行结果**。串行 = 扇出宽度为 1。
- 并行有三层，彼此独立：**流程间**（trigger / job 并发）、**节点间**（拓扑 fan-out）、**节点内**（同一个 ctx 上的多线程）。
- 循环必须显式写 `control.loop` / `control.for_each` / `control.while`，图本身不允许有环（校验器直接报错）。
- 条件必须走端口（`pass`/`fail`/`true`/`false`），没有隐式分支。

---

## 2. 接入面总表

Flow 在系统中只有 4 种身份：**执行主体**、**图内积木**、**Agent 工具**、**事件源**。其余接入点都是这 4 种身份的壳。

| # | 接入点 | 身份 | 谁发起 | 变量关系 | 失败语义 | 典型用途 |
|---|---|---|---|---|---|---|
| 1 | `wirek flow run` / `POST /api/flows/run` | 执行主体 | 人 / 外部系统 | 新建 RunContext | 进退出码 `0/1/2` | 手动跑、CI 跑 |
| 2 | `control.call_flow` 节点 | 图内积木 | 引擎 | **共享父级 ctx 与变量黑板** | 默认 `on_error=stop` 连坐父流程；走 `pass`/`fail` 端口 | 复用公共链路 |
| 3 | `subflow_tool`（harness 画布编译） | Agent 工具 | LLM | 嵌套 run，仅透传白名单变量 | 回包裁成 envelope | 把 Flow 变成模型的手艺 |
| 4 | `agent_control.run` 的 `cap` 口 | Agent 工具 | LLM | 嵌套 run + `_harness_flow_depth` | 同上 | 外部 CLI Agent 调 Flow |
| 5 | harness 钩子链（`before_tool` / `after_tool`） | 图内积木（事件触发） | 引擎钩子 | **把 `call_flow` 挂在钩子里时不恢复变量** | 钩子失败按链策略 | 工具调用前后自动补动作 |
| 6 | Trigger（`once` / `interval` / `event`） | 执行主体 | 服务端宿主（`WIREK_DISABLE_TRIGGERS=1` 可关） | 独立 run，注入 `_event_*` 变量 | 记 `last_ok` / `last_error`，不阻塞 | 定时回归、事件驱动巡检 |
| 7 | Job（`jobs.py`） | 执行主体 | API / UI | 独立 run + cancel_token | 可 `cancel` / `resume` / `request_input` | 长任务、可挂起可续跑 |
| 8 | `testing.eval_suite` | 被测对象 | 另一条 Flow | 逐行 dataset 喂入，独立 engine.run | 按 `min_pass_rate` 判定 | Flow 测 Flow |
| 9 | `bundle` | 素材 | CLI | 不运行 | 递归收集 `call_flow` 子流程 + scripts | 交付可分发包 |
| 10 | MCP（`run_flow` / `schedule_flow`） | 执行主体 | AI | 独立 run | 同步返回汇总 | AI 直接跑/排定时 |

### 2.1 三种变量关系必须分清

| 关系 | 出现位置 | 表现 |
|---|---|---|
| **共享黑板** | `control.call_flow`（默认） | 子流程写变量，父流程立刻可见；父级同名变量会被覆盖 |
| **保存/恢复** | `control.call_flow` 传了 `env` / `vars` / `isolate_vars: true`；钩子里的普通积木 | 进出前后快照变量，子流程污染不外泄 |
| **独立 run** | Job / Trigger / eval_suite / subflow_tool / MCP | 全新 RunContext，只通过入参和回包交换数据 |

> 口诀：**「子流程」共享黑板，「子任务」独立上下文**。选哪个取决于你要不要变量互通，不是看谁调用。

### 2.2 三种失败语义

- **连坐**：`call_flow` 失败且 `on_error=stop` → 父流程停止（默认）。
- **转端口**：`call_flow` 失败会走 `fail` 端口，`save_as` 能拿到 `{flow_id, ok, summary, result, last_node, ...}`。
- **记状态**：Trigger 只把结果写进 `last_ok`/`last_error`，不中断调度；Job 变成 `failed` 状态留在列表里。

### 2.3 运行身份（`origin`）

`origin` 是内核的一等参数，回答「这次运行为什么存在」。可见性等派生行为都从这里来，而不是每个接入面各自约定。

| `origin` | 谁发起 | 对外发 `flow_done` | 上下文 |
|---|---|---|---|
| `cli` | 命令行 `flow run` | 是 | 独立 run |
| `api` | HTTP 路由 / MCP（默认值） | 是 | 独立 run |
| `job` | `JobManager` | 是 | 独立 run（可取消、可续跑） |
| `trigger` | Trigger 调度器 | 是 | 独立 run |
| `agent` | Agent 的 `subflow_tool` | 否 | 嵌套 run |
| `flow` | Flow 内 `testing.eval_suite` | 否 | 嵌套 run |

未知取值按 `api` 处理（保持既有行为不回退）。身份写入 `manifest.origin`。

---

## 3. 拓扑用法

### 3.1 串行

最普通的 `edges` 直线。默认端口 `out`。

```yaml
edges:
  - { from: a, to: b }
  - { from: b, to: c }
```

### 3.2 并行扇出 / 汇合

在**源节点**上声明 `parallel: true`，它下游的多条边即并行执行；汇合条件写在**汇合节点**上。

```yaml
nodes:
  - id: fan
    action: control.set_var
    params: { name: started, value: true }
    parallel: true          # 从本节点出去的多条边并行执行
    max_workers: 4          # 可省略，默认 DEFAULT_MAX_PARALLEL_WORKERS
  - id: collect
    action: control.merge
    params: { mode: keyed } # 留空 sources 时自动收集所有连入的上游输出
    join_mode: all          # all = 等全部；any（默认）= 第一个到就继续
edges:
  - { from: fan, to: branch_a }
  - { from: fan, to: branch_b }
  - { from: branch_a, to: collect }
  - { from: branch_b, to: collect }
```

- 并行分支各自拿到**深拷贝的变量容器**，共享资源、监听器、取消令牌与锁。
- 汇合节点**自动识别**：入度 > 1 或显式写 `join: true`。
- 变量合并默认 `last_write`，可由插件注册 `sum_by_key` 等策略。
- 汇合节点有去重保护，多分支汇入同一节点只执行一次。

### 3.3 循环

图不允许有环，循环只能显式表达，且一定带 `body` / `done` 两个端口。

```yaml
nodes:
  - id: loop_n
    action: control.loop
    params: { count: 10, var: i, max_loops: 200 }
edges:
  - { from: loop_n, to: body_first, port: body }   # 循环体（引擎自动重复 N 轮）
  - { from: loop_n, to: after_loop, port: done }   # 退出后
```

**循环体末端不要连回循环节点**——那样会被判成有向环直接报错。循环次数由 `control.loop` 自己驱动，`body` 分支不需要回边。

注意 `edges` 的端口字段名是 **`port`**（省略即 `out`），不是 `from_port`。

| 积木 | 语义 | 关键参数 |
|---|---|---|
| `control.loop` | 固定次数 | `count`、`var`（默认 `i`）、`max_loops` |
| `control.for_each` | 遍历列表 | `items`（列表或 JSON 数组）、`var`（默认 `item`）、`index_var`（默认 `index`）、`max_items` |
| `control.while` | 条件为真则继续 | `condition`、`max_loops` |

上限默认 `DEFAULT_MAX_LOOPS`（200），硬顶 `HARD_MAX_LOOPS`（10000）。

超上限不静默：结果 `error` 里写明「循环次数 N 超过上限 M，已截断」。

### 3.4 条件分支

`control.branch` 按条件选择端口；任意节点也可用 `when` 直接跳过。

```yaml
nodes:
  - id: check
    action: control.branch
    params: { actual: '{{status}}', op: eq, expected: 200 }   # 输出到 true / false 端口
  - id: maybe
    action: shell.exec
    when: '{{need_cleanup}} != false'                          # 条件不满足直接跳过，不算失败
edges:
  - { from: check, to: ok_path, port: true }
  - { from: check, to: err_path, port: false }
```

`control.branch` 不接表达式字符串，而是 `actual` + `op` + `expected` 三元组（`op` 支持 `eq/neq/contains/regex/gt/gte/lt/lte/empty/ok/fail` 等）。

### 3.5 子流程

```yaml
nodes:
  - id: call_login
    action: control.call_flow
    params:
      flow_id: common/login
      env: dev                    # 可选：子流程用另一套环境
      vars: { account: '{{user}}' }   # 覆盖子流程默认 vars，退出后恢复
      isolate_vars: true          # 可选：进出前后快照父级变量
    save_as: login_result
```

- 子流程可以是**同文件 `subflows:` 内联**，也可以是**跨文件 `flow_id`**。
- 子流程自己有完整的 `setup` / `mode` / `on_error` / `vars`。
- 递归有护栏：默认最大调用深度 8（`DEFAULT_MAX_CALL_DEPTH`）。
- 子流程用 `control.output` 显式声明返回值，父流程从 `result` 里取。

### 3.6 运行内事件（并行分支同步）

`control.emit_event` / `control.wait_event` 是**同一次运行内**的软信号，用来同步并行分支，不是跨 Flow 通知。

```yaml
nodes:
  - id: fire
    action: control.emit_event
    params: { name: "device_ready", payload: { port: 8080 } }
  - id: wait
    action: control.wait_event
    params: { name: "device_ready", timeout_s: 30, reset: true }
```

跨 Flow 靠的是另一套：顶层 Flow 结束时会自动发射 `flow_done:<id>` 与 `flow_ok:<id>` / `flow_fail:<id>`，Trigger 用 `event_topic` 订阅（支持末尾 `*` 通配）。两者不要混用——软信号不落库、不跨进程。

两个细节：

- **同一次结束只派发一次**。`flow_done` 与 `flow_ok/flow_fail` 是同一次结束的两种视图，调度器按 `(trigger, run_id)` 去重，所以订阅 `*` 不会被执行两次。
- **运行身份决定可见性**。`engine.run(plan, origin=...)` 的 `origin` 取 `cli` / `api` / `job` / `trigger` / `agent` / `flow` 之一，未知值按 `api` 处理。只有外部入口（`cli`/`api`/`job`/`trigger`）才发上述事件；`agent`（Agent 调子流程）和 `flow`（`testing.eval_suite` 跑用例）属于内部执行，不广播。身份会写进 `manifest.origin`，非 `api` 时也写进 `extra.origin`。

### 3.7 运行模式（流程级）

| `mode` | 语义 | 注入变量 |
|---|---|---|
| `once`（默认） | 跑一遍 | — |
| `repeat` | 跑 `count` 次，`interval_ms` / `fixed_rate` 定节拍 | `iteration`，产出 `repeat_stats`（p50/p95/max） |
| `dataset` | 每行一个数据快照 | 行内字段 + `row_index`，行间变量彻底重置 |

`setup` 在所有模式之前跑一次（失败则整体中止），`teardown` 在最后跑（失败不掩盖主结果）。

### 3.8 端口全表

| 端口 | 含义 | 位置 | 色调 |
|---|---|---|---|
| `in` | 输入 | 左 | 默认 |
| `out` | 默认输出 | 右 | 默认 |
| `pass` / `fail` | 断言类通过 / 失败 | 右 | 绿 / 红 |
| `true` / `false` | 条件分支 | 右 | 绿 / 红 |
| `error` | 异常（虚线） | 右 | 红 |
| `body` / `done` | 循环体 / 退出 | 右 | 靛 / 琥珀 |
| `confirm` / `reject` | 人工确认 / 拒绝 | 右 | 绿 / 红 |

端口文案与位置由插件通过 `register_port_spec` 注册，画布零硬编码。

### 3.9 护栏常量

| 常量 | 值 | 作用域 |
|---|---|---|
| `DEFAULT_MAX_LOOPS` | 200 | 循环节点默认上限 |
| `HARD_MAX_LOOPS` | 10000 | 循环节点硬顶 |
| `DEFAULT_MAX_CALL_DEPTH` | 8 | `control.call_flow` 递归深度 |
| harness `depth_limit` | 6 | `subflow_tool` 的 Flow 嵌套深度 |
| Trigger `max_depth` | 4（每个 Trigger 可配） | 事件链式触发递归 |

---

## 4. 选型口诀

| 诉求 | 用哪个 |
|---|---|
| 变量要互通，算同一次运行 | `control.call_flow` |
| 给模型当手艺 | 同一节点 + `cap` 口 / `subflow_tool` |
| 不占主流程、要能挂起续跑 | Job |
| 定时或事件驱动 | Trigger |
| 被事件触发后自动做点事 | harness 钩子 |
| 当作被测系统 | `testing.eval_suite` |
| 脱离平台运行 | `bundle` |

---

## 5. 已知注意事项（语义不对称）

写 Flow 时容易踩的五处，都是当前设计的真实行为：

1. **`control.call_flow` 默认共享变量**。子流程 `control.set_var` 会直接改父流程黑板；需要隔离必须显式写 `isolate_vars: true` 或传 `env`/`vars`。
2. **钩子链里的变量语义不一致**。普通积木在钩子中执行会保存/恢复变量，`control.call_flow` 走的路径不恢复，会污染宿主流程变量。
3. **三套深度护栏互不相通**。`call_flow` 深度、harness Flow 深度、事件递归深度分别计数，`call_flow → 事件 → call_flow` 的叠加链路不会触发任何单层熔断。
4. **Trigger 产生的运行不进 Job 列表**。触发执行只写 `run_count` / `last_run_id` / `last_ok`，无法从 Job 侧取消、续跑或人工介入。
5. **触发器宿主只有一个**。服务端启动时会恢复已有活动 Trigger，运行期新建 Trigger 时按需拉起常驻调度器；`ensure_scheduler` 是进程内单例，多进程部署（多 worker）会各自派发导致重复执行，需靠 `WIREK_DISABLE_TRIGGERS=1` 在从进程关闭。MCP 独立进程不拉调度器，只复用宿主已有的。
