# wirek Flow 编写与模块化规范

这份文档面向**流程编写者与 AI Agent**，说明如何写出**清晰、可复用、好维护**的 wirek Flow。核心思想和写程序一样：**模块化分层、能复用就复用、克制拆分、命名简洁直观**。

---

## 1. Flow 的基本结构

一个 Flow 就是一个 YAML 文件（放在 `projects/<project_id>/flows/` 下），由**头部配置** + **节点（`nodes`）** + **连线（`edges`）**组成：

```yaml
id: api/health_check
name: 接口状态读写校验
description: 验证配置项可正常修改并在测试后恢复原值
default_env: dev          # 绑定的默认环境（可选）
mode: once                # once（单次）| dataset（数据表驱动）| repeat（重复压测）
vars:                     # 流程默认初始变量（可选）
  target_key: timeout_ms
  test_value: 2000

nodes:
  - id: read_before
    action: http.request
    label: 读取当前配置
    params:
      url: '{{base_url}}/config/{{target_key}}'
      method: GET
    save_as: before

  - id: write_test
    action: http.request
    label: 写入测试值
    params:
      url: '{{base_url}}/config/{{target_key}}'
      method: PUT
      body: { value: '{{test_value}}' }

  - id: verify
    action: testing.assert
    label: 校验写入生效
    params:
      actual: '{{write_test.body.value}}'
      op: eq
      expected: '{{test_value}}'

  - id: restore
    action: http.request
    label: 恢复原值
    params:
      url: '{{base_url}}/config/{{target_key}}'
      method: PUT
      body: { value: '{{before.body.value}}' }

edges:
  - { from: read_before, to: write_test, port: out }
  - { from: write_test, to: verify, port: out }
  - { from: verify, to: restore, port: pass }
  - { from: verify, to: restore, port: fail }
```

### 常用顶层字段速查
- **`mode`**：
  - `once`（默认）：单次执行整条流程。
  - `dataset`：配合 `dataset_file: projects/<pid>/data/xxx.csv`（支持 `.csv` / `.json` / `.yaml` / `.xlsx`），引擎逐行把列名注入 `{{列名}}`，把整条流程作为用例模板循环执行，报告按行展开。
  - `repeat`：配合 `repeat: { count: 10, interval_ms: 500 }` 重复执行并统计 P50/P95 耗时。
- **`save_as`**：把当前节点的输出存入上下文变量，供下游用 `{{变量名}}` 或 `{{变量名.字段}}` 引用。
- **`edges` 端口**：普通节点用 `port: out`；断言/分支用 `pass` / `fail` 或 `true` / `false`；循环容器用 `body` / `done`。无论前序成功与否都要执行的清理步骤（如恢复设备原值），把 `pass` 和 `fail` 两条边同时连到清理节点即可。

---

## 2. 模块化设计原则（像写代码一样写 Flow）

把 Flow 当作“函数”，把画布上的节点当作“语句”：

### 原则一：能复用的 Flow 就复用（`control.call_flow`）
- 把在多条流程中反复出现的公共步骤序列（例如：登录鉴权、连接设备并切到调试态、抓取并校验一帧图像、恢复出厂快照）抽成公共子流程，统一放到 `flows/common/` 下。
- 业务流程通过 `control.call_flow` 调用并传入 `vars`，不要把同一段 4~5 个节点复制到 10 个 Flow 里。

```yaml
- id: init_device
  action: control.call_flow
  label: 初始化设备
  params:
    flow_id: common/device_init
    vars:
      device_ip: '{{device_ip}}'
```

### 原则二：同逻辑不同数据，只写一个 `dataset` Flow
- **不要为了不同参数/用例复制粘贴出一堆几乎一模一样的 Flow**。
- 只要测试骨架相同（例如“尝试写入只读属性 → 校验值未变 → 恢复原值”），就只维护**1 个** `mode: dataset` 的 Flow，把差异全部放进 CSV/JSON 数据表里，换表即换用例集。

### 原则三：克制拆分，不要“碎片化”也不要“巨无霸”
- **避免过度拆分（Flow 堆太多）**：只会被用一次的 1~2 个普通节点，不要强行拆成单独的 Flow 文件——目录里堆几十个只有两三个节点的碎 Flow，阅读和跳转成本反而更高。
- **避免过度膨胀（单图太复杂）**：当一条 Flow 超过约 12~15 个节点、画布上出现多层交错连线时，按业务阶段拆成 2~4 个职责清晰的子流程（如 `准备 → 执行 → 校验 → 恢复`），顶层主流用 `control.call_flow` 串联，一眼能看清主干。

### 原则四：选对抽象层级（四级优先级）
1. **内置/插件原子节点**：设备通信、HTTP/TCP、分支循环（`control.*`）、断言（`testing.*`）、数据文件读写与筛选（`data.load_file` / `data.filter_rows` / `data.write_file`）优先直接拖节点。
2. **数据表驱动（`mode: dataset`）**：批量参数化用例直接用 Flow 级 `dataset_file`。
3. **子流程（`control.call_flow`）**：需要复用的多步业务动作抽成 `flows/common/*.yaml`。
4. **自定义脚本（`scripts/`）**：仅封装现有节点做不了的细粒度计算/解析逻辑。同一领域的多个 `@action` 集中放在一个 `.py` 模块里（或用 `.sh`/`.js`/`.ps1` 多语言协议），不要把整条端到端流程塞进单个黑盒脚本。

---

