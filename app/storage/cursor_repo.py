from __future__ import annotations

import time

from app.storage.connection import SQLiteConnectionManager


class CursorRepository:
    """群聊增量总结游标仓库。"""

    def __init__(self, conn_mgr: SQLiteConnectionManager):
        self.conn_mgr = conn_mgr

    def get_last_summary_ts(self, group_id: str) -> int:
        with self.conn_mgr.read() as conn:
            row = conn.execute(
                "SELECT last_summary_ts FROM group_cursors WHERE group_id = ?",
                (str(group_id),),
            ).fetchone()
            return int(row["last_summary_ts"]) if row else 0

    def update_last_summary_ts(self, group_id: str, end_ts: int) -> None:
        now = int(time.time())
        with self.conn_mgr.write() as conn:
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
