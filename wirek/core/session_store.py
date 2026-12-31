# -*- coding: utf-8 -*-
"""会话持久化地基（内核能力）。

分工原则：
  - 内核负责「怎么可靠地存」：原子写、schema 版本与迁移、按项目/会话寻址、并发锁、配额清理
  - 插件负责「存什么」：harness / agent_control 各自的消息结构、压缩策略、能力快照

存储后端可替换：默认落盘实现，外部可用 register_session_store 注册自己的后端（DB/远端对象存储）。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .utils import default_root_dir

SESSION_SCHEMA_VERSION = 1

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._\-]{1,120}$")


class SessionStoreError(RuntimeError):
    """会话读写失败（路径非法、版本不兼容等）。"""


def _check_id(value: str, label: str) -> str:
    text = str(value or "").strip()
    if not text or not _SAFE_ID_RE.match(text):
        raise SessionStoreError(f"非法{label}: {value!r}")
    return text


@dataclass
class SessionRecord:
    """一份会话记录：结构由插件定义，内核只管版本与寻址。"""

    session_id: str
    project_id: str
    payload: dict[str, Any] = field(default_factory=dict)
    flow_id: str = ""
    run_id: str = ""
    schema_version: int = SESSION_SCHEMA_VERSION
    updated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "project_id": self.project_id,
            "flow_id": self.flow_id,
            "run_id": self.run_id,
            "schema_version": int(self.schema_version),
            "updated_at": self.updated_at or _now_iso(),
            "payload": self.payload,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SessionRecord":
        raw_ver = data.get("schema_version")
        return cls(
            session_id=str(data.get("session_id") or ""),
            project_id=str(data.get("project_id") or ""),
            payload=data.get("payload") if isinstance(data.get("payload"), dict) else {},
            flow_id=str(data.get("flow_id") or ""),
            run_id=str(data.get("run_id") or ""),
            # 注意：0 是合法版本，不能用 `or` 兜底
            schema_version=int(raw_ver) if raw_ver is not None else SESSION_SCHEMA_VERSION,
            updated_at=str(data.get("updated_at") or ""),
        )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# 版本迁移：from_version -> 把该版本的 payload 就地升级到 from_version+1
_MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {}


def register_session_migration(from_version: int, migrate: Callable[[dict[str, Any]], dict[str, Any]]) -> None:
    """注册一次 schema 迁移：把 from_version 的会话升级到 from_version+1。"""
    _MIGRATIONS[int(from_version)] = migrate


def migrate_payload(payload: dict[str, Any], from_version: int, *, session_id: str = "") -> dict[str, Any]:
    """按注册的迁移链逐级升级 payload；缺少迁移则报可读错误。"""
    data = dict(payload or {})
    version = int(from_version)
    while version < SESSION_SCHEMA_VERSION:
        fn = _MIGRATIONS.get(version)
        if fn is None:
            raise SessionStoreError(
                f"会话 {session_id or '?'} 的 schema 版本 {version} 缺少迁移到 {version + 1} 的规则"
            )
        data = fn(data) or data
        version += 1
    return data


class SessionStore(ABC):
    """会话存储后端契约。"""

    name: str = ""

    @abstractmethod
    def save(self, record: SessionRecord) -> str:
        """写入会话，返回寻址键。"""

    @abstractmethod
    def load(self, session_id: str, project_id: str) -> SessionRecord | None:
        """读取会话；不存在返回 None。"""

    @abstractmethod
    def list_sessions(self, project_id: str) -> list[dict[str, Any]]:
        """列出某项目的会话摘要（session_id / updated_at / flow_id / run_id）。"""

    @abstractmethod
    def delete(self, session_id: str, project_id: str) -> bool:
        """删除会话，返回是否存在过。"""

    def prune(self, project_id: str, *, max_count: int = 0, older_than_days: int = 0) -> int:
        """清理会话（默认不实现，后端可覆写）。"""
        return 0


class FileSessionStore(SessionStore):
    """默认落盘实现：原子写 + 进程内互斥，路径 projects/<pid>/sessions/<sid>.json。"""

    name = "file"

    def __init__(self, root_dir: Path | None = None, subdir: str = "sessions") -> None:
        self.root_dir = Path(root_dir or default_root_dir())
        sub = str(subdir or "sessions").strip().strip("/")
        if not sub or ".." in Path(sub).parts:
            raise SessionStoreError(f"非法会话子目录: {subdir!r}")
        self.subdir = sub
        self._locks: dict[str, threading.RLock] = {}
        self._lock = threading.RLock()

    def _lock_for(self, key: str) -> threading.RLock:
        with self._lock:
            return self._locks.setdefault(key, threading.RLock())

    def _path(self, session_id: str, project_id: str) -> Path:
        sid = _check_id(session_id, "会话 ID")
        pid = _check_id(project_id, "项目 ID")
        base = (self.root_dir / "projects" / pid / self.subdir).resolve()
        target = (base / f"{sid}.json").resolve()
        if not target.is_relative_to(base):
            raise SessionStoreError(f"会话路径越界: {session_id!r}")
        return target

    def save(self, record: SessionRecord) -> str:
        target = self._path(record.session_id, record.project_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        record.updated_at = record.updated_at or _now_iso()
        record.schema_version = int(record.schema_version or SESSION_SCHEMA_VERSION)
        payload = json.dumps(record.to_dict(), ensure_ascii=False, indent=2, default=str)
        with self._lock_for(str(target)):
            fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=".tmp_", suffix=".json")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, target)  # 原子替换，避免读到半个文件
            finally:
                if os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
        return f"{record.project_id}/{record.session_id}"

    def load(self, session_id: str, project_id: str) -> SessionRecord | None:
        target = self._path(session_id, project_id)
        if not target.is_file():
            return None
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SessionStoreError(f"会话文件损坏: {target.name}（{exc}）") from exc
        record = SessionRecord.from_dict(raw if isinstance(raw, dict) else {})
        if record.schema_version > SESSION_SCHEMA_VERSION:
            raise SessionStoreError(
                f"会话 {session_id} 由更新的版本写入（schema {record.schema_version} > 当前 {SESSION_SCHEMA_VERSION}），请升级 wirek"
            )
        if record.schema_version < SESSION_SCHEMA_VERSION:
            record.payload = migrate_payload(record.payload, record.schema_version, session_id=session_id)
            record.schema_version = SESSION_SCHEMA_VERSION
        return record

    def list_sessions(self, project_id: str) -> list[dict[str, Any]]:
        pid = _check_id(project_id, "项目 ID")
        base = self.root_dir / "projects" / pid / self.subdir
        if not base.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for path in sorted(base.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            out.append(
                {
                    "session_id": str(data.get("session_id") or path.stem),
                    "updated_at": str(data.get("updated_at") or ""),
                    "flow_id": str(data.get("flow_id") or ""),
                    "run_id": str(data.get("run_id") or ""),
                    "schema_version": int(data.get("schema_version") or 1),
                }
            )
        return out

    def delete(self, session_id: str, project_id: str) -> bool:
        target = self._path(session_id, project_id)
        with self._lock_for(str(target)):
            if target.is_file():
                target.unlink()
                return True
        return False

    def prune(self, project_id: str, *, max_count: int = 0, older_than_days: int = 0) -> int:
        """按数量与年龄清理会话，返回删除条数。"""
        pid = _check_id(project_id, "项目 ID")
        base = self.root_dir / "projects" / pid / self.subdir
        if not base.is_dir():
            return 0
        files = [p for p in base.glob("*.json") if p.is_file()]
        removed = 0
        if older_than_days > 0:
            cutoff = datetime.now(timezone.utc) - timedelta(days=int(older_than_days))
            for path in list(files):
                mtime = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
                if mtime < cutoff:
                    path.unlink()
                    files.remove(path)
                    removed += 1
        if max_count > 0 and len(files) > int(max_count):
            files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            for path in files[int(max_count):]:
                path.unlink()
                removed += 1
        return removed


_STORES: dict[str, SessionStore] = {"file": FileSessionStore()}
_DEFAULT_NAME = "file"


def register_session_store(store: SessionStore, *, make_default: bool = False) -> None:
    """注册一个存储后端；make_default=True 时替换默认后端。"""
    if store is None or not getattr(store, "name", ""):
        raise ValueError("session store 缺少 name")
    global _DEFAULT_NAME
    _STORES[str(store.name)] = store
    if make_default:
        _DEFAULT_NAME = str(store.name)


def get_session_store(name: str = "") -> SessionStore:
    """取用存储后端（默认落盘实现）。"""
    key = str(name or _DEFAULT_NAME)
    store = _STORES.get(key)
    if store is None:
        raise SessionStoreError(f"未注册的会话存储后端: {key!r}（可用: {', '.join(sorted(_STORES))}）")
    return store


def list_session_stores() -> list[str]:
    return sorted(_STORES)


def save_session(record: SessionRecord, *, store: str = "") -> str:
    return get_session_store(store).save(record)


def load_session(session_id: str, project_id: str, *, store: str = "") -> SessionRecord | None:
    return get_session_store(store).load(session_id, project_id)


__all__ = [
    "SESSION_SCHEMA_VERSION",
    "FileSessionStore",
    "SessionRecord",
    "SessionStore",
    "SessionStoreError",
    "get_session_store",
    "list_session_stores",
    "load_session",
    "migrate_payload",
    "register_session_migration",
    "register_session_store",
    "save_session",
]
