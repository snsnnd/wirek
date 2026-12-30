# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from wirek.core.context import CancelToken
from wirek.core.registry import get_default_registry
from wirek.plugins import agent_control as ac_mod
from wirek.plugins.agent_control.adapters import (
    build_agent_spec,
    diagnose_cli_error,
    is_stream_flag_unsupported,
    parse_agent_output,
)


class AgentControlPluginTests(unittest.TestCase):
    def _make_ctx(self, cancel_token: CancelToken | None = None, on_progress=None, extra_vars=None):
        v = {"root_dir": str(Path(__file__).resolve().parents[1])}
        if extra_vars:
            v.update(extra_vars)
        return SimpleNamespace(
            vars=v,
            cancel_token=cancel_token or CancelToken(),
            on_progress=on_progress,
        )

    def test_register_and_skill_discovery(self):
        reg = get_default_registry(auto_discover=True)
        self.assertIsNotNone(reg.get_step("agent_control.run"))
        self.assertIsNotNone(reg.get_step("agent_control.context"))
        skills = reg.list_skills()
        self.assertTrue(any(s["name"] == "agent-control-usage" and s["pack_id"] == "agent_control" for s in skills))

    def test_context_step_loads_skills_and_mcp(self):
        step = ac_mod.AgentContextStep()
        res = step.execute(
            self._make_ctx(),
            {
                "skills": ["agent-control-usage", "flow-authoring", "missing-xyz"],
                "mcp_tools": ["list_plugins", "run_flow"],
                "extra_rules": "只输出中文结论",
            },
        )
        self.assertTrue(res.ok)
        self.assertIn("agent-control-usage", res.output_var["skills"])
        self.assertIn("flow-authoring", res.output_var["skills"])
        self.assertIn("missing-xyz", res.output_var["missing_skills"])

    def test_streaming_progress_and_interleaved_trace(self):
        events_seen: list[dict] = []
        script = (
            "import json, sys; "
            "print(json.dumps({'type':'assistant','session_id':'s9','message':{'content':["
            "{'type':'thinking','thinking':'先查日志'},"
            "{'type':'tool_use','id':'t1','name':'Read','input':{'path':'a.log'}}"
            "]}}), flush=True); "
            "print(json.dumps({'type':'user','message':{'content':["
            "{'type':'tool_result','tool_use_id':'t1','content':'ok','is_error':False}"
            "]}}), flush=True); "
            "print(json.dumps({'type':'result','session_id':'s9','result':'完成','usage':{'input_tokens':50,'output_tokens':20}}), flush=True)"
        )
        step = ac_mod.AgentControlRunStep()
        res = step.execute(
            self._make_ctx(on_progress=events_seen.append),
            {
                "harness": "custom",
                "command": f'{sys.executable} -c "{script}"',
                "prompt": "go",
            },
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.output_var["text"], "完成")
        self.assertEqual(len(res.output_var["trace"]), 2)
        self.assertEqual(res.output_var["trace"][0]["type"], "thinking")
        self.assertEqual(res.output_var["trace"][1]["type"], "action")
        self.assertTrue(any(e.get("kind") == "thinking" and e.get("event") == "thinking" and e.get("text") == "先查日志" for e in events_seen))
        self.assertTrue(any(e.get("kind") == "action_start" and e.get("event") == "action_start" and e.get("input") == {"path": "a.log"} for e in events_seen))
        self.assertTrue(any(e.get("kind") == "action_end" and e.get("event") == "action_end" and e.get("ok") is True and e.get("output") == "ok" for e in events_seen))

    def test_flow_budget_limits(self):
        ctx = self._make_ctx()
        step = ac_mod.AgentControlRunStep()
        script = (
            "import json; "
            "print(json.dumps({'type':'result','result':'ok','usage':{'input_tokens':80,'output_tokens':40}}))"
        )
        r1 = step.execute(
            ctx,
            {
                "harness": "custom",
                "command": f'{sys.executable} -c "{script}"',
                "prompt": "first",
                "max_budget_tokens": 100,
            },
        )
        self.assertTrue(r1.ok)
        # 第二次应因累计 tokens (120 >= 100) 被熔断
        r2 = step.execute(
            ctx,
            {
                "harness": "custom",
                "command": f'{sys.executable} -c "{script}"',
                "prompt": "second",
                "max_budget_tokens": 100,
            },
        )
        self.assertFalse(r2.ok)
        self.assertIn("Token 预算上限", r2.error)

    def test_git_worktree_isolation_and_diff(self):
        with tempfile.TemporaryDirectory(prefix="wt_repo_") as td:
            repo = Path(td)
            subprocess.run(["git", "init"], cwd=repo, check=True, stdout=subprocess.DEVNULL)
            subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
            subprocess.run(["git", "config", "user.name", "tester"], cwd=repo, check=True)
            (repo / "hello.txt").write_text("v1\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, stdout=subprocess.DEVNULL)

            step = ac_mod.AgentControlRunStep()
            res = step.execute(
                self._make_ctx(),
                {
                    "harness": "custom",
                    "command": f'{sys.executable} -c "from pathlib import Path; Path(\'hello.txt\').write_text(\'v2\\n\'); print(\'edited\')"',
                    "prompt": "edit",
                    "cwd": str(repo),
                    "git_worktree": True,
                },
            )
            self.assertTrue(res.ok, res.error)
            # 原仓库未被污染
            self.assertEqual((repo / "hello.txt").read_text("utf-8"), "v1\n")
            # 返回值包含 worktree diff
            wt = res.output_var["worktree"]
            self.assertIn("M hello.txt", wt["changed_files"])
            self.assertIn("+v2", wt["diff"])

    def test_fallback_and_auth_diagnostics(self):
        self.assertTrue(is_stream_flag_unsupported("error: unknown option '--output-format'"))
        msg = diagnose_cli_error("claude", 1, "Error: Not logged in. Please run claude login.")
        self.assertIn("认证失败或未登录", msg)
        fb = build_agent_spec("claude", prompt="hi", plain_fallback=True)
        self.assertNotIn("stream-json", fb.argv)

    def test_claude_native_flags_and_usage_normalization(self):
        spec = build_agent_spec(
            "claude",
            prompt="audit",
            allowed_tools=["Read", "Grep"],
            disallowed_tools=["Bash"],
            effort="medium",
            fallback_model="claude-haiku",
            json_schema={"type": "object", "properties": {"score": {"type": "integer"}}, "required": ["score"]},
            add_dirs=["/tmp/extra"],
            strict_mcp=True,
        )
        self.assertEqual(spec.stdin_text, "audit")
        self.assertIn("--allowedTools", spec.argv)
        self.assertIn("--disallowedTools", spec.argv)
        self.assertIn("--effort", spec.argv)
        self.assertIn("--fallback-model", spec.argv)
        self.assertIn("--json-schema", spec.argv)
        self.assertIn("--add-dir", spec.argv)
        self.assertIn("--strict-mcp-config", spec.argv)

        raw = json.dumps({
            "type": "result",
            "session_id": "s_cc",
            "result": "fallback text",
            "structured_output": {"score": 95},
            "usage": {"input_tokens": 100, "cache_read_input_tokens": 300, "output_tokens": 20},
        })
        parsed = parse_agent_output("claude", raw, output_format="json")
        self.assertEqual(parsed["data"], {"score": 95})
        self.assertEqual(parsed["usage"]["cached_tokens"], 300)
        self.assertEqual(parsed["usage"]["input_tokens"], 400)
        self.assertEqual(parsed["usage"]["total_tokens"], 420)


if __name__ == "__main__":
    unittest.main()
