# -*- coding: utf-8 -*-
"""项目、环境、接口库、脚本、目录树与数据文件管理路由。"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, HTTPException, Request, UploadFile

from .. import flow_store
from ..core import (
    annotate_plugins_meta,
    create_project_script_folder,
    delete_env,
    delete_project,
    delete_project_interface,
    delete_project_script,
    delete_project_script_folder,
    get_default_registry,
    list_envs,
    list_project_interfaces,
    list_project_script_folders,
    list_project_scripts,
    list_projects,
    load_env,
    load_project,
    load_project_interface,
    load_project_script,
    normalize_enabled_plugins,
    project_subdir,
    save_env,
    save_project,
    save_project_interface,
    save_project_script,
)
from ..core.storage import _safe_child
from .deps import (
    CreateFolderReq,
    RenameItemReq,
    SaveScriptReq,
    get_project_registry,
    get_root,
    safe_project_enabled,
)

router = APIRouter()


@router.get("/api/projects")
def api_list_projects():
    return list_projects(get_root())



@router.get("/api/projects/{project_id}")
def api_get_project(project_id: str):
    try:
        return load_project(get_root(), project_id)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.put("/api/projects")
def api_save_project(data: dict[str, Any]):
    try:
        return save_project(get_root(), data)
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.delete("/api/projects/{project_id}")
def api_delete_project(project_id: str):
    try:
        if not delete_project(get_root(), project_id):
            raise HTTPException(404, "项目不存在")
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.get("/api/projects/{project_id}/plugins")
def api_project_plugins(project_id: str):
    try:
        proj = load_project(get_root(), project_id)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    desc = get_project_registry(project_id).describe_all()
    return annotate_plugins_meta(desc, enabled_plugins=proj["enabled_plugins"])



@router.get("/api/projects/{project_id}/environments")
def api_project_envs(project_id: str):
    try:
        return list_envs(get_root(), project_id)
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.get("/api/projects/{project_id}/environments/{env_name}")
def api_project_env_get(project_id: str, env_name: str, reveal: bool = False):
    try:
        return load_env(get_root(), project_id, env_name, reveal_secrets=reveal)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.put("/api/projects/{project_id}/environments/{env_name}")
def api_project_env_save(project_id: str, env_name: str, payload: dict[str, Any]):
    try:
        return save_env(get_root(), project_id, env_name, payload)
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.delete("/api/projects/{project_id}/environments/{env_name}")
def api_project_env_delete(project_id: str, env_name: str):
    try:
        if not delete_env(get_root(), project_id, env_name):
            raise HTTPException(404, "环境不存在")
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.get("/api/projects/{project_id}/interfaces")
def api_project_interfaces(project_id: str):
    try:
        return list_project_interfaces(get_root(), project_id)
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.get("/api/projects/{project_id}/interfaces/{name}")
def api_project_interface_detail(project_id: str, name: str, source: str = "root"):
    try:
        return load_project_interface(get_root(), project_id, name, source=source)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.put("/api/projects/{project_id}/interfaces/{name}")
def api_project_interface_save(project_id: str, name: str, data: dict[str, Any], source: str = "root"):
    try:
        return save_project_interface(get_root(), project_id, name, data, source=source)
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.delete("/api/projects/{project_id}/interfaces/{name}")
def api_project_interface_delete(project_id: str, name: str, source: str = "root"):
    try:
        ok = delete_project_interface(get_root(), project_id, name, source=source)
        if not ok:
            raise HTTPException(404, f"接口定义不存在: {name}")
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.post("/api/projects/{project_id}/interfaces/import")
async def api_project_interface_import(project_id: str, file: UploadFile = File(...), name: str = "", env: str = ""):
    raw = await file.read()
    fname = file.filename or "spec.json"
    if_dir = project_subdir(get_root(), project_id, "interfaces")
    if_dir.mkdir(parents=True, exist_ok=True)
    stem = (name or Path(fname).stem).strip() or "spec"
    ext = Path(fname).suffix.lower()
    if ext not in (".json", ".yaml", ".yml"):
        raise HTTPException(400, f"暂仅支持 .json / .yaml / .yml 上传: {fname}")
    try:
        target = _safe_child(if_dir, f"{stem}{ext}")
    except ValueError as e:
        raise HTTPException(400, str(e))
    env_tag = str(env or "").strip()
    if env_tag:
        try:
            import yaml as _yaml
            obj = json.loads(raw.decode("utf-8-sig")) if ext == ".json" else (_yaml.safe_load(raw.decode("utf-8-sig")) or {})
            if isinstance(obj, dict):
                obj["env"] = env_tag
                out_text = json.dumps(obj, ensure_ascii=False, indent=2) if ext == ".json" else _yaml.safe_dump(obj, allow_unicode=True, sort_keys=False)
                target.write_text(out_text, encoding="utf-8")
            else:
                target.write_bytes(raw)
        except Exception:
            target.write_bytes(raw)
    else:
        target.write_bytes(raw)
    return {"ok": True, "name": stem, "filename": target.name, "env": env_tag}



@router.get("/api/projects/{project_id}/scripts")
def api_project_scripts_list(project_id: str):
    try:
        return list_project_scripts(get_root(), project_id)
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.get("/api/projects/{project_id}/scripts/{name:path}")
def api_project_script_get(project_id: str, name: str):
    try:
        return load_project_script(get_root(), project_id, name)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.put("/api/projects/{project_id}/scripts/{name:path}")
def api_project_script_save(project_id: str, name: str, req: SaveScriptReq):
    try:
        return save_project_script(
            get_root(),
            project_id,
            name,
            req.content,
            validate_syntax=req.validate_syntax,
        )
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.delete("/api/projects/{project_id}/scripts/{name:path}")
def api_project_script_delete(project_id: str, name: str):
    try:
        ok = delete_project_script(get_root(), project_id, name)
        if not ok:
            raise HTTPException(404, f"脚本不存在: {name}")
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.post("/api/ui/pick-folder")
def api_ui_pick_folder(body: dict | None = None):
    """呼出系统原生文件夹选择对话框，返回所选目录绝对路径。"""
    import subprocess
    import sys

    initial_dir = str((body or {}).get("initial_dir") or "").strip()
    if sys.platform == "win32":
        init_esc = initial_dir.replace("'", "''")
        init_line = f"$d.SelectedPath = '{init_esc}';" if init_esc and Path(initial_dir).is_dir() else ""
        ps_script = (
            "Add-Type -AssemblyName System.Windows.Forms;"
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
            "$d.Description = '选择工作区目录';"
            "$d.ShowNewFolderButton = $true;"
            f"{init_line}"
            "$top = New-Object System.Windows.Forms.Form;"
            "$top.TopMost = $true;"
            "if ($d.ShowDialog($top) -eq 'OK') { [Console]::Out.Write($d.SelectedPath) }"
        )
        try:
            cp = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
            chosen = (cp.stdout or "").strip()
            if not chosen:
                return {"ok": False, "cancelled": True, "path": ""}
            return {"ok": True, "cancelled": False, "path": chosen}
        except Exception as exc:
            raise HTTPException(500, f"打开文件夹选择器失败: {exc}")
    if sys.platform == "darwin":
        try:
            cp = subprocess.run(
                ["osascript", "-e", 'POSIX path of (choose folder with prompt "选择工作区目录")'],
                capture_output=True,
                text=True,
                timeout=120,
            )
            chosen = (cp.stdout or "").strip().rstrip("/")
            if cp.returncode != 0 or not chosen:
                return {"ok": False, "cancelled": True, "path": ""}
            return {"ok": True, "cancelled": False, "path": chosen}
        except Exception as exc:
            raise HTTPException(500, f"打开文件夹选择器失败: {exc}")
    try:
        cp = subprocess.run(
            ["zenity", "--file-selection", "--directory", "--title=选择工作区目录"],
            capture_output=True,
            text=True,
            timeout=120,
        )
        chosen = (cp.stdout or "").strip()
        if cp.returncode != 0 or not chosen:
            return {"ok": False, "cancelled": True, "path": ""}
        return {"ok": True, "cancelled": False, "path": chosen}
    except Exception as exc:
        raise HTTPException(500, f"打开文件夹选择器失败: {exc}")


@router.get("/api/projects/{project_id}/tree")
def api_project_tree(project_id: str):
    """返回项目完整目录树（flows 嵌套目录、scripts、environments），供工作台资源管理器渲染。"""
    try:
        flows = flow_store.list_flows(project_id=project_id)
        folders = flow_store.list_flow_folders(project_id=project_id)
        scripts = list_project_scripts(get_root(), project_id)
        envs = list_envs(get_root(), project_id)
        raw_ifaces = list_project_interfaces(get_root(), project_id)
        interfaces_catalog = []
        for meta in raw_ifaces:
            entry = dict(meta)
            try:
                detail = load_project_interface(get_root(), project_id, meta["name"], source=meta.get("source", "root"))
                if detail.get("kind") == "openapi":
                    entry["endpoints"] = detail.get("endpoints") or []
                else:
                    # 通用 items 转成可插入画布的接口列表
                    eps = []
                    for it in (detail.get("items") or []):
                        if not isinstance(it, dict):
                            continue
                        eps.append({
                            "method": str(it.get("method") or "GET").upper(),
                            "path": str(it.get("path") or it.get("url") or it.get("name") or ""),
                            "summary": str(it.get("summary") or it.get("name") or it.get("description") or ""),
                            "tags": list(it.get("tags") or []),
                            "headers": list(it.get("headers") or []) if isinstance(it.get("headers"), list) else [],
                            "has_body": bool(it.get("body") or it.get("json") or it.get("has_body")),
                            "body": it.get("json") if it.get("json") is not None else it.get("body"),
                        })
                    entry["endpoints"] = eps
            except Exception:
                entry["endpoints"] = []
            interfaces_catalog.append(entry)
        script_folders = list_project_script_folders(get_root(), project_id)
        enabled_set: set[str] | None = None
        try:
            proj = load_project(get_root(), project_id)
            enabled_set = set(proj.get("enabled_plugins") or [])
        except Exception:
            enabled_set = None
        extras = get_default_registry().collect_project_tree_extras(
            get_root(),
            project_id,
            enabled_plugins=enabled_set,
            extra_ctx={"flow_store": flow_store},
        )
        return {
            "project_id": project_id,
            "flows": flows,
            "flow_folders": folders,
            "scripts": scripts,
            "script_folders": script_folders,
            "environments": envs,
            "interfaces": interfaces_catalog,
            **extras,
        }
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.get("/api/projects/{project_id}/data-files")
def api_list_project_data_files(project_id: str):
    """列出 projects/<project_id>/data/ 下的可用数据表文件。"""
    exts = {".csv", ".tsv", ".json", ".yaml", ".yml", ".xlsx"}
    try:
        ddir = project_subdir(get_root(), project_id, "data")
    except ValueError as e:
        raise HTTPException(400, str(e))
    if not ddir.is_dir():
        return []
    out = []
    for p in sorted(ddir.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in exts:
            continue
        rel_parts = p.relative_to(ddir).parts
        if any(part.startswith(".") for part in rel_parts):
            continue
        rel_posix = p.relative_to(ddir).as_posix()
        st = p.stat()
        out.append({
            "name": rel_posix,
            "filename": p.name,
            "dataset_file": f"projects/{project_id}/data/{rel_posix}",
            "ext": p.suffix.lower(),
            "size": st.st_size,
        })
    return out



@router.get("/api/projects/{project_id}/data-files/preview")
def api_preview_project_data_file(project_id: str, path: str):
    """预览项目数据表（CSV/JSON/YAML/XLSX）的列名、总行数与前 3 行样例。"""
    from ..core.env_data import load_dataset_file

    raw = str(path or "").strip()
    if not raw:
        raise HTTPException(400, "path 不能为空")
    try:
        rows = load_dataset_file(raw, base_dir=get_root(), allow_external=False)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except Exception as e:
        raise HTTPException(400, f"解析数据文件失败: {e}")

    cols = list(rows[0].keys()) if rows and isinstance(rows[0], dict) else []
    return {
        "path": raw,
        "total_rows": len(rows),
        "columns": cols,
        "sample": rows[:3],
    }



@router.post("/api/projects/{project_id}/folders")
def api_project_create_folder(project_id: str, req: CreateFolderReq):
    try:
        return flow_store.create_flow_folder(req.path, project_id=project_id)
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.post("/api/projects/{project_id}/script-folders")
def api_project_create_script_folder(project_id: str, req: CreateFolderReq):
    try:
        return create_project_script_folder(get_root(), project_id, req.path)
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.delete("/api/projects/{project_id}/folders")
def api_project_delete_folder(project_id: str, path: str = ""):
    try:
        return flow_store.delete_flow_folder(path, project_id=project_id, root_dir=get_root())
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.delete("/api/projects/{project_id}/script-folders")
def api_project_delete_script_folder(project_id: str, path: str = ""):
    try:
        return delete_project_script_folder(get_root(), project_id, path)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))



@router.post("/api/projects/{project_id}/rename")
def api_project_rename_item(project_id: str, req: RenameItemReq):
    """重命名项目内的流程、脚本或环境文件。"""
    kind = req.kind.strip().lower()
    try:
        if kind == "flow":
            old_p = flow_store._flow_path(req.old_id, project_id)
            if not old_p.is_file():
                raise HTTPException(404, f"流程不存在: {req.old_id}")
            old_data = flow_store.load_flow(req.old_id, project_id=project_id)
            old_canonical = str(old_data.get("id") or req.old_id)
            new_id = flow_store._safe_id(req.new_id)
            new_p = flow_store._flow_path(new_id, project_id)
            if new_p.exists() and new_p != old_p:
                raise HTTPException(409, f"目标流程已存在: {new_id}")
            new_p.parent.mkdir(parents=True, exist_ok=True)
            data = dict(old_data)
            data["id"] = new_id
            data["name"] = new_id
            flow_store.save_flow(data, project_id=project_id)
            if old_p != new_p:
                if old_p.is_file():
                    old_p.unlink()
                old_lp = flow_store._layout_path(req.old_id, project_id)
                if old_lp.is_file():
                    old_lp.unlink()
            if old_canonical != new_id:
                flow_store.propagate_flow_references(
                    project_id, old_canonical, new_id, old_canonical, new_id, root_dir=get_root()
                )
            return {"ok": True, "kind": "flow", "old_id": old_canonical, "new_id": new_id}
        if kind == "script":
            import re as _re

            detail = load_project_script(get_root(), project_id, req.old_id.strip())
            old_canonical = detail["name"]
            old_ext = detail.get("ext") or ".py"
            raw_new = req.new_id.strip()
            has_ext = bool(_re.search(r"\.[0-9A-Za-z][0-9A-Za-z0-9_-]{0,15}$", raw_new))
            target_input = raw_new if has_ext or old_ext == ".py" else f"{raw_new}{old_ext}"
            saved = save_project_script(get_root(), project_id, target_input, detail["content"], validate_syntax=False)
            new_canonical = saved["name"]
            if old_canonical != new_canonical:
                delete_project_script(get_root(), project_id, old_canonical)
            return {"ok": True, "kind": "script", "old_id": old_canonical, "new_id": new_canonical}
        if kind == "env":
            old_name = req.old_id.strip().removesuffix(".yaml").removesuffix(".yml")
            new_name = req.new_id.strip().removesuffix(".yaml").removesuffix(".yml")
            detail = load_env(get_root(), project_id, old_name, reveal_secrets=True)
            save_env(
                get_root(),
                project_id,
                new_name,
                {
                    "description": detail.get("description", ""),
                    "vars": detail.get("vars", {}),
                    "resources": detail.get("resources", {}),
                },
            )
            if old_name != new_name:
                delete_env(get_root(), project_id, old_name)
            return {"ok": True, "kind": "env", "old_id": old_name, "new_id": new_name}
        raise HTTPException(400, f"不支持的重命名类型: {kind}")
    except HTTPException:
        raise
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))

