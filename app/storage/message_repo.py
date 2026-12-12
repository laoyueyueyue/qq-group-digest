from __future__ import annotations

import sqlite3
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.storage.connection import SQLiteConnectionManager
from app.storage.migrations import build_fts_or_query
from app.tz import DEFAULT_TIMEZONE, now_in_tz


class MessageRepository:
    """原始群聊消息存储与检索仓库（支持成员白名单过滤、跨成员引用补齐、单次聚合统计与 FTS5 跨群检索）。"""

    def __init__(self, conn_mgr: SQLiteConnectionManager):
        self.conn_mgr = conn_mgr

    @staticmethod
    def _sender_filter_clause(allowed_senders: Optional[List[str]], alias: str = "") -> Tuple[str, List[Any]]:
        clean = [str(x).strip() for x in (allowed_senders or []) if str(x).strip()]
        if not clean:
            return "", []
        prefix = f"{alias}." if alias else ""
        placeholders = ",".join(["?"] * len(clean))
        return f"({prefix}sender_id IN ({placeholders}) OR {prefix}sender_name IN ({placeholders}))", clean + clean

    @staticmethod
    def _enrich_reply_previews(
        conn: sqlite3.Connection, items: List[Dict[str, Any]], group_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """为缺少 reply_preview 但有 reply_to_id 的消息补齐被引用摘要（支持单群与跨群结果）。"""
        missing_by_group: Dict[str, List[str]] = {}
        seen_pairs: set[Tuple[str, str]] = set()
        for item in items:
            rid = str(item.get("reply_to_id") or "").strip()
            gid = str(group_id or item.get("group_id") or "").strip()
            if rid and gid and not item.get("reply_preview") and (gid, rid) not in seen_pairs:
                seen_pairs.add((gid, rid))
                missing_by_group.setdefault(gid, []).append(rid)

        if not missing_by_group:
            return items

        ref_map: Dict[Tuple[str, str], str] = {}
        for gid, missing_ids in missing_by_group.items():
            for i in range(0, len(missing_ids), 200):
                batch = missing_ids[i : i + 200]
                placeholders = ",".join(["?"] * len(batch))
                rows = conn.execute(
                    f"SELECT message_id, sender_name, content FROM messages WHERE group_id = ? AND message_id IN ({placeholders})",
                    [gid] + batch,
                ).fetchall()
                for r in rows:
                    snippet = str(r["content"] or "").replace("\n", " ")[:80]
                    ref_map[(gid, str(r["message_id"]))] = f"{r['sender_name'] or '群友'}: {snippet}"

        if ref_map:
            for item in items:
                rid = str(item.get("reply_to_id") or "").strip()
                gid = str(group_id or item.get("group_id") or "").strip()
                if rid and gid and not item.get("reply_preview") and (gid, rid) in ref_map:
                    item["reply_preview"] = ref_map[(gid, rid)]
        return items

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
        now = int(time.time())
        with self.conn_mgr.write() as conn:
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

    @staticmethod
    def _try_upgrade_legacy_sticker_placeholder(
        conn: sqlite3.Connection, gid: str, mid: str, new_content: str, new_type: str
    ) -> bool:
        """兼容历史旧数据：若库里记录仍为旧版 '[表情]' 占位而新抓取已解析出小黄脸名称，则原地刷新。"""
        if "[表情]" in new_content:
            return False
        upd = conn.execute(
            """
            UPDATE messages
            SET content = ?, msg_type = ?
            WHERE group_id = ? AND message_id = ? AND content LIKE '%[表情]%'
            """,
            (new_content, new_type, gid, mid),
        )
        return upd.rowcount > 0

    def save_messages_bulk(
        self, items: Iterable[Dict[str, Any]], *, upgrade_legacy_stickers: bool = True
    ) -> Tuple[int, int]:
        now = int(time.time())
        inserted = 0
        total = 0
        with self.conn_mgr.write() as conn:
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
                elif upgrade_legacy_stickers and self._try_upgrade_legacy_sticker_placeholder(
                    conn, gid, mid, new_content, new_type
                ):
                    inserted += 1
        return inserted, total - inserted

    def get_message_by_id(self, group_id: str, message_id: str) -> Optional[Dict[str, Any]]:
        with self.conn_mgr.read() as conn:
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
        with self.conn_mgr.read() as conn:
            rows = conn.execute(sql, params).fetchall()
            items = [dict(r) for r in rows]
            return self._enrich_reply_previews(conn, items, group_id=str(group_id))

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
        with self.conn_mgr.read() as conn:
            rows = conn.execute(sql, params).fetchall()
            items = [dict(r) for r in reversed(rows)]
            return self._enrich_reply_previews(conn, items, group_id=str(group_id))

    @staticmethod
    def _build_keyword_match_clause(keywords: List[str], alias: str = "m") -> Tuple[str, List[Any]]:
        """
        混合全文检索条件：
        - >= 3 字符词走 SQLite FTS5 trigram 索引（毫秒级）
        - 1~2 字符短词（如“东瑞”“腾讯”“AI”）自动回退 LIKE 匹配，避免 trigram 漏召回
        """
        clean_kws = [str(k).strip() for k in keywords if str(k).strip()][:8]
        if not clean_kws:
            return "", []

        fts_terms = [k for k in clean_kws if len(k) >= 3]
        short_terms = [k for k in clean_kws if len(k) < 3]

        or_parts: List[str] = []
        params: List[Any] = []

        if fts_terms:
            fts_expr = build_fts_or_query(fts_terms)
            if fts_expr:
                or_parts.append(f"{alias}.id IN (SELECT rowid FROM messages_fts WHERE messages_fts MATCH ?)")
                params.append(fts_expr)

        for kw in short_terms:
            or_parts.append(
                f"({alias}.content LIKE ? OR {alias}.sender_name LIKE ? "
                f"OR {alias}.extracted_links LIKE ? OR {alias}.reply_preview LIKE ?)"
            )
            pattern = f"%{kw}%"
            params.extend([pattern, pattern, pattern, pattern])

        if not or_parts:
            return "", []
        return f"({' OR '.join(or_parts)})", params

    def search_messages(
        self,
        group_id: str,
        keywords: List[str],
        days: int = 7,
        limit: int = 300,
        allowed_senders: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        return self.search_messages_cross_group(
            group_ids=[str(group_id)],
            keywords=keywords,
            days=days,
            limit=limit,
            allowed_senders_by_group={str(group_id): allowed_senders or []} if allowed_senders else None,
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
        """支持单群或跨群联合检索（自动结合 FTS5 trigram 索引与各群独立成员白名单）。"""
        clauses: List[str] = []
        params: List[Any] = []

        clean_gids = [str(g).strip() for g in (group_ids or []) if str(g).strip()]
        if clean_gids:
            if len(clean_gids) == 1:
                clauses.append("m.group_id = ?")
                params.append(clean_gids[0])
            else:
                placeholders = ",".join(["?"] * len(clean_gids))
                clauses.append(f"m.group_id IN ({placeholders})")
                params.extend(clean_gids)

        if days is not None and int(days) > 0:
            cutoff = int(time.time()) - int(days) * 86400
            clauses.append("m.timestamp >= ?")
            params.append(cutoff)

        # 按群分别套用成员白名单（非白名单群不加限制，白名单群仅保留名单成员）
        if allowed_senders_by_group:
            wl_clauses: List[str] = []
            for gid, senders in allowed_senders_by_group.items():
                sender_sql, sender_params = self._sender_filter_clause(senders, alias="m")
                if sender_sql:
                    wl_clauses.append(f"(m.group_id != ? OR {sender_sql})")
                    params.append(str(gid))
                    params.extend(sender_params)
            clauses.extend(wl_clauses)

        kw_sql, kw_params = self._build_keyword_match_clause(keywords, alias="m")
        if kw_sql:
            clauses.append(kw_sql)
            params.extend(kw_params)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT m.* FROM messages m {where} ORDER BY m.timestamp DESC, m.id DESC LIMIT ?"
        params.append(int(limit))

        with self.conn_mgr.read() as conn:
            rows = conn.execute(sql, params).fetchall()
            items = [dict(r) for r in reversed(rows)]
            single_gid = clean_gids[0] if len(clean_gids) == 1 else None
            return self._enrich_reply_previews(conn, items, group_id=single_gid)

    def cleanup_old_messages(self, retention_days: int = 7) -> int:
        cutoff = int(time.time()) - max(1, int(retention_days)) * 86400
        with self.conn_mgr.write() as conn:
            cur = conn.execute("DELETE FROM messages WHERE timestamp < ?", (cutoff,))
            return cur.rowcount

    def get_all_messages_for_export(self) -> List[Dict[str, Any]]:
        with self.conn_mgr.read() as conn:
            rows = conn.execute(
                "SELECT * FROM messages ORDER BY group_id ASC, timestamp ASC, id ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_earliest_message_ts(self) -> int:
        with self.conn_mgr.read() as conn:
            row = conn.execute("SELECT MIN(timestamp) FROM messages").fetchone()
            return int(row[0]) if row and row[0] else 0

    def get_total_message_count(self) -> int:
        with self.conn_mgr.read() as conn:
            row = conn.execute("SELECT COUNT(*) FROM messages").fetchone()
            return int(row[0]) if row else 0

    def get_group_stats(
        self,
        group_id: str,
        *,
        cursor_ts: int,
        allowed_senders: Optional[List[str]] = None,
        tz_name: Optional[str] = DEFAULT_TIMEZONE,
    ) -> Dict[str, Any]:
        """单次聚合 SQL 统计群聊全部指标，替代旧版每群 6 条独立 SQL 的 N+1 查询。"""
        now = now_in_tz(tz_name)
        today_start = int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
        sender_sql, sender_params = self._sender_filter_clause(allowed_senders)
        wl_active = bool(sender_sql)

        with self.conn_mgr.read() as conn:
            if wl_active:
                msg_row = conn.execute(
                    f"""
                    SELECT
                        COUNT(*) AS total_unfiltered,
                        COALESCE(SUM(CASE WHEN {sender_sql} THEN 1 ELSE 0 END), 0) AS total_filtered,
                        COALESCE(SUM(CASE WHEN timestamp >= ? AND {sender_sql} THEN 1 ELSE 0 END), 0) AS today_cnt,
                        COALESCE(SUM(CASE WHEN timestamp > ? AND {sender_sql} THEN 1 ELSE 0 END), 0) AS unread_cnt,
                        COALESCE(MAX(CASE WHEN {sender_sql} THEN timestamp ELSE 0 END), 0) AS last_msg_ts
                    FROM messages
                    WHERE group_id = ?
                    """,
                    sender_params
                    + [today_start]
                    + sender_params
                    + [int(cursor_ts)]
                    + sender_params
                    + sender_params
                    + [str(group_id)],
                ).fetchone()
            else:
                msg_row = conn.execute(
                    """
                    SELECT
                        COUNT(*) AS total_unfiltered,
                        COUNT(*) AS total_filtered,
                        COALESCE(SUM(CASE WHEN timestamp >= ? THEN 1 ELSE 0 END), 0) AS today_cnt,
                        COALESCE(SUM(CASE WHEN timestamp > ? THEN 1 ELSE 0 END), 0) AS unread_cnt,
                        COALESCE(MAX(timestamp), 0) AS last_msg_ts
                    FROM messages
                    WHERE group_id = ?
                    """,
                    (today_start, int(cursor_ts), str(group_id)),
                ).fetchone()

            arc_cnt_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM summaries WHERE group_id = ?",
                (str(group_id),),
            ).fetchone()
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

        total_filtered = int(msg_row["total_filtered"] or 0)
        total_unfiltered = int(msg_row["total_unfiltered"] or 0)
        return {
            "group_id": str(group_id),
            "total_messages_7d": total_filtered,
            "total_messages_retained": total_filtered,
            "total_messages_unfiltered": total_unfiltered,
            "sender_whitelist_active": wl_active,
            "today_messages": int(msg_row["today_cnt"] or 0),
            "pending_messages": int(msg_row["unread_cnt"] or 0),
            "last_message_ts": int(msg_row["last_msg_ts"] or 0),
            "last_summary_ts": int(cursor_ts),
            "archive_count": int(arc_cnt_row["cnt"] or 0) if arc_cnt_row else 0,
            "latest_summary_id": int(latest_arc["id"]) if latest_arc else None,
            "latest_summary_date": str(latest_arc["summary_date"]) if latest_arc else "",
            "latest_summary_mode": str(latest_arc["range_mode"]) if latest_arc else "",
        }

    def get_group_members(self, group_id: str, limit: int = 300) -> List[Dict[str, Any]]:
        with self.conn_mgr.read() as conn:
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
