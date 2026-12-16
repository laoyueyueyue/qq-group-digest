from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from app.storage.connection import SQLiteConnectionManager
from app.tz import DEFAULT_TIMEZONE, now_in_tz, resolve_tz


class TokenUsageRepository:
    """大模型 Token 消耗记账、全链路调用遥测与监控查询仓库。"""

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
        *,
        status: str = "ok",
        ttft_ms: int = 0,
        retries: int = 0,
        error_type: str = "",
        error_message: str = "",
        cache_hit: bool = False,
        created_at: Optional[int] = None,
    ) -> None:
        norm_status = str(status or "ok").strip().lower()
        if norm_status not in {"ok", "error", "cache_hit"}:
            norm_status = "ok"
        is_cache_hit = 1 if (cache_hit or norm_status == "cache_hit") else 0
        if is_cache_hit:
            norm_status = "cache_hit"

        ts = int(created_at) if created_at is not None else int(time.time())
        with self.conn_mgr.write() as conn:
            conn.execute(
                """
                INSERT INTO token_usage (
                    task_type, group_id, model, prompt_tokens,
                    completion_tokens, total_tokens, duration_ms, created_at,
                    status, ttft_ms, retries, error_type, error_message, cache_hit
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    str(task_type or ""),
                    str(group_id or ""),
                    str(model or ""),
                    max(0, int(prompt_tokens or 0)),
                    max(0, int(completion_tokens or 0)),
                    max(0, int(total_tokens or 0)),
                    max(0, int(duration_ms or 0)),
                    ts,
                    norm_status,
                    max(0, int(ttft_ms or 0)),
                    max(0, int(retries or 0)),
                    str(error_type or "")[:64],
                    str(error_message or "")[:600],
                    is_cache_hit,
                ),
            )

    def get_token_stats(self, tz_name: Optional[str] = DEFAULT_TIMEZONE) -> Dict[str, Any]:
        now = now_in_tz(tz_name)
        today_start = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        week_start = int((now - timedelta(days=7)).timestamp())
        with self.conn_mgr.read() as conn:
            today = conn.execute(
                """
                SELECT
                    COALESCE(SUM(total_tokens), 0),
                    COALESCE(SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN status = 'cache_hit' OR cache_hit = 1 THEN 1 ELSE 0 END), 0)
                FROM token_usage
                WHERE created_at >= ?
                """,
                (today_start,),
            ).fetchone()
            week = conn.execute(
                """
                SELECT
                    COALESCE(SUM(total_tokens), 0),
                    COALESCE(SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END), 0),
                    COALESCE(SUM(CASE WHEN status = 'cache_hit' OR cache_hit = 1 THEN 1 ELSE 0 END), 0)
                FROM token_usage
                WHERE created_at >= ?
                """,
                (week_start,),
            ).fetchone()
            all_time = conn.execute(
                """
                SELECT
                    COALESCE(SUM(total_tokens), 0),
                    COALESCE(SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END), 0)
                FROM token_usage
                """
            ).fetchone()
            today_models = conn.execute(
                """
                SELECT model, COALESCE(SUM(total_tokens), 0) AS tokens, COUNT(*) AS calls
                FROM token_usage
                WHERE created_at >= ? AND status = 'ok'
                GROUP BY model
                ORDER BY tokens DESC
                """,
                (today_start,),
            ).fetchall()
            week_models = conn.execute(
                """
                SELECT model, COALESCE(SUM(total_tokens), 0) AS tokens, COUNT(*) AS calls
                FROM token_usage
                WHERE created_at >= ? AND status = 'ok'
                GROUP BY model
                ORDER BY tokens DESC
                """,
                (week_start,),
            ).fetchall()
        return {
            "today_tokens": int(today[0]),
            "today_calls": int(today[1]),
            "today_errors": int(today[2]),
            "today_cache_hits": int(today[3]),
            "week_tokens": int(week[0]),
            "week_calls": int(week[1]),
            "week_errors": int(week[2]),
            "week_cache_hits": int(week[3]),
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

    def list_usage_since(self, since_ts: int) -> List[Dict[str, Any]]:
        """返回指定时间戳以来的全部调用记录（用于聚合日趋势、模型榜单与分布统计）。"""
        with self.conn_mgr.read() as conn:
            rows = conn.execute(
                """
                SELECT
                    id, task_type, group_id, model,
                    prompt_tokens, completion_tokens, total_tokens,
                    duration_ms, created_at,
                    status, ttft_ms, retries, error_type, error_message, cache_hit
                FROM token_usage
                WHERE created_at >= ?
                ORDER BY created_at DESC, id DESC
                """,
                (int(since_ts),),
            ).fetchall()
        return [dict(r) for r in rows]

    def query_call_logs(
        self,
        *,
        status: Optional[str] = None,
        model: Optional[str] = None,
        task_type: Optional[str] = None,
        group_id: Optional[str] = None,
        error_type: Optional[str] = None,
        since_ts: Optional[int] = None,
        until_ts: Optional[int] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Tuple[int, List[Dict[str, Any]]]:
        """按多维条件分页检索调用流水与失败诊断日志。"""
        where: List[str] = []
        params: List[Any] = []

        if status and status != "all":
            where.append("status = ?")
            params.append(status)
        if model:
            where.append("model = ?")
            params.append(model)
        if task_type:
            if task_type.endswith("*"):
                where.append("task_type LIKE ?")
                params.append(task_type[:-1] + "%")
            else:
                where.append("task_type = ?")
                params.append(task_type)
        if group_id is not None and group_id != "":
            if group_id == "__global__":
                where.append("group_id = ''")
            else:
                where.append("group_id = ?")
                params.append(str(group_id))
        if error_type:
            where.append("error_type = ?")
            params.append(error_type)
        if since_ts is not None and since_ts > 0:
            where.append("created_at >= ?")
            params.append(int(since_ts))
        if until_ts is not None and until_ts > 0:
            where.append("created_at <= ?")
            params.append(int(until_ts))

        where_sql = ("WHERE " + " AND ".join(where)) if where else ""
        lim = max(1, min(200, int(limit)))
        off = max(0, int(offset))

        with self.conn_mgr.read() as conn:
            total = int(
                conn.execute(f"SELECT COUNT(*) FROM token_usage {where_sql}", params).fetchone()[0]
            )
            rows = conn.execute(
                f"""
                SELECT
                    id, task_type, group_id, model,
                    prompt_tokens, completion_tokens, total_tokens,
                    duration_ms, created_at,
                    status, ttft_ms, retries, error_type, error_message, cache_hit
                FROM token_usage
                {where_sql}
                ORDER BY created_at DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                [*params, lim, off],
            ).fetchall()
        return total, [dict(r) for r in rows]

    def get_filter_facets(self, since_ts: Optional[int] = None) -> Dict[str, List[str]]:
        """返回出现过的模型、任务类型与错误类型列表（供前端筛选器使用）。"""
        where = "WHERE created_at >= ?" if (since_ts and since_ts > 0) else ""
        params = [int(since_ts)] if (since_ts and since_ts > 0) else []
        with self.conn_mgr.read() as conn:
            models = [
                str(r[0])
                for r in conn.execute(
                    f"SELECT DISTINCT model FROM token_usage {where} ORDER BY model ASC", params
                ).fetchall()
                if r[0]
            ]
            task_types = [
                str(r[0])
                for r in conn.execute(
                    f"SELECT DISTINCT task_type FROM token_usage {where} ORDER BY task_type ASC", params
                ).fetchall()
                if r[0]
            ]
            error_types = [
                str(r[0])
                for r in conn.execute(
                    f"SELECT DISTINCT error_type FROM token_usage {where} ORDER BY error_type ASC", params
                ).fetchall()
                if r[0]
            ]
        return {
            "models": models,
            "task_types": task_types,
            "error_types": error_types,
        }

    def get_recent_health_summary(self, hours: int = 24) -> Dict[str, Any]:
        """近 N 小时调用稳定性速览（供系统体检调用）。"""
        since_ts = int(time.time()) - max(1, int(hours)) * 3600
        with self.conn_mgr.read() as conn:
            row = conn.execute(
                """
                SELECT
                    COALESCE(SUM(CASE WHEN status = 'ok' THEN 1 ELSE 0 END), 0) AS ok_calls,
                    COALESCE(SUM(CASE WHEN status = 'error' THEN 1 ELSE 0 END), 0) AS error_calls,
                    COALESCE(SUM(CASE WHEN status = 'cache_hit' OR cache_hit = 1 THEN 1 ELSE 0 END), 0) AS cache_hits,
                    COALESCE(SUM(CASE WHEN status IN ('ok', 'error') AND retries > 0 THEN 1 ELSE 0 END), 0) AS retried_calls
                FROM token_usage
                WHERE created_at >= ?
                """,
                (since_ts,),
            ).fetchone()
        ok_calls = int(row["ok_calls"])
        error_calls = int(row["error_calls"])
        real_calls = ok_calls + error_calls
        success_rate = round((ok_calls / real_calls) * 100, 1) if real_calls > 0 else 100.0
        return {
            "hours": hours,
            "ok_calls": ok_calls,
            "error_calls": error_calls,
            "real_calls": real_calls,
            "cache_hits": int(row["cache_hits"]),
            "retried_calls": int(row["retried_calls"]),
            "success_rate": success_rate,
        }
