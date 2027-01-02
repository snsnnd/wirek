---
name: flow-authoring
description: Full capability map and white-box authoring guide for wirek. Exposes built-in plugin packs, workspace layout, rich output contracts (images, waveforms, structured trees, metrics), MCP/CLI tools, and node-first Flow YAML composition rules instead of monolithic black-box scripts. Use whenever designing, building, debugging, or refactoring a wirek project flow, script, or environment.
---

# wirek — System Capabilities & Flow Authoring Guide

wirek is a **white-box, visual DAG workflow & test studio**. Its value comes from step-level observability (structured JSON trees, live image previews, interactive oscilloscope waveforms, pinned multi-node comparison, and branch routing). Always compose workflows with explicit nodes and edges rather than hiding end-to-end logic inside a single script.

## 1. Workspace & Project Layout

Each project lives under `projects/<project_id>/` and syncs live to the Web Studio via SSE:
- `project.yaml` — project metadata, `default_env`, `enabled_plugins`.
- `flows/<path>.yaml` — nested DAG flows (`nodes`, `edges`, `vars`, `resources`, `default_env`).
- `scripts/<path>.{py,sh,ps1,js,bat,cmd}` — nested project scripts auto-discovered and hot-loaded as Flow atoms (skipping `_`-prefixed files/dirs): `.py` via `@action("ns.name", ...)` decorators; `.sh`/`.ps1`/`.js`/`.bat`/`.cmd` via header comment `@action {JSON}` metadata + stdin/stdout JSON protocol.
- `environments/<env>.yaml` — per-environment `vars` and `resources` (secrets masked on read).
- `interfaces/` — reusable OpenAPI / JSON / YAML / SCP / probe interface catalogs.
- `runs/` — optional repro bundles generated when the `reporters` plugin is enabled (`summary.json`, `steps.jsonl`, `config_diff.json`, `files/`, `report.html`).

## 2. Built-in & External Platform Capabilities

Always call `list_plugins(project_id)` first to get the exact `params_schema` and any project-specific or external plugins (e.g. hardware/SCP plugins loaded via `entry_points` or external plugin directories, hot-reloadable via `/api/plugins/reload`).

| Pack | Purpose | Key Actions |
| :--- | :--- | :--- |
| **`control`** | Orchestration, branching, loops, subflows, state snapshots | `control.branch`, `control.loop`, `control.for_each`, `control.while`, `control.call_flow`, `control.set_var`, `control.output`, `control.sleep`, `control.collect`, `control.snapshot`, `control.restore_snapshot` |
| **`logic`** | Inline Python compute & multi-language `@action` project scripts | `logic.script` (`ctx` / `result`), `@action` in `scripts/*.py` and polyglot `.sh`/`.ps1`/`.js`/`.bat`/`.cmd` |
| **`data`** | Read/write CSV, JSON, YAML, XLSX & filter/pluck table rows | `data.load_file`, `data.write_file`, `data.filter_rows` |
| **`testing`** | Structured assertions, ledger/diff checks, aggregation | `testing.assert`, `testing.all_equal`, `testing.diff_check`, `testing.compare_ledgers`, `testing.aggregate` |
| **`http`** | REST / HTTP requests & status/body assertions | `http.request` |
| **`net`** | Raw TCP / UDP / Modbus TCP exchanges | `net.tcp_exchange`, `net.udp_exchange`, `net.modbus_exchange` |
| **`probe`** | Multi-protocol endpoint probing, port scanning & interface export | `probe.endpoint`, `probe.port_scan`, `probe.scan_export`, `probe.update_interface` |
| **`perf`** | Latency/decode benchmarks, baseline regression, host/SSH monitors | `perf.decode_benchmark`, `perf.record_series`, `perf.compare_baseline`, `perf.host_monitor_start/stop`, `perf.ssh_monitor_start/stop` |
| **`browser`** | Playwright web automation & screenshots | `browser.goto`, `browser.click`, `browser.fill`, `browser.assert_text`, `browser.screenshot` |
| **`desktop`** | Windows GUI automation, region diff/color/stability & screenshots | `desktop.launch_app`, `desktop.list_windows`, `desktop.focus_window`, `desktop.click`, `desktop.type_text`, `desktop.hotkey`, `desktop.screenshot`, `desktop.snapshot_region`, `desktop.assert_region_changed`, `desktop.assert_region_color`, `desktop.wait_region_stable`, `desktop.lock_input/unlock_input` |
| **`human`** | Human-like mouse/keyboard motion & pacing | `human.move`, `human.hover`, `human.click`, `human.drag`, `human.scroll`, `human.type`, `human.hotkey`, `human.think` |
| **`shell`** | External CLI / binary execution & managed background processes | `shell.exec`, `shell.bg` (`start`/`status`/`logs`/`stop`/`list`) |
| **`notify`** | Protocol-first notification transport & bridge layer (SMTP / Webhook / Memory + extensible) | `notify.send`, `notify.channels` |
| **`web`** | Zero-dependency web search & SSRF-guarded page fetch | `web.search`, `web.fetch`, `web.providers` |
| **`manual`** | Human-in-the-loop checkpoints & dynamic approval modal | `manual.check`, `manual.decide` |
| **`reporters`** | Event-listener persistence (`steps.jsonl`, `files/`, `report.html`) | Enabled per project in `project.yaml` (no standalone step atoms) |
| **`agent_control`** | External CLI Agent orchestration (Claude / Gemini / Codex / custom) | `agent_control.context`, `agent_control.run` |
| **`workspace`** | Named workspaces, Git worktree isolation, symbols, atomic patch & Git history | `workspace.open`, `workspace.diff`, `fs.list`, `fs.read` (optional `line_numbers`), `fs.write`, `fs.edit`, `fs.patch`, `fs.grep`, `fs.symbols`, `git.history` |
| **`harness`** | Graph-native white-box Agent runtime (v2) | `harness.agent`, `harness.model`, `harness.context`, `harness.goal`, `harness.todo`, `harness.subagent`, `harness.kit` + hidden assets `harness.skill`, `harness.mcp` |

