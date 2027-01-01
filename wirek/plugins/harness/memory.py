# -*- coding: utf-8 -*-
"""Harness 长期记忆存储（零外部依赖 SQLite WAL + FTS5 BM25 全文检索 + 中英文混合召回与去重写入）。"""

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


def _fts_index_text(mem_key: str, tags: list[str], content: str) -> str:
    """构造 FTS5 索引文本：保留原始词项并附加中文双字切分，使 BM25 同时精准覆盖中英文。"""
    raw = f"{mem_key} {' '.join(tags)} {content}".strip()
    cjk_bigrams: list[str] = []
    for seg in _CJK_RE.findall(raw):
        if len(seg) >= 2:
            for i in range(len(seg) - 1):
                cjk_bigrams.append(seg[i : i + 2])
        else:
            cjk_bigrams.append(seg)
    return raw + (" " + " ".join(cjk_bigrams) if cjk_bigrams else "")


def _build_fts_query(query: str) -> str:
    """把用户输入安全转成 FTS5 OR 查询，避免特殊符号触发 FTS 语法错误。"""
    terms: list[str] = []
    q = str(query or "").strip().lower()
    for w in _TOKEN_ASCII_RE.findall(q):
        if w not in terms:
            terms.append(w)
    for seg in _CJK_RE.findall(q):
        if len(seg) >= 2:
            for i in range(len(seg) - 1):
                bg = seg[i : i + 2]
                if bg not in terms:
                    terms.append(bg)
        elif seg not in terms:
            terms.append(seg)
    if not terms:
        return ""
    return " OR ".join(f'"{t}"' for t in terms[:24])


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
    """项目级长期记忆库（落盘在 `<storage_dir>/memory.sqlite3`，支持 FTS5 BM25 混合召回）。"""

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
        self._fts_enabled = False
        self._init_schema()

    @property
    def fts_enabled(self) -> bool:
        return self._fts_enabled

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
                try:
                    conn.execute(
                        """
                        CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                            mem_id UNINDEXED,
                            namespace UNINDEXED,
                            body,
                            tokenize='unicode61'
                        )
                        """
                    )
                    self._fts_enabled = True
                    # 为既有库自动回填 FTS 索引
                    total_m = conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
                    total_f = conn.execute("SELECT COUNT(*) FROM memories_fts").fetchone()[0]
                    if total_m != total_f:
                        conn.execute("DELETE FROM memories_fts")
                        rows = conn.execute("SELECT id, namespace, mem_key, tags, content FROM memories").fetchall()
                        for r in rows:
                            try:
                                tags = json.loads(r["tags"] or "[]")
                                if not isinstance(tags, list):
                                    tags = []
                            except Exception:
                                tags = []
                            conn.execute(
                                "INSERT INTO memories_fts(mem_id, namespace, body) VALUES (?, ?, ?)",
                                (r["id"], r["namespace"], _fts_index_text(r["mem_key"], tags, r["content"])),
                            )
                except sqlite3.OperationalError:
                    self._fts_enabled = False

    def _sync_fts_upsert(self, conn: sqlite3.Connection, mem_id: str, ns: str, mem_key: str, tags: list[str], content: str) -> None:
        if not self._fts_enabled:
            return
        try:
            conn.execute("DELETE FROM memories_fts WHERE mem_id = ?", (mem_id,))
            conn.execute(
                "INSERT INTO memories_fts(mem_id, namespace, body) VALUES (?, ?, ?)",
                (mem_id, ns, _fts_index_text(mem_key, tags, content)),
            )
        except sqlite3.OperationalError:
            pass

    def _sync_fts_delete(self, conn: sqlite3.Connection, mem_ids: list[str]) -> None:
        if not self._fts_enabled or not mem_ids:
            return
        try:
            conn.executemany("DELETE FROM memories_fts WHERE mem_id = ?", [(mid,) for mid in mem_ids])
        except sqlite3.OperationalError:
            pass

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
        dedup_threshold: float = 0.0,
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
                deduped = False
                if mem_key:
                    existing = conn.execute(
                        "SELECT * FROM memories WHERE namespace = ? AND mem_key = ? LIMIT 1",
                        (ns, mem_key),
                    ).fetchone()
                elif dedup_threshold and float(dedup_threshold) > 0:
                    thresh = min(1.0, max(0.5, float(dedup_threshold)))
                    new_toks = _tokenize(text)
                    if new_toks:
                        cand_rows = conn.execute(
                            "SELECT * FROM memories WHERE namespace = ? ORDER BY updated_at DESC LIMIT 200",
                            (ns,),
                        ).fetchall()
                        best_sim = 0.0
                        best_row = None
                        for cr in cand_rows:
                            old_toks = _tokenize(cr["content"])
                            if not old_toks:
                                continue
                            sim = len(new_toks & old_toks) / max(1, len(new_toks | old_toks))
                            if sim >= thresh and sim > best_sim:
                                best_sim = sim
                                best_row = cr
                        if best_row is not None:
                            existing = best_row
                            deduped = True
                            old_item = self._row_to_dict(best_row)
                            norm_tags = list(dict.fromkeys([*old_item["tags"], *norm_tags]))

                if existing is not None:
                    mem_id = existing["id"]
                    eff_key = mem_key or existing["mem_key"]
                    conn.execute(
                        """
                        UPDATE memories
                        SET content = ?, tags = ?, importance = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (text, json.dumps(norm_tags, ensure_ascii=False), imp, now, mem_id),
                    )
                    self._sync_fts_upsert(conn, mem_id, ns, eff_key, norm_tags, text)
                    row = conn.execute("SELECT * FROM memories WHERE id = ?", (mem_id,)).fetchone()
                    out = self._row_to_dict(row)
                    out["updated"] = True
                    if deduped:
                        out["deduped"] = True
                    return out

                mem_id = f"mem_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    """
                    INSERT INTO memories (id, namespace, mem_key, content, tags, importance, hit_count, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (mem_id, ns, mem_key, text, json.dumps(norm_tags, ensure_ascii=False), imp, now, now),
                )
                self._sync_fts_upsert(conn, mem_id, ns, mem_key, norm_tags, text)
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
        fts_scores: dict[str, float] = {}

        with self._lock:
            with self._connect() as conn:
                if self._fts_enabled and q_raw:
                    fts_q = _build_fts_query(q_raw)
                    if fts_q:
                        try:
                            if ns == "*":
                                frows = conn.execute(
                                    "SELECT mem_id, bm25(memories_fts) AS rank FROM memories_fts WHERE memories_fts MATCH ? ORDER BY rank LIMIT 200",
                                    (fts_q,),
                                ).fetchall()
                            else:
                                frows = conn.execute(
                                    "SELECT mem_id, bm25(memories_fts) AS rank FROM memories_fts WHERE namespace = ? AND memories_fts MATCH ? ORDER BY rank LIMIT 200",
                                    (ns, fts_q),
                                ).fetchall()
                            for fr in frows:
                                # sqlite bm25() 越小（越负）相关性越高，归一化为正分 (0, 1.5]
                                raw_r = float(fr["rank"])
                                fts_scores[str(fr["mem_id"])] = 1.5 / (1.0 + max(0.0, 1.0 + raw_r))
                        except sqlite3.OperationalError:
                            fts_scores = {}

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
                        bm25_bonus = fts_scores.get(item["id"], 0.0)
                        if overlap == 0 and bm25_bonus == 0.0 and q_raw not in doc_text:
                            continue
                        ratio = overlap / max(1, len(q_tokens))
                        exact_bonus = 0.6 if (q_raw and q_raw in doc_text) else 0.0
                        tag_bonus = 0.3 if (q_tokens & _tokenize(" ".join(item["tags"]))) else 0.0
                        score = (ratio + bm25_bonus + exact_bonus + tag_bonus) * (0.7 + 0.3 * item["importance"])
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
                    ids = [r["id"] for r in conn.execute("SELECT id FROM memories WHERE id = ?", (mid,)).fetchall()]
                    cur = conn.execute("DELETE FROM memories WHERE id = ?", (mid,))
                else:
                    ids = [
                        r["id"]
                        for r in conn.execute(
                            "SELECT id FROM memories WHERE id = ? OR (namespace = ? AND mem_key = ?)",
                            (mkey, ns, mkey),
                        ).fetchall()
                    ]
                    cur = conn.execute(
                        "DELETE FROM memories WHERE id = ? OR (namespace = ? AND mem_key = ?)",
                        (mkey, ns, mkey),
                    )
                self._sync_fts_delete(conn, ids)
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
