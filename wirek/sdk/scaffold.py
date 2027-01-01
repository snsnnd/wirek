# -*- coding: utf-8 -*-
"""
插件包脚手架生成器与契约合规校验器

支持 CLI 命令：
  - wirek plugin new <pack_id> [--title ...] [--lang python|polyglot] [--dir ...]
  - wirek plugin check <pack_dir>
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any

from ..core.contracts import StepPlugin
from ..core.registry import PluginRegistry
from .charts import CHART_SCHEMA_VERSION, validate_chart

_PACK_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
_LLM_TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,63}$")
_ACTION_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_]+$")

PLUGIN_NAMING_GUIDELINES = [
    "MCP 工具名：必须匹配 ^[A-Za-z0-9_-]{1,64}$（仅字母/数字/下划线/连字符，建议 <pack>_<verb>，禁止点号/空格/中文），否则 DeepSeek/OpenAI 等模型会拒绝该工具定义。",
    "工具/节点 action：统一使用小写 <pack>.<verb>（如 my_pack.read_file）；作为 Agent 工具暴露给模型时会自动规范化为下划线形式（my_pack_read_file），请避免多个 action 规范化后重名。",
    "Skills：放在 skills/<skill-name>/SKILL.md，frontmatter 必须包含 name 与 description；name 建议使用小写字母/数字/连字符（如 my-pack-usage）。",
    "节点参数 Schema：每个字段必须提供清晰中文 title，必填字段写入 required，枚举字段提供 enum。",
]


def create_plugin_scaffold(
    pack_id: str,
    target_parent: Path,
    *,
    title: str = "",
    lang: str = "python",
) -> Path:
    """在 target_parent/<pack_id> 下生成标准插件包骨架。"""
    pid = str(pack_id or "").strip().lower()
    if not _PACK_ID_RE.match(pid):
        raise ValueError(f"非法插件 ID '{pack_id}'（需为小写字母开头，仅含小写字母/数字/下划线，长度 2~40）")

    pack_dir = target_parent / pid
    if pack_dir.exists():
        raise FileExistsError(f"目标插件目录已存在: {pack_dir}")

    display_title = title.strip() or f"{pid.upper()} 插件包"
    pack_dir.mkdir(parents=True, exist_ok=False)

    manifest = {
        "id": pid,
        "title": display_title,
        "version": "0.1.0",
        "sdk_version": CHART_SCHEMA_VERSION,
        "language": lang,
        "prefixes": [f"{pid}."],
        "ui_extensions": [],
    }
    (pack_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    if lang == "polyglot":
        init_code = f'''# -*- coding: utf-8 -*-
"""{display_title}（跨语言外部插件示例 — stdio JSON 协议）"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from wirek.core.registry import PluginRegistry
from wirek.sdk import SubprocessStepPlugin

PLUGIN_PACK = {{
    "id": "{pid}",
    "title": "{display_title}",
    "description": "通过 stdio JSON 协议桥接任意语言可执行程序（C++/Rust/Go/Node.js 等）",
    "prefixes": ["{pid}."],
}}

_WORKER = str(Path(__file__).resolve().parent / "worker.py")


class {pid.title().replace("_", "")}ExternalStep(SubprocessStepPlugin):
    action = "{pid}.sample_wave"
    group = "{display_title}"
    label = "外部进程波形采集"
    description = "调用外部可执行程序并返回标准波形数据"
    color = "#0891b2"
    ports = ["out"]
    command = [sys.executable, _WORKER]  # 可替换为任意编译好的 C++/Rust/Go 可执行文件
    params_schema = {{
        "type": "object",
        "properties": {{
            "points": {{"type": "integer", "title": "采样点数", "default": 40}},
        }},
    }}


def register(registry: PluginRegistry) -> None:
    registry.catalog.register_pack(PLUGIN_PACK)
    registry.register_step({pid.title().replace("_", "")}ExternalStep())
'''
        worker_code = '''#!/usr/bin/env python3
"""跨语言外部插件 Worker 示例（可替换为任意能读写 stdin/stdout JSON 的语言程序）"""
import json
import math
import sys

req = json.loads(sys.stdin.read() or "{}")
points = int((req.get("params") or {}).get("points") or 40)
ts = [f"{i}ms" for i in range(points)]
ch1 = [round(3.3 + 0.4 * math.sin(i * 0.35), 3) for i in range(points)]

