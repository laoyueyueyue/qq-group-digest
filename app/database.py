from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.config import DB_PATH


class Database:
    """SQLite 存储层（WAL 模式，线程安全）：存储原始群消息、总结游标、归档索引与 Token 用量。"""

    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    @contextmanager
    def _connect(self):
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    group_id TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    sender_id TEXT NOT NULL DEFAULT '',
                    sender_name TEXT NOT NULL DEFAULT '群友',
                    content TEXT NOT NULL,
                    msg_type TEXT NOT NULL DEFAULT 'text',
                    reply_to_id TEXT DEFAULT NULL,
                    reply_preview TEXT DEFAULT NULL,
                    extracted_links TEXT DEFAULT NULL,
                    timestamp INTEGER NOT NULL,
                    source TEXT NOT NULL DEFAULT 'onebot',
                    created_at INTEGER NOT NULL,
                    UNIQUE(group_id, message_id)
                );

                CREATE INDEX IF NOT EXISTS idx_messages_group_time
                    ON messages(group_id, timestamp);
                CREATE INDEX IF NOT EXISTS idx_messages_time
                    ON messages(timestamp);
                CREATE INDEX IF NOT EXISTS idx_messages_msgid
                    ON messages(group_id, message_id);

                CREATE TABLE IF NOT EXISTS group_cursors (
                    group_id TEXT PRIMARY KEY,
                    last_summary_ts INTEGER NOT NULL DEFAULT 0,
                    last_summary_at INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS summaries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    group_id TEXT NOT NULL,
                    group_name TEXT NOT NULL,
                    summary_date TEXT NOT NULL,
                    range_mode TEXT NOT NULL DEFAULT 'incremental',
                    start_ts INTEGER NOT NULL,
                    end_ts INTEGER NOT NULL,
                    message_count INTEGER NOT NULL DEFAULT 0,
                    cleaned_count INTEGER NOT NULL DEFAULT 0,
                    model TEXT NOT NULL DEFAULT '',
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    archive_path TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_summaries_group_date
                    ON summaries(group_id, summary_date DESC);

                CREATE TABLE IF NOT EXISTS token_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_type TEXT NOT NULL,
                    group_id TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    prompt_tokens INTEGER NOT NULL DEFAULT 0,
                    completion_tokens INTEGER NOT NULL DEFAULT 0,
                    total_tokens INTEGER NOT NULL DEFAULT 0,
                    duration_ms INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_token_usage_time
                    ON token_usage(created_at DESC);
                """
            )
            # 无损迁移旧数据库：为历史 summaries 表补充 range_mode 列
            cols = {row[1] for row in conn.execute("PRAGMA table_info(summaries)").fetchall()}
            if "range_mode" not in cols:
                conn.execute("ALTER TABLE summaries ADD COLUMN range_mode TEXT NOT NULL DEFAULT 'incremental'")

    # ---------- 原始消息操作 ----------

    def save_message(
        self,
        group_id: str,
        message_id: str,
        sender_id: str,
        sender_name: str,
        content: str,
        timestamp: int,
        msg_type: str = "text",
        reply_to_id: Optional[str] = None,
        reply_preview: Optional[str] = None,
        extracted_links: Optional[str] = None,
        source: str = "onebot",
    ) -> bool:
        """保存单条消息，若 (group_id, message_id) 已存在则忽略。返回是否新插入。"""
        now = int(time.time())
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO messages (
                    group_id, message_id, sender_id, sender_name, content,
                    msg_type, reply_to_id, reply_preview, extracted_links,
                    timestamp, source, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(group_id),
                    str(message_id),
                    str(sender_id),
                    sender_name or "群友",
                    content,
                    msg_type,
                    reply_to_id,
                    reply_preview,
                    extracted_links,
                    int(timestamp),
                    source,
                    now,
                ),
            )
            return cur.rowcount > 0

    def save_messages_bulk(self, items: Iterable[Dict[str, Any]]) -> Tuple[int, int]:
        """批量插入消息（自动去重；若旧消息含未解析的 '[表情]' 占位且新解析已还原，则原地升级）。返回 (新增/更新条数, 跳过重复条数)。"""
        now = int(time.time())
        inserted = 0
        total = 0
        with self._connect() as conn:
            for item in items:
                total += 1
                gid = str(item["group_id"])
                mid = str(item["message_id"])
                new_content = item["content"]
                new_type = item.get("msg_type", "text")
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO messages (
                        group_id, message_id, sender_id, sender_name, content,
                        msg_type, reply_to_id, reply_preview, extracted_links,
                        timestamp, source, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        gid,
                        mid,
                        str(item.get("sender_id", "")),
                        item.get("sender_name") or "群友",
                        new_content,
                        new_type,
                        item.get("reply_to_id"),
                        item.get("reply_preview"),
                        item.get("extracted_links"),
                        int(item["timestamp"]),
                        item.get("source", "import"),
                        now,
                    ),
                )
                if cur.rowcount > 0:
                    inserted += 1
                elif "[表情]" not in new_content:
                    # 原地升级旧版存成 '[表情]' 的历史记录
                    upd = conn.execute(
                        """
                        UPDATE messages
                        SET content = ?, msg_type = ?
                        WHERE group_id = ? AND message_id = ? AND content LIKE '%[表情]%'
                        """,
                        (new_content, new_type, gid, mid),
                    )
                    if upd.rowcount > 0:
                        inserted += 1
        return inserted, total - inserted

    def get_message_by_id(self, group_id: str, message_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM messages WHERE group_id = ? AND message_id = ? LIMIT 1",
                (str(group_id), str(message_id)),
            ).fetchone()
            return dict(row) if row else None

    def get_messages(
        self,
        group_id: str,
        start_ts: int,
        end_ts: int,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        sql = (
            "SELECT * FROM messages WHERE group_id = ? AND timestamp >= ? AND timestamp <= ? "
            "ORDER BY timestamp ASC, id ASC"
        )
        params: List[Any] = [str(group_id), int(start_ts), int(end_ts)]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def get_recent_messages(self, group_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM messages WHERE group_id = ? ORDER BY timestamp DESC, id DESC LIMIT ?",
                (str(group_id), int(limit)),
            ).fetchall()
            return [dict(r) for r in reversed(rows)]

    def search_messages(
        self,
        group_id: str,
        keywords: List[str],
        days: int = 7,
        limit: int = 300,
    ) -> List[Dict[str, Any]]:
        cutoff = int(time.time()) - days * 86400
        with self._connect() as conn:
            if not keywords:
                rows = conn.execute(
                    "SELECT * FROM messages WHERE group_id = ? AND timestamp >= ? "
                    "ORDER BY timestamp DESC LIMIT ?",
                    (str(group_id), cutoff, int(limit)),
                ).fetchall()
                return [dict(r) for r in reversed(rows)]

            like_clauses = []
            params: List[Any] = [str(group_id), cutoff]
            for kw in keywords[:8]:
                like_clauses.append("(content LIKE ? OR sender_name LIKE ? OR extracted_links LIKE ?)")
                pattern = f"%{kw}%"
                params.extend([pattern, pattern, pattern])

            sql = (
                f"SELECT * FROM messages WHERE group_id = ? AND timestamp >= ? "
                f"AND ({' OR '.join(like_clauses)}) ORDER BY timestamp DESC LIMIT ?"
            )
            params.append(int(limit))
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in reversed(rows)]

    def cleanup_old_messages(self, retention_days: int = 7) -> int:
        """删除超过 retention_days 天的原始聊天记录，返回删除条数。"""
        cutoff = int(time.time()) - max(1, int(retention_days)) * 86400
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM messages WHERE timestamp < ?", (cutoff,))
            deleted = cur.rowcount
        return deleted

    def get_all_messages_for_export(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM messages ORDER BY group_id ASC, timestamp ASC, id ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_earliest_message_ts(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT MIN(timestamp) FROM messages").fetchone()
            return int(row[0]) if row and row[0] else 0

    def get_total_message_count(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) FROM messages").fetchone()
            return int(row[0]) if row else 0

    def get_group_stats(self, group_id: str) -> Dict[str, Any]:
        now = datetime.now()
        today_start = int(datetime(now.year, now.month, now.day).timestamp())
        cursor = self.get_last_summary_ts(group_id)
        with self._connect() as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE group_id = ?", (str(group_id),)
            ).fetchone()[0]
            today_cnt = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE group_id = ? AND timestamp >= ?",
                (str(group_id), today_start),
            ).fetchone()[0]
            unread_cnt = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE group_id = ? AND timestamp > ?",
                (str(group_id), cursor),
            ).fetchone()[0]
            last_msg_row = conn.execute(
                "SELECT MAX(timestamp) FROM messages WHERE group_id = ?",
                (str(group_id),),
            ).fetchone()
            last_msg_ts = last_msg_row[0] if last_msg_row and last_msg_row[0] else 0
            archive_cnt = conn.execute(
                "SELECT COUNT(*) FROM summaries WHERE group_id = ?",
                (str(group_id),),
            ).fetchone()[0]
        return {
            "group_id": str(group_id),
            "total_messages_7d": total,
            "today_messages": today_cnt,
            "pending_messages": unread_cnt,
            "last_message_ts": last_msg_ts,
            "last_summary_ts": cursor,
            "archive_count": archive_cnt,
        }

    # ---------- 增量总结游标 ----------

    def get_last_summary_ts(self, group_id: str) -> int:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT last_summary_ts FROM group_cursors WHERE group_id = ?",
                (str(group_id),),
            ).fetchone()
            return int(row["last_summary_ts"]) if row else 0

    def update_last_summary_ts(self, group_id: str, end_ts: int) -> None:
        now = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO group_cursors (group_id, last_summary_ts, last_summary_at)
                VALUES (?, ?, ?)
                ON CONFLICT(group_id) DO UPDATE SET
                    last_summary_ts = MAX(group_cursors.last_summary_ts, excluded.last_summary_ts),
                    last_summary_at = excluded.last_summary_at
                """,
                (str(group_id), int(end_ts), now),
            )

    # ---------- 总结归档索引 ----------

    def find_summaries_by_mode(
        self, group_id: str, summary_date: str, range_mode: str
    ) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM summaries
                WHERE group_id = ? AND summary_date = ? AND range_mode = ?
                ORDER BY created_at DESC, id DESC
                """,
                (str(group_id), summary_date, range_mode),
            ).fetchall()
            return [dict(r) for r in rows]

    def save_summary_record(
        self,
        group_id: str,
        group_name: str,
        summary_date: str,
        start_ts: int,
        end_ts: int,
        message_count: int,
        cleaned_count: int,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        archive_path: str,
        content: str,
        range_mode: str = "incremental",
    ) -> int:
        now = int(time.time())
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO summaries (
                    group_id, group_name, summary_date, range_mode, start_ts, end_ts,
                    message_count, cleaned_count, model,
                    prompt_tokens, completion_tokens, total_tokens,
                    archive_path, content, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(group_id),
                    group_name,
                    summary_date,
                    range_mode,
                    int(start_ts),
                    int(end_ts),
                    int(message_count),
                    int(cleaned_count),
                    model,
                    int(prompt_tokens),
                    int(completion_tokens),
                    int(total_tokens),
                    archive_path,
                    content,
                    now,
                ),
            )
            return int(cur.lastrowid)

    def update_summary_record(
        self,
        summary_id: int,
        *,
        group_name: str,
        start_ts: int,
        end_ts: int,
        message_count: int,
        cleaned_count: int,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        archive_path: str,
        content: str,
    ) -> int:
        now = int(time.time())
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE summaries
                SET group_name = ?, start_ts = ?, end_ts = ?,
                    message_count = ?, cleaned_count = ?, model = ?,
                    prompt_tokens = ?, completion_tokens = ?, total_tokens = ?,
                    archive_path = ?, content = ?, created_at = ?
                WHERE id = ?
                """,
                (
                    group_name,
                    int(start_ts),
                    int(end_ts),
                    int(message_count),
                    int(cleaned_count),
                    model,
                    int(prompt_tokens),
                    int(completion_tokens),
                    int(total_tokens),
                    archive_path,
                    content,
                    now,
                    int(summary_id),
                ),
            )
        return int(summary_id)

    def list_summaries(
        self,
        group_id: Optional[str] = None,
        keyword: Optional[str] = None,
        range_mode: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        clauses = []
        params: List[Any] = []
        if group_id:
            clauses.append("group_id = ?")
            params.append(str(group_id))
        if range_mode:
            rm = range_mode.strip().lower()
            if rm == "other":
                clauses.append("range_mode != 'today'")
            elif rm != "all":
                clauses.append("range_mode = ?")
                params.append(rm)
        if keyword:
            clauses.append("(content LIKE ? OR group_name LIKE ? OR summary_date LIKE ?)")
            kw = f"%{keyword}%"
            params.extend([kw, kw, kw])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM summaries {where} ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit))
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def get_summary_by_id(self, summary_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM summaries WHERE id = ?", (int(summary_id),)
            ).fetchone()
            return dict(row) if row else None

    def delete_summary(self, summary_id: int) -> Optional[Dict[str, Any]]:
        record = self.get_summary_by_id(summary_id)
        if not record:
            return None
        with self._connect() as conn:
            conn.execute("DELETE FROM summaries WHERE id = ?", (int(summary_id),))
        return record

    # ---------- Token 消耗统计 ----------

    def record_token_usage(
        self,
        task_type: str,
        group_id: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        duration_ms: int,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO token_usage (
                    task_type, group_id, model, prompt_tokens,
                    completion_tokens, total_tokens, duration_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_type,
                    str(group_id),
                    model,
                    int(prompt_tokens),
                    int(completion_tokens),
                    int(total_tokens),
                    int(duration_ms),
                    int(time.time()),
                ),
            )

    def get_token_stats(self) -> Dict[str, Any]:
        now = datetime.now()
        today_start = int(datetime(now.year, now.month, now.day).timestamp())
        week_start = int((now - timedelta(days=7)).timestamp())
        with self._connect() as conn:
            today = conn.execute(
                "SELECT COALESCE(SUM(total_tokens), 0), COUNT(*) FROM token_usage WHERE created_at >= ?",
                (today_start,),
            ).fetchone()
            week = conn.execute(
                "SELECT COALESCE(SUM(total_tokens), 0), COUNT(*) FROM token_usage WHERE created_at >= ?",
                (week_start,),
            ).fetchone()
            all_time = conn.execute(
                "SELECT COALESCE(SUM(total_tokens), 0), COUNT(*) FROM token_usage"
            ).fetchone()
        return {
            "today_tokens": int(today[0]),
            "today_calls": int(today[1]),
            "week_tokens": int(week[0]),
            "week_calls": int(week[1]),
            "total_tokens": int(all_time[0]),
            "total_calls": int(all_time[1]),
        }


db = Database()
