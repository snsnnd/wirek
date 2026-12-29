# wirek Flow 编写与模块化规范

这份文档面向**流程编写者与 AI Agent**，说明如何写出**清晰、可复用、好维护**的 wirek Flow。核心思想和写程序一样：**模块化分层、能复用就复用、克制拆分、命名简洁直观**。

---

## 1. Flow 的基本结构

一个 Flow 就是一个 YAML 文件（放在 `projects/<project_id>/flows/` 下），由**头部配置** + **节点（`nodes`）** + **连线（`edges`）**组成：

```yaml
id: camera/exposure_check
name: 曝光参数读写校验
description: 验证曝光参数可正常修改并在测试后恢复原值
default_env: dev          # 绑定的默认环境（可选）
mode: once                # once（单次）| dataset（数据表驱动）| repeat（重复压测）
vars:                     # 流程默认初始变量（可选）
  target_alias: ExposureTime
  test_value: 2000

nodes:
  - id: read_before
    action: scp.read_attr
    label: 读取当前曝光
    params:
      target: '{{target_alias}}'
    save_as: before

  - id: write_test
    action: scp.write_attr
    label: 写入测试值
    params:
      target: '{{target_alias}}'
      value: '{{test_value}}'

  - id: verify
    action: testing.assert
    label: 校验写入生效
    params:
      actual: '{{write_test.after}}'
      op: eq
      expected: '{{test_value}}'

  - id: restore
    action: scp.write_attr
    label: 恢复原值
    params:
      target: '{{target_alias}}'
      value: '{{before.value}}'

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
| **节点 `label`** | **动词 + 对象**，控制在 **4~10 个字**内：<br>`读取参数`、`尝试写入`、`校验不变`、`恢复原值`、`筛选只读项` | 把完整句子、文件路径或大段模板塞进标题：<br>~~`通过SCP协议尝试向设备写入只读属性测试值并检查是否返回错误码`~~ |
| **带动态变量时** | 只放最关键的 1 个短变量：<br>`写入 {{label}}`、`探测 {{host}}` | 堆砌多个长占位符导致节点撑爆：<br>~~`尝试写入{{category}}.{{alias}}={{write_value}}(原值{{orig_at_export}})`~~ |
| **节点 `id`** | 短小英文/蛇形命名，语义清晰：<br>`read_orig`、`write_probe`、`assert_unchanged`、`restore` | 无意义编号或超长 ID：<br>~~`node_1735302819`~~、~~`step_verify_readonly_attribute_not_changed_after_write`~~ |
| **`save_as` 变量** | 贴合数据含义的短名词：<br>`probe`、`rows`、`visible_params`、`snapshot` | 泛化无意义名：<br>~~`res1`~~、~~`data2`~~、~~`tmp`~~ |
| **Flow 目录与命名** | 按业务域分 1~2 层目录：<br>`flows/common/`（公共可复用子流程）<br>`flows/camera/`、`flows/scp/`（业务主流程） | 所有流程平铺在根目录，或把一次性实验脚本也混进 `flows/` |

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
## 画布镜像翻转（水平 / 垂直）

- 工具栏「水平镜像翻转」会在「从左到右」与「从右到左」布局之间切换，同时镜像节点输入/输出端口的位置，保证连线仍贴合端口；自动整理布局也会遵循当前水平方向。
- 「垂直镜像翻转」将节点上下镜像，并把能力 `cap` / 钩子 `hook` 端口移动到底部。
- 翻转方向保存在 Flow YAML 的 `canvas_flip_x` / `canvas_flip_y` 字段中，刷新或重新打开后保持；支持撤销/重做。
- 默认快捷键：`Shift+H` 水平镜像翻转，`Shift+V` 垂直镜像翻转；可在「设置 → 快捷键」中自定义。
- 也可以右键任意节点，在菜单中点击「水平镜像翻转画布 / 垂直镜像翻转画布」。

