# wirek Harness 真实评测报告

日期：2026-01-02
环境：wirek Studio `127.0.0.1:8766`（本地服务）+ 真实 DeepSeek 模型（`https://api.deepseek.com/v1`，`deepseek-flash`）
评测方式：**浏览器（UI）真实操作**触发运行，读取 `projects/harness_eval/runs/` 下的产物取证。

---

## 1. 评测目标

在真实 Agent 工作负载下端到端检验 wirek harness 的两类独有机制：

1. **图决定机制**：循环、重试、分支、工具能力绑定全部由「图（节点 + 端口 + 边）」决定，而不是靠 prompt 或模型自觉；
2. **Agent 自我迭代**：一次运行的经验能沉淀进长期记忆，下一次运行召回并注入模型上下文（跨会话）。

同时检验 harness 的真实工程属性：真实读写工作区文件、真实执行测试命令、确定性门禁、可观测/可复现产物。

---

## 2. 真实场景设计

**问题**：一个两处缺陷的计价模块（`pricing.py`），配 6 个 unittest 用例（3 个失败）。

- 缺陷 1：`apply_discount` 阶梯判断用了 `amount > threshold`，恰好落在门槛（100 / 50）的金额拿不到折扣；
- 缺陷 2：`split_invoice` 先 round 再复制，分摊后总额与 `total` 不一致（丢失尾差）。

这是 harness 的典型真实负载：需要「读代码 → 改代码 → 跑测试 → 被确定性结果判定 → 失败重来」。

**项目**：`projects/harness_eval/`

- `workspace/pricing_repo/pricing.py`（缺陷源码）
- `workspace/pricing_repo/test_pricing.py`（不改测试）
- `flows/harness_eval_bugfix.yaml`（主评测 Flow）
- `flows/harness_eval_gate_demo.yaml`（图路由验证 Flow，不调用模型）

---

## 3. 图结构（主评测 Flow）

```
workspace.open ──▶ harness.context ──▶ harness.memory(recall) ──▶ control.while
                                                                    ├─ body ──▶ harness.agent ──▶ shell.exec(verify)
                                                                    │              └ cap ──▶ harness.kit(dev_kit) ──▶ fs.read / fs.write / shell.exec
                                                                    └─ done ──▶ testing.assert_many(gate)
                                                                                    ├─ pass ──▶ harness.memory(store：成功经验)
                                                                                    └─ fail ──▶ harness.memory(store：失败教训)
```

要点：

- `control.while` 条件：`{{= 'OK' not in verify_out or 'FAILED' in verify_out }}`，**由确定性测试输出决定是否继续重试**（而非 agent 自称完成）；
- `verify` 节点 `save_as: verify_out`，供 while 条件与门禁读取；
- 门禁 `testing.assert_many` 两条规则（含 `OK`、不含 `FAILED`），用 `pass` / `fail` 端口分流；
- Agent 的能力不是写死在 prompt 里的，而是**画布上挂在 `cap` 端口的工具节点**（`harness.kit` 渐进式能力包，必须先 `harness_open("dev_kit")` 才解锁 `fs.read` / `fs.write` / `shell.exec`）；
- `fs.write` / `fs.read` 的参数使用 `{{ai: ...}}` 占位符，由模型动态填参。

---

## 4. 浏览器执行过程

在 Studio 界面里对项目「Harness 真实评测」分别执行三次运行（全部由浏览器点击「运行」触发）：

| # | 场景 | 结果 | 关键数据 |
|---|---|---|---|
| Run 1 | **冷启动**：仓库带缺陷、长期记忆为空 | ✅ 完成，10 步全过，pass_rate 100% | Agent 6 turns / 14207 tokens（cached 11136）/ 6 个工具动作；总耗时 8.2s；verify 输出 `Ran 6 tests ... OK`；门禁 2/2 通过；成功经验写入长期记忆 |
| Run 2 | **温记忆**：仓库重置为缺陷态、**清空会话文件**（只保留长期记忆） | ✅ 完成，10 步全过 | `harness.memory(recall)` **命中 1 条**（key=`pricing_fix_lesson`，score 2.05），`injected_to_context=true`；Agent 7 turns / 19521 tokens（cached 13440）/ 7 个动作；耗时 9.7s；经验被更新写回同一 key |
| Run 3 | **图路由验证**：`harness_eval_gate_demo`，不调用模型 | ⚠️ 按预期“失败”：门禁失败 → 走 `fail` 端口 → 执行「失败分支」节点 | 4 步：ws_open ✅ → verify ❌(退出码 1) → gate ❌ → on_fail ✅ |

Run 1 的 Agent 工具调用序列（真实动作，来自 `steps.jsonl`）：

1. `harness_open(id="dev_kit")` —— 先展开图上的能力包
2. `fs_read(pricing.py)`
3. `fs_read(test_pricing.py)`
4. `fs_write(pricing.py)` —— 修改源码
5. `shell_exec("python -m unittest -q")` —— 复验（含 expect_exit_code）
6. `shell_exec("python -c ...")` —— 手工核对分摊与折扣结果

