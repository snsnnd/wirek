# -*- coding: utf-8 -*-
"""
跨 Job 进程级资源互斥锁管理器（wirek.core.resource_locks）

解决多 Tab / 多并发 Job 同时访问同一独占硬件或有状态资源（如串口 COM3、Modbus 从站、桌面输入锁）
时的竞态冲突：按资源的物理连接指纹 lock_key(config) 在进程内全局串行化访问。
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any, Iterator


def derive_resource_lock_key(resource_type: str, config: dict[str, Any] | None = None) -> str:
    """根据资源类型与连接配置推导稳定的互斥锁键。"""
    rtype = str(resource_type or "resource").strip() or "resource"
    cfg = config if isinstance(config, dict) else {}
    parts: list[str] = [rtype]
    for field in ("lock_key", "device", "com_port", "serial_port", "port_name", "host", "ip", "base_url", "url", "path"):
        val = cfg.get(field)
        if val not in (None, ""):
            parts.append(f"{field}={val}")
            if field in ("host", "ip") and cfg.get("port") not in (None, ""):
                parts.append(f"port={cfg['port']}")
            break
    return ":".join(parts)


class ResourceLockManager:
    """进程级独占资源锁池：相同 lock_key 跨所有并发 Job 共享同一把 RLock。"""

    def __init__(self) -> None:
        self._guard = threading.RLock()
        self._locks: dict[str, threading.RLock] = {}

    def get_lock(self, key: str) -> threading.RLock:
        norm = str(key or "default").strip() or "default"
        with self._guard:
            lk = self._locks.get(norm)
            if lk is None:
                lk = threading.RLock()
                self._locks[norm] = lk
            return lk

    @contextmanager
    def acquire(self, key: str) -> Iterator[None]:
        lk = self.get_lock(key)
        lk.acquire()
        try:
            yield
        finally:
            lk.release()

    def active_keys(self) -> list[str]:
        with self._guard:
            return sorted(self._locks.keys())


_DEFAULT_LOCK_MANAGER = ResourceLockManager()


def get_resource_lock_manager() -> ResourceLockManager:
    return _DEFAULT_LOCK_MANAGER