resp = {
    "ok": True,
    "actual": {"points": points, "vpp": round(max(ch1) - min(ch1), 3)},
    "charts": [
        {
            "type": "waveform",
            "title": "外部进程采集波形",
            "labels": ts,
            "unit": "V",
            "series": [{"name": "CH1", "values": ch1}],
        }
    ],
}
print(json.dumps(resp, ensure_ascii=False))
'''
        (pack_dir / "worker.py").write_text(worker_code, encoding="utf-8")
    else:
        cls_name = f"{pid.title().replace('_', '')}SampleStep"
        init_code = f'''# -*- coding: utf-8 -*-
"""{display_title} — 基于 wirek Plugin SDK 生成"""
from __future__ import annotations

import math
from typing import Any

from wirek.core.registry import PluginRegistry
from wirek.sdk import StepPlugin, StepResult, metric, ok, waveform

PLUGIN_PACK = {{
    "id": "{pid}",
    "title": "{display_title}",
    "description": "自定义业务插件包（自动支持参数表单与示波器波形预览）",
    "prefixes": ["{pid}."],
}}


class {cls_name}(StepPlugin):
    action = "{pid}.sample_wave"
    group = "{display_title}"
    label = "采样信号波形"
    description = "示例积木：采集双通道波形并输出标准波形协议"
    color = "#4f46e5"
    ports = ["out"]
    params_schema = {{
        "type": "object",
        "properties": {{
            "points": {{"type": "integer", "title": "采样点数", "default": 48}},
            "limit_max": {{"type": "number", "title": "上限阈值 (V)", "default": 3.85}},
        }},
    }}

    def execute(self, ctx: Any, params: dict[str, Any]) -> StepResult:
        n = max(4, int(params.get("points") or 48))
        lim = float(params.get("limit_max") or 3.85)
        ts = [f"{{i}}ms" for i in range(n)]
        ch1 = [round(3.3 + 0.42 * math.sin(i * 0.38), 3) for i in range(n)]
        ch2 = [round(1.8 + 0.28 * math.cos(i * 0.31), 3) for i in range(n)]
        vpp = round(max(ch1) - min(ch1), 3)

        return ok(
            actual={{"points": n, "vpp": vpp}},
            metrics={{"vpp": vpp, "v_max": max(ch1)}},
            measurements=[metric("v_max", max(ch1), unit="V", limit_max=lim)],
            charts=[
                waveform(
                    "双通道采样波形",
                    {{"V_core": ch1, "V_io": ch2}},
                    x=ts,
                    unit="V",
                    limit_max=lim,
                )
            ],
        )


def register(registry: PluginRegistry) -> None:
    registry.catalog.register_pack(PLUGIN_PACK)
    registry.register_step({cls_name}())