Run 2 的动作序列前 6 步相同，末尾追加 1 次 `shell_exec` 复核（共 7 个动作）。

---

## 5. wirek 独有机制验证结论

| 机制 | 结论 | 证据 |
|---|---|---|
| **图决定控制流** | ✅ 通过 | Run 3 完全无模型：门禁（`testing.assert`）失败后，执行的是 `fail` 端口下属节点「失败分支」，`pass` 分支未执行；主流程的 while 条件由 shell 输出变量决定是否重试 |
| **canvas 即能力边界（cap + harness.kit）** | ✅ 通过 | Agent 的第一个动作必须是 `harness_open("dev_kit")`，随后才出现 `fs_read/fs_write/shell_exec` 工具调用；能力天然受画布约束（不在图上的工具模型拿不到） |
| **确定性门禁替代模型自述** | ✅ 通过 | Run 1/2：Agent 说完“已修复”后，图仍然执行 `shell.exec` 跑 unittest 并以输出判定；Run 3 证明失败输出会被门禁拦下 |
| **长期记忆自迭代（跨会话）** | ✅ 通过（机制）/ ➖ 收益未体现 | Run 1 写入 `pricing_fix_lesson` → 清空会话文件后 Run 2 仍召回 1 条并注入（`injected_to_context=true`）；说明记忆摆脱会话独立生效。但本任务太小：Run 2 turns 7 vs Run 1 6、tokens 19521 vs 14207，**未观测到轮次/耗时下降**（注入记忆本身还增加了输入 token）；要衡量“自迭代收益”需要更复杂、多步骤的任务 |
| **可观测 / 可复现产物** | ✅ 通过 | 每次运行产出 `summary.json`、`steps.jsonl`（含 `views`：`harness_chat` 等默认视图）、`metrics.jsonl`、`report.html`、`plan_snapshot.yaml`、`replay.cmd`、`config_diff.json` |
| **会话持久化** | ✅ 通过 | 运行后 `.harness/sessions/harness_eval_ds.json` 落盘；Run 2 前手动删除该文件后再次运行，会话重新生成，而长期记忆（`.harness/memory.sqlite3`）不受影响 |

---

## 6. 评测中暴露的问题 / 改进建议

1. **`shell.exec` 的 `save_as` 只保存 stdout，不保存 stderr（坑）**
   - `python -m unittest -q` 的输出走 stderr，导致 `verify_out` 实际是空串，`while` 条件判为“未通过”，**空转 3 轮**才停；把命令写成 `2>&1` 后才正确。
   - 建议：`shell.exec` 保存输出时合并 stderr，或至少在说明里明确“仅取 stdout”，或提供 `save_stderr`/`output_stream` 选项。
   - 本例中该问题也让 Agent 在后两轮空转（第 2、3 轮 Agent 返回“当前代码无缺陷”），属于图条件与 shell 契约不匹配，不是模型问题。

2. **自迭代收益缺乏量化场景**
   - 单一小任务不足以体现长期记忆带来的轮次下降；要作为“自我迭代”证据，应设计“同一类缺陷、多轮演化”的评测集（如 3~5 个相似工单先冷后温对比，或带 `harness.memory` 的策略演进模板）。

3. **浏览器 UI 侧的一个观察**
   - 运行完成后顶栏提示「运行完成（双击节点查看输出）」，节点输出面板能正确展示 `harness_chat` 视图与 memory 命中的表格视图（见截图）；暂未发现 UI 渲染缺陷。

---

## 7. 证据路径

- 评测项目：`projects/harness_eval/`（Flow：`flows/harness_eval_bugfix.yaml`、`flows/harness_eval_gate_demo.yaml`）
- 运行产物（含 steps/summary/report）：
  - Run 1（冷）：`projects/harness_eval/runs/20270102_150356_once_harness_eval_bugfix_c81e3c/`
  - Run 2（温）：`projects/harness_eval/runs/20270102_150443_once_harness_eval_bugfix_29281c/`
  - Run 3（门禁分流）：`projects/harness_eval/runs/20270102_150546_once_harness_eval_gate_demo_b67fde/`
- 长期记忆库：`projects/harness_eval/.harness/memory.sqlite3`
- 浏览器截图（已归档到 `docs/eval-evidence/`）：
  - `run_complete.jpg`（Run 1 完成，步骤列表）
  - `run2_complete.jpg`（Run 2 完成）
  - `run2_memory_output.jpg`（记忆召回命中 1 条）
  - `harness_eval_gate_demo_run_result.jpg`（门禁失败 → 失败分支）

> 备注：`projects/` 在 `.gitignore` 中，评测现场数据不会进入仓库；本报告与截图归档在 `docs/` 下。
