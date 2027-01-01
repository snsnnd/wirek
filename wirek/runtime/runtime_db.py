# -*- coding: utf-8 -*-
"""
嵌入式 SQLite 运行时持久化存储（wirek.runtime.runtime_db）

零外部依赖（仅使用 Python 标准库 sqlite3），支持：
  - jobs 表：记录任务状态、Plan 快照、waiting_input 挂起弹窗载荷、错误与时间戳
  - checkpoints 表：记录每步完成后的节点 ID、next_port、vars 快照，用于崩溃/重启后断点续跑
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from ..core.utils import redact_sensitive


def _safe_json_dumps(obj: Any) -> str:
    try:
        return json.dumps(obj, ensure_ascii=False, default=str)
    except Exception:
        return "{}"


def _safe_json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _sanitize_vars_for_checkpoint(vars_map: dict[str, Any]) -> dict[str, Any]:
    """过滤不可序列化对象，保留业务变量与基础结构供断点续跑恢复。"""
    out: dict[str, Any] = {}
    for k, v in (vars_map or {}).items():
        ks = str(k)
        if ks.startswith("_"):
            continue
        try:
            json.dumps(v, ensure_ascii=False)
            out[ks] = v
        except (TypeError, ValueError):
            out[ks] = str(v)
    return redact_sensitive(out)


class RuntimeStore:
    """线程安全的 SQLite 运行时状态与 Checkpoint 存储（WAL 模式）。"""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                plan_id TEXT NOT NULL,
                plan_name TEXT NOT NULL,
                status TEXT NOT NULL,
                plan_snapshot_json TEXT NOT NULL,
                pending_input_json TEXT,
                error TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                finished_at REAL
            );
            CREATE INDEX IF NOT EXISTS idx_jobs_project_status
                ON jobs (project_id, status, updated_at DESC);

            CREATE TABLE IF NOT EXISTS checkpoints (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL,
                step_seq INTEGER NOT NULL,
                node_id TEXT NOT NULL,
                next_port TEXT NOT NULL DEFAULT 'out',
                ok INTEGER NOT NULL DEFAULT 1,
                vars_json TEXT NOT NULL,
                completed_nodes_json TEXT NOT NULL,
                ts REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_checkpoints_job_seq
                ON checkpoints (job_id, step_seq DESC, id DESC);
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass

    def save_job(
        self,
        *,
        job_id: str,
        project_id: str,
        plan_id: str,
        plan_name: str,
        status: str,
        plan_snapshot: dict[str, Any],
        pending_input: dict[str, Any] | None = None,
        error: str = "",
        created_at: float | None = None,
        finished_at: float | None = None,
    ) -> None:
        now = time.time()
        c_at = float(created_at if created_at is not None else now)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO jobs (
                    job_id, project_id, plan_id, plan_name, status,
                    plan_snapshot_json, pending_input_json, error,
                    created_at, updated_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    status=excluded.status,
                    pending_input_json=excluded.pending_input_json,
                    error=excluded.error,
                    updated_at=excluded.updated_at,
                    finished_at=COALESCE(excluded.finished_at, jobs.finished_at)
                """,
                (
                    job_id,
                    project_id,
                    plan_id,
                    plan_name,
                    status,
                    _safe_json_dumps(plan_snapshot),
                    _safe_json_dumps(pending_input) if pending_input is not None else None,
                    str(error or ""),
                    c_at,
                    now,
                    finished_at,
                ),
            )
            self._conn.commit()

    def update_job_status(
        self,
        job_id: str,
        status: str,
        *,
        pending_input: dict[str, Any] | None = None,
        error: str | None = None,
        finished_at: float | None = None,
    ) -> None:
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                UPDATE jobs
                   SET status = ?,
                       pending_input_json = ?,
                       error = COALESCE(?, error),
                       updated_at = ?,
                       finished_at = COALESCE(?, finished_at)
                 WHERE job_id = ?
                """,
                (
                    status,
                    _safe_json_dumps(pending_input) if pending_input is not None else None,
                    error,
                    now,
                    finished_at,
                    job_id,
                ),
            )
            self._conn.commit()

    def _row_to_job(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "job_id": row["job_id"],
            "project_id": row["project_id"],
            "plan_id": row["plan_id"],
            "plan_name": row["plan_name"],
            "status": row["status"],
            "plan_snapshot": _safe_json_loads(row["plan_snapshot_json"], {}),
            "pending_input": _safe_json_loads(row["pending_input_json"], None),
            "error": row["error"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "finished_at": row["finished_at"],
        }

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_job(row) if row is not None else None

    def list_recoverable_jobs(self, project_id: str | None = None) -> list[dict[str, Any]]:
        """列出可续跑的任务（服务异常退出时停留在 running / waiting_input / interrupted / error）。"""
        sql = "SELECT * FROM jobs WHERE status IN ('running', 'waiting_input', 'interrupted', 'error', 'aborted')"
        args: list[Any] = []
        if project_id:
            sql += " AND project_id = ?"
            args.append(project_id)
        sql += " ORDER BY updated_at DESC"
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [self._row_to_job(r) for r in rows]

    def save_checkpoint(
        self,
        *,
        job_id: str,
        step_seq: int,
        node_id: str,
        next_port: str,
        ok: bool,
        vars_map: dict[str, Any],
        completed_nodes: dict[str, dict[str, Any]],
    ) -> None:
        clean_vars = _sanitize_vars_for_checkpoint(vars_map)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO checkpoints (
                    job_id, step_seq, node_id, next_port, ok,
                    vars_json, completed_nodes_json, ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    int(step_seq),
                    str(node_id),
                    str(next_port or "out"),
                    1 if ok else 0,
                    _safe_json_dumps(clean_vars),
                    _safe_json_dumps(completed_nodes),
                    time.time(),
                ),
            )
            self._conn.commit()

    def get_latest_checkpoint(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM checkpoints WHERE job_id = ? ORDER BY step_seq DESC, id DESC LIMIT 1",
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "job_id": row["job_id"],
            "step_seq": row["step_seq"],
            "node_id": row["node_id"],
            "next_port": row["next_port"],
            "ok": bool(row["ok"]),
            "vars": _safe_json_loads(row["vars_json"], {}),
            "completed_nodes": _safe_json_loads(row["completed_nodes_json"], {}),
            "ts": row["ts"],
        }

    def list_checkpoints(self, job_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM checkpoints WHERE job_id = ? ORDER BY step_seq ASC, id ASC",
                (job_id,),
            ).fetchall()
        return [
            {
                "job_id": r["job_id"],
                "step_seq": r["step_seq"],
                "node_id": r["node_id"],
                "next_port": r["next_port"],
                "ok": bool(r["ok"]),
                "vars": _safe_json_loads(r["vars_json"], {}),
                "completed_nodes": _safe_json_loads(r["completed_nodes_json"], {}),
                "ts": r["ts"],
            }
            for r in rows
        ]
