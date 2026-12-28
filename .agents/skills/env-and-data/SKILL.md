---
name: env-and-data
description: Guidelines for managing TestHub environments, secrets, interface catalogs, and dataset CSV/JSON/YAML/XLSX files. Use whenever configuring device IPs, credentials, variables, scanning/updating interfaces, or choosing between Flow mode:dataset and data.* nodes.
---

# TestHub Environments, Interfaces & Data Governance

Keep flows reusable and safe to commit by separating **configuration**, **interface catalogs**, **test data tables**, and **execution logic**.

## 1. Environments & Secrets (`projects/<pid>/environments/`)

- **Never hardcode** device IPs, hostnames, ports, usernames, passwords, API keys, or tokens inside `flows/*.yaml` or `scripts/*`.
- Put non-secret per-environment values in `dev.yaml` / `staging.yaml` / `prod.yaml`, and put secrets (keys matching `password`, `token`, `secret`, `api_key`, `authorization`, `cookie`, `private_key`) in **`*.local.yaml`** (gitignored).
- Remember the **variable merge precedence** (later wins):
  `plan.vars` < `env.vars` < explicit runtime/CLI/call_flow `vars`
- Use `read_env` / `write_env` via MCP; masked secret placeholders (`__KEEP_SECRET__`) preserve existing secret values on save—never overwrite them with empty strings or literals.

## 2. Interface Catalogs (`projects/<pid>/interfaces/`)

- Store discovered HTTP OpenAPI specs and multi-protocol endpoint catalogs in `interfaces/` instead of duplicating endpoint URLs across many flows.
- Use `probe.scan_export` to generate/refresh interface catalogs from live targets, and `probe.update_interface` to write back inferred types, categories, defaults, or notes.

## 3. Data Tables: `mode: dataset` vs. `data.*` Nodes

Choose the right mechanism cleanly:

| Use Case | Mechanism |
| :--- | :--- |
| Same test flow skeleton run across N rows (e.g. 100 readonly parameters, report expands `row#1..N`) | Flow-level **`mode: dataset`** + **`dataset_file`** (`.csv` / `.json` / `.yaml` / `.xlsx`). Each row resets vars to prevent cross-row leakage and injects columns as `{{col}}`. |
| Reading a file dynamically mid-flow (e.g. path from a previous step), filtering rows, comparing two tables, or exporting a cleaned CSV | Node-level **`data.load_file`** → **`data.filter_rows`** → **`data.write_file`** (or feed extracted list into `control.for_each`). |

- Always write CSV exports in **`utf-8-sig`** (default in `data.write_file`) so Chinese characters open cleanly in Excel.
- Treat reference columns in CSV (such as `orig_at_export`) as snapshots only; for device mutation/restore tests, always read the **live** pre-test value at runtime before modifying the device.
