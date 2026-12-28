"""原生 Harness + Workspace 节点即工具 + Flow 即钩子 + Flow 即 Harness 全链路单元测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from scptest.core.registry import get_default_registry
from scptest.plugins.agent_control import AgentControlRunStep
from scptest.plugins.harness import (
    HarnessCompactStep,
    HarnessContextStep,
    HarnessLoopStep,
    HarnessModelStep,
    HarnessToolExecStep,
)
from scptest.plugins.harness.providers import (
    build_anthropic_payload,
    build_gemini_payload,
    build_openai_payload,
    parse_anthropic_response,
    parse_gemini_response,
    parse_openai_response,
)
from scptest.plugins.workspace import (
    FsEditStep,
    FsGrepStep,
    FsListStep,
    FsReadStep,
    FsWriteStep,
    WorkspaceOpenStep,
)


class HarnessAtomicPluginTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parent.parent

    def test_register_workspace_harness_and_agent_control(self):
        reg = get_default_registry(auto_discover=True, root_dir=self.root)
        for pack_id in ("workspace", "harness", "agent_control"):
            self.assertIn(pack_id, reg._packs)
        for action in (
            "workspace.open",
            "workspace.diff",
            "fs.list",
            "fs.read",
            "fs.write",
            "fs.edit",
            "fs.grep",
            "harness.context",
            "harness.loop",
            "harness.model",
            "harness.tool_exec",
            "harness.compact",
        ):
            self.assertIn(action, reg._steps)
        self.assertIsNotNone(reg.get_skill("harness-atomic-design"))
        self.assertIsNotNone(reg.get_skill("workspace-fs-usage"))

    def test_workspace_and_fs_nodes_with_path_guard(self):
        with tempfile.TemporaryDirectory() as td:
            ctx = SimpleNamespace(vars={"root_dir": str(self.root)})
            r_open = WorkspaceOpenStep().execute(ctx, {"path": td})
            self.assertTrue(r_open.ok)
            self.assertEqual(Path(ctx.vars["_workspace_root"]).resolve(), Path(td).resolve())

            r_w = FsWriteStep().execute(ctx, {"path": "src/app.py", "content": "x = 1\ny = 2\n"})
            self.assertTrue(r_w.ok)

            r_e = FsEditStep().execute(ctx, {"path": "src/app.py", "old_text": "y = 2", "new_text": "y = 42"})
            self.assertTrue(r_e.ok)

            r_r = FsReadStep().execute(ctx, {"path": "src/app.py"})
            self.assertTrue(r_r.ok)
            self.assertIn("y = 42", r_r.actual["content"])

            r_l = FsListStep().execute(ctx, {"path": "src", "glob": "*.py"})
            self.assertTrue(r_l.ok)
            self.assertEqual(r_l.actual["count"], 1)

            r_g = FsGrepStep().execute(ctx, {"pattern": "42", "include": "*.py"})
            self.assertTrue(r_g.ok)
            self.assertEqual(r_g.actual["count"], 1)

            # Path traversal must be rejected
            r_bad = FsReadStep().execute(ctx, {"path": "../../etc/passwd"})
            self.assertFalse(r_bad.ok)
            self.assertEqual(r_bad.next_port, "fail")

    def test_harness_loop_node_as_tool_progressive_skill_and_flow_hooks(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            (work / "note.txt").write_text("status=TODO\n", encoding="utf-8")

            # Inline Hook Flows:
            # 1) before_tool hook: rejects fs.write, allows everything else
            hook_before_tool = {
                "id": "hooks/block_write",
                "name": "拦截写文件",
                "steps": [
                    {
                        "id": "check",
                        "action": "logic.script",
                        "params": {
                            "code": (
                                "if ctx.vars.get('hook_tool') == 'fs.write':\n"
                                "    return {'allow': False, 'reason': '禁止整文件覆写，请改用 fs.edit'}\n"
                                "return {'allow': True}\n"
                            )
                        },
                    }
                ],
            }
            # 2) on_finish hook: checks note.txt contains DONE; if not, rejects with feedback
            hook_on_finish = {
                "id": "hooks/verify_done",
                "name": "验收钩子",
                "steps": [
                    {
                        "id": "chk",
                        "action": "logic.script",
                        "params": {
                            "code": (
                                "rd = ctx.call('fs.read', {'path': 'note.txt'})\n"
                                "txt = (rd.actual or {}).get('content', '')\n"
                                "if 'status=DONE' in txt:\n"
                                "    return {'allow': True}\n"
                                "return {'allow': False, 'feedback': 'note.txt 尚未改成 status=DONE'}\n"
                            )
                        },
                    },
                ],
            }

            ctx = SimpleNamespace(
                vars={
                    "root_dir": str(self.root),
                    "_inline_flows": {
                        "hooks/block_write": hook_before_tool,
                        "hooks/verify_done": hook_on_finish,
                    },
                }
            )
            WorkspaceOpenStep().execute(ctx, {"path": str(work)})

            progress_events: list[dict] = []
            ctx.on_progress = lambda ev: progress_events.append(ev)

            # 3-turn mock script:
            # Turn 1: loads skill progressively + tries blocked fs.write
            # Turn 2: tries to finish early -> on_finish hook rejects and sends feedback
            # Turn 3: calls fs.edit to fix note.txt -> Turn 4: finishes and passes on_finish hook!
            mock_script = [
                {
                    "thinking": "先按需加载 Skill，并尝试用 fs.write 修改。",
                    "tool_calls": [
                        {"id": "c1", "name": "harness.load_skill", "arguments": {"name": "workspace-fs-usage"}},
                        {"id": "c2", "name": "fs.write", "arguments": {"path": "note.txt", "content": "bad"}},
                    ],
                    "usage": {"input_tokens": 30, "output_tokens": 20, "total_tokens": 50},
                },
                {
                    "thinking": "尝试直接结束。",
                    "text": "我改完了。",
                    "tool_calls": [],
                    "usage": {"input_tokens": 20, "output_tokens": 10, "total_tokens": 30},
                },
                {
                    "thinking": "验收钩子提示未改成 DONE，改用 fs.edit 精准替换。",
                    "tool_calls": [
                        {"id": "c3", "name": "fs.edit", "arguments": {"path": "note.txt", "old_text": "status=TODO", "new_text": "status=DONE"}},
                    ],
                    "usage": {"input_tokens": 40, "output_tokens": 15, "total_tokens": 55},
                },
                {
                    "thinking": "已通过 fs.edit 完成更新。",
                    "text": "已按规范将 note.txt 更新为 status=DONE。",
                    "tool_calls": [],
                    "usage": {"input_tokens": 25, "output_tokens": 15, "total_tokens": 40},
                },
            ]

            r_loop = HarnessLoopStep().execute(
                ctx,
                {
                    "provider": "mock",
                    "model": "mock-loop",
                    "prompt": "请把 note.txt 改成 status=DONE",
                    "skills": ["workspace-fs-usage"],
                    "progressive_skills": True,
                    "include_workspace_tools": True,
                    "on_before_tool": "hooks/block_write",
                    "on_finish": "hooks/verify_done",
                    "max_turns": 6,
                    "mock_script": mock_script,
                },
            )
            self.assertTrue(r_loop.ok, r_loop.error)
            self.assertEqual(r_loop.next_port, "pass")
            self.assertEqual(r_loop.actual["turns"], 4)
            self.assertEqual(r_loop.actual["usage"]["total_tokens"], 175)
            self.assertIn("status=DONE", (work / "note.txt").read_text(encoding="utf-8"))
            # Verify hooks fired: fs.write blocked once, on_finish rejected once then accepted once
            before_logs = [h for h in r_loop.actual["hooks_log"] if h["event"] == "before_tool"]
            self.assertTrue(any(h["tool"] == "fs.write" and not h["allowed"] for h in before_logs))
            finish_logs = [h for h in r_loop.actual["hooks_log"] if h["event"] == "finish"]
            self.assertEqual([h["accepted"] for h in finish_logs], [False, True])
            self.assertGreater(len(progress_events), 0)

    def test_agent_control_flow_as_harness(self):
        """把一条内部 harness.loop Flow 当作 agent_control.run(harness='flow') 的后端来调度。"""
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            (work / "readme.md").write_text("# Demo Repo\n", encoding="utf-8")

            agent_flow = {
                "id": "agents/mini_reviewer",
                "name": "内置审查 Agent Flow",
                "steps": [
                    {
                        "id": "loop",
                        "action": "harness.loop",
                        "params": {
                            "provider": "mock",
                            "model": "mock-reviewer",
                            "prompt": "{{prompt}}",
                            "include_workspace_tools": True,
                            "mock_script": [
                                {
                                    "thinking": "读取 readme.md",
                                    "tool_calls": [{"id": "r1", "name": "fs.read", "arguments": {"path": "readme.md"}}],
                                    "usage": {"total_tokens": 30},
                                },
                                {
                                    "thinking": "整理审查结论",
                                    "text": "审查通过：readme.md 包含 Demo Repo 标题。",
                                    "tool_calls": [],
                                    "usage": {"total_tokens": 25},
                                },
                            ],
                        },
                        "save_as": "review_out",
                    }
                ],
            }

            ctx = SimpleNamespace(
                vars={
                    "root_dir": str(self.root),
                    "_inline_flows": {"agents/mini_reviewer": agent_flow},
                }
            )
            WorkspaceOpenStep().execute(ctx, {"path": str(work)})

            res = AgentControlRunStep().execute(
                ctx,
                {
                    "harness": "flow",
                    "flow_id": "agents/mini_reviewer",
                    "prompt": "请审查当前仓库的 readme.md",
                },
            )
            self.assertTrue(res.ok, res.error)
            self.assertEqual(res.next_port, "pass")
            self.assertEqual(res.actual["harness"], "flow:agents/mini_reviewer")
            self.assertIn("Demo Repo", res.actual["text"])
            self.assertEqual(res.actual["usage"]["total_tokens"], 55)
            self.assertGreaterEqual(len(res.actual["trace"]), 2)

    def test_compact_rule_strategy_reduces_tokens(self):
        msgs = []
        for i in range(12):
            msgs.append({"role": "user", "content": f"第 {i} 轮详细问题 " + ("内容" * 80)})
            msgs.append({"role": "assistant", "content": f"第 {i} 轮详细分析 " + ("分析" * 80)})
        ctx = SimpleNamespace(vars={"big_ctx": {"system": ["系统规则"], "messages": msgs}})

        r_cmp = HarnessCompactStep().execute(
            ctx,
            {
                "context": "big_ctx",
                "max_tokens_threshold": 200,
                "max_messages": 10,
                "keep_recent": 4,
                "strategy": "rule",
            },
        )
        self.assertTrue(r_cmp.ok)
        self.assertTrue(r_cmp.actual["compacted"])
        self.assertEqual(r_cmp.actual["dropped_messages"], 20)
        self.assertLess(r_cmp.actual["after_tokens"], r_cmp.actual["before_tokens"])
        self.assertEqual(len(r_cmp.actual["context"]["messages"]), 5)

    def test_provider_payload_and_response_adapters(self):
        sample_ctx = {
            "system": ["You are helpful."],
            "messages": [
                {"role": "user", "content": "Check status"},
                {
                    "role": "assistant",
                    "content": "Calling tool",
                    "tool_calls": [{"id": "c1", "name": "ping", "arguments": {"host": "1.1.1.1"}}],
                },
                {"role": "tool", "tool_call_id": "c1", "name": "ping", "content": '{"ok": true}'},
            ],
            "tools": [{"name": "ping", "description": "Ping host", "parameters": {"type": "object", "properties": {}}}],
        }

        oa_req = build_openai_payload(sample_ctx, model="gpt-4o-mini", temperature=0.2)
        self.assertEqual(oa_req["messages"][0]["role"], "system")
        oa_res = parse_openai_response({
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {
                    "content": "",
                    "reasoning_content": "thinking...",
                    "tool_calls": [{"id": "c2", "function": {"name": "ping", "arguments": '{"host":"8.8.8.8"}'}}],
                },
            }],
            "usage": {"total_tokens": 55},
        })
        self.assertEqual(oa_res.thinking, "thinking...")
        self.assertEqual(oa_res.tool_calls[0]["arguments"]["host"], "8.8.8.8")

        an_req = build_anthropic_payload(sample_ctx, model="claude-3-5-sonnet-latest")
        self.assertEqual(an_req["system"], "You are helpful.")
        an_res = parse_anthropic_response({
            "stop_reason": "tool_use",
            "content": [
                {"type": "thinking", "thinking": "check host"},
                {"type": "tool_use", "id": "tu1", "name": "ping", "input": {"host": "8.8.8.8"}},
            ],
            "usage": {"input_tokens": 10, "output_tokens": 20},
        })
        self.assertEqual(an_res.thinking, "check host")
        self.assertEqual(an_res.tool_calls[0]["name"], "ping")

        gm_req = build_gemini_payload(sample_ctx)
        self.assertIn("systemInstruction", gm_req)
        gm_res = parse_gemini_response({
            "candidates": [{
                "finishReason": "STOP",
                "content": {
                    "parts": [
                        {"thought": True, "text": "plan"},
                        {"functionCall": {"name": "ping", "args": {"host": "8.8.8.8"}}},
                    ]
                },
            }],
            "usageMetadata": {"promptTokenCount": 12, "candidatesTokenCount": 8, "totalTokenCount": 20},
        })
        self.assertEqual(gm_res.thinking, "plan")
        self.assertEqual(gm_res.tool_calls[0]["arguments"]["host"], "8.8.8.8")
        self.assertEqual(gm_res.usage["total_tokens"], 20)


if __name__ == "__main__":
    unittest.main()