'''

    (pack_dir / "__init__.py").write_text(init_code, encoding="utf-8")
    guideline_md = "\n".join(f"- {line}" for line in PLUGIN_NAMING_GUIDELINES)
    (pack_dir / "README.md").write_text(
        f"# {display_title} (`{pid}`)\n\n"
        f"- 命名空间前缀：`{pid}.`\n"
        f"- 插件校验：`wirek plugin check {pack_dir}`\n"
        f"- 图表协议：返回 `ok(..., charts=[waveform(...)])` 即可在工作台与 HTML 报告自动渲染波形图。\n\n"
        f"## 命名规范（MCP / Skills / Tools）\n\n{guideline_md}\n",
        encoding="utf-8",
    )
    return pack_dir


def check_plugin_pack(pack_dir: Path) -> dict[str, Any]:
    """静态检查插件目录是否满足最小契约（PLUGIN_PACK / register / params_schema / manifest）。"""
    errors: list[str] = []
    warnings: list[str] = []
    discovered_actions: list[str] = []

    if not pack_dir.is_dir():
        return {"ok": False, "errors": [f"目录不存在: {pack_dir}"], "warnings": [], "actions": []}

    init_file = pack_dir / "__init__.py"
    if not init_file.is_file():
        errors.append("缺少 __init__.py 入口文件")
        return {"ok": False, "errors": errors, "warnings": warnings, "actions": []}

    manifest_file = pack_dir / "manifest.json"
    if manifest_file.is_file():
        try:
            mf = json.loads(manifest_file.read_text(encoding="utf-8"))
            if not mf.get("id"):
                errors.append("manifest.json 缺少 id")
        except Exception as exc:
            errors.append(f"manifest.json 解析失败: {exc}")
    else:
        warnings.append("未提供 manifest.json（可选，但推荐用于声明版本与 UI 扩展点）")

    mod_name = f"_wirek_check_{pack_dir.name}"
    spec = importlib.util.spec_from_file_location(
        mod_name, str(init_file), submodule_search_locations=[str(pack_dir)]
    )
    if spec is None or spec.loader is None:
        errors.append("无法加载 __init__.py 模块")
        return {"ok": False, "errors": errors, "warnings": warnings, "actions": []}

    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        for k in list(sys.modules.keys()):
            if k == mod_name or k.startswith(mod_name + "."):
                sys.modules.pop(k, None)
        errors.append(f"导入插件失败: {exc}")
        return {"ok": False, "errors": errors, "warnings": warnings, "actions": []}

    reg_fn = getattr(module, "register", None)
    if not callable(reg_fn):
        errors.append("缺少可调用的 register(registry) 入口函数")
        return {"ok": False, "errors": errors, "warnings": warnings, "actions": []}

    tmp_reg = PluginRegistry()
    try:
        reg_fn(tmp_reg)
    except Exception as exc:
        errors.append(f"执行 register(registry) 异常: {exc}")
        return {"ok": False, "errors": errors, "warnings": warnings, "actions": []}

    if not tmp_reg.catalog.list_packs():
        warnings.append("register() 未注册 PluginPack（建议调用 registry.catalog.register_pack(PLUGIN_PACK)）")

    for act, step in tmp_reg._steps.items():
        discovered_actions.append(act)
        if not isinstance(step, StepPlugin):
            errors.append(f"步骤 {act} 不是 StepPlugin 子类")
            continue
        if "." not in act:
            warnings.append(f"动作名 '{act}' 建议使用 '<domain>.<verb>' 命名空间格式")
        schema = step.params_schema
        if not isinstance(schema, dict) or schema.get("type") != "object":
            errors.append(f"步骤 {act} 的 params_schema 必须是 type='object' 的 JSON Schema")

    # LLM 暴露名称规范检查：MCP 工具名 / action 规范化 / Skills frontmatter
    normalized_actions: dict[str, str] = {}
    for act in discovered_actions:
        if not _ACTION_NAME_RE.match(act):
            warnings.append(
                f"动作名 '{act}' 建议使用小写 <pack>.<verb>（仅小写字母/数字/下划线，如 my_pack.read_file）"
            )
        safe_name = re.sub(r"[^A-Za-z0-9_-]", "_", act)[:64]
        if safe_name in normalized_actions and normalized_actions[safe_name] != act:
            warnings.append(
                f"动作 '{act}' 与 '{normalized_actions[safe_name]}' 规范化为模型工具名后重名 ({safe_name})，请调整命名"
            )
        normalized_actions.setdefault(safe_name, act)

    for tname, meta in sorted(tmp_reg.catalog._mcp_tools.items()):
        if not _LLM_TOOL_NAME_RE.match(str(tname)):
            warnings.append(
                f"MCP 工具名 '{tname}' 不符合模型函数名规范 ^[A-Za-z0-9_-]{{1,64}}$（建议 <pack>_<verb>，不要使用点号/空格/中文）"
            )
        schema = meta.get("inputSchema") if isinstance(meta, dict) else None
        if not isinstance(schema, dict) or schema.get("type") != "object":
            warnings.append(f"MCP 工具 '{tname}' 的 input_schema 建议为 type='object' 的 JSON Schema")

    skills_dir = pack_dir / "skills"
    if skills_dir.is_dir():
        for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
            if not skill_md.is_file():
                continue
            raw = skill_md.read_text(encoding="utf-8-sig", errors="replace")
            sname, sdesc = PluginRegistry._parse_skill_frontmatter(raw)
            if not sname:
                warnings.append(f"Skill 文件缺少 frontmatter name: {skill_md.relative_to(pack_dir)}")
            elif not _SKILL_NAME_RE.match(sname):
                warnings.append(
                    f"Skill 名称 '{sname}' 建议使用小写字母/数字/连字符（如 my-pack-usage）: {skill_md.relative_to(pack_dir)}"
                )
            if not sdesc:
                warnings.append(f"Skill 文件缺少 frontmatter description: {skill_md.relative_to(pack_dir)}")
            if sname and sname != skill_md.parent.name:
                warnings.append(
                    f"Skill 目录名 '{skill_md.parent.name}' 与 frontmatter name '{sname}' 不一致: {skill_md.relative_to(pack_dir)}"
                )

    return {
        "ok": len(errors) == 0,
        "pack_dir": str(pack_dir),
        "packs": [p["id"] for p in tmp_reg.catalog.list_packs()],
        "actions": discovered_actions,
        "errors": errors,
        "warnings": warnings,
        "naming_guidelines": PLUGIN_NAMING_GUIDELINES,
        "chart_validator_ready": callable(validate_chart),
    }
