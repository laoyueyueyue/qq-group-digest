from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from app.config import DB_PATH
from app.storage.connection import SQLiteConnectionManager
from app.storage.cursor_repo import CursorRepository
from app.storage.knowledge_repo import KnowledgeRepository
from app.storage.media_repo import MediaRepository
from app.storage.message_repo import MessageRepository
from app.storage.migrations import get_schema_version, run_migrations
from app.storage.profile_repo import ProfileRepository
from app.storage.qa_repo import QASessionRepository
from app.storage.summary_repo import SummaryRepository
from app.storage.synthesis_repo import SynthesisRepository
from app.storage.token_repo import TokenUsageRepository
from app.tz import DEFAULT_TIMEZONE


class Database:
    """
    SQLite (WAL) 存储层统一门面：
    内部由 5 个独立领域 Repository 与版本化 Schema 迁移组成，对外保持向后兼容接口。
    """

    def __init__(
        self, db_path: Path = DB_PATH, *,
        tz_name: str = DEFAULT_TIMEZONE,
        blocked_by_group: Callable[[], Dict[str, List[str]]] = dict,
        media_dir: Optional[Path] = None,
    ):
        self.db_path = Path(db_path)
        self.media_dir = Path(media_dir) if media_dir is not None else (self.db_path.parent / "media")
        self.conn_mgr = SQLiteConnectionManager(self.db_path)
        with self.conn_mgr.write() as conn:
            self.schema_version = run_migrations(conn, tz_name)

        self.knowledge = KnowledgeRepository(self.conn_mgr)
        self.media = MediaRepository(self.conn_mgr)
        self.messages = MessageRepository(self.conn_mgr, blocked_by_group)
        self.summaries = SummaryRepository(self.conn_mgr)
        self.syntheses = SynthesisRepository(self.conn_mgr)
        self.profiles = ProfileRepository(self.conn_mgr)
        self.cursors = CursorRepository(self.conn_mgr)
        self.tokens = TokenUsageRepository(self.conn_mgr)
        self.qa = QASessionRepository(self.conn_mgr)

    def get_schema_version(self) -> int:
        with self.conn_mgr.read() as conn:
            return get_schema_version(conn)

    def close(self) -> None:
        self.conn_mgr.close_all()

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
        return self.messages.save_message(
            group_id=group_id,
            message_id=message_id,
            sender_id=sender_id,
            sender_name=sender_name,
            content=content,
            timestamp=timestamp,
            msg_type=msg_type,
            reply_to_id=reply_to_id,
            reply_preview=reply_preview,
            extracted_links=extracted_links,
            source=source,
        )

    def save_messages_bulk(
        self, items: Iterable[Dict[str, Any]], *, upgrade_legacy_stickers: bool = True
    ) -> Tuple[int, int]:
        return self.messages.save_messages_bulk(
            items, upgrade_legacy_stickers=upgrade_legacy_stickers
        )

    def get_message_by_id(self, group_id: str, message_id: str) -> Optional[Dict[str, Any]]:
        return self.messages.get_message_by_id(group_id, message_id)

    def get_messages(
        self,
        group_id: str,
        start_ts: int,
        end_ts: int,
        limit: Optional[int] = None,
        allowed_senders: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        return self.messages.get_messages(
            group_id, start_ts, end_ts, limit=limit, allowed_senders=allowed_senders
        )

    def get_recent_messages(
        self,
        group_id: str,
        limit: int = 100,
        allowed_senders: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        return self.messages.get_recent_messages(
            group_id, limit=limit, allowed_senders=allowed_senders
        )

    def search_messages(
        self,
        group_id: str,
        keywords: List[str],
        days: int = 7,
        limit: int = 300,
        allowed_senders: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        return self.messages.search_messages(
            group_id, keywords, days=days, limit=limit, allowed_senders=allowed_senders
        )

    def search_messages_cross_group(
        self,
        *,
        group_ids: Optional[List[str]] = None,
        keywords: List[str],
        days: Optional[int] = None,
        limit: int = 300,
        allowed_senders_by_group: Optional[Dict[str, List[str]]] = None,
    ) -> List[Dict[str, Any]]:
        return self.messages.search_messages_cross_group(
            group_ids=group_ids,
            keywords=keywords,
            days=days,
            limit=limit,
            allowed_senders_by_group=allowed_senders_by_group,
        )

    def cleanup_old_messages(self, retention_days: int = 7) -> int:
        deleted = self.messages.cleanup_old_messages(retention_days=retention_days)
        self.media.cleanup_orphaned_media(media_dir=self.media_dir)
        return deleted

    def get_all_messages_for_export(self) -> List[Dict[str, Any]]:
        return self.messages.get_all_messages_for_export()

    def get_earliest_message_ts(self) -> int:
        return self.messages.get_earliest_message_ts()

    def get_latest_message_ts(self, group_id: str) -> int:
        return self.messages.get_latest_message_ts(group_id)

    def get_latest_timestamps(self, group_ids: Iterable[str]) -> Dict[str, int]:
        return self.messages.get_latest_timestamps(group_ids)

    def find_recent_gaps(
        self,
        group_id: str,
        *,
        since_ts: int,
        until_ts: Optional[int] = None,
        min_gap_seconds: int = 1800,
        max_gaps: int = 20,
    ) -> List[Dict[str, Any]]:
        return self.messages.find_recent_gaps(
            group_id,
            since_ts=since_ts,
            until_ts=until_ts,
            min_gap_seconds=min_gap_seconds,
            max_gaps=max_gaps,
        )

    def get_total_message_count(self) -> int:
        return self.messages.get_total_message_count()

    def get_group_stats(
        self,
        group_id: str,
        allowed_senders: Optional[List[str]] = None,
        tz_name: Optional[str] = DEFAULT_TIMEZONE,
    ) -> Dict[str, Any]:
        cursor = self.cursors.get_last_summary_ts(group_id)
        return self.messages.get_group_stats(
            group_id, cursor_ts=cursor, allowed_senders=allowed_senders, tz_name=tz_name
        )

    def get_group_members(self, group_id: str, limit: int = 300) -> List[Dict[str, Any]]:
        return self.messages.get_group_members(group_id, limit=limit)

    # ---------- 增量总结游标 ----------

    def get_last_summary_ts(self, group_id: str) -> int:
        return self.cursors.get_last_summary_ts(group_id)

    def update_last_summary_ts(self, group_id: str, end_ts: int) -> None:
        """兼容旧调用方显式设置进度。正常总结通过 record_coverage 精确记录。"""
        with self.conn_mgr.write() as conn:
            self.cursors.update_last_summary_ts(group_id, end_ts)
            conn.execute(
                "INSERT OR IGNORE INTO processed_messages SELECT id FROM messages WHERE group_id=? AND timestamp<=?",
                (str(group_id), int(end_ts)),
            )

    def record_coverage(
        self, summary_id: int, group_id: str, messages: List[Dict[str, Any]], update_cursor: bool
    ) -> None:
        """只消费本次快照，推理期间新入库的消息留给下次。已过期的行不再建关联。"""
        with self.conn_mgr.write() as conn:
            conn.execute("UPDATE summaries SET exact_sources=1 WHERE id=?", (summary_id,))
            conn.execute("DELETE FROM summary_sources WHERE summary_id=?", (summary_id,))
            conn.executemany(
                "INSERT INTO summary_sources SELECT ?, id FROM messages WHERE id=? AND group_id=?",
                ((summary_id, m["id"], group_id) for m in messages),
            )
            if update_cursor:
                conn.execute(
                    "INSERT OR IGNORE INTO processed_messages SELECT message_row FROM summary_sources WHERE summary_id=?",
                    (summary_id,),
                )
                self.cursors.update_last_summary_ts(group_id, int(messages[-1]["timestamp"]))

    # ---------- 总结归档索引 ----------

    def find_summaries_by_mode(
        self, group_id: str, summary_date: str, range_mode: str
    ) -> List[Dict[str, Any]]:
        return self.summaries.find_summaries_by_mode(group_id, summary_date, range_mode)

    def find_overlapping_summaries(
        self, group_id: str, start_ts: int, end_ts: int
    ) -> List[Dict[str, Any]]:
        return self.summaries.find_overlapping_summaries(group_id, start_ts, end_ts)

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
        return self.summaries.save_summary_record(
            group_id=group_id,
            group_name=group_name,
            summary_date=summary_date,
            start_ts=start_ts,
            end_ts=end_ts,
            message_count=message_count,
            cleaned_count=cleaned_count,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            archive_path=archive_path,
            content=content,
            range_mode=range_mode,
        )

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
        return self.summaries.update_summary_record(
            summary_id,
            group_name=group_name,
            start_ts=start_ts,
            end_ts=end_ts,
            message_count=message_count,
            cleaned_count=cleaned_count,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            archive_path=archive_path,
            content=content,
        )

    def list_summaries(
        self,
        group_id: Optional[str] = None,
        keyword: Optional[str] = None,
        range_mode: Optional[str] = None,
        limit: int = 100,
        include_content: bool = False,
    ) -> List[Dict[str, Any]]:
        return self.summaries.list_summaries(
            group_id=group_id,
            keyword=keyword,
            range_mode=range_mode,
            limit=limit,
            include_content=include_content,
        )

    def search_summaries(
        self,
        keywords: List[str],
        *,
        group_ids: Optional[List[str]] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        return self.summaries.search_summaries(keywords, group_ids=group_ids, limit=limit)

    def count_summaries(self, group_id: Optional[str] = None) -> int:
        return self.summaries.count_summaries(group_id=group_id)

    def get_summary_by_id(self, summary_id: int) -> Optional[Dict[str, Any]]:
        return self.summaries.get_summary_by_id(summary_id)

    def delete_summary(self, summary_id: int) -> Optional[Dict[str, Any]]:
        return self.summaries.delete_summary(summary_id)

    # ---------- Token 消耗与调用监控 ----------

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
        self.tokens.record_token_usage(
            task_type=task_type,
            group_id=group_id,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            duration_ms=duration_ms,
            status=status,
            ttft_ms=ttft_ms,
            retries=retries,
            error_type=error_type,
            error_message=error_message,
            cache_hit=cache_hit,
            created_at=created_at,
        )

    def get_token_stats(self, tz_name: Optional[str] = DEFAULT_TIMEZONE) -> Dict[str, Any]:
        return self.tokens.get_token_stats(tz_name=tz_name)
