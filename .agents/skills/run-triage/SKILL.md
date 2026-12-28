---
name: run-triage
description: Structured run failure triage, root-cause classification, and regression analysis for TestHub flows and dataset runs. Use after any run fails, returns unexpected output, or needs comparison against a previous run or baseline before retrying or editing flows.
---

# TestHub Run Triage & Regression Analysis

Never blindly re-run a failing flow or rewrite a flow blindly. Follow a structured read-first triage loop to classify the root cause cleanly.

## 1. Standard Triage Workflow

1. **Locate the run**: Call `list_runs(project_id)` and pick the target `run_id`.
2. **Inspect evidence**: Call `inspect_run(project_id, run_id)`. Check in order:
   - `summary.json` — `exec_status` (`ok` / `error`), `total` / `ok_count` / `error_count`, `config_changed_count`, `duration_ms`.
   - `steps` — find the **first** failing step (or failing `row#N` in a `dataset` run), inspect `action`, `params`, `actual`, `error`, `metrics`, and any image/waveform attachments.
   - `config_diff.json` — verify whether any device/resource setting drifted during the run and was not restored.
3. **Reproduce minimally**: When isolating a single failing case from a large `dataset` run, test only that node or a single-row flow rather than re-running 100+ rows repeatedly.

## 2. Three-Way Root-Cause Classification

Always classify failures into one of three buckets before proposing a fix:

| Category | Signals | Right Action |
| :--- | :--- | :--- |
| **Environment / Connectivity** | CLI exit code `2`, connection refused/timeout, missing binary/interpreter, wrong IP/port, missing `.local.yaml` secret | Fix `environments/<env>.yaml`, device network/power, or installed runtime; do **not** alter flow logic to hide it. |
| **DUT / Real Product Defect** | Command succeeded and protocol responded, but asserted value/behavior violated spec (e.g. a read-only attribute changed after write, P95 latency regressed past baseline) | Preserve the failing run evidence, report exact `expected` vs `actual` + `row#N` + `config_diff`, and **never** weaken assertions just to turn green. |
| **Flow / Script / Schema Bug** | Missing `{{var}}`, wrong `params` key or type, missing edge, uncaught exception in `@action` or polyglot script, JSON parse error | Fix the flow YAML, `params`, or script module, run `validate_plan`, and re-test. |

## 3. Dataset & Regression Checks

- **Dataset runs (`mode: dataset`)**: Group failing rows by common attribute (e.g. `flag_kind`, `sub_type`, category) instead of listing 50 identical errors. Check whether the failure started at a specific row (suggesting state pollution or device crash mid-run).
- **State drift**: If `config_changed_count > 0` after a failure, confirm cleanup/restore nodes have **both** `pass` and `fail` edges connected (or use `control.snapshot` + `control.restore_snapshot`).
- **Triage output**: Always state (1) root-cause category, (2) first failing step/row + key `actual` vs `error` evidence, (3) whether device state may be dirty, and (4) the minimal fix or repro command.