## 3. Rich Output & Observability Contracts

Returning structured outputs from nodes unlocks native Studio visualizations automatically:
- **Variables (`save_as` + `{{var}}`)**: Set `save_as: "res"` on a node and reference `{{res}}` or `{{res.field}}` downstream; every intermediate value is inspectable on the canvas.
- **Structured JSON & Mixed Output**: Returning a dict/list or JSON string renders as a collapsible tree with one-click `{{var.path}}` copy; mixed JSON + file-path log lines auto-split into a tree + copyable path chips.
- **Live Image Preview**: Returning `Attachment(name="shot.png", content_type="image/png", content=png_bytes)` or `meta={"image_path": "..."}` renders an inline image viewer with zoom lightbox and download (even when `reporters` is disabled).
- **Interactive Waveform Charts**: Returning `meta={"charts": [...]}` (or numeric time-series arrays) renders an interactive oscilloscope SVG chart with zoom, pan, crosshair readout, and pinned multi-node side-by-side comparison.
- **Metrics**: Returning `metrics={...}` or `measurements=[Metric(...)]` displays metric chips on the node and in run reports.

## 4. MCP & CLI Toolset

- **MCP tools** (preferred when connected): `list_projects`, `get_project_tree`, `list_plugins`, `read_flow`, `write_flow`, `run_flow`, `validate_plan`, `run_plan`, `read_script`, `write_script`, `read_env`, `write_env`, `list_runs`, `inspect_run`.
- **CLI** (always pass `--json`; exit codes `0`=OK, `1`=FAIL, `2`=ENV/ARG ERROR):
  - `uv run wirek plugin list --project <id> --json`
  - `uv run wirek flow list --project <id> --json`
  - `uv run wirek flow new <flow_id> --project <id> [--template basic|gate|while-fix] --json`
  - `uv run wirek flow validate <flow_id> --project <id> [--env <env>] [--strict-vars] --json`
  - `uv run wirek flow run <flow_id> --project <id> [--env <env>] --json`
  - `uv run wirek env init <env> --project <id> --json` / `uv run wirek env set <env> key=value ... --project <id> --json`

## 5. White-Box Flow Composition Rules

1. **Discover First**: Call `list_plugins(project_id)` and `get_project_tree(project_id)` before authoring.
2. **Three-Tier Priority**:
   - **Tier 1 — Built-in / Plugin Atoms**: Always use existing atoms for device I/O, HTTP/network/probe, loops (`control.for_each` / `control.while` / `control.loop`), branches (`control.branch`), and assertions (`testing.*`).
   - **Tier 2 — Subflows (`control.call_flow`)**: Extract repeated multi-step sequences into `flows/common/*.yaml` and reuse them across flows.
   - **Tier 3 — Single-Responsibility Scripts (Last Resort)**: Use `logic.script` or `@action` functions in `scripts/<folder>/<name>.py` **only** for single-responsibility computation, parsing, or data shaping that no atom provides (no arbitrary line-count cap — judge by whether steps should be split on the canvas). Group related `@action` atoms into one domain module (e.g. `scripts/vision/image_ops.py` exporting multiple `@action` functions plus private helpers) to avoid file sprawl.
