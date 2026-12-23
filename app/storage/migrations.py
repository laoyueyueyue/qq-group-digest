from __future__ import annotations

import logging
import sqlite3
from typing import Callable, List, Tuple

from app.tz import DEFAULT_TIMEZONE

logger = logging.getLogger("qq_digest.storage.migrations")

LATEST_SCHEMA_VERSION = 10


def _migrate_v1_core_tables(conn: sqlite3.Connection) -> None:
    """v1: 核心基础表（messages / group_cursors / summaries / token_usage）及旧表 range_mode 无损补齐。"""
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
    cols = {row[1] for row in conn.execute("PRAGMA table_info(summaries)").fetchall()}
    if "range_mode" not in cols:
        conn.execute("ALTER TABLE summaries ADD COLUMN range_mode TEXT NOT NULL DEFAULT 'incremental'")


def _migrate_v2_qa_history_tables(conn: sqlite3.Connection) -> None:
    """v2: 持久化多轮问答会话表（qa_sessions / qa_messages），原生支持日报划词引用追问、单群问答与跨群问答。"""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS qa_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL DEFAULT '',
            source_type TEXT NOT NULL DEFAULT 'group_qa',
            category TEXT NOT NULL DEFAULT '',
            tags_json TEXT NOT NULL DEFAULT '[]',
            summary_id INTEGER DEFAULT NULL REFERENCES summaries(id) ON DELETE SET NULL,
            group_ids_json TEXT NOT NULL DEFAULT '[]',
            quoted_text TEXT NOT NULL DEFAULT '',
            quote_section TEXT NOT NULL DEFAULT '',
            context_mode TEXT NOT NULL DEFAULT 'hybrid',
            default_model TEXT NOT NULL DEFAULT '',
            pinned INTEGER NOT NULL DEFAULT 0,
            turn_count INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_qa_sessions_summary
            ON qa_sessions(summary_id, updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_qa_sessions_source_updated
            ON qa_sessions(source_type, updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_qa_sessions_pinned_updated
            ON qa_sessions(pinned DESC, updated_at DESC);

        CREATE TABLE IF NOT EXISTS qa_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL REFERENCES qa_sessions(id) ON DELETE CASCADE,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            reasoning TEXT NOT NULL DEFAULT '',
            quoted_text TEXT NOT NULL DEFAULT '',
            model TEXT NOT NULL DEFAULT '',
            context_refs_json TEXT NOT NULL DEFAULT '{}',
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            duration_ms INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_qa_messages_session
            ON qa_messages(session_id, id ASC);
        """
    )


def _migrate_v3_fts5_indexes(conn: sqlite3.Connection) -> None:
    """v3: 为原始消息、归档日报、历史问答建立 SQLite FTS5 (trigram) 全文索引及自动同步触发器。"""
    conn.executescript(
        """
        CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
            content,
            sender_name,
            reply_preview,
            extracted_links,
            content='messages',
            content_rowid='id',
            tokenize='trigram'
        );

        CREATE TRIGGER IF NOT EXISTS trg_messages_ai AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts(rowid, content, sender_name, reply_preview, extracted_links)
            VALUES (
                new.id,
                COALESCE(new.content, ''),
                COALESCE(new.sender_name, ''),
                COALESCE(new.reply_preview, ''),
                COALESCE(new.extracted_links, '')
            );
        END;

        CREATE TRIGGER IF NOT EXISTS trg_messages_ad AFTER DELETE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, content, sender_name, reply_preview, extracted_links)
            VALUES (
                'delete',
                old.id,
                COALESCE(old.content, ''),
                COALESCE(old.sender_name, ''),
                COALESCE(old.reply_preview, ''),
                COALESCE(old.extracted_links, '')
            );
        END;

        CREATE TRIGGER IF NOT EXISTS trg_messages_au AFTER UPDATE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts, rowid, content, sender_name, reply_preview, extracted_links)
            VALUES (
                'delete',
                old.id,
                COALESCE(old.content, ''),
                COALESCE(old.sender_name, ''),
                COALESCE(old.reply_preview, ''),
                COALESCE(old.extracted_links, '')
            );
            INSERT INTO messages_fts(rowid, content, sender_name, reply_preview, extracted_links)
            VALUES (
                new.id,
                COALESCE(new.content, ''),
                COALESCE(new.sender_name, ''),
                COALESCE(new.reply_preview, ''),
                COALESCE(new.extracted_links, '')
            );
        END;

        CREATE VIRTUAL TABLE IF NOT EXISTS summaries_fts USING fts5(
            group_name,
            summary_date,
            content,
            content='summaries',
            content_rowid='id',
            tokenize='trigram'
        );

        CREATE TRIGGER IF NOT EXISTS trg_summaries_ai AFTER INSERT ON summaries BEGIN
            INSERT INTO summaries_fts(rowid, group_name, summary_date, content)
            VALUES (
                new.id,
                COALESCE(new.group_name, ''),
                COALESCE(new.summary_date, ''),
                COALESCE(new.content, '')
            );
        END;

        CREATE TRIGGER IF NOT EXISTS trg_summaries_ad AFTER DELETE ON summaries BEGIN
            INSERT INTO summaries_fts(summaries_fts, rowid, group_name, summary_date, content)
            VALUES (
                'delete',
                old.id,
                COALESCE(old.group_name, ''),
                COALESCE(old.summary_date, ''),
                COALESCE(old.content, '')
            );
        END;

        CREATE TRIGGER IF NOT EXISTS trg_summaries_au AFTER UPDATE ON summaries BEGIN
            INSERT INTO summaries_fts(summaries_fts, rowid, group_name, summary_date, content)
            VALUES (
                'delete',
                old.id,
                COALESCE(old.group_name, ''),
                COALESCE(old.summary_date, ''),
                COALESCE(old.content, '')
            );
            INSERT INTO summaries_fts(rowid, group_name, summary_date, content)
            VALUES (
                new.id,
                COALESCE(new.group_name, ''),
                COALESCE(new.summary_date, ''),
                COALESCE(new.content, '')
            );
        END;

        CREATE VIRTUAL TABLE IF NOT EXISTS qa_messages_fts USING fts5(
            content,
            quoted_text,
            content='qa_messages',
            content_rowid='id',
            tokenize='trigram'
        );

        CREATE TRIGGER IF NOT EXISTS trg_qa_messages_ai AFTER INSERT ON qa_messages BEGIN
            INSERT INTO qa_messages_fts(rowid, content, quoted_text)
            VALUES (new.id, COALESCE(new.content, ''), COALESCE(new.quoted_text, ''));
        END;

        CREATE TRIGGER IF NOT EXISTS trg_qa_messages_ad AFTER DELETE ON qa_messages BEGIN
            INSERT INTO qa_messages_fts(qa_messages_fts, rowid, content, quoted_text)
            VALUES ('delete', old.id, COALESCE(old.content, ''), COALESCE(old.quoted_text, ''));
        END;

        CREATE TRIGGER IF NOT EXISTS trg_qa_messages_au AFTER UPDATE ON qa_messages BEGIN
            INSERT INTO qa_messages_fts(qa_messages_fts, rowid, content, quoted_text)
            VALUES ('delete', old.id, COALESCE(old.content, ''), COALESCE(old.quoted_text, ''));
            INSERT INTO qa_messages_fts(rowid, content, quoted_text)
            VALUES (new.id, COALESCE(new.content, ''), COALESCE(new.quoted_text, ''));
        END;

        INSERT INTO messages_fts(messages_fts) VALUES('rebuild');
        INSERT INTO summaries_fts(summaries_fts) VALUES('rebuild');
        INSERT INTO qa_messages_fts(qa_messages_fts) VALUES('rebuild');
        """
    )


def _migrate_v4_message_coverage(conn: sqlite3.Connection) -> None:
    """旧游标仅作升级基线。新消息按实际入选的行记录，保留期清理时同步释放。"""
    # v1-v3 executescript 可能已经结束了外层事务。
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    conn.execute("""
        CREATE TABLE processed_messages (
            message_row INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        INSERT INTO processed_messages(message_row)
        SELECT m.id FROM messages m JOIN group_cursors c ON c.group_id = m.group_id
        WHERE m.timestamp <= c.last_summary_ts AND m.created_at <= c.last_summary_at
    """)
    # 标记区分没有来源映射的旧归档与原文已全部过期的新归档。
    conn.execute("ALTER TABLE summaries ADD COLUMN exact_sources INTEGER NOT NULL DEFAULT 0")
    conn.execute("""
        CREATE TABLE summary_sources (
            summary_id INTEGER NOT NULL REFERENCES summaries(id) ON DELETE CASCADE,
            message_row INTEGER NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
            PRIMARY KEY(summary_id, message_row)
        ) WITHOUT ROWID
    """)
    conn.execute("CREATE INDEX idx_sources_message ON summary_sources(message_row)")
    conn.execute("CREATE INDEX idx_messages_sender ON messages(group_id, sender_id, timestamp, id)")


def _migrate_v5_knowledge(conn: sqlite3.Connection) -> None:
    """过期原文解除关联，用户主动保存的知识独立于原文、日报和问答的生命周期。"""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    conn.execute("""
        CREATE TABLE citations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            summary_id INTEGER NOT NULL REFERENCES summaries(id) ON DELETE CASCADE,
            message_row INTEGER REFERENCES messages(id) ON DELETE SET NULL,
            anchor TEXT NOT NULL, excerpt TEXT NOT NULL,
            sender_name TEXT NOT NULL, sent_at INTEGER NOT NULL,
            legacy INTEGER NOT NULL DEFAULT 0,
            UNIQUE(summary_id, anchor)
        )
    """)
    conn.execute("CREATE INDEX idx_citation_message ON citations(message_row)")
    conn.execute("""
        CREATE TABLE favorites (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fingerprint TEXT NOT NULL UNIQUE,
            kind TEXT NOT NULL, title TEXT NOT NULL, content TEXT NOT NULL,
            category TEXT NOT NULL, tags_json TEXT NOT NULL, note TEXT NOT NULL,
            source_label TEXT NOT NULL, source_ts INTEGER NOT NULL, group_ids_json TEXT NOT NULL,
            summary_id INTEGER REFERENCES summaries(id) ON DELETE SET NULL,
            message_row INTEGER REFERENCES messages(id) ON DELETE SET NULL,
            session_id INTEGER REFERENCES qa_sessions(id) ON DELETE SET NULL,
            created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
        )
    """)
    for column in ("summary_id", "message_row", "session_id", "updated_at"):
        conn.execute(f"CREATE INDEX idx_favorites_{column} ON favorites({column})")


def _migrate_v6_syntheses(conn: sqlite3.Connection) -> None:
    """v6: 跨日报知识整合（周期综述与专题整合）、结构化来源追溯与 FTS5 全文索引。"""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    conn.execute("""
        CREATE TABLE syntheses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            mode TEXT NOT NULL DEFAULT 'period',
            title TEXT NOT NULL DEFAULT '',
            topic_query TEXT NOT NULL DEFAULT '',
            period_label TEXT NOT NULL DEFAULT '',
            start_date TEXT NOT NULL DEFAULT '',
            end_date TEXT NOT NULL DEFAULT '',
            group_ids_json TEXT NOT NULL DEFAULT '[]',
            group_names_json TEXT NOT NULL DEFAULT '[]',
            style TEXT NOT NULL DEFAULT 'auto',
            model TEXT NOT NULL DEFAULT '',
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            source_count INTEGER NOT NULL DEFAULT 0,
            archive_path TEXT NOT NULL DEFAULT '',
            content TEXT NOT NULL DEFAULT '',
            pinned INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )
    """)
    conn.execute("CREATE INDEX idx_syntheses_mode_updated ON syntheses(mode, updated_at DESC)")
    conn.execute("CREATE INDEX idx_syntheses_pinned_updated ON syntheses(pinned DESC, updated_at DESC)")
    conn.execute("""
        CREATE TABLE synthesis_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            synthesis_id INTEGER NOT NULL REFERENCES syntheses(id) ON DELETE CASCADE,
            ref_key TEXT NOT NULL,
            source_kind TEXT NOT NULL,
            source_id INTEGER NOT NULL,
            source_title TEXT NOT NULL DEFAULT '',
            source_group_name TEXT NOT NULL DEFAULT '',
            source_date TEXT NOT NULL DEFAULT '',
            source_excerpt TEXT NOT NULL DEFAULT '',
            UNIQUE(synthesis_id, ref_key)
        )
    """)
    conn.execute("CREATE INDEX idx_synthesis_sources_parent ON synthesis_sources(synthesis_id, id ASC)")
    conn.execute("CREATE INDEX idx_synthesis_sources_ref ON synthesis_sources(source_kind, source_id)")
    conn.execute("""
        CREATE VIRTUAL TABLE syntheses_fts USING fts5(
            title,
            topic_query,
            period_label,
            content,
            content='syntheses',
            content_rowid='id',
            tokenize='trigram'
        )
    """)
    conn.execute("""
        CREATE TRIGGER trg_syntheses_ai AFTER INSERT ON syntheses BEGIN
            INSERT INTO syntheses_fts(rowid, title, topic_query, period_label, content)
            VALUES (
                new.id,
                COALESCE(new.title, ''),
                COALESCE(new.topic_query, ''),
                COALESCE(new.period_label, ''),
                COALESCE(new.content, '')
            );
        END
    """)
    conn.execute("""
        CREATE TRIGGER trg_syntheses_ad AFTER DELETE ON syntheses BEGIN
            INSERT INTO syntheses_fts(syntheses_fts, rowid, title, topic_query, period_label, content)
            VALUES (
                'delete',
                old.id,
                COALESCE(old.title, ''),
                COALESCE(old.topic_query, ''),
                COALESCE(old.period_label, ''),
                COALESCE(old.content, '')
            );
        END
    """)
    conn.execute("""
        CREATE TRIGGER trg_syntheses_au AFTER UPDATE ON syntheses BEGIN
            INSERT INTO syntheses_fts(syntheses_fts, rowid, title, topic_query, period_label, content)
            VALUES (
                'delete',
                old.id,
                COALESCE(old.title, ''),
                COALESCE(old.topic_query, ''),
                COALESCE(old.period_label, ''),
                COALESCE(old.content, '')
            );
            INSERT INTO syntheses_fts(rowid, title, topic_query, period_label, content)
            VALUES (
                new.id,
                COALESCE(new.title, ''),
                COALESCE(new.topic_query, ''),
                COALESCE(new.period_label, ''),
                COALESCE(new.content, '')
            );
        END
    """)
    fav_cols = {row[1] for row in conn.execute("PRAGMA table_info(favorites)").fetchall()}
    if "synthesis_id" not in fav_cols:
        conn.execute("ALTER TABLE favorites ADD COLUMN synthesis_id INTEGER REFERENCES syntheses(id) ON DELETE SET NULL")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_favorites_synthesis_id ON favorites(synthesis_id)")


def _migrate_v7_monitor_telemetry(conn: sqlite3.Connection) -> None:
    """v7: 无损扩展 token_usage 为全链路模型调用遥测表（状态、TTFT、重试、错误分类与缓存命中）。"""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    cols = {row[1] for row in conn.execute("PRAGMA table_info(token_usage)").fetchall()}
    additions = [
        ("status", "TEXT NOT NULL DEFAULT 'ok'"),
        ("ttft_ms", "INTEGER NOT NULL DEFAULT 0"),
        ("retries", "INTEGER NOT NULL DEFAULT 0"),
        ("error_type", "TEXT NOT NULL DEFAULT ''"),
        ("error_message", "TEXT NOT NULL DEFAULT ''"),
        ("cache_hit", "INTEGER NOT NULL DEFAULT 0"),
    ]
    for col_name, col_def in additions:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE token_usage ADD COLUMN {col_name} {col_def}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_token_usage_status_time ON token_usage(status, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_token_usage_model_time ON token_usage(model, created_at DESC)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_token_usage_task_time ON token_usage(task_type, created_at DESC)")


def _migrate_v8_member_profiles(conn: sqlite3.Connection) -> None:
    """v8: 群友长期个人画像表（独立持久化、增量水位线、FTS5 检索、预留 sender_id 跨群索引）。"""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS member_profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id TEXT NOT NULL,
            group_name TEXT NOT NULL DEFAULT '',
            sender_id TEXT NOT NULL,
            display_name TEXT NOT NULL DEFAULT '',
            aliases_json TEXT NOT NULL DEFAULT '[]',
            one_liner TEXT NOT NULL DEFAULT '',
            tags_json TEXT NOT NULL DEFAULT '[]',
            card_json TEXT NOT NULL DEFAULT '{}',
            biography_md TEXT NOT NULL DEFAULT '',
            evidences_json TEXT NOT NULL DEFAULT '[]',
            change_log_json TEXT NOT NULL DEFAULT '[]',
            behavior_stats_json TEXT NOT NULL DEFAULT '{}',
            user_note TEXT NOT NULL DEFAULT '',
            user_tags_json TEXT NOT NULL DEFAULT '[]',
            pinned INTEGER NOT NULL DEFAULT 0,
            version INTEGER NOT NULL DEFAULT 1,
            last_analyzed_msg_ts INTEGER NOT NULL DEFAULT 0,
            last_analyzed_msg_id INTEGER NOT NULL DEFAULT 0,
            analyzed_msg_count INTEGER NOT NULL DEFAULT 0,
            analyzed_char_count INTEGER NOT NULL DEFAULT 0,
            first_msg_ts INTEGER NOT NULL DEFAULT 0,
            last_msg_ts INTEGER NOT NULL DEFAULT 0,
            model TEXT NOT NULL DEFAULT '',
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            archive_path TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL,
            UNIQUE(group_id, sender_id)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_member_profiles_group_updated ON member_profiles(group_id, updated_at DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_member_profiles_sender ON member_profiles(sender_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_member_profiles_pinned ON member_profiles(group_id, pinned DESC, updated_at DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_messages_group_reply ON messages(group_id, reply_to_id)"
    )
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS member_profiles_fts USING fts5(
            display_name,
            aliases_json,
            one_liner,
            tags_json,
            user_tags_json,
            user_note,
            card_json,
            biography_md,
            content='member_profiles',
            content_rowid='id',
            tokenize='trigram'
        )
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS trg_member_profiles_ai AFTER INSERT ON member_profiles BEGIN
            INSERT INTO member_profiles_fts(
                rowid, display_name, aliases_json, one_liner, tags_json,
                user_tags_json, user_note, card_json, biography_md
            )
            VALUES (
                new.id,
                COALESCE(new.display_name, ''),
                COALESCE(new.aliases_json, ''),
                COALESCE(new.one_liner, ''),
                COALESCE(new.tags_json, ''),
                COALESCE(new.user_tags_json, ''),
                COALESCE(new.user_note, ''),
                COALESCE(new.card_json, ''),
                COALESCE(new.biography_md, '')
            );
        END
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS trg_member_profiles_ad AFTER DELETE ON member_profiles BEGIN
            INSERT INTO member_profiles_fts(
                member_profiles_fts, rowid, display_name, aliases_json, one_liner, tags_json,
                user_tags_json, user_note, card_json, biography_md
            )
            VALUES (
                'delete',
                old.id,
                COALESCE(old.display_name, ''),
                COALESCE(old.aliases_json, ''),
                COALESCE(old.one_liner, ''),
                COALESCE(old.tags_json, ''),
                COALESCE(old.user_tags_json, ''),
                COALESCE(old.user_note, ''),
                COALESCE(old.card_json, ''),
                COALESCE(old.biography_md, '')
            );
        END
    """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS trg_member_profiles_au AFTER UPDATE ON member_profiles BEGIN
            INSERT INTO member_profiles_fts(
                member_profiles_fts, rowid, display_name, aliases_json, one_liner, tags_json,
                user_tags_json, user_note, card_json, biography_md
            )
            VALUES (
                'delete',
                old.id,
                COALESCE(old.display_name, ''),
                COALESCE(old.aliases_json, ''),
                COALESCE(old.one_liner, ''),
                COALESCE(old.tags_json, ''),
                COALESCE(old.user_tags_json, ''),
                COALESCE(old.user_note, ''),
                COALESCE(old.card_json, ''),
                COALESCE(old.biography_md, '')
            );
            INSERT INTO member_profiles_fts(
                rowid, display_name, aliases_json, one_liner, tags_json,
                user_tags_json, user_note, card_json, biography_md
            )
            VALUES (
                new.id,
                COALESCE(new.display_name, ''),
                COALESCE(new.aliases_json, ''),
                COALESCE(new.one_liner, ''),
                COALESCE(new.tags_json, ''),
                COALESCE(new.user_tags_json, ''),
                COALESCE(new.user_note, ''),
                COALESCE(new.card_json, ''),
                COALESCE(new.biography_md, '')
            );
        END
    """)


def _migrate_v9_cross_group_profiles(conn: sqlite3.Connection) -> None:
    """独立的跨群快照。原始消息过期、单群画像重算均不级联删除。"""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    conn.execute("""
        CREATE TABLE cross_group_profiles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_id TEXT NOT NULL UNIQUE,
            display_name TEXT NOT NULL,
            aliases_json TEXT NOT NULL DEFAULT '[]',
            source_group_ids_json TEXT NOT NULL,
            source_group_names_json TEXT NOT NULL,
            source_profile_ids_json TEXT NOT NULL,
            group_differences_json TEXT NOT NULL DEFAULT '[]',
            behavior_summary_json TEXT NOT NULL DEFAULT '{}',
            one_liner TEXT NOT NULL DEFAULT '',
            tags_json TEXT NOT NULL DEFAULT '[]',
            card_json TEXT NOT NULL DEFAULT '{}',
            biography_md TEXT NOT NULL DEFAULT '',
            evidences_json TEXT NOT NULL DEFAULT '[]',
            change_log_json TEXT NOT NULL DEFAULT '[]',
            user_note TEXT NOT NULL DEFAULT '',
            user_tags_json TEXT NOT NULL DEFAULT '[]',
            pinned INTEGER NOT NULL DEFAULT 0,
            version INTEGER NOT NULL DEFAULT 1,
            model TEXT NOT NULL DEFAULT '',
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            archive_path TEXT NOT NULL DEFAULT '',
            created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL
        )
    """)
    fields = ("display_name", "aliases_json", "one_liner", "tags_json", "user_tags_json",
              "user_note", "card_json", "biography_md", "group_differences_json")
    cols = ", ".join(fields)
    conn.execute(f"""
        CREATE VIRTUAL TABLE cross_group_profiles_fts USING fts5(
            {cols}, content='cross_group_profiles', content_rowid='id', tokenize='trigram'
        )
    """)
    new = ", ".join("new." + f for f in fields)
    old = ", ".join("old." + f for f in fields)
    insert = f"INSERT INTO cross_group_profiles_fts(rowid, {cols}) VALUES (new.id, {new});"
    delete = (f"INSERT INTO cross_group_profiles_fts(cross_group_profiles_fts, rowid, {cols}) "
              f"VALUES ('delete', old.id, {old});")
    for suffix, event, action in (("ai", "INSERT", insert), ("ad", "DELETE", delete),
                                  ("au", "UPDATE", delete + insert)):
        conn.execute(f"CREATE TRIGGER trg_cross_group_profiles_{suffix} AFTER {event} "
                     f"ON cross_group_profiles BEGIN {action} END")


def _migrate_v10_message_media(conn: sqlite3.Connection) -> None:
    """v10: 统一多媒体本地收纳底座（message_media）与知识收藏媒体永久绑定表（favorite_media）。"""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS message_media (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id TEXT NOT NULL,
            message_id TEXT NOT NULL,
            media_index INTEGER NOT NULL DEFAULT 0,
            media_type TEXT NOT NULL DEFAULT 'image',
            sha256 TEXT NOT NULL DEFAULT '',
            rel_path TEXT NOT NULL DEFAULT '',
            mime_type TEXT NOT NULL DEFAULT '',
            file_size INTEGER NOT NULL DEFAULT 0,
            width INTEGER NOT NULL DEFAULT 0,
            height INTEGER NOT NULL DEFAULT 0,
            duration_sec REAL NOT NULL DEFAULT 0,
            original_name TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending',
            keep_forever INTEGER NOT NULL DEFAULT 0,
            created_at INTEGER NOT NULL,
            ocr_text TEXT NOT NULL DEFAULT '',
            vlm_caption TEXT NOT NULL DEFAULT '',
            transcript_text TEXT NOT NULL DEFAULT '',
            analysis_model TEXT NOT NULL DEFAULT '',
            analyzed_at INTEGER NOT NULL DEFAULT 0,
            UNIQUE(group_id, message_id, media_index)
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_message_media_group_msg ON message_media(group_id, message_id)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_message_media_sha256 ON message_media(sha256)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_message_media_keep ON message_media(keep_forever)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_message_media_type ON message_media(media_type)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_message_media_status ON message_media(status)"
    )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS favorite_media (
            favorite_id INTEGER NOT NULL REFERENCES favorites(id) ON DELETE CASCADE,
            media_id INTEGER NOT NULL REFERENCES message_media(id) ON DELETE CASCADE,
            PRIMARY KEY (favorite_id, media_id)
        ) WITHOUT ROWID
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_favorite_media_media ON favorite_media(media_id)"
    )


MIGRATIONS: List[Tuple[int, Callable[[sqlite3.Connection], None]]] = [
    (1, _migrate_v1_core_tables),
    (2, _migrate_v2_qa_history_tables),
    (3, _migrate_v3_fts5_indexes),
    (4, _migrate_v4_message_coverage),
    (5, _migrate_v5_knowledge),
    (6, _migrate_v6_syntheses),
    (7, _migrate_v7_monitor_telemetry),
    (8, _migrate_v8_member_profiles),
    (9, _migrate_v9_cross_group_profiles),
    (10, _migrate_v10_message_media),
]


def get_schema_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("PRAGMA user_version").fetchone()
    return int(row[0]) if row else 0


def run_migrations(conn: sqlite3.Connection, tz_name: str = DEFAULT_TIMEZONE) -> int:
    """按 PRAGMA user_version 顺序执行增量无损迁移，返回最新版本号。"""
    current = get_schema_version(conn)
    for version, fn in MIGRATIONS:
        if current < version:
            logger.info("执行 SQLite Schema 迁移: v%d -> v%d", current, version)
            fn(conn)
            if version == 5:
                from app.citations import link_existing_quotes
                link_existing_quotes(conn, tz_name)
            conn.execute(f"PRAGMA user_version = {int(version)}")
            current = version
    return current


def build_fts_or_query(terms: List[str]) -> str:
    """将多个关键词安全转义为 FTS5 OR 查询表达式（防特殊符号触发语法错误）。"""
    escaped = []
    for raw in terms:
        clean = str(raw or "").strip()
        if len(clean) >= 3:
            quoted = '"' + clean.replace('"', '""') + '"'
            escaped.append(quoted)
    return " OR ".join(escaped)
