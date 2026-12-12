from __future__ import annotations

import time
from datetime import timedelta
from typing import Any, Dict, Optional

from app.storage.connection import SQLiteConnectionManager
from app.tz import DEFAULT_TIMEZONE, now_in_tz


class TokenUsageRepository:
    """大模型 Token 消耗记账与按日/按周/按模型维度统计仓库。"""

    def __init__(self, conn_mgr: SQLiteConnectionManager):
        self.conn_mgr = conn_mgr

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
        with self.conn_mgr.write() as conn:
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
        with self.conn_mgr.read() as conn:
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