3. **Forbidden Anti-Patterns**:
   - Never put an entire end-to-end pipeline inside a single `logic.script` or `shell.exec` node.
   - Never bypass Flow orchestration with a monolithic standalone Python script.
4. **Explicit Graph (`nodes` + `edges`)**:
   - Always supply `edges` whenever `len(nodes) >= 2` (`port: "out"` for normal flow; `"pass"` / `"fail"`, `"true"` / `"false"`, `"body"` / `"done"` for branches/loops).
5. **Subflow Results (`control.call_flow` + `control.output`)**:
   - `control.call_flow` now returns a structured result `{flow_id, ok, summary, total, ok_count, result, last_node, last_action, last_label}` and exposes it via `save_as`.
   - By default `result` is the last executed body node's `actual`; add a `control.output` node in the subflow (params: `value: ...`) to explicitly return a specific value/object to the parent.
   - Parent can reference `{{call_node.result}}` / `{{call_node.result.text}}` or configure `save_as` for downstream nodes.
6. **Check Warnings**: Inspect `warnings` returned by `write_flow` and `validate_plan`, and refactor any flagged monolithic script or missing edges before finishing.
6. **Modularization & Concise Naming** (see `docs/flow-authoring-guide.md`):
   - **Reuse before duplicating**: Extract repeated sequences into `flows/common/*.yaml` via `control.call_flow`; for same-skeleton multi-case tests, use **one** `mode: dataset` flow + CSV instead of cloning flows.
   - **Avoid fragmentation & bloat**: Do not create single-use 1–2 node micro-flows, and split overly dense flows (>12–15 nodes) by logical phase (`prepare -> execute -> verify -> restore`).
   - **Concise node labels**: Keep `label` very short (**4–8 Chinese chars** or 2–3 English words, e.g. `打开工作区`, `工作区工具`, `符号索引`, `二次复核`, `汇总交付`) so titles never truncate on `220–260px` canvas cards. Never put long prefixes (`工具包：...` / `(不随主流执行)`) or raw placeholders inside node labels.

## 6. Polyglot Script Protocol (`.sh` / `.ps1` / `.js` / `.bat` / `.cmd`)

Non-Python scripts under `scripts/` are automatically registered as Flow atoms by the built-in `logic` plugin when they declare a header `@action` JSON comment:
- Shell / PowerShell: `# @action {"name": "ops.ping", "label": "Ping", "params": {"host": {"type": "string", "required": true}}}`
- JavaScript (Node.js): `// @action {"name": "parse.log", "label": "Parse Log", "params": {"text": "string"}}` (single-line or multi-line `//` comments)
- Windows Batch: `:: @action {"name": "win.check", "params": {"service": "string"}}`

Runtime contract:
- **Input**: `stdin` receives `{"action": "...", "params": {...}, "vars": {...}}`; environment variables `WIREK_ACTION`, `WIREK_PARAMS_JSON`, `WIREK_VARS_JSON`, and scalar `WIREK_PARAM_<UPPER_KEY>` are also injected.
- **Output**: print either a full envelope JSON (`{"ok": true, "actual": ..., "metrics": {...}, "charts": [...], "attachments": [...], "next_port": "out"}`) or a plain business JSON object (`{"sum": 42}`) to `stdout`. Non-zero exit code marks the step failed.

## 7. Variable & Expression Syntax Quick Reference

- **Single placeholder preserves type**: `count: "{{n}}"` keeps `int`/`bool`/`list`/`dict`; embedding inside a longer string (`"val={{n}}"`) renders text.
- **Nested path lookup**: `{{user.roles[0].name}}`, `{{probe.before}}`, `{{step_id.field}}`.
- **Safe AST expressions (`{{= ... }}` or `{{expr: ...}}`)**:
  - Operators: `+ - * / // %`, `== != < <= > >=`, `in`, `not in`, `is`, `is not`, `and`, `or`, `not`, ternary `a if cond else b`.
  - Literals: `true`, `false`, `null`, numbers, strings, lists, dicts.
  - Whitelisted functions: `len`, `int`, `float`, `str`, `bool`, `min`, `max`, `abs`, `round`, `sum`, `lower`, `upper`, `strip`.
  - Example: `{{= len(rows) > 0 and max(values) <= 100 }}`
  - No `eval`/`exec` or private attribute access (`_foo`).

