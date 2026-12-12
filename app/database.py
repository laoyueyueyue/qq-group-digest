from __future__ import annotations

import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.config import DB_PATH
from app.tz import DEFAULT_TIMEZONE, now_in_tz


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

    @staticmethod
    def _sender_filter_clause(allowed_senders: Optional[List[str]]) -> Tuple[str, List[Any]]:
        clean = [str(x).strip() for x in (allowed_senders or []) if str(x).strip()]
        if not clean:
            return "", []
        placeholders = ",".join(["?"] * len(clean))
        return f"(sender_id IN ({placeholders}) OR sender_name IN ({placeholders}))", clean + clean

    @staticmethod
    def _enrich_reply_previews(
        conn: sqlite3.Connection, group_id: str, items: List[Dict[str, Any]]
    ) -> List[Dict[str, Any]]:
        """为缺少 reply_preview 但有 reply_to_id 的消息补齐被引用摘要（跨成员查找，确保白名单成员回复非白名单成员时上下文完整）。"""
        missing_ids = []
        seen = set()
        for item in items:
            rid = str(item.get("reply_to_id") or "").strip()
            if rid and not item.get("reply_preview") and rid not in seen:
                seen.add(rid)
                missing_ids.append(rid)
        if not missing_ids:
            return items

        ref_map: Dict[str, str] = {}
        # 分批查询避免 SQLite 变量上限
        for i in range(0, len(missing_ids), 200):
            batch = missing_ids[i : i + 200]
            placeholders = ",".join(["?"] * len(batch))
            rows = conn.execute(
                f"SELECT message_id, sender_name, content FROM messages WHERE group_id = ? AND message_id IN ({placeholders})",
                [str(group_id)] + batch,
            ).fetchall()
            for r in rows:
                snippet = str(r["content"] or "").replace("\n", " ")[:80]
                ref_map[str(r["message_id"])] = f"{r['sender_name'] or '群友'}: {snippet}"

        if ref_map:
            for item in items:
                rid = str(item.get("reply_to_id") or "").strip()
                if rid and not item.get("reply_preview") and rid in ref_map:
                    item["reply_preview"] = ref_map[rid]
        return items

    def get_messages(
        self,
        group_id: str,
        start_ts: int,
        end_ts: int,
        limit: Optional[int] = None,
        allowed_senders: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        clauses = ["group_id = ?", "timestamp >= ?", "timestamp <= ?"]
        params: List[Any] = [str(group_id), int(start_ts), int(end_ts)]
        sender_sql, sender_params = self._sender_filter_clause(allowed_senders)
        if sender_sql:
            clauses.append(sender_sql)
            params.extend(sender_params)

        sql = f"SELECT * FROM messages WHERE {' AND '.join(clauses)} ORDER BY timestamp ASC, id ASC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            items = [dict(r) for r in rows]
            return self._enrich_reply_previews(conn, group_id, items)

    def get_recent_messages(
        self,
        group_id: str,
        limit: int = 100,
        allowed_senders: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        clauses = ["group_id = ?"]
        params: List[Any] = [str(group_id)]
        sender_sql, sender_params = self._sender_filter_clause(allowed_senders)
        if sender_sql:
            clauses.append(sender_sql)
            params.extend(sender_params)
        params.append(int(limit))
        sql = f"SELECT * FROM messages WHERE {' AND '.join(clauses)} ORDER BY timestamp DESC, id DESC LIMIT ?"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            items = [dict(r) for r in reversed(rows)]
            return self._enrich_reply_previews(conn, group_id, items)

    def search_messages(
        self,
        group_id: str,
        keywords: List[str],
        days: int = 7,
        limit: int = 300,
        allowed_senders: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        cutoff = int(time.time()) - days * 86400
        sender_sql, sender_params = self._sender_filter_clause(allowed_senders)
        with self._connect() as conn:
            clauses = ["group_id = ?", "timestamp >= ?"]
            params: List[Any] = [str(group_id), cutoff]
            if sender_sql:
                clauses.append(sender_sql)
                params.extend(sender_params)

            if not keywords:
                sql = f"SELECT * FROM messages WHERE {' AND '.join(clauses)} ORDER BY timestamp DESC LIMIT ?"
                params.append(int(limit))
                rows = conn.execute(sql, params).fetchall()
                items = [dict(r) for r in reversed(rows)]
                return self._enrich_reply_previews(conn, group_id, items)

            like_clauses = []
            for kw in keywords[:8]:
                like_clauses.append(
                    "(content LIKE ? OR sender_name LIKE ? OR extracted_links LIKE ? OR reply_preview LIKE ?)"
                )
                pattern = f"%{kw}%"
                params.extend([pattern, pattern, pattern, pattern])

            clauses.append(f"({' OR '.join(like_clauses)})")
            sql = f"SELECT * FROM messages WHERE {' AND '.join(clauses)} ORDER BY timestamp DESC LIMIT ?"
            params.append(int(limit))
            rows = conn.execute(sql, params).fetchall()
            items = [dict(r) for r in reversed(rows)]
            return self._enrich_reply_previews(conn, group_id, items)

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

    def get_group_stats(
        self,
        group_id: str,
        allowed_senders: Optional[List[str]] = None,
        tz_name: Optional[str] = DEFAULT_TIMEZONE,
    ) -> Dict[str, Any]:
        now = now_in_tz(tz_name)
        today_start = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        cursor = self.get_last_summary_ts(group_id)
        sender_sql, sender_params = self._sender_filter_clause(allowed_senders)
        extra_where = f" AND {sender_sql}" if sender_sql else ""

        with self._connect() as conn:
            total_unfiltered = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE group_id = ?", (str(group_id),)
            ).fetchone()[0]
            total = conn.execute(
                f"SELECT COUNT(*) FROM messages WHERE group_id = ?{extra_where}",
                [str(group_id)] + sender_params,
            ).fetchone()[0]
            today_cnt = conn.execute(
                f"SELECT COUNT(*) FROM messages WHERE group_id = ? AND timestamp >= ?{extra_where}",
                [str(group_id), today_start] + sender_params,
            ).fetchone()[0]
            unread_cnt = conn.execute(
                f"SELECT COUNT(*) FROM messages WHERE group_id = ? AND timestamp > ?{extra_where}",
                [str(group_id), cursor] + sender_params,
            ).fetchone()[0]
            last_msg_row = conn.execute(
                f"SELECT MAX(timestamp) FROM messages WHERE group_id = ?{extra_where}",
                [str(group_id)] + sender_params,
            ).fetchone()
            last_msg_ts = last_msg_row[0] if last_msg_row and last_msg_row[0] else 0
            archive_cnt = conn.execute(
                "SELECT COUNT(*) FROM summaries WHERE group_id = ?",
                (str(group_id),),
            ).fetchone()[0]
            latest_arc = conn.execute(
                """
                SELECT id, summary_date, range_mode, created_at
                FROM summaries
                WHERE group_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT 1
                """,
                (str(group_id),),
            ).fetchone()
        return {
            "group_id": str(group_id),
            "total_messages_7d": total,
            "total_messages_unfiltered": total_unfiltered,
            "sender_whitelist_active": bool(sender_sql),
            "today_messages": today_cnt,
            "pending_messages": unread_cnt,
            "last_message_ts": last_msg_ts,
            "last_summary_ts": cursor,
            "archive_count": archive_cnt,
            "latest_summary_id": int(latest_arc["id"]) if latest_arc else None,
            "latest_summary_date": str(latest_arc["summary_date"]) if latest_arc else "",
            "latest_summary_mode": str(latest_arc["range_mode"]) if latest_arc else "",
        }

    def get_group_members(self, group_id: str, limit: int = 300) -> List[Dict[str, Any]]:
        """获取该群所有发过言的成员列表（不受白名单过滤），按发言数降序，供配置成员白名单时一键勾选。"""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT sender_id, sender_name, COUNT(*) AS msg_count, MAX(timestamp) AS last_ts
                FROM messages
                WHERE group_id = ?
                GROUP BY sender_id, sender_name
                """,
                (str(group_id),),
            ).fetchall()

        merged: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            sid = str(r["sender_id"] or "").strip()
            sname = str(r["sender_name"] or "群友").strip() or "群友"
            cnt = int(r["msg_count"] or 0)
            lts = int(r["last_ts"] or 0)
            key = f"id:{sid}" if sid else f"name:{sname}"
            if key not in merged:
                merged[key] = {
                    "sender_id": sid,
                    "sender_name": sname,
                    "identifier": sid or sname,
                    "msg_count": cnt,
                    "last_ts": lts,
                }
            else:
                merged[key]["msg_count"] += cnt
                if lts >= merged[key]["last_ts"]:
                    merged[key]["last_ts"] = lts
                    merged[key]["sender_name"] = sname

        items = sorted(
            merged.values(),
            key=lambda x: (-x["msg_count"], -x["last_ts"], x["sender_name"]),
        )
        return items[: int(limit)]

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

    def find_overlapping_summaries(
        self, group_id: str, start_ts: int, end_ts: int
    ) -> List[Dict[str, Any]]:
        """查找该群与 [start_ts, end_ts] 时间区间有交集的已有归档，用于防重复总结提醒。"""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, group_id, group_name, summary_date, range_mode,
                       start_ts, end_ts, message_count, total_tokens, created_at
                FROM summaries
                WHERE group_id = ? AND start_ts <= ? AND end_ts >= ?
                ORDER BY start_ts ASC, id DESC
                """,
                (str(group_id), int(end_ts), int(start_ts)),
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

    def get_token_stats(self, tz_name: Optional[str] = DEFAULT_TIMEZONE) -> Dict[str, Any]:
        now = now_in_tz(tz_name)
        today_start = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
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
            today_models = conn.execute(
                """
                SELECT model, COALESCE(SUM(total_tokens), 0) AS tokens, COUNT(*) AS calls
                FROM token_usage
                WHERE created_at >= ?
                GROUP BY model
                ORDER BY tokens DESC
                """,
                (today_start,),
            ).fetchall()
            week_models = conn.execute(
                """
                SELECT model, COALESCE(SUM(total_tokens), 0) AS tokens, COUNT(*) AS calls
                FROM token_usage
                WHERE created_at >= ?
                GROUP BY model
                ORDER BY tokens DESC
                """,
                (week_start,),
            ).fetchall()
        return {
            "today_tokens": int(today[0]),
            "today_calls": int(today[1]),
            "week_tokens": int(week[0]),
            "week_calls": int(week[1]),
            "total_tokens": int(all_time[0]),
            "total_calls": int(all_time[1]),
            "today_by_model": [
                {"model": str(r["model"] or "未知"), "tokens": int(r["tokens"]), "calls": int(r["calls"])}
                for r in today_models
            ],
            "week_by_model": [
                {"model": str(r["model"] or "未知"), "tokens": int(r["tokens"]), "calls": int(r["calls"])}
                for r in week_models
            ],
        }


db = Database()
