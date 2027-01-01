# -*- coding: utf-8 -*-
"""
Agent 控制插件包（agent_control）：
专门用于编排与控制外部 CLI Agent（Claude Code、Gemini/Antigravity CLI、Codex、自定义 CLI）：
  - agent_control.run — 逐行流式执行 CLI Agent，统一通过顶部 cap 端口挂载 Skill/MCP/Kit/工具包，
                        支持实时思考/动作进度推送、会话续聊、harness.context/goal/todo 兼容、
                        Git Worktree 隔离、Windows/POSIX 进程树清理以及 Flow 级累计预算保护。
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from ...core.contracts import Attachment, StepPlugin, StepResult
from ...core.registry import PluginRegistry, get_default_registry
from ...core.workspace import WorkspaceHandle, WorkspaceProvider, register_workspace_provider
from .acp_client import resolve_acp_argv, run_acp_agent
from .adapters import (
    StreamEventAccumulator,
    build_agent_spec,
    build_wirek_mcp_config,
    diagnose_cli_error,
    extract_json_payload,
    extract_total_tokens,
    is_stream_flag_unsupported,
)

PACK_META = {
    "id": "agent_control",
    "name": "Agent 控制",
    "description": "控制外部 CLI Agent（Claude Code / OpenCode / ACP / Gemini CLI / Codex / 自定义 CLI），支持流式思考与动作记录、Skills/MCP 注入、Git Worktree 隔离与预算上限",
    "order": 12,
}

_SUPPORTED_AGENTS = ["claude", "opencode", "acp", "gemini", "codex", "flow", "custom"]
_PERMISSION_MODES = ["", "default", "acceptEdits", "plan", "bypassPermissions"]


def _resolve_root_dir(ctx: Any) -> Path:
    vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
    for key in ("root_dir", "workdir"):
        val = vars_map.get(key)
        if val and Path(str(val)).is_dir():
            return Path(str(val))
    return Path.cwd()


def _resolve_cwd(cwd_str: str, ctx: Any) -> Path:
    raw = str(cwd_str or "").strip()
    if raw:
        p = Path(raw)
        if p.is_absolute():
            return p
        vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
        for base_key in ("_workspace_root", "project_dir", "root_dir", "workdir"):
            base_val = vars_map.get(base_key)
            if base_val:
                return Path(str(base_val)) / p
        return p.resolve()
    vars_map = getattr(ctx, "vars", {}) if ctx is not None else {}
    for base_key in ("_workspace_root", "project_dir", "root_dir", "workdir"):
        base_val = vars_map.get(base_key)
        if base_val:
            cand = Path(str(base_val))
            if cand.is_dir():
                return cand
    return Path.cwd()


def _load_skill_docs(skill_names: list[str], root_dir: Path) -> tuple[list[dict[str, str]], list[str]]:
    loaded: list[dict[str, str]] = []
    missing: list[str] = []
    reg = get_default_registry(auto_discover=True, root_dir=root_dir)
    core_dir = root_dir / ".agents" / "skills"

    for raw_name in skill_names:
        name = str(raw_name or "").strip()
        if not name:
            continue
        found = reg.catalog.get_skill(name)
        if found and found.get("content"):
            loaded.append({
                "name": name,
                "source": f"plugin:{found.get('pack_id', '')}",
                "content": str(found["content"]),
            })
            continue
        core_file = core_dir / name / "SKILL.md"
        if core_file.is_file():
            loaded.append({
                "name": name,
                "source": "core",
                "content": core_file.read_text(encoding="utf-8", errors="replace"),
            })
            continue
        missing.append(name)
    return loaded, missing


def _assemble_context_prompt(
    skills_loaded: list[dict[str, str]],
    mcp_tools: list[str],
    extra_rules: str = "",
) -> str:
    sections: list[str] = []
    if skills_loaded:
        for sk in skills_loaded:
            sections.append(f"## Skill: {sk['name']}\n\n{sk['content'].strip()}")
    if mcp_tools:
        tools_lines = "\n".join(f"- `{t}`" for t in mcp_tools)
        sections.append(
            "## 推荐/允许使用的 MCP 工具\n"
            "请优先通过以下 wirek MCP 工具完成读取、验证或操作：\n"
            f"{tools_lines}"
        )
    if extra_rules.strip():
        sections.append(f"## 附加约束\n{extra_rules.strip()}")
    return "\n\n---\n\n".join(sections)


def _extract_harness_context_blocks(context_obj: dict[str, Any], *, include_messages: bool) -> list[str]:
    """兼容读取上游 harness.context 输出（或直接传入的 hctx dict）中的系统规则与近期对话摘要。"""
    hctx = context_obj.get("context") if isinstance(context_obj.get("context"), dict) else context_obj
    if not isinstance(hctx, dict):
        return []
    blocks: list[str] = []
    raw_sys = hctx.get("system")
    if isinstance(raw_sys, list):
        for item in raw_sys:
            if isinstance(item, str) and item.strip():
                blocks.append(item.strip())
            elif isinstance(item, dict):
                txt = str(item.get("text") or item.get("content") or "").strip()
                if txt:
                    blocks.append(txt)
    if include_messages and isinstance(hctx.get("messages"), list):
        lines: list[str] = []
        total_len = 0
        for msg in reversed(hctx["messages"]):
            if not isinstance(msg, dict):
                continue
            role = str(msg.get("role") or "").strip().lower()
            if role not in ("user", "assistant"):
                continue
            raw_c = msg.get("content")
            if isinstance(raw_c, list):
                txt = " ".join(
                    str(p.get("text") or "") for p in raw_c if isinstance(p, dict) and p.get("text")
                ).strip()
            else:
                txt = str(raw_c or "").strip()
            if not txt:
                continue
            if len(txt) > 500:
                txt = txt[:500] + "…"
            line = f"- **{role}**: {txt}"
            if total_len + len(line) > 2400 or len(lines) >= 6:
                break
            lines.append(line)
            total_len += len(line)
        if lines:
            lines.reverse()
            blocks.append("## 上游会话摘要（来自 harness.context）\n" + "\n".join(lines))
    return blocks


def _collect_cap_attachments(
    owner_nid: str,
    graph: dict[str, Any] | None,
    root_dir: Path,
    reg: PluginRegistry,
    *,
    project_id: str = "",
) -> dict[str, Any]:
    """扫描挂在 agent_control.run 顶部 `cap` 端口的 Skill / MCP / Kit / 工具包子流程 / 原子工具，编译为提示词块与 MCP Server 配置。"""
    result: dict[str, Any] = {
        "system_blocks": [],
        "mcp_servers": {},
        "skills": [],
        "tools": [],
        "kits": [],
    }
    if not owner_nid or not isinstance(graph, dict):
        return result

    raw_nodes = graph.get("nodes") or {}
    if isinstance(raw_nodes, list):
        node_map: dict[str, dict[str, Any]] = {
            str(n.get("id") or ""): n for n in raw_nodes if isinstance(n, dict) and n.get("id")
        }
    elif isinstance(raw_nodes, dict):
        node_map = {str(k): v for k, v in raw_nodes.items() if isinstance(v, dict)}
    else:
        return result
    raw_edges = [e for e in (graph.get("edges") or []) if isinstance(e, dict)]

    # 收集从 owner_nid 的 cap 口出发的直接目标
    start_targets: list[str] = []
    for e in raw_edges:
        if str(e.get("from") or "") == owner_nid and str(e.get("port") or "") == "cap":
            tid = str(e.get("to") or "").strip()
            if tid and tid in node_map and tid not in start_targets:
                start_targets.append(tid)
    if not start_targets:
        return result

    visited_flows: set[str] = set()
    skill_names: list[str] = []
    inline_skill_docs: list[dict[str, str]] = []
    tool_hints: list[str] = []
    kit_labels: list[str] = []
    mcp_servers: dict[str, dict[str, Any]] = {}

    def _walk_graph(cur_nodes: dict[str, dict[str, Any]], cur_edges: list[dict[str, Any]], roots: list[str], prefix: str = "") -> None:
        out_adj: dict[str, list[str]] = {}
        for e in cur_edges:
            port = str(e.get("port") or "out")
            if port in ("out", "pass", "cap"):
                src = str(e.get("from") or "")
                dst = str(e.get("to") or "")
                if src and dst and dst in cur_nodes:
                    out_adj.setdefault(src, []).append(dst)

        queue = list(roots)
        seen: set[str] = set()
        while queue:
            nid = queue.pop(0)
            if nid in seen:
                continue
            seen.add(nid)
            nd = cur_nodes.get(nid) or {}
            action = str(nd.get("action") or "").strip()
            params = nd.get("params") if isinstance(nd.get("params"), dict) else {}
            label = str(nd.get("label") or action or nid).strip()

            if action == "harness.skill":
                sk_single = str(params.get("skill") or params.get("skill_name") or params.get("name") or "").strip()
                sk_list = params.get("skills") if isinstance(params.get("skills"), list) else []
                names_here = [sk_single] if sk_single else []
                names_here.extend(str(s).strip() for s in sk_list if str(s).strip())
                inline_content = str(params.get("content") or "").strip()
                if inline_content:
                    inline_skill_docs.append({
                        "name": sk_single or label,
                        "source": f"node:{prefix}{nid}",
                        "content": inline_content,
                    })
                for nm in names_here:
                    if nm and nm not in skill_names:
                        skill_names.append(nm)
            elif action == "harness.mcp":
                srv_name = str(params.get("name") or params.get("server_name") or nid).strip()
                cmd = str(params.get("command") or "").strip()
                url = str(params.get("url") or "").strip()
                if cmd:
                    srv_cfg: dict[str, Any] = {
                        "command": cmd,
                        "args": [str(a) for a in (params.get("args") or []) if str(a) != ""],
                    }
                    if isinstance(params.get("env"), dict) and params["env"]:
                        srv_cfg["env"] = {str(k): str(v) for k, v in params["env"].items()}
                    mcp_servers[srv_name] = srv_cfg
                elif url:
                    mcp_servers[srv_name] = {"url": url}
                mcp_tools_param = params.get("tools")
                if isinstance(mcp_tools_param, list) and mcp_tools_param:
                    for t in mcp_tools_param:
                        ts = str(t).strip()
                        if ts and ts not in tool_hints:
                            tool_hints.append(ts)
                else:
                    desc = str(params.get("description") or label).strip()
                    hint = f"MCP:{srv_name}" + (f" ({desc})" if desc and desc != srv_name else "")
                    if hint not in tool_hints:
                        tool_hints.append(hint)
            elif action == "harness.kit":
                if label and label not in kit_labels:
                    kit_labels.append(label)
                desc = str(params.get("description") or "").strip()
                if desc:
                    inline_skill_docs.append({
                        "name": f"Kit: {label}",
                        "source": f"kit:{prefix}{nid}",
                        "content": desc,
                    })
            elif action == "control.call_flow":
                flow_id = str(params.get("flow_id") or "").strip()
                if flow_id and flow_id not in visited_flows:
                    visited_flows.add(flow_id)
                    try:
                        from ..harness.flow_runner import _load_plan
                        sub_plan = _load_plan(flow_id, root_dir=root_dir, project_id=project_id)
                    except Exception:
                        sub_plan = None
                    if isinstance(sub_plan, dict):
                        sub_raw_nodes = sub_plan.get("nodes") or []
                        sub_nodes = {
                            str(sn.get("id") or ""): sn
                            for sn in sub_raw_nodes
                            if isinstance(sn, dict) and sn.get("id")
                        }
                        sub_edges = [se for se in (sub_plan.get("edges") or []) if isinstance(se, dict)]
                        in_deg: dict[str, int] = {k: 0 for k in sub_nodes}
                        for se in sub_edges:
                            dst = str(se.get("to") or "")
                            if dst in in_deg:
                                in_deg[dst] += 1
                        sub_roots = [k for k, d in in_deg.items() if d == 0] or list(sub_nodes.keys())
                        _walk_graph(sub_nodes, sub_edges, sub_roots, prefix=f"{flow_id}/")
            elif action:
                step_spec = reg.get_step(action) if reg is not None else None
                desc = str(getattr(step_spec, "description", "") or "").strip()
                if len(desc) > 80:
                    desc = desc[:80] + "…"
                hint = f"{action} ({label})" + (f": {desc}" if desc else "")
                if hint not in tool_hints:
                    tool_hints.append(hint)

            for nxt in out_adj.get(nid, []):
                if nxt not in seen:
                    queue.append(nxt)

    _walk_graph(node_map, raw_edges, start_targets)

    loaded_skills, _ = _load_skill_docs(skill_names, root_dir)
    all_skills = [*loaded_skills, *inline_skill_docs]
    prompt_block = _assemble_context_prompt(all_skills, tool_hints, "")
    if prompt_block:
        result["system_blocks"].append(prompt_block)
    result["mcp_servers"] = mcp_servers
    result["skills"] = list(dict.fromkeys([*skill_names, *(d["name"] for d in inline_skill_docs)]))
    result["tools"] = tool_hints
    result["kits"] = kit_labels
    return result


def _build_prompt_mcp_fallback(root_dir: Path, project_id: str) -> str:
    """对不支持 --mcp-config 的 CLI（如 gemini / codex），把可用 MCP 工具清单以提示词方式注入。"""
    reg = get_default_registry(auto_discover=True, root_dir=root_dir)
    tools = reg.catalog.list_mcp_tools()
    lines = [
        "## wirek 项目能力提示（MCP 提示词降级注入）",
        f"- 当前项目 ID：`{project_id or 'default'}`，工作区根路径：`{root_dir}`",
        "- 若本环境已挂载 wirek MCP Server，可直接调用相关工具；未挂载时可通过终端读取项目文件或调用本地脚本完成验证。",
    ]
    if tools:
        lines.append("- 当前已启用插件提供的 MCP 工具：")
        for t in tools[:25]:
            desc = str(t.get("description") or "").strip()
            lines.append(f"  - `{t.get('name')}`{f': {desc}' if desc else ''}")
    return "\n".join(lines)


def _kill_process_tree(proc: subprocess.Popen[bytes]) -> None:
    """跨平台终止进程树：POSIX 用 killpg，Windows 用 taskkill /T /F 防止孙子进程残留。"""
    if proc.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        elif os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
        else:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
    except ProcessLookupError:
        pass
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def git_worktree_tree(repo_dir: Path) -> tuple[str, str]:
    """计算"当前工作区内容"的 tree 指纹（含未提交与未跟踪改动，只读、不改 index）。

    内容寻址：同一份内容必然得到同一个 tree sha，可直接用于并行基线一致性校验。
    """
    root = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=str(repo_dir), capture_output=True, text=True, check=False,
    )
    if root.returncode != 0 or not root.stdout.strip():
        return "", f"{repo_dir} 不是有效的 Git 仓库"
    repo_root = Path(root.stdout.strip())

    head = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=str(repo_root), capture_output=True, text=True, check=False,
    )
    parent = head.stdout.strip() if head.returncode == 0 else ""

    with tempfile.TemporaryDirectory(prefix="wirek_idx_") as idx_dir:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(idx_dir) / "index")}
        if parent:
            rt = subprocess.run(
                ["git", "read-tree", parent],
                cwd=str(repo_root), env=env, capture_output=True, text=True, check=False,
            )
            if rt.returncode != 0:
                return "", f"读取基线 tree 失败: {(rt.stderr or rt.stdout).strip()}"
        add = subprocess.run(
            ["git", "add", "-A", "."],
            cwd=str(repo_root), env=env, capture_output=True, text=True, check=False,
        )
        if add.returncode != 0:
            return "", f"暂存失败: {(add.stderr or add.stdout).strip()}"
        tree = subprocess.run(
            ["git", "write-tree"],
            cwd=str(repo_root), env=env, capture_output=True, text=True, check=False,
        )
        if tree.returncode != 0:
            return "", f"写入 tree 失败: {(tree.stderr or tree.stdout).strip()}"
        return tree.stdout.strip(), ""


def resolve_worktree_mode(
    params: dict[str, Any],
    ctx: Any,
    base_cwd: Path,
) -> tuple[bool, str]:
    """是否启用 git worktree 隔离：策略判定已归内核（core.workspace），此处仅做委托。"""
    from ...core.workspace import resolve_isolation

    return resolve_isolation(params, ctx, base_cwd)


class GitWorktreeProvider(WorkspaceProvider):
    """git worktree 隔离域的 provider 实现（内核定义的扩展点之一）。"""

    name = "git_worktree"
    label = "Git Worktree 隔离"

    def available(self, repo_dir: Path) -> tuple[bool, str]:
        chk = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(repo_dir), capture_output=True, text=True, check=False,
        )
        if chk.returncode != 0 or not chk.stdout.strip():
            return False, "not_git"
        return True, "git"

    def create(self, repo_dir: Path, params: dict[str, Any] | None = None) -> tuple[WorkspaceHandle | None, str]:
        wt_dir, err, base_commit, base_tree, baseline = _create_git_worktree(repo_dir)
        if wt_dir is None or err:
            return None, err
        return WorkspaceHandle(
            provider=self.name,
            path=wt_dir,
            base_commit=base_commit,
            base_tree=base_tree,
            baseline=baseline,
        ), ""

    def collect_diff(self, handle: WorkspaceHandle) -> dict[str, Any]:
        return _collect_worktree_diff(
            handle.path,
            base_commit=handle.base_commit,
            base_tree=handle.base_tree,
            baseline=handle.baseline,
        )

    def release(self, handle: WorkspaceHandle, *, keep: bool = False) -> None:
        if keep:
            return
        _remove_git_worktree(handle.path.parent, handle.path)


def _create_git_snapshot(repo_root: Path) -> tuple[str, str, str]:
    """把当前工作区（含未提交与未跟踪改动）写成游离快照提交，作为并行基线。

    只读取仓库状态：用临时 index 文件写入 tree 再 commit-tree，
    不移动分支指针、不修改真实 index、不产生可见历史，因此不会污染用户仓库。
    """
    tree_sha, tree_err = git_worktree_tree(repo_root)
    if not tree_sha:
        return "", "", f"生成基线 tree 失败: {tree_err}"
    head = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    parent = head.stdout.strip() if head.returncode == 0 else ""

    cmd = ["git", "commit-tree", tree_sha]
    if parent:
        cmd += ["-p", parent]
    cmd += ["-m", f"wirek snapshot {time.strftime('%Y-%m-%d %H:%M:%S')}"]
    ct = subprocess.run(cmd, cwd=str(repo_root), capture_output=True, text=True, check=False)
    if ct.returncode != 0:
        return "", "", f"生成快照提交失败: {(ct.stderr or ct.stdout).strip()}"
    sha = ct.stdout.strip()
    # 保留引用，避免快照提交被 gc，并便于事后追溯并行基线
    subprocess.run(
        ["git", "update-ref", f"refs/wirek/snapshots/{sha[:12]}", sha],
        cwd=str(repo_root), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    )
    return sha, tree_sha, ""


def _create_git_worktree(repo_dir: Path) -> tuple[Path | None, str, str, str, str]:
    """为当前节点创建独立临时 git worktree。

    基线优先取「当前工作区快照」而非 HEAD：否则主工作区未提交的改动对并行 Agent
    不可见，会基于旧代码产出成果。快照不可用时回退 HEAD 并在返回的 baseline 中标注。
    """
    chk = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"],
        cwd=str(repo_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    if chk.returncode != 0 or not chk.stdout.strip():
        return None, f"git_worktree=true 但 {repo_dir} 不是有效的 Git 仓库", "", "", ""
    repo_root = Path(chk.stdout.strip())

    base_commit, base_tree, snap_err = _create_git_snapshot(repo_root)
    baseline = "snapshot"
    if not base_commit:
        head = subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"],
            cwd=str(repo_root),
            capture_output=True,
            text=True,
            check=False,
        )
        if head.returncode != 0:
            return None, f"无法确定并行基线（快照失败且仓库无提交）: {snap_err}", "", "", ""
        base_commit = head.stdout.strip()
        base_tree = subprocess.run(
            ["git", "rev-parse", f"{base_commit}^{{tree}}"],
            cwd=str(repo_root), capture_output=True, text=True, check=False,
        ).stdout.strip()
        baseline = "head_fallback"

    wt_dir = Path(tempfile.mkdtemp(prefix="wirek_wt_"))
    # git worktree add 需要目标目录不存在或为空；先移除空目录让 git 创建
    shutil.rmtree(wt_dir, ignore_errors=True)
    add = subprocess.run(
        ["git", "worktree", "add", "--detach", str(wt_dir), base_commit],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    if add.returncode != 0:
        return None, f"创建 git worktree 失败: {(add.stderr or add.stdout).strip()}", "", "", ""
    return wt_dir, "", base_commit, base_tree, baseline


def _collect_worktree_diff(
    wt_dir: Path,
    *,
    base_commit: str = "",
    base_tree: str = "",
    baseline: str = "",
) -> dict[str, Any]:
    st = subprocess.run(
        ["git", "status", "--short"],
        cwd=str(wt_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    # 让未跟踪的新文件也进入 diff（-N 只登记路径不写内容；被 .gitignore 忽略的仍不受影响）
    # 否则 Agent 新建文件的内容不会出现在仲裁与报告里，只剩 "?? path" 一行状态。
    subprocess.run(
        ["git", "add", "-N", "."],
        cwd=str(wt_dir),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    df = subprocess.run(
        ["git", "diff", "HEAD"],
        cwd=str(wt_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    diff_text = df.stdout or ""
    if not diff_text:
        # HEAD 不可用或 add -N 失败时回退到工作区 diff
        df = subprocess.run(
            ["git", "diff"],
            cwd=str(wt_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        diff_text = df.stdout or ""
    changed = [ln.strip() for ln in (st.stdout or "").splitlines() if ln.strip()]
    if len(diff_text) > 16000:
        diff_text = diff_text[:16000] + "\n... (diff 已截断)"
    out: dict[str, Any] = {
        "path": str(wt_dir),
        "changed_files": changed,
        "diff": diff_text,
    }
    if base_commit:
        out["base_commit"] = base_commit
        out["baseline"] = baseline or "snapshot"
    if base_tree:
        # 内容寻址的基线指纹：同一工作区状态多次快照会得到不同 base_commit，
        # 但 base_tree 相同，合并前的"基线一致性"校验应以此为准。
        out["base_tree"] = base_tree
    return out


def _remove_git_worktree(repo_dir: Path, wt_dir: Path) -> None:
    subprocess.run(
        ["git", "worktree", "remove", "--force", str(wt_dir)],
        cwd=str(repo_dir),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if wt_dir.exists():
        shutil.rmtree(wt_dir, ignore_errors=True)


def _agent_session_key(harness: str, cli_session_id: str) -> str:
    """内部登记键：`<harness>-<cli_session_id>`，只保留安全字符。"""
    raw = f"{harness}-{cli_session_id}"
    cleaned = "".join(ch if (ch.isalnum() or ch in ("_", "-", ".")) else "-" for ch in raw).strip("-._")
    return cleaned[:120]


def _agent_session_store() -> Any:
    from ...core.session_store import get_session_store

    return get_session_store()


def load_agent_session(project_id: str, harness: str, cli_session_id: str, *, store: Any = None) -> dict[str, Any] | None:
    """读取本地登记的 Agent 会话指针（不含任何消息内容）。"""
    key = _agent_session_key(harness, cli_session_id)
    if not project_id or not key:
        return None
    try:
        record = (store or _agent_session_store()).load(key, project_id)
    except Exception:
        return None
    return record.payload if record is not None else None


def save_agent_session(
    project_id: str,
    harness: str,
    cli_session_id: str,
    payload: dict[str, Any],
    *,
    store: Any = None,
    flow_id: str = "",
    run_id: str = "",
) -> bool:
    """登记/更新 Agent 会话指针：只存元数据，消息仍由外部 CLI 自己保管。"""
    key = _agent_session_key(harness, cli_session_id)
    if not project_id or not key:
        return False
    try:
        from ...core.session_store import SessionRecord

        (store or _agent_session_store()).save(
            SessionRecord(
                session_id=key,
                project_id=project_id,
                payload=dict(payload),
                flow_id=str(flow_id or ""),
                run_id=str(run_id or ""),
            )
        )
        return True
    except Exception:
        return False


class AgentControlRunStep(StepPlugin):
    action = "agent_control.run"
    group = "Agent 控制"
    label = "运行外部 CLI Agent"
    description = "以流式无头模式控制 Claude Code / OpenCode (ACP) / 通用 ACP / Gemini CLI / Codex / 自定义 CLI，统一通过顶部 cap 端口挂载 Skill/MCP/工具包，支持上游 harness.context/goal/todo、续聊、Git Worktree 隔离与预算上限。"
    color = "#7c3aed"
    lane = "agent"
    ports = ["pass", "fail"]
    top_ports = ["cap"]
    params_schema = {
        "type": "object",
        "properties": {
            "harness": {
                "type": "string",
                "title": "Agent 后端类型",
                "default": "claude",
                "enum": _SUPPORTED_AGENTS,
            },
            "flow_id": {
                "type": "string",
                "title": "内部 Agent Flow ID（harness=flow 时必填）",
                "default": "",
            },
            "prompt": {
                "type": "string",
                "title": "任务 Prompt（支持 {{var}}）",
            },
            "resume_session_id": {
                "type": "string",
                "title": "续聊会话 ID（如 {{step1.session_id}}，留空新建会话）",
                "default": "",
            },
            "strict_resume": {
                "type": "boolean",
                "title": "续聊时校验会话是否在本地登记（对不上则失败）",
                "default": False,
            },
            "context": {
                "title": "上游上下文变量（harness.context，可选）",
                "default": None,
            },
            "system_prompt": {
                "type": "string",
                "title": "附加角色/系统说明（可选）",
                "default": "",
            },
            "model": {
                "type": "string",
                "title": "指定模型（可选，留空沿用 CLI 默认）",
                "default": "",
            },
            "cwd": {
                "type": "string",
                "title": "工作目录（留空默认项目根目录）",
                "default": "",
            },
            "git_worktree": {
                "type": ["string", "boolean"],
                "title": "Git Worktree 隔离（auto 自动判断 / always 强制 / never 关闭）",
                "description": (
                    "auto：目录是 Git 仓库且当前跑在并行分支（或流程含并行扇出）时自动隔离，"
                    "串行执行时不做额外动作；always/never 强制开启或关闭；true/false 等价于 always/never"
                ),
                "enum": ["auto", "always", "never"],
                "default": "auto",
            },
            "keep_worktree": {
                "type": "boolean",
                "title": "运行后保留临时 Worktree 目录供人工检查",
                "default": False,
            },
            "output_format": {
                "type": "string",
                "title": "输出解析模式",
                "default": "text",
                "enum": ["text", "json"],
            },
            "permission_mode": {
                "type": "string",
                "title": "权限模式（仅支持的 CLI 生效）",
                "default": "",
                "enum": _PERMISSION_MODES,
            },
            "inject_mcp": {
                "type": "boolean",
                "title": "注入 wirek MCP（claude/custom 走原生配置，gemini/codex 自动降级为提示词注入）",
                "default": False,
            },
            "command": {
                "type": "string",
                "title": "自定义命令模板（harness=custom 必填，支持 {prompt}/{cwd}/{model}/{session_id}）",
                "default": "",
            },
            "extra_args": {
                "type": "array",
                "title": "附加命令行参数",
                "items": {"type": "string"},
                "default": [],
            },
            "timeout_s": {
                "type": "integer",
                "title": "超时时间（秒）",
                "default": 300,
            },
            "max_budget_tokens": {
                "type": "integer",
                "title": "Flow 累计 Token 预算上限（0 表示不限）",
                "default": 0,
            },
            "max_runs_per_flow": {
                "type": "integer",
                "title": "Flow 累计 Agent 调用次数上限（0 表示不限）",
                "default": 0,
            },
            "env": {
                "type": "object",
                "title": "附加环境变量（可选）",
                "default": {},
            },
            # ── 高级硬边界控制（默认折叠，Claude Code 原生参数） ──
            "allowed_tools": {
                "type": "array",
                "title": "工具白名单 (--allowedTools)",
                "items": {"type": "string"},
                "x_advanced": True,
                "default": [],
            },
            "disallowed_tools": {
                "type": "array",
                "title": "工具黑名单 (--disallowedTools)",
                "items": {"type": "string"},
                "x_advanced": True,
                "default": [],
            },
            "effort": {
                "type": "string",
                "title": "推理力度 (--effort)",
                "enum": ["", "low", "medium", "high"],
                "x_advanced": True,
                "default": "",
            },
            "fallback_model": {
                "type": "string",
                "title": "降级模型 (--fallback-model)",
                "x_advanced": True,
                "default": "",
            },
            "json_schema": {
                "type": "object",
                "title": "结构化输出 Schema (--json-schema)",
                "x_advanced": True,
                "default": {},
            },
            "add_dirs": {
                "type": "array",
                "title": "附加访问目录 (--add-dir)",
                "items": {"type": "string"},
                "x_advanced": True,
                "default": [],
            },
            "strict_mcp": {
                "type": "boolean",
                "title": "仅使用注入的 MCP (--strict-mcp-config)",
                "x_advanced": True,
                "default": False,
            },
        },
        "required": ["prompt"],
    }

    def _run_subprocess(
        self,
        *,
        ctx: Any,
        harness: str,
        spec: Any,
        cwd_path: Path,
        proc_env: dict[str, str],
        timeout_s: int,
        t0: float,
    ) -> tuple[int, str, str, StreamEventAccumulator, bool, bool]:
        acc = StreamEventAccumulator(harness)
        stdout_lines: list[str] = []
        stderr_chunks: list[bytes] = []
        cancel_tok = getattr(ctx, "cancel_token", None)
        on_progress = getattr(ctx, "on_progress", None)
        cancelled = False
        timed_out = False

        popen_kwargs: dict[str, Any] = {
            "cwd": str(cwd_path),
            "env": proc_env,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "stdin": subprocess.PIPE if spec.stdin_text is not None else subprocess.DEVNULL,
        }
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True
        elif hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
            popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

        launch_argv = list(spec.argv)
        if launch_argv and not Path(launch_argv[0]).is_file():
            resolved_bin = shutil.which(launch_argv[0])
            if resolved_bin:
                # Windows npm .CMD 包装脚本会导致 cmd.exe 解析 < > | & 特殊字符；若直指原生 .exe 则直接绕过
                if os.name == "nt" and resolved_bin.lower().endswith((".cmd", ".bat")):
                    try:
                        cmd_txt = Path(resolved_bin).read_text(encoding="utf-8", errors="ignore")
                        dp0 = str(Path(resolved_bin).parent)
                        import re as _re
                        m_exe = _re.search(r'"%dp0%[\\/]([^"]+\.exe)"\s+%\*', cmd_txt, _re.IGNORECASE)
                        if m_exe:
                            cand_exe = Path(dp0) / m_exe.group(1)
                            if cand_exe.is_file():
                                resolved_bin = str(cand_exe)
                    except Exception:
                        pass
                launch_argv[0] = resolved_bin
        proc = subprocess.Popen(launch_argv, **popen_kwargs)

        def _drain_stdout() -> None:
            if proc.stdout is None:
                return
            try:
                for raw_line in iter(proc.stdout.readline, b""):
                    if not raw_line:
                        break
                    line_s = raw_line.decode("utf-8", errors="replace")
                    stdout_lines.append(line_s)
                    emitted = acc.feed_line(line_s)
                    if emitted and callable(on_progress):
                        for ev in emitted:
                            try:
                                on_progress({"phase": "stream", "harness": harness, **ev})
                            except Exception:
                                pass
            finally:
                try:
                    proc.stdout.close()
                except Exception:
                    pass

        def _drain_stderr() -> None:
            if proc.stderr is None:
                return
            try:
                for chunk in iter(lambda: proc.stderr.read(4096), b""):
                    if not chunk:
                        break
                    stderr_chunks.append(chunk)
            finally:
                try:
                    proc.stderr.close()
                except Exception:
                    pass

        t_out = threading.Thread(target=_drain_stdout, daemon=True)
        t_err = threading.Thread(target=_drain_stderr, daemon=True)
        t_out.start()
        t_err.start()

        if spec.stdin_text is not None and proc.stdin is not None:
            try:
                proc.stdin.write(spec.stdin_text.encode("utf-8"))
                proc.stdin.flush()
            except BrokenPipeError:
                pass
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass

        deadline = t0 + timeout_s
        while proc.poll() is None:
            if cancel_tok is not None and getattr(cancel_tok, "cancelled", False):
                cancelled = True
                _kill_process_tree(proc)
                break
            if time.monotonic() >= deadline:
                timed_out = True
                _kill_process_tree(proc)
                break
            time.sleep(0.12)

        t_out.join(timeout=3.0)
        t_err.join(timeout=3.0)

        stdout_text = "".join(stdout_lines)
        stderr_text = b"".join(stderr_chunks).decode("utf-8", errors="replace")
        exit_code = int(proc.returncode or 0)
        return exit_code, stdout_text, stderr_text, acc, cancelled, timed_out

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        t0 = time.monotonic()
        vars_map = getattr(ctx, "vars", None)
        vmap = vars_map if isinstance(vars_map, dict) else {}

        env_default_harness = str(vmap.get("agent_control_default_harness") or "").strip().lower()
        harness = str(params.get("harness") or env_default_harness or "claude").strip().lower()
        prompt = str(params.get("prompt") or "")
        if not prompt.strip():
            return StepResult(ok=False, error="prompt 不能为空", next_port="fail")

        # 会话指针登记与续聊校验：wirek 只存元数据，消息仍由外部 CLI 保管
        _reg_resume = str(params.get("resume_session_id") or "").strip()
        _reg_project = str((vars_map or {}).get("project_id") or "")
        known_session = load_agent_session(_reg_project, harness, _reg_resume) if _reg_resume else None
        if _reg_resume and bool(params.get("strict_resume", False)) and known_session is None:
            return StepResult(
                ok=False,
                error=f"续聊会话未在本地登记: {_reg_resume}（外部 CLI 可能已清理该会话）",
                next_port="fail",
            )

        def _register_agent_session(cli_sid: str, usage_obj: Any, wt_info: dict[str, Any] | None) -> dict[str, Any] | None:
            """登记会话指针，返回可放进 meta 的摘要。"""
            sid = str(cli_sid or "").strip()
            if not sid or not _reg_project:
                return None
            prev = known_session if (known_session and _reg_resume) else None
            prev_usage = prev.get("usage") if isinstance((prev or {}).get("usage"), dict) else {}
            turns = int((prev or {}).get("turns") or 0) + 1
            tokens = int(prev_usage.get("tokens") or 0) + extract_total_tokens(usage_obj)
            saved = save_agent_session(
                _reg_project,
                harness,
                sid,
                {
                    "cli_session_id": sid,
                    "harness": harness,
                    "first_prompt": str((prev or {}).get("first_prompt") or prompt)[:500],
                    "turns": turns,
                    "usage": {"tokens": tokens},
                    "worktree_base_tree": str(
                        (wt_info or {}).get("base_tree") or (prev or {}).get("worktree_base_tree") or ""
                    ),
                    "last_run_id": str(getattr(ctx, "run_id", "") or ""),
                    "last_flow_id": str((vars_map or {}).get("flow_id") or ""),
                },
                flow_id=str((vars_map or {}).get("flow_id") or ""),
                run_id=str(getattr(ctx, "run_id", "") or ""),
            )
            if not saved:
                return None
            return {"turns": turns, "tokens": tokens, "resumed": bool(prev)}

        # Flow 级累计预算熔断检查（防死循环烧干额度）
        usage_ledger: dict[str, int] = {}
        if isinstance(vars_map, dict):
            existing = vars_map.get("_agent_control_usage")
            if isinstance(existing, dict):
                usage_ledger = existing
            else:
                usage_ledger = {"runs": 0, "tokens": 0}
                vars_map["_agent_control_usage"] = usage_ledger

        def _pick_int(param_key: str, env_key: str, fallback: int) -> int:
            raw = params.get(param_key)
            if raw is not None and raw != "" and int(raw or 0) > 0:
                return max(0, int(raw))
            ev = vmap.get(env_key)
            if ev is not None and ev != "":
                try:
                    return max(0, int(ev))
                except (TypeError, ValueError):
                    pass
            return fallback

        max_runs = _pick_int("max_runs_per_flow", "agent_control_max_runs_per_flow", 0)
        max_tokens = _pick_int("max_budget_tokens", "agent_control_max_budget_tokens", 0)
        if max_runs > 0 and usage_ledger.get("runs", 0) >= max_runs:
            return StepResult(
                ok=False,
                error=f"已触发 Flow 级 Agent 调用次数上限（{usage_ledger['runs']}/{max_runs}）",
                next_port="fail",
                actual={"budget_exceeded": True, "runs": usage_ledger["runs"], "max_runs": max_runs},
            )
        if max_tokens > 0 and usage_ledger.get("tokens", 0) >= max_tokens:
            return StepResult(
                ok=False,
                error=f"已触发 Flow 级 Token 预算上限（{usage_ledger['tokens']}/{max_tokens}）",
                next_port="fail",
                actual={"budget_exceeded": True, "tokens": usage_ledger["tokens"], "max_tokens": max_tokens},
            )

        resume_session_id = str(params.get("resume_session_id") or "").strip()
        context_obj = params.get("context") if isinstance(params.get("context"), dict) else {}
        root_dir = _resolve_root_dir(ctx)
        project_id = str((vars_map or {}).get("project_id") or "")
        reg = getattr(ctx, "registry", None) or get_default_registry(auto_discover=True, root_dir=root_dir)

        inject_mcp = bool(params.get("inject_mcp", False))
        mcp_injection_mode = "none"

        # 扫描顶部 cap 端口挂载的 Skill / MCP / Kit / 工具包子流程
        owner_nid = str(getattr(ctx, "current_node_id", "") or "").strip()
        graph = getattr(ctx, "graph", None)
        cap_bundle = _collect_cap_attachments(owner_nid, graph, root_dir, reg, project_id=project_id)
        cap_mcp_servers: dict[str, dict[str, Any]] = cap_bundle["mcp_servers"]

        system_parts: list[str] = []
        # 读取上游 harness.context 输出的 system blocks 与近期对话摘要
        hctx_blocks = _extract_harness_context_blocks(context_obj, include_messages=not bool(resume_session_id))
        if hctx_blocks:
            system_parts.extend(hctx_blocks)
        # 注入共享目标（harness.goal）与可认领任务板（harness.todo）
        try:
            from ..harness.coordination import format_goal_markdown, format_todo_markdown
            goal_md = format_goal_markdown(vmap.get("_harness_goal"))
            todo_md = format_todo_markdown(vmap.get("_harness_todo"))
            if goal_md:
                system_parts.append(goal_md)
            if todo_md:
                system_parts.append(todo_md)
        except Exception:
            pass
        # 注入顶部 cap 端口编译出的 Skills / MCP / 工具提示
        if cap_bundle["system_blocks"]:
            system_parts.extend(cap_bundle["system_blocks"])
        if inject_mcp and harness not in ("claude", "custom"):
            system_parts.append(_build_prompt_mcp_fallback(root_dir, project_id))
            mcp_injection_mode = "prompt_fallback"
        raw_sys = str(params.get("system_prompt") or "").strip()
        if raw_sys:
            system_parts.append(raw_sys)
        system_prompt = "\n\n---\n\n".join(p for p in system_parts if p)

        cap_summary = (
            {
                "skills": cap_bundle["skills"],
                "tools": cap_bundle["tools"],
                "kits": cap_bundle["kits"],
                "mcp_servers": list(cap_mcp_servers.keys()),
            }
            if (cap_bundle["skills"] or cap_bundle["tools"] or cap_bundle["kits"] or cap_mcp_servers)
            else None
        )

        model = str(params.get("model") or vmap.get("agent_control_default_model") or "").strip()
        output_format = str(params.get("output_format") or "text").strip().lower()
        permission_mode = str(params.get("permission_mode") or vmap.get("agent_control_permission_mode") or "").strip()
        effort_val = str(params.get("effort") or vmap.get("agent_control_effort") or "").strip()
        command = str(params.get("command") or "").strip()
        extra_args = params.get("extra_args") if isinstance(params.get("extra_args"), list) else []
        timeout_s = max(1, _pick_int("timeout_s", "agent_control_timeout_s", 300))
        env_defaults = vmap.get("agent_control_env") if isinstance(vmap.get("agent_control_env"), dict) else {}
        node_env = params.get("env") if isinstance(params.get("env"), dict) else {}
        extra_env: dict[str, Any] = {**env_defaults, **node_env}
        cli_paths = vmap.get("agent_control_cli_paths") if isinstance(vmap.get("agent_control_cli_paths"), dict) else {}
        cli_override = str(cli_paths.get(harness) or "").strip()
        if cli_override and not command and harness in ("opencode", "acp"):
            if os.name == "nt" and cli_override.startswith("/"):
                command = f"wsl {cli_override} acp" if harness == "opencode" else f"wsl {cli_override}"
            elif harness == "opencode":
                command = f'"{cli_override}" acp' if " " in cli_override else f"{cli_override} acp"
            else:
                command = cli_override
        keep_worktree = bool(params.get("keep_worktree", False))

        base_cwd = _resolve_cwd(str(params.get("cwd") or ""), ctx)
        use_worktree, worktree_mode = resolve_worktree_mode(params, ctx, base_cwd)
        if isinstance(getattr(ctx, "vars", None), dict) and ctx.vars.get("_workspace_isolation_active"):
            # 内核已为该节点开启隔离域，插件不再重复创建，避免嵌套两层工作区
            use_worktree, worktree_mode = False, "kernel"
        if not base_cwd.is_dir():
            return StepResult(ok=False, error=f"工作目录不存在: {base_cwd}", next_port="fail")

        wt_dir: Path | None = None
        wt_base_commit = ""
        wt_baseline = ""
        wt_base_tree = ""
        run_cwd = base_cwd
        if use_worktree:
            wt_dir, wt_err, wt_base_commit, wt_base_tree, wt_baseline = _create_git_worktree(base_cwd)
            if wt_err or wt_dir is None:
                return StepResult(ok=False, error=wt_err, next_port="fail")
            run_cwd = wt_dir

        temp_mcp_file: Path | None = None
        try:
            if harness == "flow":
                flow_id = str(params.get("flow_id") or "").strip()
                if not flow_id:
                    return StepResult(ok=False, error="harness=flow 时必须指定 flow_id", next_port="fail")
                from ..harness.flow_runner import run_flow_by_id

                fres = run_flow_by_id(
                    flow_id,
                    ctx=ctx,
                    root_dir=root_dir,
                    project_id=project_id,
                    extra_vars={
                        "prompt": prompt,
                        "system_prompt": system_prompt,
                        "skills": direct_skills,
                        "mcp_tools": [str(x) for x in (params.get("mcp_tools") or [])],
                        "_workspace_root": str(run_cwd),
                    },
                )
                duration_ms = int((time.monotonic() - t0) * 1000)
                wt_info = _collect_worktree_diff(wt_dir, base_commit=wt_base_commit, base_tree=wt_base_tree, baseline=wt_baseline) if use_worktree and wt_dir is not None else None
                agent_act = fres.get("last_agent_actual") or fres.get("last_actual") or {}
                usage_obj = agent_act.get("usage") if isinstance(agent_act.get("usage"), dict) else {}
                if isinstance(usage_ledger, dict):
                    usage_ledger["runs"] = usage_ledger.get("runs", 0) + 1
                    usage_ledger["tokens"] = usage_ledger.get("tokens", 0) + extract_total_tokens(usage_obj)
                out_payload: dict[str, Any] = {
                    "harness": f"flow:{flow_id}",
                    "flow_id": flow_id,
                    "text": str(agent_act.get("text") or ""),
                    "thinking": agent_act.get("thinking") if isinstance(agent_act.get("thinking"), list) else [],
                    "actions": agent_act.get("actions") if isinstance(agent_act.get("actions"), list) else [],
                    "trace": agent_act.get("trace") if isinstance(agent_act.get("trace"), list) else [],
                    "data": agent_act.get("data"),
                    "usage": usage_obj,
                    "duration_ms": duration_ms,
                    "cwd": str(run_cwd),
                    "context": agent_act.get("context"),
                }
                if wt_info is not None:
                    out_payload["worktree"] = wt_info
                if fres.get("ok"):
                    return StepResult(ok=True, duration_ms=duration_ms, next_port="pass", actual=out_payload, output_var=out_payload)
                return StepResult(
                    ok=False,
                    duration_ms=duration_ms,
                    next_port="fail",
                    error=str(fres.get("error") or f"内部 Agent Flow 执行失败: {flow_id}"),
                    actual=out_payload,
                    output_var=out_payload,
                )

            if harness in ("opencode", "acp"):
                try:
                    acp_argv, via_wsl = resolve_acp_argv(harness, command=command)
                except (FileNotFoundError, ValueError) as exc:
                    return StepResult(ok=False, error=str(exc), next_port="fail")
                proc_env = dict(os.environ)
                for k, v in extra_env.items():
                    proc_env[str(k)] = str(v)
                acp_mcp_servers: list[dict[str, Any]] = []
                if inject_mcp and not via_wsl:
                    # 原生 ACP 进程支持直接透传 stdio MCP Server 配置
                    acp_mcp_servers.append({
                        "name": "wirek",
                        "command": sys.executable if "sys" in globals() else __import__("sys").executable,
                        "args": ["-m", "wirek.adapters.mcp_server"],
                        "env": [
                            {"name": "WIREK_ROOT", "value": str(root_dir)},
                            *([{"name": "WIREK_PROJECT_ID", "value": str(project_id)}] if project_id else []),
                        ],
                    })
                    mcp_injection_mode = "acp_native"
                if cap_mcp_servers and not via_wsl:
                    for sname, scfg in cap_mcp_servers.items():
                        if scfg.get("command"):
                            acp_mcp_servers.append({
                                "name": sname,
                                "command": scfg["command"],
                                "args": list(scfg.get("args") or []),
                                "env": [{"name": k, "value": v} for k, v in (scfg.get("env") or {}).items()],
                            })
                            mcp_injection_mode = "acp_native"
                acp_res = run_acp_agent(
                    argv=acp_argv,
                    prompt=prompt,
                    cwd=str(run_cwd),
                    via_wsl=via_wsl,
                    system_prompt=system_prompt,
                    model=model,
                    resume_session_id=resume_session_id,
                    permission_mode=permission_mode,
                    mcp_servers=acp_mcp_servers,
                    env=proc_env,
                    timeout_s=timeout_s,
                    cancel_token=getattr(ctx, "cancel_token", None),
                    on_progress=getattr(ctx, "on_progress", None),
                )
                wt_info = _collect_worktree_diff(wt_dir, base_commit=wt_base_commit, base_tree=wt_base_tree, baseline=wt_baseline) if use_worktree and wt_dir is not None else None
                if isinstance(usage_ledger, dict):
                    usage_ledger["runs"] = usage_ledger.get("runs", 0) + 1
                    usage_ledger["tokens"] = usage_ledger.get("tokens", 0) + extract_total_tokens(acp_res.usage)
                parsed_data = extract_json_payload(acp_res.text) if output_format == "json" else None
                out_payload = {
                    "harness": harness,
                    "protocol": "acp",
                    "exit_code": acp_res.exit_code,
                    "text": acp_res.text,
                    "data": parsed_data,
                    "thinking": acp_res.thinking,
                    "actions": acp_res.actions,
                    "trace": acp_res.trace,
                    "session_id": acp_res.session_id,
                    "stop_reason": acp_res.stop_reason,
                    "usage": acp_res.usage,
                    "agent_info": acp_res.agent_info,
                    "via_wsl": via_wsl,
                    "mcp_injection_mode": mcp_injection_mode,
                    "duration_ms": acp_res.duration_ms,
                    "cwd": str(run_cwd),
                }
                if wt_info is not None:
                    out_payload["worktree"] = wt_info
                acp_meta: dict[str, Any] = {"harness": harness, "mcp_injection_mode": mcp_injection_mode}
                if cap_summary:
                    acp_meta["cap_summary"] = cap_summary
                acp_meta["worktree_mode"] = worktree_mode
                sess_info = _register_agent_session(str(acp_res.session_id or ""), acp_res.usage, wt_info)
                if sess_info:
                    acp_meta["session_registry"] = sess_info
                if acp_res.ok:
                    return StepResult(
                        ok=True,
                        duration_ms=acp_res.duration_ms,
                        next_port="pass",
                        actual=out_payload,
                        output_var=out_payload,
                        metrics={"duration_ms": acp_res.duration_ms, "total_tokens": extract_total_tokens(acp_res.usage)},
                        meta=acp_meta,
                    )
                return StepResult(
                    ok=False,
                    duration_ms=acp_res.duration_ms,
                    next_port="fail",
                    error=acp_res.error or "ACP Agent 执行失败",
                    actual=out_payload,
                    output_var=out_payload,
                    metrics={"duration_ms": acp_res.duration_ms},
                    meta=acp_meta,
                )

            mcp_config_path = ""
            if (inject_mcp or cap_mcp_servers) and harness in ("claude", "custom"):
                cfg: dict[str, Any] = {"mcpServers": {}}
                if inject_mcp:
                    cfg = build_wirek_mcp_config(root_dir=root_dir, project_id=project_id)
                if cap_mcp_servers:
                    cfg.setdefault("mcpServers", {}).update(cap_mcp_servers)
                fd, tmp_name = tempfile.mkstemp(prefix="wirek_mcp_", suffix=".json")
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(cfg, f, ensure_ascii=False, indent=2)
                temp_mcp_file = Path(tmp_name)
                mcp_config_path = str(temp_mcp_file)
                mcp_injection_mode = "native_config"

            spec = build_agent_spec(
                harness,
                prompt=prompt,
                system_prompt=system_prompt,
                model=model,
                cwd=str(run_cwd),
                output_format=output_format,
                permission_mode=permission_mode,
                extra_args=extra_args,
                command=command,
                mcp_config_path=mcp_config_path,
                resume_session_id=resume_session_id,
                allowed_tools=params.get("allowed_tools") if isinstance(params.get("allowed_tools"), list) else None,
                disallowed_tools=params.get("disallowed_tools") if isinstance(params.get("disallowed_tools"), list) else None,
                effort=effort_val,
                fallback_model=str(params.get("fallback_model") or "").strip(),
                json_schema=params.get("json_schema") or None,
                add_dirs=params.get("add_dirs") if isinstance(params.get("add_dirs"), list) else None,
                strict_mcp=bool(params.get("strict_mcp", False)),
            )

            if cli_override and harness not in ("custom", "flow") and spec.argv:
                spec.binary = cli_override
                spec.argv[0] = cli_override

            if not spec.binary or (not Path(spec.binary).is_file() and shutil.which(spec.binary) is None):
                return StepResult(
                    ok=False,
                    error=f"未找到 CLI 可执行文件: {spec.binary}（请确认已安装并加入 PATH）",
                    next_port="fail",
                )

            proc_env = dict(os.environ)
            for k, v in extra_env.items():
                proc_env[str(k)] = str(v)

            fallback_used = False
            exit_code, stdout_text, stderr_text, acc, cancelled, timed_out = self._run_subprocess(
                ctx=ctx,
                harness=harness,
                spec=spec,
                cwd_path=run_cwd,
                proc_env=proc_env,
                timeout_s=timeout_s,
                t0=t0,
            )

            # 旧版 CLI 不支持 stream-json 时自动降级到纯文本重试一次
            if (
                not cancelled
                and not timed_out
                and exit_code != 0
                and spec.streaming
                and harness in ("claude", "gemini", "antigravity")
                and is_stream_flag_unsupported(stderr_text, stdout_text)
            ):
                fallback_used = True
                fb_spec = build_agent_spec(
                    harness,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    model=model,
                    cwd=str(run_cwd),
                    output_format=output_format,
                    permission_mode=permission_mode,
                    extra_args=extra_args,
                    command=command,
                    mcp_config_path=mcp_config_path,
                    resume_session_id=resume_session_id,
                    plain_fallback=True,
                )
                exit_code, stdout_text, stderr_text, acc, cancelled, timed_out = self._run_subprocess(
                    ctx=ctx,
                    harness=harness,
                    spec=fb_spec,
                    cwd_path=run_cwd,
                    proc_env=proc_env,
                    timeout_s=timeout_s,
                    t0=t0,
                )

            duration_ms = int((time.monotonic() - t0) * 1000)

            if cancelled:
                return StepResult(
                    ok=False,
                    error="用户已取消 Agent 运行",
                    next_port="fail",
                    actual={"harness": harness, "cancelled": True, "duration_ms": duration_ms},
                    metrics={"duration_ms": duration_ms},
                )
            if timed_out:
                return StepResult(
                    ok=False,
                    error=f"Agent 执行超时（>{timeout_s}s）",
                    next_port="fail",
                    actual={
                        "harness": harness,
                        "timed_out": True,
                        "duration_ms": duration_ms,
                        "stderr": stderr_text[-2000:],
                    },
                    metrics={"duration_ms": duration_ms},
                )

            parsed = acc.finalize(stdout_text, output_format=output_format)
            used_tokens = extract_total_tokens(parsed.get("usage"))
            usage_ledger["runs"] = usage_ledger.get("runs", 0) + 1
            usage_ledger["tokens"] = usage_ledger.get("tokens", 0) + used_tokens

            worktree_info: dict[str, Any] | None = None
            if wt_dir is not None:
                worktree_info = _collect_worktree_diff(wt_dir, base_commit=wt_base_commit, base_tree=wt_base_tree, baseline=wt_baseline)

            payload: dict[str, Any] = {
                "harness": harness,
                "exit_code": exit_code,
                "text": parsed["text"],
                "data": parsed["data"],
                "thinking": parsed["thinking"],
                "actions": parsed["actions"],
                "trace": parsed["trace"],
                "session_id": parsed["session_id"],
                "usage": parsed["usage"],
                "duration_ms": duration_ms,
            }
            if worktree_info is not None:
                payload["worktree"] = worktree_info

            attachments: list[Attachment] = []
            if stderr_text.strip() or len(stdout_text) > 8000:
                log_body = (
                    f"=== AGENT: {harness} | EXIT: {exit_code} | {duration_ms}ms ===\n"
                    f"--- STDOUT ---\n{stdout_text}\n"
                    f"--- STDERR ---\n{stderr_text}\n"
                )
                attachments.append(
                    Attachment(
                        name=f"agent-{harness}.log",
                        content_type="text/plain",
                        content=log_body.encode("utf-8", errors="replace"),
                    )
                )

            metrics = {
                "duration_ms": duration_ms,
                "exit_code": exit_code,
                "actions": len(parsed["actions"]),
                "thinking_blocks": len(parsed["thinking"]),
                "flow_runs": usage_ledger["runs"],
                "flow_tokens": usage_ledger["tokens"],
            }
            meta = {
                "harness": harness,
                "session_id": parsed["session_id"],
                "mcp_injection_mode": mcp_injection_mode,
                "plain_fallback": fallback_used,
            }
            if cap_summary:
                meta["cap_summary"] = cap_summary
            meta["worktree_mode"] = worktree_mode
            sess_info = _register_agent_session(str(parsed["session_id"] or ""), parsed.get("usage"), worktree_info)
            if sess_info:
                meta["session_registry"] = sess_info

            if exit_code != 0:
                return StepResult(
                    ok=False,
                    error=diagnose_cli_error(harness, exit_code, stderr_text, stdout_text),
                    next_port="fail",
                    actual=payload,
                    output_var=payload,
                    metrics=metrics,
                    meta=meta,
                    attachments=attachments,
                )

            if output_format == "json" and parsed["data"] is None:
                return StepResult(
                    ok=False,
                    error="output_format=json 但未从 Agent 输出中解析到合法 JSON",
                    next_port="fail",
                    actual=payload,
                    output_var=payload,
                    metrics=metrics,
                    meta=meta,
                    attachments=attachments,
                )

            return StepResult(
                ok=True,
                next_port="pass",
                actual=payload,
                output_var=payload,
                metrics=metrics,
                meta=meta,
                attachments=attachments,
            )
        except Exception as exc:
            return StepResult(ok=False, error=f"启动 Agent 失败: {exc}", next_port="fail")
        finally:
            if temp_mcp_file is not None:
                temp_mcp_file.unlink(missing_ok=True)
            if wt_dir is not None and not keep_worktree:
                _remove_git_worktree(base_cwd, wt_dir)


def register(registry: PluginRegistry) -> None:
    registry.register_step(AgentControlRunStep())
    # 把 git worktree 注册为内核隔离域的 provider，供任意插件按名取用
    register_workspace_provider(GitWorktreeProvider())


__all__ = [
    "AgentControlRunStep",
    "GitWorktreeProvider",
    "PACK_META",
    "register",
    "resolve_worktree_mode",
]
