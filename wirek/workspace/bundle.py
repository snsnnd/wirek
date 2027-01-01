# -*- coding: utf-8 -*-
"""
Flow Bundle 导入/导出 (.zip) 与外部插件安全安装/卸载器。

Flow Bundle 结构（wirek.flow_bundle.v1）：
  manifest.yaml          # 根流程 ID、依赖清单、使用插件包、所需环境变量名
  env_template.yaml      # 环境变量空模板（仅保留变量名，绝不导出密钥值）
  flows/<id>.yaml        # 根流程与递归引用的 control.call_flow 子流程
  scripts/<rel>          # 引用的项目脚本（.py / .sh / .js / .ps1 / ...）
  datasets/<rel>         # 引用的数据集文件（.csv / .json / .yaml / .xlsx）
  skills/<name>/SKILL.md # 引用的项目级 Skill
"""
from __future__ import annotations

import ast
import io
import json
import re
import shutil
import subprocess
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from . import flow_store
from .projects import (
    find_plan_template_vars,
    list_project_scripts,
    load_env,
    load_project,
    normalize_enabled_plugins,
    plan_used_packs,
    project_dir,
)
from ..core.registry import (
    PluginRegistry,
    get_default_registry,
    load_plugin_dirs,
    reload_default_registry,
    save_plugin_dirs,
)
from ..core.storage import _safe_child

BUNDLE_FORMAT = "wirek.flow_bundle.v1"
MAX_BUNDLE_UNCOMPRESSED_BYTES = 50 * 1024 * 1024  # 50 MB safety limit
WIREK_VERSION = "0.1.0"

_PACK_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)(?:\.(\d+))?")
_REQ_SPEC_RE = re.compile(r"^(>=|<=|>|<|==)?\s*v?(\d+)\.(\d+)(?:\.(\d+))?$")

_RISK_PATTERNS: list[tuple[str, str, re.Pattern[str]]] = [
    ("subprocess", "执行外部进程 / Shell 命令", re.compile(r"\bsubprocess\b|\bos\.system\s*\(|\bos\.popen\s*\(")),
    ("shell_true", "启用 shell=True（潜在命令注入风险）", re.compile(r"shell\s*=\s*True")),
    ("dynamic_exec", "动态执行代码 eval/exec", re.compile(r"\b(eval|exec|__import__)\s*\(")),
    ("network", "发起网络连接 / HTTP 请求", re.compile(r"\b(requests|httpx|urllib|socket|aiohttp)\b")),
    ("destructive_fs", "递归删除文件或目录", re.compile(r"\bshutil\.rmtree\b|\brm\s+-rf\b")),
    ("native_ctypes", "调用底层原生库 ctypes/cffi", re.compile(r"\b(ctypes|cffi)\b")),
]


def _safe_zip_relpath(raw_name: str) -> str:
    """Validate archive member path against zip-slip attacks."""
    norm = str(raw_name or "").replace("\\", "/").lstrip("/")
    if not norm or "\x00" in norm or norm.endswith("/"):
        return ""
    if re.match(r"^[A-Za-z]:", norm):
        raise ValueError(f"压缩包包含非法绝对路径: {raw_name!r}")
    parts = [p for p in norm.split("/") if p]
    if any(p in (".", "..") for p in parts):
        raise ValueError(f"压缩包包含越界路径: {raw_name!r}")
    return "/".join(parts)


def _safe_join_rel(base_dir: Path, rel: str) -> Path:
    """Safely join a validated forward-slash relative path under base_dir."""
    clean = _safe_zip_relpath(rel)
    if not clean:
        raise ValueError(f"非法相对路径: {rel!r}")
    base_resolved = base_dir.resolve()
    target = (base_resolved / clean).resolve()
    try:
        target.relative_to(base_resolved)
    except ValueError as exc:
        raise ValueError(f"路径越界被拒绝: {rel!r}") from exc
    return target


