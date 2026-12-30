# -*- coding: utf-8 -*-
"""Wirek 轻量后台 Trigger 调度器（零外部依赖，SQLite WAL 持久化）。

支持三种自主驱动模式：
1. 延迟单次唤醒（kind="once", delay_s>0）：例如 Agent 预约 30 分钟后复查；
2. 周期心跳调度（kind="interval", interval_s>0）：定时巡检、回归或持续推进；
3. 目标达成自动停机（stop_on_success=True）：配合周期调度与验收钩子，未达标时自动按间隔重试，
   一旦 Flow 返回 summary.ok=True 即自动标记 completed 并停止继续触发。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Iterator


class TriggerStore:
    """SQLite WAL 持久化的 Trigger 元数据表。"""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=5000")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS triggers (
                        id TEXT PRIMARY KEY,
                        project_id TEXT NOT NULL,
                        flow_id TEXT NOT NULL,
                        env TEXT NOT NULL DEFAULT '',
                        vars_json TEXT NOT NULL DEFAULT '{}',
                        kind TEXT NOT NULL DEFAULT 'once',
                        delay_s REAL NOT NULL DEFAULT 0.0,
                        interval_s REAL NOT NULL DEFAULT 0.0,
                        max_runs INTEGER NOT NULL DEFAULT 1,
                        stop_on_success INTEGER NOT NULL DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'active',
                        run_count INTEGER NOT NULL DEFAULT 0,
                        next_run_at REAL NOT NULL,
                        last_run_at REAL,
                        last_run_id TEXT NOT NULL DEFAULT '',
                        last_ok INTEGER,
                        last_error TEXT NOT NULL DEFAULT '',
                        note TEXT NOT NULL DEFAULT '',
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_triggers_due ON triggers(status, next_run_at)"
                )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        try:
            vars_obj = json.loads(row["vars_json"] or "{}")
            if not isinstance(vars_obj, dict):
                vars_obj = {}
        except Exception:
            vars_obj = {}
        return {
            "id": row["id"],
            "project_id": row["project_id"],
            "flow_id": row["flow_id"],
            "env": row["env"],
            "vars": vars_obj,
            "kind": row["kind"],
            "delay_s": float(row["delay_s"]),
            "interval_s": float(row["interval_s"]),
            "max_runs": int(row["max_runs"]),
            "stop_on_success": bool(row["stop_on_success"]),
            "status": row["status"],
            "run_count": int(row["run_count"]),
            "next_run_at": float(row["next_run_at"]),
            "last_run_at": float(row["last_run_at"]) if row["last_run_at"] is not None else None,
            "last_run_id": row["last_run_id"],
            "last_ok": None if row["last_ok"] is None else bool(row["last_ok"]),
            "last_error": row["last_error"],
            "note": row["note"],
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    def create(
        self,
        *,
        project_id: str,
        flow_id: str,
        env: str = "",
        vars_override: dict[str, Any] | None = None,
        delay_s: float = 0.0,
        interval_s: float = 0.0,
        max_runs: int | None = None,
        stop_on_success: bool = False,
        note: str = "",
    ) -> dict[str, Any]:
        pid = str(project_id or "").strip() or "default"
        fid = str(flow_id or "").strip()
        if not fid:
            raise ValueError("flow_id 不能为空")
        d_s = max(0.0, float(delay_s or 0.0))
        i_s = max(0.0, float(interval_s or 0.0))
        kind = "interval" if i_s > 0 else "once"
        if max_runs is None:
            m_runs = 0 if kind == "interval" else 1
        else:
            m_runs = max(0, int(max_runs))
            if kind == "once" and m_runs == 0:
                m_runs = 1
        now = time.time()
        next_at = now + (d_s if d_s > 0 else (i_s if kind == "interval" and d_s == 0 else 0.0))
        tid = f"trg_{uuid.uuid4().hex[:12]}"
        vars_json = json.dumps(vars_override if isinstance(vars_override, dict) else {}, ensure_ascii=False)
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO triggers (
                        id, project_id, flow_id, env, vars_json, kind,
                        delay_s, interval_s, max_runs, stop_on_success,
                        status, run_count, next_run_at, last_run_at,
                        last_run_id, last_ok, last_error, note, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', 0, ?, NULL, '', NULL, '', ?, ?, ?)
                    """,
                    (
                        tid, pid, fid, str(env or "").strip(), vars_json, kind,
                        d_s, i_s, m_runs, 1 if stop_on_success else 0,
                        next_at, str(note or "").strip(), now, now,
                    ),
                )
                row = conn.execute("SELECT * FROM triggers WHERE id = ?", (tid,)).fetchone()
                return self._row_to_dict(row)

    def get(self, trigger_id: str) -> dict[str, Any] | None:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM triggers WHERE id = ?", (str(trigger_id).strip(),)).fetchone()
                return self._row_to_dict(row) if row is not None else None

    def list_triggers(
        self,
        *,
        project_id: str = "",
        status: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if str(project_id or "").strip():
            clauses.append("project_id = ?")
            params.append(str(project_id).strip())
        if str(status or "").strip():
            clauses.append("status = ?")
            params.append(str(status).strip())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM triggers {where} ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, min(500, int(limit or 100))))
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(sql, tuple(params)).fetchall()
                return [self._row_to_dict(r) for r in rows]

    def cancel(self, trigger_id: str) -> dict[str, Any] | None:
        tid = str(trigger_id or "").strip()
        if not tid:
            return None
        now = time.time()
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM triggers WHERE id = ?", (tid,)).fetchone()
                if row is None:
                    return None
                if row["status"] == "active":
                    conn.execute(
                        "UPDATE triggers SET status = 'cancelled', updated_at = ? WHERE id = ?",
                        (now, tid),
                    )
                    row = conn.execute("SELECT * FROM triggers WHERE id = ?", (tid,)).fetchone()
                return self._row_to_dict(row)

    def list_due(self, now: float | None = None) -> list[dict[str, Any]]:
        ts = time.time() if now is None else float(now)
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM triggers WHERE status = 'active' AND next_run_at <= ? ORDER BY next_run_at ASC",
                    (ts,),
                ).fetchall()
                return [self._row_to_dict(r) for r in rows]

    def next_due_at(self) -> float | None:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT MIN(next_run_at) AS m FROM triggers WHERE status = 'active'"
                ).fetchone()
                return float(row["m"]) if row is not None and row["m"] is not None else None

    def record_execution(
        self,
        trigger_id: str,
        *,
        run_id: str = "",
        ok: bool,
        error: str = "",
    ) -> dict[str, Any] | None:
        now = time.time()
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT * FROM triggers WHERE id = ?", (trigger_id,)).fetchone()
                if row is None:
                    return None
                cur_status = str(row["status"])
                new_count = int(row["run_count"]) + 1
                kind = str(row["kind"])
                max_runs = int(row["max_runs"])
                interval_s = float(row["interval_s"])
                stop_on_success = bool(row["stop_on_success"])

                if cur_status != "active":
                    new_status = cur_status
                    next_at = float(row["next_run_at"])
                elif stop_on_success and ok:
                    new_status = "completed"
                    next_at = now
                elif kind == "once" or (max_runs > 0 and new_count >= max_runs):
                    new_status = "completed"
                    next_at = now
                else:
                    new_status = "active"
                    next_at = now + max(0.05, interval_s)

                conn.execute(
                    """
                    UPDATE triggers
                    SET status = ?, run_count = ?, next_run_at = ?,
                        last_run_at = ?, last_run_id = ?, last_ok = ?,
                        last_error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        new_status,
                        new_count,
                        next_at,
                        now,
                        str(run_id or ""),
                        1 if ok else 0,
                        str(error or "")[:1000],
                        now,
                        trigger_id,
                    ),
                )
                updated = conn.execute("SELECT * FROM triggers WHERE id = ?", (trigger_id,)).fetchone()
                return self._row_to_dict(updated)


class TriggerScheduler:
    """轻量后台守护线程调度器：按需唤醒、单 Trigger 防重入、支持优雅停机。"""

    def __init__(
        self,
        root_dir: Path,
        *,
        runner: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        poll_interval_s: float = 0.5,
        max_workers: int = 4,
    ) -> None:
        self.root_dir = Path(root_dir)
        self.store = TriggerStore(self.root_dir / ".wirek_triggers.sqlite3")
        self._runner = runner
        self._poll_interval_s = max(0.02, float(poll_interval_s))
        self._max_workers = max(1, int(max_workers))
        self._stop_ev = threading.Event()
        self._wake_ev = threading.Event()
        self._in_flight_lock = threading.Lock()
        self._in_flight: set[str] = set()
        self._thread: threading.Thread | None = None
        self._pool: ThreadPoolExecutor | None = None

    def _default_run_trigger(self, trig: dict[str, Any]) -> dict[str, Any]:
        from ..flow_store import load_flow
        from .engine import GenericEngine
        from .projects import build_project_registry
        from .registry import get_default_registry

        pid = trig["project_id"]
        fid = trig["flow_id"]
        base_reg = get_default_registry(auto_discover=True, root_dir=self.root_dir)
        eff_reg = build_project_registry(self.root_dir, pid, base_registry=base_reg)
        plan = load_flow(fid, project_id=pid, root_dir=self.root_dir)
        eff_plan = {**plan, "project_id": pid}
        if isinstance(trig.get("vars"), dict) and trig["vars"]:
            merged_vars = dict(eff_plan.get("vars") or {})
            merged_vars.update(trig["vars"])
            eff_plan["vars"] = merged_vars

        def _flow_loader(sub_fid: str) -> dict[str, Any]:
            return load_flow(sub_fid, project_id=pid, root_dir=self.root_dir)

        engine = GenericEngine(eff_reg, flow_loader=_flow_loader)
        return engine.run(
            eff_plan,
            env=str(trig.get("env") or ""),
            root_dir=self.root_dir,
            command_line=f"trigger:{trig['id']}({pid}/{fid})",
        )

    def schedule(
        self,
        *,
        project_id: str,
        flow_id: str,
        env: str = "",
        vars_override: dict[str, Any] | None = None,
        delay_s: float = 0.0,
        interval_s: float = 0.0,
        max_runs: int | None = None,
        stop_on_success: bool = False,
        note: str = "",
    ) -> dict[str, Any]:
        trig = self.store.create(
            project_id=project_id,
            flow_id=flow_id,
            env=env,
            vars_override=vars_override,
            delay_s=delay_s,
            interval_s=interval_s,
            max_runs=max_runs,
            stop_on_success=stop_on_success,
            note=note,
        )
        self._wake_ev.set()
        return trig

    def list_triggers(self, *, project_id: str = "", status: str = "", limit: int = 100) -> list[dict[str, Any]]:
        return self.store.list_triggers(project_id=project_id, status=status, limit=limit)

    def cancel(self, trigger_id: str) -> dict[str, Any] | None:
        res = self.store.cancel(trigger_id)
        self._wake_ev.set()
        return res

    def _execute_one(self, trig: dict[str, Any]) -> None:
        tid = trig["id"]
        try:
            fn = self._runner or self._default_run_trigger
            res = fn(trig) or {}
            summary = res.get("summary") if isinstance(res, dict) else {}
            ok = bool(summary.get("ok", True)) if isinstance(summary, dict) else True
            run_id = str(res.get("run_id") or "") if isinstance(res, dict) else ""
            err = "" if ok else str(summary.get("error") or res.get("error") or "flow failed")
            self.store.record_execution(tid, run_id=run_id, ok=ok, error=err)
        except Exception as exc:
            self.store.record_execution(tid, run_id="", ok=False, error=str(exc))
        finally:
            with self._in_flight_lock:
                self._in_flight.discard(tid)
            self._wake_ev.set()

    def tick_once(self) -> int:
        """检查并派发当前已到期的全部 Trigger，返回本次派发数量。"""
        due = self.store.list_due()
        dispatched = 0
        for trig in due:
            tid = trig["id"]
            with self._in_flight_lock:
                if tid in self._in_flight:
                    continue
                self._in_flight.add(tid)
            if self._pool is not None:
                self._pool.submit(self._execute_one, trig)
            else:
                self._execute_one(trig)
            dispatched += 1
        return dispatched

    def _loop(self) -> None:
        while not self._stop_ev.is_set():
            try:
                self.tick_once()
            except Exception:
                pass
            next_at = self.store.next_due_at()
            if next_at is None:
                wait_s = self._poll_interval_s
            else:
                wait_s = max(0.02, min(self._poll_interval_s, next_at - time.time()))
            self._wake_ev.wait(timeout=wait_s)
            self._wake_ev.clear()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_ev.clear()
        self._wake_ev.clear()
        self._pool = ThreadPoolExecutor(max_workers=self._max_workers, thread_name_prefix="wirek-trigger")
        self._thread = threading.Thread(target=self._loop, name="wirek-trigger-scheduler", daemon=True)
        self._thread.start()

    def stop(self, timeout_s: float = 5.0) -> None:
        self._stop_ev.set()
        self._wake_ev.set()
        if self._thread is not None:
            self._thread.join(timeout=timeout_s)
            self._thread = None
        if self._pool is not None:
            self._pool.shutdown(wait=True, cancel_futures=False)
            self._pool = None


__all__ = ["TriggerScheduler", "TriggerStore"]
