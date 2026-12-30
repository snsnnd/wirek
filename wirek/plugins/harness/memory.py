# -*- coding: utf-8 -*-
"""Harness 长期记忆存储（零外部依赖 SQLite WAL，支持中英文关键词+标签检索与跨会话持久化）。"""

from __future__ import annotations

from contextlib import contextmanager
import json
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Iterator

_TOKEN_ASCII_RE = re.compile(r"[a-z0-9_]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")


def _tokenize(text: str) -> set[str]:
    """轻量中英文分词：英文/数字按词切分，中文按单字+双字切分（零外部依赖）。"""
    s = str(text or "").lower()
    tokens: set[str] = set(_TOKEN_ASCII_RE.findall(s))
    for seg in _CJK_RE.findall(s):
        for ch in seg:
            tokens.add(ch)
        for i in range(len(seg) - 1):
            tokens.add(seg[i : i + 2])
    return tokens


def _normalize_tags(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [x.strip() for x in re.split(r"[,;\s]+", raw) if x.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = [str(x).strip() for x in raw if str(x).strip()]
    else:
        items = [str(raw).strip()] if str(raw).strip() else []
    return list(dict.fromkeys(items))


class HarnessMemoryStore:
    """项目级长期记忆库（落盘在 `<storage_dir>/memory.sqlite3`）。"""

    _locks_guard = threading.Lock()
    _path_locks: dict[str, threading.RLock] = {}

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        key = str(self.db_path)
        with self._locks_guard:
            lock = self._path_locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._path_locks[key] = lock
        self._lock = lock
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS memories (
                        id TEXT PRIMARY KEY,
                        namespace TEXT NOT NULL DEFAULT 'default',
                        mem_key TEXT NOT NULL DEFAULT '',
                        content TEXT NOT NULL,
                        tags TEXT NOT NULL DEFAULT '[]',
                        importance REAL NOT NULL DEFAULT 1.0,
                        hit_count INTEGER NOT NULL DEFAULT 0,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL
                    )
                    """
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_memories_ns_updated ON memories(namespace, updated_at DESC)"
                )
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_memories_ns_key ON memories(namespace, mem_key)"
                )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        try:
            tags = json.loads(row["tags"] or "[]")
            if not isinstance(tags, list):
                tags = []
        except Exception:
            tags = []
        return {
            "id": row["id"],
            "namespace": row["namespace"],
            "key": row["mem_key"],
            "content": row["content"],
            "tags": tags,
            "importance": float(row["importance"]),
            "hit_count": int(row["hit_count"]),
            "created_at": float(row["created_at"]),
            "updated_at": float(row["updated_at"]),
        }

    def store(
        self,
        content: str,
        *,
        namespace: str = "default",
        key: str = "",
        tags: Any = None,
        importance: float = 1.0,
    ) -> dict[str, Any]:
        text = str(content or "").strip()
        if not text:
            raise ValueError("记忆内容 content 不能为空")
        ns = str(namespace or "default").strip() or "default"
        mem_key = str(key or "").strip()
        norm_tags = _normalize_tags(tags)
        imp = max(0.1, min(10.0, float(importance if importance is not None else 1.0)))
        now = time.time()

        with self._lock:
            with self._connect() as conn:
                existing = None
                if mem_key:
                    existing = conn.execute(
                        "SELECT * FROM memories WHERE namespace = ? AND mem_key = ? LIMIT 1",
                        (ns, mem_key),
                    ).fetchone()
                if existing is not None:
                    mem_id = existing["id"]
                    conn.execute(
                        """
                        UPDATE memories
                        SET content = ?, tags = ?, importance = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (text, json.dumps(norm_tags, ensure_ascii=False), imp, now, mem_id),
                    )
                    row = conn.execute("SELECT * FROM memories WHERE id = ?", (mem_id,)).fetchone()
                    out = self._row_to_dict(row)
                    out["updated"] = True
                    return out

                mem_id = f"mem_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    """
                    INSERT INTO memories (id, namespace, mem_key, content, tags, importance, hit_count, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (mem_id, ns, mem_key, text, json.dumps(norm_tags, ensure_ascii=False), imp, now, now),
                )
                row = conn.execute("SELECT * FROM memories WHERE id = ?", (mem_id,)).fetchone()
                out = self._row_to_dict(row)
                out["updated"] = False
                return out

    def list_items(
        self,
        *,
        namespace: str = "default",
        tags: Any = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        ns = str(namespace or "default").strip() or "default"
        req_tags = set(_normalize_tags(tags))
        lim = max(1, min(500, int(limit or 50)))
        with self._lock:
            with self._connect() as conn:
                if ns == "*":
                    rows = conn.execute(
                        "SELECT * FROM memories ORDER BY importance DESC, updated_at DESC LIMIT ?",
                        (lim * 2,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM memories WHERE namespace = ? ORDER BY importance DESC, updated_at DESC LIMIT ?",
                        (ns, lim * 2),
                    ).fetchall()
        items = [self._row_to_dict(r) for r in rows]
        if req_tags:
            items = [it for it in items if req_tags.issubset(set(it["tags"]))]
        return items[:lim]

    def recall(
        self,
        query: str = "",
        *,
        namespace: str = "default",
        tags: Any = None,
        top_k: int = 5,
    ) -> list[dict[str, Any]]:
        ns = str(namespace or "default").strip() or "default"
        req_tags = set(_normalize_tags(tags))
        k = max(1, min(50, int(top_k or 5)))
        q_raw = str(query or "").strip().lower()
        q_tokens = _tokenize(q_raw)

        with self._lock:
            with self._connect() as conn:
                if ns == "*":
                    rows = conn.execute(
                        "SELECT * FROM memories ORDER BY updated_at DESC LIMIT 1000"
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM memories WHERE namespace = ? ORDER BY updated_at DESC LIMIT 1000",
                        (ns,),
                    ).fetchall()

                scored: list[tuple[float, dict[str, Any]]] = []
                for r in rows:
                    item = self._row_to_dict(r)
                    item_tags = set(item["tags"])
                    if req_tags and not req_tags.issubset(item_tags):
                        continue
                    if not q_tokens:
                        score = item["importance"]
                    else:
                        doc_text = f"{item['key']} {' '.join(item['tags'])} {item['content']}".lower()
                        doc_tokens = _tokenize(doc_text)
                        overlap = len(q_tokens & doc_tokens)
                        if overlap == 0 and q_raw not in doc_text:
                            continue
                        ratio = overlap / max(1, len(q_tokens))
                        exact_bonus = 0.6 if (q_raw and q_raw in doc_text) else 0.0
                        tag_bonus = 0.3 if (q_tokens & _tokenize(" ".join(item["tags"]))) else 0.0
                        score = (ratio + exact_bonus + tag_bonus) * (0.7 + 0.3 * item["importance"])
                    item["score"] = round(score, 4)
                    scored.append((score, item))

                scored.sort(key=lambda pair: (pair[0], pair[1]["updated_at"]), reverse=True)
                picked = [it for _, it in scored[:k]]
                if picked:
                    conn.executemany(
                        "UPDATE memories SET hit_count = hit_count + 1 WHERE id = ?",
                        [(it["id"],) for it in picked],
                    )
                    for it in picked:
                        it["hit_count"] += 1
                return picked

    def delete(
        self,
        *,
        mem_id: str = "",
        key: str = "",
        namespace: str = "default",
    ) -> int:
        mid = str(mem_id or "").strip()
        mkey = str(key or "").strip()
        ns = str(namespace or "default").strip() or "default"
        if not mid and not mkey:
            raise ValueError("删除记忆必须提供 id 或 key")
        with self._lock:
            with self._connect() as conn:
                if mid:
                    cur = conn.execute("DELETE FROM memories WHERE id = ?", (mid,))
                else:
                    cur = conn.execute(
                        "DELETE FROM memories WHERE id = ? OR (namespace = ? AND mem_key = ?)",
                        (mkey, ns, mkey),
                    )
                return int(cur.rowcount or 0)


def format_memories_for_context(items: list[dict[str, Any]], *, namespace: str = "default") -> str:
    """将命中的长期记忆格式化为简洁的 System 注入块。"""
    if not items:
        return ""
    lines = [f"[长期记忆 · namespace={namespace}]"]
    for it in items:
        prefix = f"- ({it['key']}) " if it.get("key") else "- "
        tag_s = f" [{', '.join(it['tags'])}]" if it.get("tags") else ""
        lines.append(f"{prefix}{it['content']}{tag_s}")
    return "\n".join(lines)