def _safe_extract_zip(zip_source: bytes | Path, dest_dir: Path) -> list[str]:
    """Safely extract zip bytes or file path into dest_dir with size & zip-slip guards."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    stream = io.BytesIO(zip_source) if isinstance(zip_source, (bytes, bytearray)) else open(zip_source, "rb")
    extracted: list[str] = []
    total_size = 0
    try:
        with zipfile.ZipFile(stream, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                rel = _safe_zip_relpath(info.filename)
                if not rel:
                    continue
                total_size += max(0, int(info.file_size))
                if total_size > MAX_BUNDLE_UNCOMPRESSED_BYTES:
                    raise ValueError(f"压缩包解压总大小超过上限 ({MAX_BUNDLE_UNCOMPRESSED_BYTES // (1024 * 1024)} MB)")
                out_path = _safe_join_rel(dest_dir, rel)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, open(out_path, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                extracted.append(rel)
    finally:
        stream.close()
    return extracted


def _parse_ver_tuple(raw: str) -> tuple[int, int, int] | None:
    m = _SEMVER_RE.match(str(raw or "").strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def _check_requires_wirek(spec: str, current: str = WIREK_VERSION) -> tuple[bool, str]:
    s = str(spec or "").strip()
    if not s:
        return True, ""
    cur = _parse_ver_tuple(current)
    if cur is None:
        return True, ""
    for part in [p.strip() for p in s.split(",") if p.strip()]:
        m = _REQ_SPEC_RE.match(part)
        if not m:
            continue
        op = m.group(1) or ">="
        tgt = (int(m.group(2)), int(m.group(3)), int(m.group(4) or 0))
        ok = (
            cur >= tgt if op == ">=" else
            cur <= tgt if op == "<=" else
            cur > tgt if op == ">" else
            cur < tgt if op == "<" else
            cur == tgt
        )
        if not ok:
            return False, f"插件要求 wirek {s}，当前版本为 {current}"
    return True, ""


def _resolve_dataset_file(pdir: Path, raw_ref: str) -> tuple[str, Path] | None:
    ref = str(raw_ref or "").strip().replace("\\", "/")
    if not ref or "{{" in ref or ref.startswith(("/", "http://", "https://")):
        return None
    candidates = [ref]
    for prefix in ("datasets/", "data/"):
        if not ref.startswith(prefix):
            candidates.append(prefix + ref)
    for cand in candidates:
        try:
            fp = _safe_join_rel(pdir, cand)
            if fp.is_file():
                # Normalize archive path under datasets/ or data/
                rel = fp.relative_to(pdir).as_posix()
                return rel, fp
        except Exception:
            continue
    return None


def export_flow_bundle(
    flow_id: str,
    *,
    project_id: str,
    root_dir: Path,
    out_path: Path | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Export a flow and all referenced subflows, scripts, datasets, skills, and env template as a zip bundle."""
    root = Path(root_dir).resolve()
    pdir = project_dir(root, project_id)
    fid_root = str(flow_id or "").strip().replace("\\", "/").removesuffix(".yaml").removesuffix(".yml")
    if not fid_root:
        raise ValueError("flow_id 不能为空")

    # Map script action -> script rel_path in this project
    action_to_script: dict[str, str] = {}
    try:
        for sc in list_project_scripts(root, project_id):
            rel = str(sc.get("rel_path") or "").strip().replace("\\", "/")
            if not rel:
                continue
            for act in sc.get("actions") or []:
                action_to_script[str(act)] = rel
    except Exception:
        pass

    flows_collected: dict[str, dict[str, Any]] = {}
    scripts_collected: dict[str, Path] = {}
    datasets_collected: dict[str, Path] = {}
    skills_collected: dict[str, Path] = {}
    needed_vars: set[str] = set()
    used_packs_set: set[str] = set()
    reg = get_default_registry(root_dir=root)
    packs = reg.catalog.list_packs()

    queue: list[str] = [fid_root]
    visited: set[str] = set()
    while queue:
        cur_fid = queue.pop(0)
        if not cur_fid or cur_fid in visited:
            continue
        visited.add(cur_fid)
        plan = flow_store.load_flow(cur_fid, project_id=project_id, root_dir=root)
        flows_collected[cur_fid] = plan
        for v in find_plan_template_vars(plan):
            needed_vars.add(v)
        for pk in plan_used_packs(plan, packs=packs):
            used_packs_set.add(pk)

        nodes = plan.get("nodes") or plan.get("steps") or []
        for node in nodes:
            if not isinstance(node, dict):
                continue
            action = str(node.get("action") or "").strip()
            params = node.get("params") if isinstance(node.get("params"), dict) else {}

            # 1. Subflows via control.call_flow
            if action == "control.call_flow":
                sub_fid = str(params.get("flow_id") or "").strip().replace("\\", "/").removesuffix(".yaml").removesuffix(".yml")
                if sub_fid and "{{" not in sub_fid and sub_fid not in visited:
                    queue.append(sub_fid)

            # 2. Project script actions
            if action in action_to_script:
                srel = action_to_script[action]
                sfp = _safe_join_rel(pdir / "scripts", srel)
                if sfp.is_file():
                    scripts_collected[srel] = sfp

            # 3. Referenced datasets
            for key in ("dataset_file", "dataset", "path"):
                if key == "path" and action != "data.load_file":
                    continue
                raw_ds = params.get(key)
                if isinstance(raw_ds, str) and raw_ds.strip():
                    found = _resolve_dataset_file(pdir, raw_ds)
                    if found:
                        datasets_collected[found[0]] = found[1]

            # 4. Referenced project-level skills
            if action == "harness.skill":
                sname = str(params.get("skill") or params.get("name") or "").strip()
                if sname and "{{" not in sname:
                    sk_file = _safe_join_rel(pdir / "skills", f"{sname}/SKILL.md")
                    if sk_file.is_file():
                        skills_collected[sname] = sk_file

        # Flow-level dataset_file
        ds_top = plan.get("dataset_file")
        if isinstance(ds_top, str) and ds_top.strip():
            found = _resolve_dataset_file(pdir, ds_top)
            if found:
                datasets_collected[found[0]] = found[1]

    # Env template contains ONLY variable names (never secret values!)
    env_template = {
        "description": f"{fid_root} 所需环境变量模板（请填入实际值后保存为 environments/<env>.yaml）",
        "vars": {k: "" for k in sorted(needed_vars)},
    }
    manifest = {
        "bundle_format": BUNDLE_FORMAT,
        "wirek_version": WIREK_VERSION,
        "root_flow_id": fid_root,
        "name": str(flows_collected[fid_root].get("name") or fid_root),
        "description": str(flows_collected[fid_root].get("description") or ""),
        "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "flows": sorted(flows_collected.keys()),
        "scripts": sorted(scripts_collected.keys()),
        "datasets": sorted(datasets_collected.keys()),
        "skills": sorted(skills_collected.keys()),
        "used_packs": sorted(used_packs_set),
        "needed_vars": sorted(needed_vars),
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        zf.writestr("manifest.yaml", yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False))
        zf.writestr("env_template.yaml", yaml.safe_dump(env_template, allow_unicode=True, sort_keys=False))
        for fid, fdoc in sorted(flows_collected.items()):
            clean_doc = {k: v for k, v in fdoc.items() if k != "project_id"}
            zf.writestr(f"flows/{fid}.yaml", yaml.safe_dump(clean_doc, allow_unicode=True, sort_keys=False))
        for srel, sfp in sorted(scripts_collected.items()):
            zf.write(sfp, arcname=f"scripts/{srel}")
        for drel, dfp in sorted(datasets_collected.items()):
            zf.write(dfp, arcname=drel)
        for sname, skfp in sorted(skills_collected.items()):
            zf.write(skfp, arcname=f"skills/{sname}/SKILL.md")

    raw_bytes = buf.getvalue()
    if out_path is not None:
        out = Path(out_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(raw_bytes)
        manifest["out_path"] = str(out)
    manifest["size_bytes"] = len(raw_bytes)
    return raw_bytes, manifest


def import_flow_bundle(
    zip_source: bytes | Path,
    *,
    project_id: str,
    root_dir: Path,
    env: str = "",
    overwrite: bool = True,
    registry: PluginRegistry | None = None,
) -> dict[str, Any]:
    """Safely extract a Flow Bundle into project_id and run dependency/env validation."""
    from ..core.engine import GenericEngine
    from .projects import build_project_registry

    root = Path(root_dir).resolve()
    pdir = project_dir(root, project_id)
    pdir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="wirek_bundle_imp_") as td:
        tmp_dir = Path(td)
        members = _safe_extract_zip(zip_source, tmp_dir)

        manifest_file = tmp_dir / "manifest.yaml"
        manifest: dict[str, Any] = {}
        if manifest_file.is_file():
            manifest = yaml.safe_load(manifest_file.read_text(encoding="utf-8")) or {}

        env_template_file = tmp_dir / "env_template.yaml"
        env_template: dict[str, Any] = {}
        if env_template_file.is_file():
            env_template = yaml.safe_load(env_template_file.read_text(encoding="utf-8")) or {}

        imported_files: list[str] = []
        skipped_files: list[str] = []
        allowed_roots = ("flows/", "scripts/", "datasets/", "data/", "skills/")

        for rel in members:
            if not rel.startswith(allowed_roots):
                continue
            src = _safe_join_rel(tmp_dir, rel)
            dst = _safe_join_rel(pdir, rel)
            if dst.exists() and not overwrite:
                skipped_files.append(rel)
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            imported_files.append(rel)

        # Determine root flow ID
        root_flow_id = str(manifest.get("root_flow_id") or "").strip()
        if not root_flow_id:
            flow_rels = [r for r in imported_files if r.startswith("flows/") and r.endswith((".yaml", ".yml"))]
            if flow_rels:
                root_flow_id = flow_rels[0][len("flows/") :].removesuffix(".yaml").removesuffix(".yml")

        base_reg = registry or get_default_registry(root_dir=root)
        proj_reg = build_project_registry(root, project_id, base_registry=base_reg)
        warnings: list[str] = []
        errors: list[str] = []
        used_packs: list[str] = []
        disabled_packs: list[str] = []
        needed_vars: list[str] = []
        missing_vars: list[str] = []
        valid = True

        if root_flow_id:
            try:
                plan = flow_store.load_flow(root_flow_id, project_id=project_id, root_dir=root)
                engine = GenericEngine(
                    proj_reg,
                    flow_loader=lambda fid: flow_store.load_flow(fid, project_id=project_id, root_dir=root),
                )
                chk = engine.validate_plan(plan)
                valid = bool(chk.get("ok", True))
                errors = list(chk.get("errors") or [])
                warnings = list(chk.get("warnings") or [])

                proj_packs = proj_reg.catalog.list_packs()
                used_packs = plan_used_packs(plan, packs=proj_packs)
                try:
                    raw_enabled = load_project(root, project_id).get("enabled_plugins")
                except FileNotFoundError:
                    raw_enabled = None
                enabled = normalize_enabled_plugins(raw_enabled, packs=proj_packs) if raw_enabled is not None else None
                disabled_packs = [p for p in used_packs if enabled is not None and p not in enabled]
                if disabled_packs:
                    warnings.append(f"当前项目未启用插件包: {', '.join(disabled_packs)}（可在插件中心开启）")

                needed_vars = find_plan_template_vars(plan)
                env_vars: set[str] = set()
                if env:
                    try:
                        ed = load_env(root, project_id, env, reveal_secrets=False)
                        env_vars = set((ed.get("vars") or {}).keys())
                    except Exception:
                        pass
                missing_vars = [v for v in needed_vars if v not in env_vars]
                if missing_vars:
                    warnings.append(f"当前环境缺少变量: {', '.join(missing_vars)}")
            except Exception as exc:
                valid = False
                errors.append(f"校验导入流程失败: {exc}")

        return {
            "ok": valid and len(errors) == 0,
            "project_id": project_id,
            "root_flow_id": root_flow_id,
            "bundle_format": manifest.get("bundle_format", BUNDLE_FORMAT),
            "imported_files": imported_files,
            "skipped_files": skipped_files,
            "used_packs": used_packs,
            "disabled_packs": disabled_packs,
            "needed_vars": needed_vars,
            "missing_vars": missing_vars,
            "env_template": env_template,
            "warnings": warnings,
            "errors": errors,
        }