## 3. 节点命名规范（简洁、直观、一眼懂）

画布空间有限，节点卡片的 `label` 是给人扫一眼看懂流程主干用的，不是写日志的：

| 维度 | 推荐写法 | 避免写法 |
| :--- | :--- | :--- |
| **节点 `label`** | **动词 + 对象**，控制在 **4~10 个字**内：<br>`读取参数`、`尝试写入`、`校验不变`、`恢复原值`、`筛选只读项` | 把完整句子、文件路径或大段模板塞进标题：<br>~~`调用远程接口尝试向目标服务写入只读配置测试值并检查是否返回错误码`~~ |
| **带动态变量时** | 只放最关键的 1 个短变量：<br>`写入 {{label}}`、`探测 {{host}}` | 堆砌多个长占位符导致节点撑爆：<br>~~`尝试写入{{category}}.{{alias}}={{write_value}}(原值{{orig_at_export}})`~~ |
| **节点 `id`** | 短小英文/蛇形命名，语义清晰：<br>`read_orig`、`write_probe`、`assert_unchanged`、`restore` | 无意义编号或超长 ID：<br>~~`node_1735302819`~~、~~`step_verify_readonly_attribute_not_changed_after_write`~~ |
| **`save_as` 变量** | 贴合数据含义的短名词：<br>`probe`、`rows`、`visible_params`、`snapshot` | 泛化无意义名：<br>~~`res1`~~、~~`data2`~~、~~`tmp`~~ |
| **Flow 目录与命名** | 按业务域分 1~2 层目录：<br>`flows/common/`（公共可复用子流程）<br>`flows/api/`、`flows/harness/`（业务主流程） | 所有流程平铺在根目录，或把一次性实验脚本也混进 `flows/` |

---

## 4. 写完 Flow 后的快速自检清单

1. **看画布**：点击自动整理（ELK 排版）后，主干是否从左到右清晰易读？有没有能看一眼就懂的节点短标题？
2. **看复用**：有没有和现有 `flows/common/` 重复的步骤？有没有同类用例其实应该合并成 `mode: dataset`？
3. **看边界**：节点数量适中吗？分支结束或失败时，设备状态是否都有清理/恢复连线（`pass` + `fail` 汇入恢复节点）？
4. **看白盒**：核心步骤是否都拆成了可见节点，而不是藏在一个 `logic.script` / `shell.exec` 黑盒里？
## 子流程返回值（`control.call_flow`）

- `control.call_flow` 节点返回结构化结果：`{flow_id, ok, summary, total, ok_count, result, last_node, last_action, last_label}`。
- 默认 `result` 为子流程主体最后一个执行节点的 `actual`；可在子流程末尾放置 `control.output` 节点，通过 `value` 显式指定返回给父流程的结果（支持对象/数组/`{{var}}`）。
- 给 `control.call_flow` 设置 `save_as: sub_out` 后，下游可引用 `{{sub_out.result}}`、`{{sub_out.result.text}}` 等。
## 翻转（画布 / 节点）

- **工具栏按钮 = 翻转画布**：镜像全部节点坐标，并同步翻转所有节点的端口方向，保持整体连线方向清晰；自动整理布局会遵循水平翻转后的布局方向。
- **快捷键 / 节点右键菜单 = 翻转节点**：只作用于选中节点（快捷键 `Shift+H` / `Shift+V`）或右键点击的节点，只改变该节点自身的输入/输出或 `cap` / `hook` 端口方向，不移动坐标。
- 水平翻转节点对应 YAML 节点字段 `flip_x: true`，垂直翻转对应 `flip_y: true`，刷新后保持。
- 连线由端口位置自动重算，始终贴合端口；支持多选批量翻转与撤销/重做。

## 常用快捷键（均可在「设置 → 快捷键」自定义）

| 功能 | 默认快捷键 |
| --- | --- |
| 快速添加积木 / 子流程 | `/` |
| 保存当前文件 | `Ctrl+S` |
| 运行当前流程 | `Ctrl+Enter` |
| 停止当前运行 | `Ctrl+.` |
| 撤销 / 重做 | `Ctrl+Z` / `Ctrl+Shift+Z` |
| 删除选中节点 / 连线 | `Delete` |
| 复制选中节点 | `Ctrl+D` |
| 自动整理布局 | `Ctrl+Shift+L` |
| 适应画布 | `Shift+F` |
| 展开 / 收起资源管理器 | `Ctrl+B` |
| 流程设置 | `Ctrl+,` |
| 水平 / 垂直翻转选中节点 | `Shift+H` / `Shift+V` |
| 水平 / 垂直翻转画布 | `Ctrl+Shift+H` / `Ctrl+Shift+V` |
| 切换底部执行输出面板 | `Ctrl + 反引号键` |
| 关闭属性/输出/菜单弹层 | `Esc`（固定） |

## scripts 目录：脚本与自定义文件

- 资源管理器 `scripts` 右键「新建文件」既可创建脚本（`.py` / `.sh` / `.js` / `.ps1` / `.bat` / `.cmd`，会按 `@action` 自动注册积木），也可选择或输入自定义后缀（如 `.md` / `.json` / `.yaml` / `.log`）创建普通文本文件。
- 创建时若文件名中已显式带后缀（例如 `data.json`），优先使用文件名后缀；否则使用弹窗中选择/输入的后缀（默认 `.py`）。
- 自定义后缀文件可在内置编辑器中打开、保存、重命名、删除，但不会注册为脚本积木。

