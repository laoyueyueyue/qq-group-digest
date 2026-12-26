from __future__ import annotations

import re
import sqlite3
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from app.storage.connection import SQLiteConnectionManager
from app.storage.migrations import build_fts_or_query
from app.tz import DEFAULT_TIMEZONE, now_in_tz


_PENDING = "NOT EXISTS (SELECT 1 FROM processed_messages p WHERE p.message_row = messages.id)"


def extract_search_keywords(query: str) -> List[str]:
    parts = re.split(r"[\s,，、;；]+", (query or "").strip())
    return list(dict.fromkeys(p for p in parts if p))[:8]


def _media_match(keywords: List[str], alias: str) -> Tuple[str, List[str]]:
    # 一个 EXISTS 同时检查语音和图片，避免多媒体命中使消息重复或分页失真。
    conditions = []
    for kind, column in (("audio", "transcript_text"), ("image", "ocr_text")):
        matches = " OR ".join([f"instr(lower(mm.{column}), lower(?)) > 0"] * len(keywords))
        conditions.append(f"(mm.media_type = '{kind}' AND mm.{column} != '' AND ({matches}))")
    return (
        f"EXISTS (SELECT 1 FROM message_media mm WHERE mm.group_id = {alias}.group_id "
        f"AND mm.message_id = {alias}.message_id AND mm.status = 'ready' "
        f"AND ({' OR '.join(conditions)}))",
        keywords * len(conditions),
    )