## 8. Side-Effect Safety & Device State Recovery

When a flow mutates real hardware, device parameters, or shared state:
1. **Snapshot before mutating**: Use `control.snapshot` before risky edits (or capture the live pre-test value via `save_as: before` / `probe.before`). Never trust stale CSV snapshots like `orig_at_export` as the rollback value.
2. **Always wire cleanup on BOTH outcomes**: Connect both `pass` and `fail` edges from assertions/probes into the restore node (or use `control.restore_snapshot`).
3. **Avoid leaving devices dirty**: When a flow fails mid-run, check `config_diff.json` via `inspect_run` and confirm rollback executed cleanly (see `run-triage`).

### Canvas / Node Mirror Flip & 2D Layered Flow Layout Standard
- **Avoid 1D horizontal spaghetti lines** — write explicit `x`/`y` coordinates using a clean 2D layered grid (card size `220–260px × ~90px`; recommended column step `300–320px`, row step `135–160px`):
  1. **Top capability layer (`y ≈ 40..250`)**: Mount `control.call_flow` toolkit cards (or atomic tool nodes) in a compact **column-major 2–3 column bus grid directly above `agent`** (`COL_GAP ≈ 68px`). Use the **zero-crossing PCB bus flip rule**: keep **`flip_x: false`** on all columns except the **rightmost** column (so left/middle columns have vertical buses on their left/aisle side), and set **`flip_x: true`** on the **rightmost** column (outer-right bus) — **zero wires ever cross a card**.
  2. **Middle main spine (`y ≈ 360..380`, left → right)**: Fan out independent preparation nodes in parallel (`parallel: true` on `ws`, e.g. `ws -> [goal, todo]` at `y ± 80`), then merge via `join: true, join_mode: all` into `ctx -> agent -> control.branch -> [true: verify / false: skip] -> deliver (join_mode: any)`.
  3. **Bottom-left isolated scratch corner (`y ≈ 600+`)**: Place temporary/debug/side-question nodes (like `quick_ask_temp`) unconnected in their own corner, protected by `start_node: true` on the main entry node so they never auto-run.
- Toolbar flip buttons mirror the whole canvas: all node coordinates are mirrored and every node's port orientation is toggled; ELK auto-layout follows the horizontal canvas orientation.
- Shortcuts (`Shift+H` / `Shift+V`) and node right-click menu flip only the selected/clicked node(s) in place, without moving coordinates.
- Horizontal node flip swaps left/right input/output handles and persists `flip_x: true`; vertical node flip moves top `cap`/`hook` ports to the bottom and persists `flip_y: true`.
- Edges re-route from handle positions automatically; multi-select and undo/redo are supported. Flipping does not change execution semantics.

### Resource Explorer & Subflow Reference Sync
- Flow/script folders can be deleted recursively from the context menu (with confirmation); open tabs inside the deleted folder are closed.
- Flow name is unified with the file name / flow ID (`name == id`); the Flow Settings panel no longer edits a separate display name. Renaming a flow ID updates `flow_id` references in other flows, updates default node labels that matched the old ID, preserves custom local node labels, and open parents refresh via file-watch.
- A `control.call_flow` node title in a parent flow is a local alias only; editing it never modifies the child flow file.
- Creating a flow/script/env that already exists is rejected with an error instead of silently overwriting the existing file.
- Switching away from a dirty flow tab now prompts before discarding unsaved changes (FlowCanvasPane reloads from disk when remounted).
- Session history Flow group rows support right-click: open flow, new session, copy flow ID.
- Tool-to-tool `out` connection inside a capability subtree means progressive unlock: downstream tool becomes callable only after upstream succeeds; parallel tools attached directly to Agent `cap`/same portal are available together.
- Capability/flow graphs must stay acyclic (DAG). A cycle among tool nodes (e.g. A -> B -> A) is rejected by engine preflight and by canvas connection validation; use `control.loop` / `control.while` for loops.

### Flow Entry Nodes & Start Nodes (Isolation Rule for Scratch/Temp Nodes)
- **If ANY node has `start_node: true`**: the engine executes **ONLY** starting from those marked node(s). Any disconnected or unreachable node on the canvas (e.g. a scratch `quick_ask` helper, debug node, or draft `control.call_flow`) **is NOT executed during a full flow run** — run it individually when needed.
- **If NO node has `start_node: true`**: the engine falls back to executing **every** node with `in_deg == 0` (no incoming edges, including `cap`/`hook` edges), sequentially in node order. Therefore, whenever a canvas holds helper/temporary nodes alongside a main flow, always mark the main entry node with `start_node: true`.
- Mark nodes as start nodes via node right-click「设为启动节点」; they persist as `start_node: true` on the node and show a green「启动」badge.
- Multiple marked start nodes run in parallel automatically with `max_workers` concurrency limit (Flow Settings「启动节点并发上限」, 1~16, default 4); marking more than the limit pops a warning and excess nodes queue.
- Node-level `parallel: true` fans out outgoing branches of that node. Parallel branches merge vars with conflict logging; join nodes (`join` or in_deg > 1) support `join_mode: any | all`.