# ───────────────────────── External Plugin Install / Uninstall ─────────────────────────

def _locate_plugin_root(base_dir: Path) -> Path:
    if (base_dir / "__init__.py").is_file() or (base_dir / "manifest.json").is_file():
        return base_dir
    subs = [p for p in base_dir.iterdir() if p.is_dir() and not p.name.startswith(".")]
    for p in subs:
        if (p / "__init__.py").is_file() or (p / "manifest.json").is_file():
            return p
    raise ValueError(f"未在 {base_dir} 中找到有效的插件包目录（需包含 __init__.py 或 manifest.json）")


def _extract_meta_ast(init_file: Path) -> dict[str, Any]:
    """Safely extract PACK_META / PLUGIN_PACK dict literal via AST without executing untrusted code."""
    if not init_file.is_file():
        return {}
    try:
        tree = ast.parse(init_file.read_text(encoding="utf-8-sig", errors="replace"))
    except SyntaxError:
        return {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id in ("PACK_META", "PLUGIN_PACK"):
                    try:
                        val = ast.literal_eval(node.value)
                        if isinstance(val, dict):
                            return val
                    except Exception:
                        pass
    return {}


def _scan_plugin_risks(pack_dir: Path) -> list[dict[str, Any]]:
    """Static regex scan over plugin source files to surface security-relevant capabilities."""
    findings: list[dict[str, Any]] = []
    exts = {".py", ".sh", ".ps1", ".js", ".bat", ".cmd"}
    for fp in sorted(pack_dir.rglob("*")):
        if not fp.is_file() or fp.suffix.lower() not in exts:
            continue
        rel = fp.relative_to(pack_dir).as_posix()
        try:
            lines = fp.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        except Exception:
            continue
        for lineno, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            for code, desc, rx in _RISK_PATTERNS:
                if rx.search(line):
                    findings.append({
                        "rule": code,
                        "description": desc,
                        "file": rel,
                        "line": lineno,
                        "snippet": stripped[:120],
                    })
                    if len(findings) >= 40:
                        return findings
    return findings


def _fetch_plugin_source(source: str, tmp_dir: Path) -> Path:
    src = str(source or "").strip()
    if not src:
        raise ValueError("插件来源不能为空（支持本地目录、.zip 文件或 git URL）")

    # Git URL
    if src.startswith(("git+", "https://", "http://", "ssh://")) or src.endswith(".git"):
        git_url = src.removeprefix("git+").strip()
        clone_dir = tmp_dir / "repo"
        proc = subprocess.run(
            ["git", "clone", "--depth", "1", git_url, str(clone_dir)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"git clone 失败: {(proc.stderr or proc.stdout).strip()}")
        return _locate_plugin_root(clone_dir)

    local = Path(src).expanduser().resolve()
    if not local.exists():
        raise FileNotFoundError(f"找不到插件来源: {src}")
    if local.is_file() and local.suffix.lower() == ".zip":
        ext_dir = tmp_dir / "zip_src"
        _safe_extract_zip(local, ext_dir)
        return _locate_plugin_root(ext_dir)
    if local.is_dir():
        return _locate_plugin_root(local)
    raise ValueError(f"不支持的插件来源格式: {src}（仅支持目录、.zip 或 git URL）")


def _build_plugin_inspection(pack_dir: Path, source: str) -> dict[str, Any]:
    manifest: dict[str, Any] = {}
    mf = pack_dir / "manifest.json"
    if mf.is_file():
        manifest = json.loads(mf.read_text(encoding="utf-8-sig"))
    ast_meta = _extract_meta_ast(pack_dir / "__init__.py")

    pack_id = str(manifest.get("id") or ast_meta.get("id") or pack_dir.name).strip().lower()
    if not _PACK_ID_RE.match(pack_id):
        raise ValueError(f"非法插件 ID {pack_id!r}（需为小写字母开头，仅含小写字母/数字/下划线）")

    version = str(manifest.get("version") or ast_meta.get("version") or "").strip()
    requires_wirek = str(manifest.get("requires_wirek") or ast_meta.get("requires_wirek") or "").strip()
    warnings: list[str] = []
    errors: list[str] = []

    if not version:
        warnings.append("插件未声明 version（建议在 manifest.json / PACK_META 中标注语义化版本）")
    elif _parse_ver_tuple(version) is None:
        warnings.append(f"插件 version={version!r} 不是标准语义化版本（如 0.1.0）")

    compat_ok, compat_err = _check_requires_wirek(requires_wirek)
    if not compat_ok:
        errors.append(compat_err)

    risks = _scan_plugin_risks(pack_dir)
    risk_summary = sorted({r["rule"] for r in risks})

    return {
        "ok": len(errors) == 0,
        "source": source,
        "pack_id": pack_id,
        "title": str(manifest.get("title") or manifest.get("name") or ast_meta.get("name") or ast_meta.get("title") or pack_id),
        "description": str(manifest.get("description") or ast_meta.get("description") or ""),
        "version": version or "0.0.0",
        "requires_wirek": requires_wirek,
        "risk_summary": risk_summary,
        "risk_findings": risks,
        "errors": errors,
        "warnings": warnings,
    }


def install_plugin(
    source: str,
    *,
    root_dir: Path,
    target_parent: Path | None = None,
    confirm: bool = False,
) -> dict[str, Any]:
    """Inspect, safety-check, confirm, and install a plugin from local dir, .zip, or git URL."""
    from ..sdk.scaffold import check_plugin_pack

    root = Path(root_dir).resolve()
    parent = Path(target_parent).resolve() if target_parent else (root / "plugins_installed")

    with tempfile.TemporaryDirectory(prefix="wirek_plg_inst_") as td:
        pack_dir = _fetch_plugin_source(source, Path(td))
        inspection = _build_plugin_inspection(pack_dir, source)
        if not inspection["ok"]:
            return {"ok": False, "installed": False, "inspection": inspection, "errors": inspection["errors"]}

        if not confirm:
            return {
                "ok": False,
                "installed": False,
                "needs_confirmation": True,
                "message": "插件将在宿主 Python 进程中全权限运行，确认安全后请传入 --yes 继续安装。",
                "inspection": inspection,
            }

        dest = _safe_child(parent, inspection["pack_id"])
        parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(pack_dir, dest, ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc"))

        # Validate contract after explicit confirmation
        chk = check_plugin_pack(dest)
        dirs = list(load_plugin_dirs(root))
        parent_str = str(parent)
        if parent_str not in dirs:
            dirs.append(parent_str)
            save_plugin_dirs(dirs, root)
        reg = reload_default_registry(root)

        return {
            "ok": bool(chk.get("ok")),
            "installed": True,
            "pack_id": inspection["pack_id"],
            "pack_dir": str(dest),
            "version": inspection["version"],
            "inspection": inspection,
            "check": chk,
            "packs_count": len(reg.catalog.list_packs()),
            "load_errors": reg.catalog.list_load_errors(),
        }


def uninstall_plugin(pack_id: str, *, root_dir: Path, target_parent: Path | None = None) -> dict[str, Any]:
    """Remove an installed plugin from plugins_installed/ and reload registry."""
    root = Path(root_dir).resolve()
    parent = Path(target_parent).resolve() if target_parent else (root / "plugins_installed")
    pid = str(pack_id or "").strip().lower()
    if not _PACK_ID_RE.match(pid):
        raise ValueError(f"非法插件 ID: {pack_id!r}")
    dest = _safe_child(parent, pid)
    if not dest.exists():
        raise FileNotFoundError(f"未找到已安装的插件: {pid} ({dest})")
    shutil.rmtree(dest)
    reg = reload_default_registry(root)
    return {
        "ok": True,
        "uninstalled": pid,
        "packs_count": len(reg.catalog.list_packs()),
        "load_errors": reg.catalog.list_load_errors(),
    }