class MessageRepository:
    """原始群聊消息存储与检索仓库（支持成员白名单过滤、跨成员引用补齐、单次聚合统计与 FTS5 跨群检索）。"""

    def __init__(self, conn_mgr: SQLiteConnectionManager, blocked_by_group: Callable[[], Dict[str, List[str]]] = dict):
        # 每次读取最新的群设置，保存后立即生效。采集、成员名册与原始备份保持完整。
        self.blocked_by_group = blocked_by_group
        self.conn_mgr = conn_mgr

    @staticmethod
    def _sender_filter_clause(allowed_senders: Optional[List[str]], alias: str = "") -> Tuple[str, List[Any]]:
        clean = [str(x).strip() for x in (allowed_senders or []) if str(x).strip()]
        if not clean:
            return "", []
        prefix = f"{alias}." if alias else ""
        placeholders = ",".join(["?"] * len(clean))
        # QQ 号只匹配账号。无账号的导入记录仍支持按纯数字昵称筛选。
        return (
            f"({prefix}sender_id IN ({placeholders}) OR "
            f"({prefix}sender_name IN ({placeholders}) AND "
            f"({prefix}sender_id = '' OR {prefix}sender_name GLOB '*[^0-9]*')))",
            clean + clean,
        )

    def _visible_senders(self, group_id: str, allowed_senders: Optional[List[str]]) -> Tuple[str, List[Any]]:
        allowed, params = self._sender_filter_clause(allowed_senders)
        blocked, excluded = self._sender_filter_clause(self.blocked_by_group().get(str(group_id)))
        if not blocked:
            return allowed, params
        return (allowed + " AND " if allowed else "") + "NOT " + blocked, params + excluded

    def _enrich_reply_previews(
        self, conn: sqlite3.Connection, items: List[Dict[str, Any]], group_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """为缺少 reply_preview 但有 reply_to_id 的消息补齐被引用摘要（支持单群与跨群结果）。"""
        blocked = self.blocked_by_group()
        missing_by_group: Dict[str, List[str]] = {}
        seen_pairs: set[Tuple[str, str]] = set()
        for item in items:
            rid = str(item.get("reply_to_id") or "").strip()
            gid = str(group_id or item.get("group_id") or "").strip()
            if gid in blocked:
                # 旧缓存可能含有已屏蔽的原文。仅从可核实、未屏蔽的父消息重建引用。
                item["reply_preview"] = None
            if rid and gid and not item.get("reply_preview") and (gid, rid) not in seen_pairs:
                seen_pairs.add((gid, rid))
                missing_by_group.setdefault(gid, []).append(rid)

        if not missing_by_group:
            return items

        ref_map: Dict[Tuple[str, str], str] = {}
        for gid, missing_ids in missing_by_group.items():
            hidden, params = self._sender_filter_clause(blocked.get(gid))
            visible = f" AND NOT {hidden}" if hidden else ""
            for i in range(0, len(missing_ids), 200):
                batch = missing_ids[i : i + 200]
                placeholders = ",".join(["?"] * len(batch))
                rows = conn.execute(
                    f"SELECT message_id, sender_name, content FROM messages WHERE group_id = ? AND message_id IN ({placeholders}){visible}",
                    [gid] + batch + params,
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

    def has_stored_messages(self, group_id, start_ts, end_ts, source_id=None) -> bool:
        """区分原文已过期和被成员规则全部过滤，不返回原文。"""
        sql = "SELECT 1 FROM messages WHERE group_id=? AND timestamp BETWEEN ? AND ?"
        params = [group_id, start_ts, end_ts]
        if source_id is not None:
            sql += " AND id IN (SELECT message_row FROM summary_sources WHERE summary_id=?)"
            params.append(source_id)
        with self.conn_mgr.read() as conn:
            return conn.execute(sql + " LIMIT 1", params).fetchone() is not None

    def get_messages(
        self,
        group_id: str,
        start_ts: int,
        end_ts: int,
        limit: Optional[int] = None,
        allowed_senders: Optional[List[str]] = None,
        *,
        pending_only: bool = False,
        include_progress: bool = False,
        source_summary_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        clauses = ["group_id = ?", "timestamp >= ?", "timestamp <= ?"]
        params: List[Any] = [str(group_id), int(start_ts), int(end_ts)]
        if pending_only:
            clauses.append(_PENDING)
        if source_summary_id is not None:
            clauses.append("id IN (SELECT message_row FROM summary_sources WHERE summary_id = ?)")
            params.append(source_summary_id)
        sender_sql, sender_params = self._visible_senders(group_id, allowed_senders)
        if sender_sql:
            clauses.append(sender_sql)
            params.extend(sender_params)

        fields = f"*, {_PENDING} AS is_pending" if include_progress else "*"
        sql = f"SELECT {fields} FROM messages WHERE {' AND '.join(clauses)} ORDER BY timestamp ASC, id ASC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        with self.conn_mgr.read() as conn:
            rows = conn.execute(sql, params).fetchall()
            items = [dict(r) for r in rows]
            return self._enrich_reply_previews(conn, items, group_id=str(group_id))

    def context(self, row_id: int, group_id: str, allowed_senders, radius: int):
        """同群按 (时间, 行号) 双向取邻近消息，避免相同时间戳错位。"""
        clause, senders = self._visible_senders(group_id, allowed_senders)
        where = "group_id=?" + (" AND " + clause if clause else "")
        with self.conn_mgr.read() as conn:
            target = conn.execute(
                f"SELECT * FROM messages WHERE {where} AND id=?", [group_id, *senders, row_id]
            ).fetchone()
            if not target:
                return None

            def side(op, direction):
                rows = conn.execute(
                    f"""SELECT * FROM messages WHERE {where} AND (timestamp,id) {op} (?,?)
                        ORDER BY timestamp {direction}, id {direction} LIMIT ?""",
                    [group_id, *senders, target["timestamp"], row_id, radius],
                )
                return [dict(r) for r in rows]

            items = side("<", "DESC")[::-1] + [dict(target)] + side(">", "ASC")
            return self._enrich_reply_previews(conn, items, group_id)

    def get_recent_messages(
        self,
        group_id: str,
        limit: int = 100,
        allowed_senders: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        clauses = ["group_id = ?"]
        params: List[Any] = [str(group_id)]
        sender_sql, sender_params = self._visible_senders(group_id, allowed_senders)
        if sender_sql:
            clauses.append(sender_sql)
            params.extend(sender_params)
        params.append(int(limit))
        sql = f"SELECT * FROM messages WHERE {' AND '.join(clauses)} ORDER BY timestamp DESC, id DESC LIMIT ?"
        with self.conn_mgr.read() as conn:
            rows = conn.execute(sql, params).fetchall()
            items = [dict(r) for r in reversed(rows)]
            return self._enrich_reply_previews(conn, items, group_id=str(group_id))

    def get_member_history(
        self, group_id: str, sender: str, *, start_ts: Optional[int], end_ts: Optional[int],
        keyword: str, limit: int, offset: int, source_id: Optional[int] = None,
    ) -> Tuple[List[Dict[str, Any]], int]:
        # 先按人筛选再分页。纯数字按 QQ 号匹配，避免混入把别人 QQ 号当昵称的账号。
        identity, sender_params = self._sender_filter_clause([sender])
        params: List[Any] = [group_id, *sender_params]
        clauses = ["group_id = ?", identity]
        visible, excluded = self._visible_senders(group_id, None)
        if visible:
            clauses.append(visible)
            params.extend(excluded)
        if source_id is not None:
            clauses.append("id IN (SELECT message_row FROM summary_sources WHERE summary_id = ?)")
            params.append(source_id)
        if start_ts is not None:
            clauses.append("timestamp >= ?")
            params.append(start_ts)
        if end_ts is not None:
            clauses.append("timestamp <= ?")
            params.append(end_ts)
        terms = extract_search_keywords(keyword) or ([keyword] if keyword else [])
        if terms:
            media_sql, media_params = _media_match(terms, "messages")
            body_sql = " OR ".join(["instr(lower(content), lower(?)) > 0"] * len(terms))
            clauses.append(f"({body_sql} OR {media_sql})")
            params.extend([*terms, *media_params])
        where = " AND ".join(clauses)
        with self.conn_mgr.read() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM messages WHERE {where}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM messages WHERE {where} ORDER BY timestamp DESC, id DESC LIMIT ? OFFSET ?",
                [*params, limit, offset],
            ).fetchall()
            items = [dict(row) for row in reversed(rows)]
            return self._enrich_reply_previews(conn, items, group_id=group_id), total

    def image_texts(self, messages: List[Dict[str, Any]]) -> Dict[Tuple[str, str], List[str]]:
        """只读取本次命中的消息，按媒体顺序返回完整图片文字，不依赖展示 DTO。"""
        keys = list(dict.fromkeys((str(m["group_id"]), str(m["message_id"])) for m in messages))
        result: Dict[Tuple[str, str], List[str]] = {}
        if not keys:
            return result
        with self.conn_mgr.read() as conn:
            for start in range(0, len(keys), 400):
                batch = keys[start:start + 400]
                values = ",".join(["(?, ?)"] * len(batch))
                rows = conn.execute(
                    f"""WITH wanted(group_id, message_id) AS (VALUES {values})
                        SELECT mm.group_id, mm.message_id, mm.ocr_text
                        FROM wanted JOIN message_media mm USING (group_id, message_id)
                        WHERE mm.media_type = 'image' AND mm.status = 'ready' AND mm.ocr_text != ''
                        ORDER BY mm.media_index""",
                    [value for key in batch for value in key],
                )
                for row in rows:
                    text = row["ocr_text"].strip()
                    if text:
                        result.setdefault((row["group_id"], row["message_id"]), []).append(text)
        return result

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

        media_sql, media_params = _media_match(clean_kws, alias)
        or_parts.append(media_sql)
        params.extend(media_params)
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

        # 临时查看全员只放宽白名单，跨群时同一账号在其他群仍正常显示。
        for gid, senders in self.blocked_by_group().items():
            if clean_gids and gid not in clean_gids:
                continue
            hidden, excluded = self._sender_filter_clause(senders, alias="m")
            if hidden:
                clauses.append(f"(m.group_id != ? OR NOT {hidden})")
                params.extend([gid, *excluded])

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

    def get_latest_message_ts(self, group_id: str) -> int:
        with self.conn_mgr.read() as conn:
            row = conn.execute(
                "SELECT COALESCE(MAX(timestamp), 0) FROM messages WHERE group_id = ?",
                (str(group_id),),
            ).fetchone()
            return int(row[0] or 0) if row else 0

    def get_latest_timestamps(self, group_ids: Iterable[str]) -> Dict[str, int]:
        clean_ids = list(dict.fromkeys(str(g).strip() for g in group_ids if str(g).strip()))
        if not clean_ids:
            return {}
        placeholders = ",".join(["?"] * len(clean_ids))
        with self.conn_mgr.read() as conn:
            rows = conn.execute(
                f"SELECT group_id, COALESCE(MAX(timestamp), 0) AS max_ts "
                f"FROM messages WHERE group_id IN ({placeholders}) GROUP BY group_id",
                clean_ids,
            ).fetchall()
        found = {str(r["group_id"]): int(r["max_ts"] or 0) for r in rows}
        return {gid: found.get(gid, 0) for gid in clean_ids}

    @staticmethod
    def _is_int_like_message_id(message_id: str) -> bool:
        s = str(message_id or "").strip()
        return bool(s) and (s.isdigit() or (s.startswith("-") and s[1:].isdigit()))

    def find_recent_gaps(
        self,
        group_id: str,
        *,
        since_ts: int,
        until_ts: Optional[int] = None,
        min_gap_seconds: int = 1800,
        max_gaps: int = 20,
    ) -> List[Dict[str, Any]]:
        """
        扫描指定时间窗内该群原始消息中的显著时间断层（按最新断层优先返回）。
        不做成员过滤，确保真实反映采集链路中的缺失区间。
        """
        gid = str(group_id).strip()
        threshold = max(60, int(min_gap_seconds))
        clauses = ["group_id = ?", "timestamp >= ?"]
        params: List[Any] = [gid, int(since_ts)]
        if until_ts is not None:
            clauses.append("timestamp <= ?")
            params.append(int(until_ts))
        sql = (
            f"SELECT id, message_id, timestamp, source FROM messages "
            f"WHERE {' AND '.join(clauses)} ORDER BY timestamp ASC, id ASC"
        )
        with self.conn_mgr.read() as conn:
            rows = conn.execute(sql, params).fetchall()

        if len(rows) < 2:
            return []

        gaps: List[Dict[str, Any]] = []
        total_rows = len(rows)
        for idx in range(1, total_rows):
            prev_ts = int(rows[idx - 1]["timestamp"] or 0)
            curr_ts = int(rows[idx]["timestamp"] or 0)
            if prev_ts <= 0 or curr_ts <= prev_ts:
                continue
            gap_sec = curr_ts - prev_ts
            if gap_sec < threshold:
                continue

            # 优先选择断层后首条有效的 OneBot 数字型 message_id 作为锚点，避开群文件通知或手工导入伪 ID
            anchor_mid: Optional[str] = None
            curr_mid = str(rows[idx]["message_id"] or "").strip()
            curr_src = str(rows[idx]["source"] or "").strip()
            if self._is_int_like_message_id(curr_mid) and curr_src in ("onebot", "onebot_history", ""):
                anchor_mid = curr_mid
            else:
                lookahead_limit = min(total_rows, idx + 15)
                for j in range(idx, lookahead_limit):
                    cand_ts = int(rows[j]["timestamp"] or 0)
                    if cand_ts - curr_ts > 1800:
                        break
                    cand_mid = str(rows[j]["message_id"] or "").strip()
                    cand_src = str(rows[j]["source"] or "").strip()
                    if self._is_int_like_message_id(cand_mid) and cand_src in ("onebot", "onebot_history", ""):
                        anchor_mid = cand_mid
                        break
                if anchor_mid is None and curr_mid and curr_src in ("onebot", "onebot_history", ""):
                    anchor_mid = curr_mid

            gaps.append(
                {
                    "group_id": gid,
                    "gap_start_ts": prev_ts,
                    "gap_end_ts": curr_ts,
                    "gap_seconds": gap_sec,
                    "anchor_message_id": anchor_mid,
                }
            )

        gaps.sort(key=lambda item: (-item["gap_end_ts"], -item["gap_seconds"]))
        return gaps[: max(1, int(max_gaps))]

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
        sender_sql, sender_params = self._visible_senders(group_id, allowed_senders)

        with self.conn_mgr.read() as conn:
            if sender_sql:
                msg_row = conn.execute(
                    f"""
                    SELECT
                        COUNT(*) AS total_unfiltered,
                        COALESCE(SUM(CASE WHEN {sender_sql} THEN 1 ELSE 0 END), 0) AS total_filtered,
                        COALESCE(SUM(CASE WHEN timestamp >= ? AND {sender_sql} THEN 1 ELSE 0 END), 0) AS today_cnt,
                        COALESCE(SUM(CASE WHEN timestamp <= ? AND {sender_sql} AND {_PENDING} THEN 1 ELSE 0 END), 0) AS unread_cnt,
                        COALESCE(MAX(CASE WHEN {sender_sql} THEN timestamp ELSE 0 END), 0) AS last_msg_ts
                    FROM messages
                    WHERE group_id = ?
                    """,
                    sender_params
                    + [today_start]
                    + sender_params
                    + [int(now.timestamp())]
                    + sender_params
                    + sender_params
                    + [str(group_id)],
                ).fetchone()
            else:
                msg_row = conn.execute(
                    f"""
                    SELECT
                        COUNT(*) AS total_unfiltered,
                        COUNT(*) AS total_filtered,
                        COALESCE(SUM(CASE WHEN timestamp >= ? THEN 1 ELSE 0 END), 0) AS today_cnt,
                        COALESCE(SUM(CASE WHEN timestamp <= ? AND {_PENDING} THEN 1 ELSE 0 END), 0) AS unread_cnt,
                        COALESCE(MAX(timestamp), 0) AS last_msg_ts
                    FROM messages
                    WHERE group_id = ?
                    """,
                    (today_start, int(now.timestamp()), str(group_id)),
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
            "sender_whitelist_active": bool(allowed_senders),
            "today_messages": int(msg_row["today_cnt"] or 0),
            "pending_messages": int(msg_row["unread_cnt"] or 0),
            "last_message_ts": int(msg_row["last_msg_ts"] or 0),
            "last_summary_ts": int(cursor_ts),
            "latest_summary_created_at": int(latest_arc["created_at"]) if latest_arc else 0,
            "archive_count": int(arc_cnt_row["cnt"] or 0) if arc_cnt_row else 0,
            "latest_summary_id": int(latest_arc["id"]) if latest_arc else None,
            "latest_summary_date": str(latest_arc["summary_date"]) if latest_arc else "",
            "latest_summary_mode": str(latest_arc["range_mode"]) if latest_arc else "",
        }

    def selected_names(self, group_id: str, senders: List[str]) -> Dict[str, str]:
        """只查询选中账号最近的群名片，不受成员列表分页限制。"""
        if not senders:
            return {}
        values = ",".join("(?)" for _ in senders)
        with self.conn_mgr.read() as conn:
            rows = conn.execute(
                f"""WITH selected(sid) AS (VALUES {values})
                    SELECT sid, (SELECT sender_name FROM messages
                        WHERE group_id=? AND sender_id=sid ORDER BY timestamp DESC, id DESC LIMIT 1)
                    FROM selected""",
                [*senders, str(group_id)],
            )
            return {sid: name for sid, name in rows if name}

    def get_group_members(self, group_id: str, limit: int = 300) -> List[Dict[str, Any]]:
        with self.conn_mgr.read() as conn:
            rows = conn.execute(
                """
                SELECT sender_id, sender_name, COUNT(*) AS msg_count, MAX(timestamp) AS last_ts, MAX(id) AS last_id
                FROM messages
                WHERE group_id = ?
                GROUP BY sender_id, sender_name ORDER BY last_ts, last_id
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