### Subflow Capability Mounting & Flow-as-Subagent Guardrails
- Mounting a `control.call_flow` node directly onto an Agent's `cap` port has two modes automatically selected by `_is_capability_subflow()`:
  - **Entry is `harness.kit` / `harness.skill` / `harness.mcp`** (e.g. all 5 flows in `base_harness/toolkits/*.yaml`): **automatically expands** the subflow into a progressive capability graph on the parent Agent with a single wire. Keep toolkit flows pure (`harness.kit` entry, no `workspace.open` before it).
  - **Ordinary business / sub-Agent subflow** (e.g. `subflows/quick_ask`, `subflows/code_verifier`): exposed as a single composite `subflow_tool` (callable on demand without entering the subflow first).
- **Same-session side questions (`session_id` + `readonly`)**: To query a main Agent's live conversation from a separate `quick_ask` helper node, persist the main `harness.context` (`persist: true`, fixed `session_id`) and point the helper's `harness.context` at the same `session_id`. Use `readonly: true` to peek without mutating the main session JSON, or `readonly: false` (`persist: true`) to append the Q&A back into the shared session.
- MCP `run_plan` and `run_flow` enforce 3 guardrails by default: `depth` circuit breaker (`max_depth=2`, via `ContextVar`), downward-only `readonly` privilege scoping (blocks mutating/exec/notify nodes and prevents child escalation), and `compact: true` concise summary returns (use `inspect_run(run_id)` for full details).

### Self-Built Agent Loop (`harness.model` + `control.while`)
- `harness.agent` / `harness.model` / `harness.context` accept `context` as either `string` or `object` (`dict`).
- To build a transparent loop (see `examples/base_harness/subflows/custom_model_loop.yaml`): initialize `ctx` (`save_as: loop_ctx`), set `loop_continue: true` and `turn_prompt: "{{task}}"`, loop with `control.while(condition: "loop_continue == True")`, call `harness.model(context: "{{loop_ctx.context}}", prompt: "{{turn_prompt}}", execute_tools: true, save_as: loop_ctx)`, then clear `turn_prompt` to `""` and update `loop_continue` to `"{{loop_ctx.has_tool_calls}}"`.

### Compaction-Proof State & Tool Output Rules
- `harness.goal` and `harness.todo` live in `ctx.vars` outside `hctx["messages"]` and are injected via `extra_system` (`cache: True` for goal, `cache: False` for todo), so auto-compaction never erases them and multiple agents in the same Flow share them.
- `fs.read` automatically gets 1-indexed line prefixes when formatted for LLM consumption (raw `StepResult.actual["content"]` stays unnumbered unless `line_numbers: true`). Auto-compaction clears `_fs_read_cache` automatically; identical repeated tool calls (`>= 3`, even `ok=True`) trigger a loop-break hint; `max_turns >= 6` injects a wrap-up nudge at `max_turns - 2`.
- Use `fs.patch` for atomic multi-hunk / multi-file edits (two-phase validation + rollback on failure) instead of sequential `fs.edit` calls when changes span multiple spots.

### Live Pinned Output Below Node
- Detached node output window supports free X/Y drag from its title bar and a「固定节点」button that pins live output as a popup initially placed directly below the node.
- Pinned below-node output popups render inside the React Flow viewport portal in canvas coordinates: width equals the node width, anchored directly below the node, follows node drag, and scales/translates together with canvas pan/zoom (not fixed to screen pixels).
- Node right-click also offers「固定实时输出到节点下方 / 取消节点下方固定输出」.

### Harness Context Placement
- Place `harness.context` upstream of `harness.agent` / `harness.model` when you need session creation/restore, upstream context injection, shared `cap`/`hook` bindings, or persistence for continuation. A context node downstream of Agent only snapshots/compacts the final context and cannot influence that Agent run.
- Context node output is hydrated from the persisted session (or same-run agent output for non-persisted sessions) after execution so message count / estimated tokens / tools / actual token usage reflect the final state instead of the pre-run zero snapshot.

