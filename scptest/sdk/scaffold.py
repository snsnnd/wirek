# -*- coding: utf-8 -*-
"""
插件包脚手架生成器与契约合规校验器

支持 CLI 命令：
  - scptest plugin new <pack_id> [--title ...] [--lang python|polyglot] [--dir ...]
  - scptest plugin check <pack_dir>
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

from scptest.core.registry import PluginRegistry
from scptest.sdk import SubprocessStepPlugin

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
    registry.register_pack(PLUGIN_PACK)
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
"""{display_title} — 基于 TestHub Plugin SDK 生成"""
from __future__ import annotations

import math
from typing import Any

from scptest.core.registry import PluginRegistry
from scptest.sdk import StepPlugin, StepResult, metric, ok, waveform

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
    registry.register_pack(PLUGIN_PACK)
    registry.register_step({cls_name}())
'''

    (pack_dir / "__init__.py").write_text(init_code, encoding="utf-8")
    (pack_dir / "README.md").write_text(
        f"# {display_title} (`{pid}`)\n\n"
        f"- 命名空间前缀：`{pid}.`\n"
        f"- 插件校验：`scptest plugin check {pack_dir}`\n"
        f"- 图表协议：返回 `ok(..., charts=[waveform(...)])` 即可在工作台与 HTML 报告自动渲染波形图。\n",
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

    mod_name = f"_testhub_check_{pack_dir.name}"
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

    if not tmp_reg.list_packs():
        warnings.append("register() 未注册 PluginPack（建议调用 registry.register_pack(PLUGIN_PACK)）")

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

    return {
        "ok": len(errors) == 0,
        "pack_dir": str(pack_dir),
        "packs": [p["id"] for p in tmp_reg.list_packs()],
        "actions": discovered_actions,
        "errors": errors,
        "warnings": warnings,
        "chart_validator_ready": callable(validate_chart),
    }
