from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.storage.connection import SQLiteConnectionManager
from app.storage.migrations import build_fts_or_query

_SUMMARY_LIST_COLS = (
    "id, group_id, group_name, summary_date, range_mode, start_ts, end_ts, "
    "message_count, cleaned_count, model, prompt_tokens, completion_tokens, "
    "total_tokens, archive_path, created_at"
)


class SummaryRepository:
    """总结归档仓库：支持轻量列表查询（默认可跳过正文大字段）与 FTS5 跨群归档检索。"""

    def __init__(self, conn_mgr: SQLiteConnectionManager):
        self.conn_mgr = conn_mgr

    def find_summaries_by_mode(
        self, group_id: str, summary_date: str, range_mode: str
    ) -> List[Dict[str, Any]]:
        with self.conn_mgr.read() as conn:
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
        with self.conn_mgr.read() as conn:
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
        with self.conn_mgr.write() as conn:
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
        with self.conn_mgr.write() as conn:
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
        include_content: bool = False,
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
        if keyword and keyword.strip():
            kw_clean = keyword.strip()
            if len(kw_clean) >= 3:
                fts_expr = build_fts_or_query([kw_clean])
                clauses.append("id IN (SELECT rowid FROM summaries_fts WHERE summaries_fts MATCH ?)")
                params.append(fts_expr)
            else:
                clauses.append("(content LIKE ? OR group_name LIKE ? OR summary_date LIKE ?)")
                kw = f"%{kw_clean}%"
                params.extend([kw, kw, kw])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        select_cols = "*" if include_content else _SUMMARY_LIST_COLS
        sql = f"SELECT {select_cols} FROM summaries {where} ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(int(limit))
        with self.conn_mgr.read() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def search_summaries(
        self,
        keywords: List[str],
        *,
        group_ids: Optional[List[str]] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """跨群归档全文检索（返回摘要片段与元信息）。"""
        clean_kws = [str(k).strip() for k in keywords if str(k).strip()][:8]
        clauses: List[str] = []
        params: List[Any] = []

        clean_gids = [str(g).strip() for g in (group_ids or []) if str(g).strip()]
        if clean_gids:
            placeholders = ",".join(["?"] * len(clean_gids))
            clauses.append(f"group_id IN ({placeholders})")
            params.extend(clean_gids)

        if clean_kws:
            fts_terms = [k for k in clean_kws if len(k) >= 3]
            short_terms = [k for k in clean_kws if len(k) < 3]
            or_parts: List[str] = []
            if fts_terms:
                fts_expr = build_fts_or_query(fts_terms)
                if fts_expr:
                    or_parts.append("id IN (SELECT rowid FROM summaries_fts WHERE summaries_fts MATCH ?)")
                    params.append(fts_expr)
            for kw in short_terms:
                or_parts.append("(content LIKE ? OR group_name LIKE ? OR summary_date LIKE ?)")
                pat = f"%{kw}%"
                params.extend([pat, pat, pat])
            if or_parts:
                clauses.append(f"({' OR '.join(or_parts)})")

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM summaries {where} ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(int(limit))
        with self.conn_mgr.read() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def count_summaries(self, group_id: Optional[str] = None) -> int:
        with self.conn_mgr.read() as conn:
            if group_id:
                row = conn.execute(
                    "SELECT COUNT(*) FROM summaries WHERE group_id = ?", (str(group_id),)
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) FROM summaries").fetchone()
            return int(row[0]) if row else 0

    def get_summary_by_id(self, summary_id: int) -> Optional[Dict[str, Any]]:
        with self.conn_mgr.read() as conn:
            row = conn.execute(
                "SELECT * FROM summaries WHERE id = ?", (int(summary_id),)
            ).fetchone()
            return dict(row) if row else None

    def shares_file(self, summary_id: int, path: Path) -> bool:
        with self.conn_mgr.read() as conn:
            rows = conn.execute("SELECT archive_path FROM summaries WHERE id != ?", (summary_id,))
            return any(Path(row[0]) == path for row in rows)

    def delete_summary(self, summary_id: int) -> Optional[Dict[str, Any]]:
        record = self.get_summary_by_id(summary_id)
        if not record:
            return None
        with self.conn_mgr.write() as conn:
            conn.execute("DELETE FROM summaries WHERE id = ?", (int(summary_id),))
        return record
