# -*- coding: utf-8 -*-
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from wirek.core.context import RunContext
from wirek.core.engine import GenericEngine
from wirek.core.registry import PluginRegistry
from wirek.plugins import control, harness, shell, testing, workspace
from wirek.plugins.harness.coordination import format_goal_markdown, format_todo_markdown
from wirek.plugins.harness.runtime import _format_tool_output_for_model


class TestHarnessUpgrades(unittest.TestCase):
    def _reg(self) -> PluginRegistry:
        reg = PluginRegistry()
        for p in (control, workspace, shell, testing, harness):
            p.register(reg)
        return reg

    def test_fs_read_line_numbers_and_llm_formatting(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "sample.py").write_text("a = 1\nb = 2\nc = 3\nd = 4\n", encoding="utf-8")
            reg = self._reg()
            ctx = RunContext(run_id="ln1")
            ctx.vars = {"root_dir": str(root)}
            ctx.registry = reg

            # Default raw content unchanged (backward compatibility)
            r_raw = ctx.call("fs.read", {"path": "sample.py", "start_line": 2, "end_line": 3})
            self.assertTrue(r_raw.ok)
            self.assertEqual(r_raw.actual["content"], "b = 2\nc = 3")
            self.assertFalse(r_raw.actual["line_numbers"])

            # LLM formatter auto-adds 1-indexed line numbers without double-numbering
            llm_fmt = _format_tool_output_for_model("fs_read", r_raw.actual)
            self.assertIn("2: b = 2\n3: c = 3", llm_fmt)

            # Explicit line_numbers=True works and is NOT double-numbered
            r_num = ctx.call("fs.read", {"path": "sample.py", "start_line": 2, "end_line": 3, "force": True, "line_numbers": True})
            self.assertTrue(r_num.ok)
            self.assertEqual(r_num.actual["content"], "2: b = 2\n3: c = 3")
            llm_fmt2 = _format_tool_output_for_model("fs_read", r_num.actual)
            self.assertIn("2: b = 2\n3: c = 3", llm_fmt2)
            self.assertNotIn("2: 2:", llm_fmt2)

    def test_fs_patch_atomic_multi_hunk_and_zero_side_effect_on_fail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fa = root / "a.txt"
            fb = root / "b.txt"
            fa.write_text("alpha = 1\nbeta = 2\n", encoding="utf-8")
            fb.write_text("gamma = 3\n", encoding="utf-8")
            reg = self._reg()
            ctx = RunContext(run_id="pt1")
            ctx.vars = {"root_dir": str(root)}
            ctx.registry = reg

            # 1. Second hunk fails -> FIRST file MUST stay completely untouched!
            r_fail = ctx.call("fs.patch", {
                "patches": [
                    {"path": "a.txt", "old_text": "alpha = 1", "new_text": "alpha = 10"},
                    {"path": "b.txt", "old_text": "MISSING_NEEDLE", "new_text": "gamma = 30"},
                ]
            })
            self.assertFalse(r_fail.ok)
            self.assertEqual(r_fail.next_port, "fail")
            self.assertEqual(r_fail.actual["failed_hunk"], 1)
            self.assertEqual(fa.read_text(encoding="utf-8"), "alpha = 1\nbeta = 2\n")
            self.assertEqual(fb.read_text(encoding="utf-8"), "gamma = 3\n")

            # 2. Both hunks succeed atomically + invalidate fs.read cache
            ctx.call("fs.read", {"path": "a.txt"})
            r_ok = ctx.call("fs.patch", {
                "patches": [
                    {"path": "a.txt", "old_text": "alpha = 1", "new_text": "alpha = 10"},
                    {"path": "a.txt", "old_text": "beta = 2", "new_text": "beta = 20"},
                    {"path": "b.txt", "old_text": "gamma = 3", "new_text": "gamma = 30"},
                ]
            })
            self.assertTrue(r_ok.ok, r_ok.error)
            self.assertEqual(r_ok.actual["changed_count"], 2)
            self.assertEqual(r_ok.actual["hunk_count"], 3)
            self.assertEqual(fa.read_text(encoding="utf-8"), "alpha = 10\nbeta = 20\n")
            self.assertEqual(fb.read_text(encoding="utf-8"), "gamma = 30\n")
            r_after = ctx.call("fs.read", {"path": "a.txt"})
            self.assertFalse(r_after.actual.get("unchanged", False))
            self.assertIn("alpha = 10", r_after.actual["content"])

    def test_git_history_log_show_blame(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            subprocess.run(["git", "init"], cwd=str(root), check=True, capture_output=True)
            subprocess.run(["git", "config", "user.email", "t@example.local"], cwd=str(root), check=True)
            subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(root), check=True)
            fp = root / "hello.py"
            fp.write_text("x = 1\n", encoding="utf-8")
            subprocess.run(["git", "add", "hello.py"], cwd=str(root), check=True)
            subprocess.run(["git", "commit", "-m", "init hello"], cwd=str(root), check=True, capture_output=True)
            fp.write_text("x = 1\ny = 2\n", encoding="utf-8")
            subprocess.run(["git", "add", "hello.py"], cwd=str(root), check=True)
            subprocess.run(["git", "commit", "-m", "add y"], cwd=str(root), check=True, capture_output=True)

            reg = self._reg()
            ctx = RunContext(run_id="gh1")
            ctx.vars = {"root_dir": str(root)}
            ctx.registry = reg

            r_log = ctx.call("git.history", {"mode": "log", "path": "hello.py", "max_count": 5})
            self.assertTrue(r_log.ok, r_log.error)
            self.assertEqual(r_log.actual["count"], 2)
            self.assertEqual(r_log.actual["commits"][0]["subject"], "add y")

            r_show = ctx.call("git.history", {"mode": "show", "ref": "HEAD"})
            self.assertTrue(r_show.ok, r_show.error)
            self.assertIn("y = 2", r_show.actual["content"])

            r_blame = ctx.call("git.history", {"mode": "blame", "path": "hello.py", "start_line": 1, "end_line": 2})
            self.assertTrue(r_blame.ok, r_blame.error)
            self.assertIn("Tester", r_blame.actual["content"])

    def test_goal_todo_survive_compaction_and_subagent_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "notes.txt").write_text("important fact = 42\n", encoding="utf-8")
            reg = self._reg()
            eng = GenericEngine(reg)
            res = eng.run({
                "id": "goal_todo_sub",
                "vars": {"root_dir": str(root)},
                "nodes": [
                    {
                        "id": "g1",
                        "action": "harness.goal",
                        "params": {
                            "mode": "set",
                            "objective": "Verify notes.txt",
                            "acceptance_criteria": ["Quote exact value"],
                            "constraints": ["Read-only"],
                        },
                    },
                    {
                        "id": "td1",
                        "action": "harness.todo",
                        "params": {
                            "mode": "set",
                            "items": [{"id": "t1", "title": "Read notes", "status": "in_progress"}],
                        },
                    },
                    {
                        "id": "td2",
                        "action": "harness.todo",
                        "params": {"mode": "update", "id": "t1", "status": "done", "note": "found 42"},
                    },
                    {
                        "id": "sub1",
                        "action": "harness.subagent",
                        "params": {
                            "provider": "mock",
                            "prompt": "Read notes.txt and summarize",
                            "mock_script": [
                                {"tool_calls": [{"id": "s1", "name": "fs_read", "arguments": {"path": "notes.txt"}}]},
                                {"text": "Subagent found important fact = 42"},
                            ],
                        },
                    },
                ],
                "edges": [
                    {"from": "g1", "to": "td1", "port": "out"},
                    {"from": "td1", "to": "td2", "port": "out"},
                    {"from": "td2", "to": "sub1", "port": "out"},
                ],
            })
            self.assertTrue(res["summary"]["ok"], res)
            by_id = {s["node_id"]: s["actual"] for s in res["steps"]}
            self.assertEqual(by_id["td2"]["summary"]["done"], 1)
            self.assertIn("42", by_id["sub1"]["summary"])
            self.assertIn("Verify notes.txt", format_goal_markdown(by_id["g1"]))
            self.assertIn("[x] `t1` Read notes", format_todo_markdown(by_id["td2"]["items"]))

    def test_fs_symbols_python_ts_cpp_and_gitignore(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / ".gitignore").write_text("/gen/\n", encoding="utf-8")
            (root / "gen").mkdir()
            (root / "gen" / "skip.py").write_text("def SkipMe():\n    pass\n", encoding="utf-8")
            (root / "mod.py").write_text(
                "class Service:\n    async def fetch_data(self, url):\n        return url\n\ndef helper():\n    return 1\n",
                encoding="utf-8",
            )
            (root / "api.ts").write_text(
                "export interface PluginMeta { id: string }\nexport const fetchPlugin = async (id: string) => id;\n",
                encoding="utf-8",
            )
            (root / "store.cpp").write_text(
                "namespace hub::plugin {\nclass Store {\n};\nvoid Store::UpsertPackage() {\n}\n}\n",
                encoding="utf-8",
            )
            reg = self._reg()
            ctx = RunContext(run_id="sym1")
            ctx.vars = {"root_dir": str(root)}
            ctx.registry = reg

            r_py = ctx.call("fs.symbols", {"mode": "outline", "path": "mod.py"})
            self.assertTrue(r_py.ok, r_py.error)
            py_names = [s["qualified_name"] for s in r_py.actual["symbols"]]
            self.assertEqual(py_names, ["Service", "Service.fetch_data", "helper"])

            r_ts = ctx.call("fs.symbols", {"mode": "outline", "path": "api.ts"})
            self.assertTrue(r_ts.ok, r_ts.error)
            self.assertEqual([s["name"] for s in r_ts.actual["symbols"]], ["PluginMeta", "fetchPlugin"])

            r_cpp = ctx.call("fs.symbols", {"mode": "outline", "path": "store.cpp"})
            self.assertTrue(r_cpp.ok, r_cpp.error)
            cpp_names = [s["name"] for s in r_cpp.actual["symbols"]]
            self.assertIn("Store", cpp_names)
            self.assertIn("Store::UpsertPackage", cpp_names)

            r_srch = ctx.call("fs.symbols", {"mode": "search", "query": "Skip|fetch"})
            self.assertTrue(r_srch.ok, r_srch.error)
            found = [(m["path"], m["name"]) for m in r_srch.actual["symbols"]]
            self.assertIn(("mod.py", "fetch_data"), found)
            self.assertIn(("api.ts", "fetchPlugin"), found)
            self.assertFalse(any(p.startswith("gen/") for p, _ in found))

    def test_shell_bg_start_logs_status_stop(self) -> None:
        import sys

        reg = self._reg()
        ctx = RunContext(run_id="bg1")
        ctx.registry = reg
        cmd = f'"{sys.executable}" -u -c "import time; print(\'SERVER_READY\', flush=True); time.sleep(30)"'
        r_start = ctx.call("shell.bg", {
            "mode": "start",
            "command": cmd,
            "wait_ready_pattern": "SERVER_READY",
            "wait_ready_s": 5.0,
        })
        self.assertTrue(r_start.ok, r_start.error)
        pid = r_start.actual["proc_id"]
        try:
            self.assertTrue(r_start.actual["running"])
            self.assertTrue(r_start.actual["ready"])
            r_st = ctx.call("shell.bg", {"mode": "status", "proc_id": pid})
            self.assertTrue(r_st.ok)
            self.assertTrue(r_st.actual["running"])
            r_log = ctx.call("shell.bg", {"mode": "logs", "proc_id": pid, "tail_lines": 20})
            self.assertTrue(r_log.ok)
            self.assertIn("SERVER_READY", r_log.actual["content"])
        finally:
            r_stop = ctx.call("shell.bg", {"mode": "stop", "proc_id": pid})
            self.assertTrue(r_stop.ok)
            self.assertTrue(r_stop.actual["stopped"])

    def test_mcp_run_plan_guardrails_depth_readonly_compact(self) -> None:
        from wirek.adapters import mcp_server as ms

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            reg = self._reg()
            srv = ms.WirekMCPServer(root_dir=root, registry=reg)

            # 1. compact=True returns slim summary & caps final_output
            big_text = "A" * 5000
            r_cmp = srv._run_plan_internal(
                {
                    "id": "cmp_test",
                    "nodes": [{"id": "s1", "action": "control.set_var", "params": {"name": "x", "value": big_text}}],
                    "edges": [],
                },
                "default",
                compact=True,
            )
            self.assertTrue(r_cmp["ok"])
            self.assertTrue(r_cmp["compact"])
            self.assertEqual(r_cmp["step_count"], 1)
            self.assertLessEqual(len(r_cmp["final_output"]), 3150)

            # 2. readonly blocks mutating actions before execution
            r_ro = srv._run_plan_internal(
                {
                    "id": "ro_block",
                    "nodes": [{"id": "w1", "action": "fs.write", "params": {"path": "evil.txt", "content": "x"}}],
                    "edges": [],
                },
                "default",
                readonly=True,
            )
            self.assertFalse(r_ro["ok"])
            self.assertTrue(r_ro["permission_denied"])
            self.assertFalse((root / "evil.txt").exists())

            # 3. depth breaker triggers when ContextVar depth >= max_depth
            import contextvars
            if "_MCP_FLOW_DEPTH_VAR" not in vars(ms):
                ms._MCP_FLOW_DEPTH_VAR = contextvars.ContextVar("_mcp_flow_depth", default=0)
            tok = ms._MCP_FLOW_DEPTH_VAR.set(2)
            try:
                r_dep = srv._run_plan_internal(
                    {"id": "dep_test", "nodes": [{"id": "s1", "action": "control.set_var", "params": {"name": "a", "value": 1}}], "edges": []},
                    "default",
                    max_depth=2,
                )
                self.assertFalse(r_dep["ok"])
                self.assertTrue(r_dep["depth_exceeded"])
            finally:
                ms._MCP_FLOW_DEPTH_VAR.reset(tok)

            # 4. child cannot escalate out of parent readonly=True
            if "_MCP_FLOW_READONLY_VAR" not in vars(ms):
                ms._MCP_FLOW_READONLY_VAR = contextvars.ContextVar("_mcp_flow_readonly", default=False)
            tok_r = ms._MCP_FLOW_READONLY_VAR.set(True)
            try:
                r_esc = srv._run_plan_internal(
                    {"id": "esc_test", "nodes": [{"id": "sh1", "action": "shell.exec", "params": {"command": "echo hi"}}], "edges": []},
                    "default",
                    readonly=False,
                )
                self.assertFalse(r_esc["ok"])
                self.assertTrue(r_esc["permission_denied"])
            finally:
                ms._MCP_FLOW_READONLY_VAR.reset(tok_r)

    def test_persist_false_context_never_hijacks_persisted_parent_session(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            reg = self._reg()
            eng = GenericEngine(reg)
            res = eng.run({
                "id": "parent_flow",
                "vars": {"root_dir": str(root), "flow_id": "parent_flow"},
                "nodes": [
                    {"id": "ctx_p", "action": "harness.context", "params": {"session_id": "main_s", "persist": True}},
                    {"id": "ctx_c", "action": "harness.context", "params": {"persist": False}},
                ],
                "edges": [{"from": "ctx_p", "to": "ctx_c", "port": "out"}],
            })
            self.assertTrue(res["summary"]["ok"], res)
            by_id = {s["node_id"]: s["actual"] for s in res["steps"]}
            self.assertEqual(by_id["ctx_p"]["session_id"], "main_s")
            self.assertNotEqual(by_id["ctx_c"]["session_id"], "main_s")
            self.assertFalse(by_id["ctx_c"]["context"]["meta"]["persisted"])

    def test_call_flow_passes_params_vars_and_restores_parent(self) -> None:
        reg = self._reg()
        sub = {
            "id": "sub_echo",
            "vars": {"msg": "default_msg"},
            "nodes": [{"id": "out", "action": "control.output", "params": {"value": "ECHO:{{msg}}"}}],
            "edges": [],
        }
        eng = GenericEngine(reg, flow_loader=lambda fid: sub if fid == "sub_echo" else None)
        res = eng.run({
            "id": "parent_call",
            "vars": {"msg": "parent_msg"},
            "nodes": [
                {
                    "id": "c1",
                    "action": "control.call_flow",
                    "save_as": "sub_res",
                    "params": {"flow_id": "sub_echo", "vars": {"msg": "override_val"}},
                },
                {
                    "id": "chk",
                    "action": "control.output",
                    "params": {"value": "{{msg}}|{{sub_res.result}}"},
                },
            ],
            "edges": [{"from": "c1", "to": "chk", "port": "out"}],
        })
        self.assertTrue(res["summary"]["ok"], res)
        chk = next(s["actual"] for s in res["steps"] if s["node_id"] == "chk")
        self.assertEqual(chk, "parent_msg|ECHO:override_val")

    def test_parent_child_session_metadata_and_cascade_delete(self) -> None:
        from wirek.plugins.harness.state import (
            delete_session,
            list_session_summaries,
            load_session_detail,
        )

        reg = self._reg()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plan = {
                "id": "parent_flow",
                "vars": {"root_dir": str(root), "project_id": "p1"},
                "nodes": [
                    {
                        "id": "ctx_root",
                        "action": "harness.context",
                        "params": {"session_id": "root_s", "persist": True},
                    },
                    {
                        "id": "ctx_child",
                        "action": "harness.context",
                        "params": {
                            "session_id": "root_s__critic",
                            "parent_session_id": "root_s",
                            "role_label": "只读复核官",
                            "persist": True,
                            "reset_messages": True,
                        },
                    },
                ],
                "edges": [{"from": "ctx_root", "to": "ctx_child", "port": "out"}],
            }
            res = GenericEngine(reg).run(plan)
            self.assertTrue(res["summary"]["ok"], res)

            sums = {s["session_id"]: s for s in list_session_summaries(root, "p1")}
            self.assertIn("root_s", sums)
            self.assertIn("root_s__critic", sums)
            self.assertEqual(sums["root_s__critic"]["parent_session_id"], "root_s")
            self.assertEqual(sums["root_s__critic"]["role_label"], "只读复核官")

            detail = load_session_detail(root, "p1", "root_s__critic")
            self.assertIsNotNone(detail)
            self.assertEqual(detail["parent_session_id"], "root_s")
            self.assertEqual(detail["role_label"], "只读复核官")

            self.assertTrue(delete_session(root, "p1", "root_s", cascade_children=True))
            self.assertEqual(list_session_summaries(root, "p1"), [])

    def test_session_overrides_persist_without_touching_flow_or_messages(self) -> None:
        from wirek.plugins.harness.state import (
            list_session_summaries,
            load_session_detail,
            save_session_context,
            update_session_overrides,
        )

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            storage_dir = root / "projects" / "p1" / ".harness"
            save_session_context(
                {
                    "schema": "harness.context.v2",
                    "session_id": "ses_ov",
                    "system": [],
                    "messages": [{"role": "user", "content": "hello"}],
                    "artifacts": {},
                    "capabilities": {},
                    "meta": {"flow_id": "demo_flow", "turns": 1, "persisted": True},
                },
                storage_dir,
            )
            res = update_session_overrides(
                root,
                "p1",
                "ses_ov",
                env_override="deepseek",
                vars_override={"workspace_dir": "D:\\hub"},
            )
            self.assertIsNotNone(res)
            self.assertEqual(res["env_override"], "deepseek")
            self.assertEqual(res["vars_override"], {"workspace_dir": "D:\\hub"})

            detail = load_session_detail(root, "p1", "ses_ov")
            self.assertEqual(detail["env_override"], "deepseek")
            self.assertEqual(detail["vars_override"], {"workspace_dir": "D:\\hub"})
            self.assertEqual(len(detail["messages"]), 1)

            sums = {s["session_id"]: s for s in list_session_summaries(root, "p1")}
            self.assertEqual(sums["ses_ov"]["env_override"], "deepseek")
            self.assertEqual(sums["ses_ov"]["vars_override"], {"workspace_dir": "D:\\hub"})

            # Clear overrides cleanly
            cleared = update_session_overrides(root, "p1", "ses_ov", env_override="", vars_override={})
            self.assertEqual(cleared["env_override"], "")
            self.assertEqual(cleared["vars_override"], {})

            # Copy-on-write flow_override preserves messages and can be cleared back to None
            ov_flow = {"id": "demo_flow", "nodes": [{"id": "n1", "action": "control.output", "params": {"value": "variant"}}], "edges": []}
            saved_ov = update_session_overrides(root, "p1", "ses_ov", flow_override=ov_flow)
            self.assertTrue(saved_ov["has_flow_override"])
            self.assertEqual(saved_ov["flow_override"]["nodes"][0]["params"]["value"], "variant")
            detail_ov = load_session_detail(root, "p1", "ses_ov")
            self.assertTrue(detail_ov["has_flow_override"])
            self.assertEqual(detail_ov["flow_override"]["nodes"][0]["id"], "n1")
            self.assertEqual(len(detail_ov["messages"]), 1)
            sums_ov = {s["session_id"]: s for s in list_session_summaries(root, "p1")}
            self.assertTrue(sums_ov["ses_ov"]["has_flow_override"])
            reset_ov = update_session_overrides(root, "p1", "ses_ov", flow_override=None)
            self.assertFalse(reset_ov["has_flow_override"])
            self.assertIsNone(reset_ov["flow_override"])


if __name__ == "__main__":
    unittest.main()
