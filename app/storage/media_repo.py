from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from app.storage.connection import SQLiteConnectionManager

logger = logging.getLogger("qq_digest.storage.media")

BROWSER_PLAYABLE_AUDIO_MIMES = {
    "audio/mpeg",
    "audio/mp3",
    "audio/wav",
    "audio/x-wav",
    "audio/wave",
    "audio/ogg",
    "audio/mp4",
    "audio/aac",
    "audio/x-m4a",
    "audio/flac",
    "audio/webm",
}


def is_browser_playable_media(media_type: str, mime_type: str) -> bool:
    mtype = str(media_type or "image").strip().lower()
    mime = str(mime_type or "").split(";", 1)[0].strip().lower()
    if mtype == "image":
        return True
    if mtype == "audio":
        return mime in BROWSER_PLAYABLE_AUDIO_MIMES
    return False


def is_safe_rel_path(rel_path: str) -> bool:
    """校验数据库存储的媒体相对路径是否安全（仅允许 POSIX 相对路径，禁止路径穿越与特殊字符）。"""
    raw = str(rel_path or "").strip()
    if not raw or "\x00" in raw or "\\" in raw or raw.startswith("/"):
        return False
    p = PurePosixPath(raw)
    if p.is_absolute():
        return False
    parts = p.parts
    if not parts:
        return False
    for part in parts:
        if part in ("", ".", "..") or ":" in part:
            return False
    return True


def resolve_media_path(media_dir: Path, rel_path: str) -> Optional[Path]:
    """将安全相对路径解析到 media_dir 内部，严防符号链接逃逸与路径穿越。"""
    if not is_safe_rel_path(rel_path):
        return None
    root = Path(media_dir).resolve()
    posix_rel = PurePosixPath(rel_path)
    raw_target = root / posix_rel
    # 沿途各级目录及目标本身均禁止符号链接
    cur = root
    for part in posix_rel.parts:
        cur = cur / part
        if cur.is_symlink():
            return None
    try:
        resolved = raw_target.resolve()
    except OSError:
        return None
    if resolved == root or not resolved.is_relative_to(root):
        return None
    return resolved


def serialize_media_dto(
    row: Dict[str, Any],
    *,
    asr_state: Optional[Dict[str, Any]] = None,
    ocr_state: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """面向前端的安全媒体 DTO（绝不泄露本地磁盘路径或已过期的 QQ 外链）。"""
    mid = int(row["id"])
    mtype = str(row.get("media_type") or "image")
    mime = str(row.get("mime_type") or "")
    transcript = str(row.get("transcript_text") or "")
    analysis_model = str(row.get("analysis_model") or "")
    analyzed_at = int(row.get("analyzed_at") or 0)

    asr_status = "idle"
    asr_error = ""
    if mtype == "audio":
        if asr_state and asr_state.get("status"):
            asr_status = str(asr_state["status"])
            asr_error = str(asr_state.get("error") or "")
        elif transcript.strip():
            asr_status = "done"
        elif analyzed_at > 0:
            asr_status = "empty"

    image_fields = {}
    name = str(row.get("original_name") or "")
    if mtype == "image":
        if any(char in name for char in ("/", "\\", ":", "?")):
            name = ""
        text = str(row.get("ocr_text") or "")
        status = "done" if text.strip() else "idle"
        if status == "idle" and analyzed_at and analysis_model.startswith("rapidocr"):
            status = "empty"
        image_fields = {
            "ocr_text": text,
            "ocr_status": (ocr_state or {}).get("status", status),
            "ocr_error": (ocr_state or {}).get("error", ""),
        }

    return {
        "id": mid,
        **image_fields,
        "group_id": str(row.get("group_id") or ""),
        "message_id": str(row.get("message_id") or ""),
        "media_index": int(row.get("media_index") or 0),
        "media_type": mtype,
        "mime_type": mime,
        "file_size": int(row.get("file_size") or 0),
        "width": int(row.get("width") or 0),
        "height": int(row.get("height") or 0),
        "duration_sec": float(row.get("duration_sec") or 0),
        "original_name": name,
        "keep_forever": bool(row.get("keep_forever")),
        "url": f"/api/media/files/{mid}",
        "created_at": int(row.get("created_at") or 0),
        "transcript_text": transcript,
        "analysis_model": analysis_model,
        "analyzed_at": analyzed_at,
        "playable": is_browser_playable_media(mtype, mime),
        "asr_status": asr_status,
        "asr_error": asr_error,
    }


def _prune_empty_parents(file_path: Path, stop_dir: Path) -> None:
    """删除孤立物理文件后清理空的 sha256 分级子目录。"""
    stop_resolved = stop_dir.resolve()
    parent = file_path.parent
    while True:
        try:
            if parent.resolve() == stop_resolved or not parent.resolve().is_relative_to(stop_resolved):
                break
            parent.rmdir()
            parent = parent.parent
        except OSError:
            break


class MediaRepository:
    """统一本地多媒体记录仓库（支持去重查询、消息/收藏批量挂载、收藏永久免疫与引用计数清理）。"""

    def __init__(self, conn_mgr: SQLiteConnectionManager):
        self.conn_mgr = conn_mgr
        self._asr_status_provider: Optional[Callable[[int], Optional[Dict[str, Any]]]] = None
        self._ocr_status_provider: Optional[Callable[[int], Optional[Dict[str, Any]]]] = None

    def set_ocr_status_provider(
        self, provider: Optional[Callable[[int], Optional[Dict[str, Any]]]]
    ) -> None:
        self._ocr_status_provider = provider

    def set_asr_status_provider(
        self, provider: Optional[Callable[[int], Optional[Dict[str, Any]]]]
    ) -> None:
        self._asr_status_provider = provider

    def serialize_row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        asr_state = None
        if self._asr_status_provider is not None and str(row.get("media_type") or "") == "audio":
            try:
                asr_state = self._asr_status_provider(int(row["id"]))
            except Exception:
                asr_state = None
        ocr_state = None
        if self._ocr_status_provider and row.get("media_type") == "image":
            ocr_state = self._ocr_status_provider(int(row["id"]))
        return serialize_media_dto(row, asr_state=asr_state, ocr_state=ocr_state)

    def upsert_pending(
        self,
        group_id: str,
        message_id: str,
        media_index: int = 0,
        *,
        media_type: str = "image",
        original_name: str = "",
        source_url: str = "",
        reset_failed: bool = False,
    ) -> Tuple[int, str]:
        """写入或复用 (group_id, message_id, media_index) 占位记录，返回 (id, status)。"""
        now = int(time.time())
        gid = str(group_id)
        mid = str(message_id)
        idx = int(media_index)
        clean_url = str(source_url or "").strip()
        clean_name = str(original_name or "").strip()
        with self.conn_mgr.write() as conn:
            existing = conn.execute(
                "SELECT id, status FROM message_media WHERE group_id = ? AND message_id = ? AND media_index = ?",
                (gid, mid, idx),
            ).fetchone()
            if existing:
                row_id = int(existing["id"])
                status = str(existing["status"])
                if status == "failed" and (reset_failed or clean_url or clean_name):
                    conn.execute(
                        """
                        UPDATE message_media
                        SET status = 'pending',
                            source_url = CASE WHEN ? != '' THEN ? ELSE source_url END,
                            original_name = CASE WHEN ? != '' THEN ? ELSE original_name END
                        WHERE id = ?
                        """,
                        (clean_url, clean_url, clean_name, clean_name, row_id),
                    )
                    return row_id, "pending"
                if status == "pending" and (clean_url or clean_name):
                    conn.execute(
                        """
                        UPDATE message_media
                        SET source_url = CASE WHEN ? != '' THEN ? ELSE source_url END,
                            original_name = CASE WHEN ? != '' THEN ? ELSE original_name END
                        WHERE id = ?
                        """,
                        (clean_url, clean_url, clean_name, clean_name, row_id),
                    )
                return row_id, status

            cur = conn.execute(
                """
                INSERT INTO message_media (
                    group_id, message_id, media_index, media_type,
                    original_name, source_url, status, keep_forever, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?)
                """,
                (gid, mid, idx, str(media_type), clean_name, clean_url, now),
            )
            return int(cur.lastrowid), "pending"

    def create_ready(
        self,
        *,
        group_id: str,
        message_id: str,
        media_index: int = 0,
        media_type: str = "image",
        sha256: str,
        rel_path: str,
        mime_type: str,
        file_size: int,
        width: int = 0,
        height: int = 0,
        duration_sec: float = 0.0,
        original_name: str = "",
        source_url: str = "",
        keep_forever: bool = False,
        created_at: Optional[int] = None,
    ) -> int:
        """直接插入或更新一条已就绪的媒体记录，返回记录 ID。"""
        ts = int(created_at if created_at is not None else time.time())
        with self.conn_mgr.write() as conn:
            conn.execute(
                """
                INSERT INTO message_media (
                    group_id, message_id, media_index, media_type,
                    sha256, rel_path, mime_type, file_size, width, height,
                    duration_sec, original_name, source_url, status, keep_forever, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ready', ?, ?)
                ON CONFLICT(group_id, message_id, media_index) DO UPDATE SET
                    media_type = excluded.media_type,
                    sha256 = excluded.sha256,
                    rel_path = excluded.rel_path,
                    mime_type = excluded.mime_type,
                    file_size = excluded.file_size,
                    width = excluded.width,
                    height = excluded.height,
                    duration_sec = excluded.duration_sec,
                    original_name = CASE WHEN excluded.original_name != '' THEN excluded.original_name ELSE message_media.original_name END,
                    source_url = CASE WHEN excluded.source_url != '' THEN excluded.source_url ELSE message_media.source_url END,
                    status = 'ready',
                    keep_forever = MAX(message_media.keep_forever, excluded.keep_forever)
                """,
                (
                    str(group_id),
                    str(message_id),
                    int(media_index),
                    str(media_type),
                    str(sha256),
                    str(rel_path),
                    str(mime_type),
                    int(file_size),
                    int(width),
                    int(height),
                    float(duration_sec),
                    str(original_name or ""),
                    str(source_url or ""),
                    1 if keep_forever else 0,
                    ts,
                ),
            )
            row = conn.execute(
                "SELECT id FROM message_media WHERE group_id = ? AND message_id = ? AND media_index = ?",
                (str(group_id), str(message_id), int(media_index)),
            ).fetchone()
            return int(row["id"])

    def mark_ready(
        self,
        media_id: int,
        *,
        sha256: str,
        rel_path: str,
        mime_type: str,
        file_size: int,
        width: int = 0,
        height: int = 0,
        duration_sec: float = 0.0,
    ) -> bool:
        with self.conn_mgr.write() as conn:
            cur = conn.execute(
                """
                UPDATE message_media
                SET sha256 = ?, rel_path = ?, mime_type = ?, file_size = ?,
                    width = ?, height = ?, duration_sec = ?, status = 'ready'
                WHERE id = ?
                """,
                (
                    str(sha256),
                    str(rel_path),
                    str(mime_type),
                    int(file_size),
                    int(width),
                    int(height),
                    float(duration_sec),
                    int(media_id),
                ),
            )
            return cur.rowcount > 0

    def mark_failed(self, media_id: int) -> bool:
        with self.conn_mgr.write() as conn:
            cur = conn.execute(
                "UPDATE message_media SET status = 'failed' WHERE id = ? AND status != 'ready'",
                (int(media_id),),
            )
            return cur.rowcount > 0

    def mark_failed_for_message(
        self,
        group_id: str,
        message_id: str,
        *,
        media_types: Optional[Iterable[str]] = None,
    ) -> int:
        """将指定消息下仍停留在 pending 的媒体记录标记为 failed（不触碰 ready 项）。"""
        params: List[Any] = [str(group_id), str(message_id)]
        type_clause = ""
        if media_types is not None:
            clean_types = [str(t).strip().lower() for t in media_types if str(t).strip()]
            if not clean_types:
                return 0
            placeholders = ",".join(["?"] * len(clean_types))
            type_clause = f" AND media_type IN ({placeholders})"
            params.extend(clean_types)
        with self.conn_mgr.write() as conn:
            cur = conn.execute(
                f"UPDATE message_media SET status = 'failed' WHERE group_id = ? AND message_id = ? AND status = 'pending'{type_clause}",
                params,
            )
            return cur.rowcount

    def list_pending_batch(
        self,
        *,
        limit: int = 100,
        exclude_ids: Optional[Iterable[int]] = None,
        only_ids: Optional[Iterable[int]] = None,
    ) -> List[Dict[str, Any]]:
        """按 id ASC 分批取出待消费的 pending 媒体记录，供队列溢出回落与重启续传使用。"""
        safe_limit = max(1, min(1000, int(limit)))
        clauses = ["status = 'pending'"]
        params: List[Any] = []

        excluded = {int(x) for x in (exclude_ids or []) if int(x) > 0}
        if only_ids is not None:
            allowed = [int(x) for x in only_ids if int(x) > 0 and int(x) not in excluded]
            if not allowed:
                return []
            allowed.sort()
            chunk = allowed[:safe_limit]
            placeholders = ",".join(["?"] * len(chunk))
            clauses.append(f"id IN ({placeholders})")
            params.extend(chunk)
        elif excluded:
            # 防止超长排除集超出 SQLite 参数上限，最多在 SQL 层过滤 500 个，其余在 Python 层跳过
            exc_list = sorted(excluded)[:500]
            placeholders = ",".join(["?"] * len(exc_list))
            clauses.append(f"id NOT IN ({placeholders})")
            params.extend(exc_list)

        params.append(safe_limit)
        sql = f"SELECT * FROM message_media WHERE {' AND '.join(clauses)} ORDER BY id ASC LIMIT ?"
        with self.conn_mgr.read() as conn:
            rows = conn.execute(sql, params).fetchall()
        results = [dict(r) for r in rows]
        if excluded:
            results = [r for r in results if int(r["id"]) not in excluded]
        return results

    def find_backfill_targets(
        self,
        group_id: str,
        *,
        since_ts: int,
        until_ts: Optional[int] = None,
        include_images: bool = True,
        include_audio: bool = True,
        include_failed: bool = True,
        limit: int = 2000,
    ) -> List[Dict[str, Any]]:
        """
        精准定位指定群与时间窗内需要补拉图片/语音的老消息：
        1) 文本含 [图片 / [语音] 或 msg_type 为 image / audio 且缺少对应 ready 媒体记录；
        2) 以及 message_media 中存在 pending（或勾选重试时的 failed）记录的消息。
        """
        gid = str(group_id or "").strip()
        if not gid or (not include_images and not include_audio):
            return []

        or_clauses: List[str] = []
        params: List[Any] = [gid, int(since_ts)]
        time_clause = "m.group_id = ? AND m.timestamp >= ?"
        if until_ts is not None:
            time_clause += " AND m.timestamp <= ?"
            params.append(int(until_ts))

        enabled_types: List[str] = []
        if include_images:
            enabled_types.append("image")
            if include_failed:
                or_clauses.append(
                    "("
                    "(m.msg_type = 'image' OR m.content LIKE '%[图片%') "
                    "AND NOT EXISTS ("
                    "  SELECT 1 FROM message_media mm "
                    "  WHERE mm.group_id = m.group_id AND mm.message_id = m.message_id "
                    "    AND mm.media_type = 'image' AND mm.status = 'ready'"
                    ")"
                    ")"
                )
            else:
                or_clauses.append(
                    "("
                    "(m.msg_type = 'image' OR m.content LIKE '%[图片%') "
                    "AND NOT EXISTS ("
                    "  SELECT 1 FROM message_media mm "
                    "  WHERE mm.group_id = m.group_id AND mm.message_id = m.message_id "
                    "    AND mm.media_type = 'image' AND mm.status IN ('ready', 'failed')"
                    ")"
                    ")"
                )

        if include_audio:
            enabled_types.append("audio")
            if include_failed:
                or_clauses.append(
                    "("
                    "(m.msg_type = 'audio' OR m.content LIKE '%[语音]%') "
                    "AND NOT EXISTS ("
                    "  SELECT 1 FROM message_media mm "
                    "  WHERE mm.group_id = m.group_id AND mm.message_id = m.message_id "
                    "    AND mm.media_type = 'audio' AND mm.status = 'ready'"
                    ")"
                    ")"
                )
            else:
                or_clauses.append(
                    "("
                    "(m.msg_type = 'audio' OR m.content LIKE '%[语音]%') "
                    "AND NOT EXISTS ("
                    "  SELECT 1 FROM message_media mm "
                    "  WHERE mm.group_id = m.group_id AND mm.message_id = m.message_id "
                    "    AND mm.media_type = 'audio' AND mm.status IN ('ready', 'failed')"
                    ")"
                    ")"
                )

        type_placeholders = ",".join(["?"] * len(enabled_types))
        retry_statuses = ["pending", "failed"] if include_failed else ["pending"]
        status_placeholders = ",".join(["?"] * len(retry_statuses))
        or_clauses.append(
            f"EXISTS ("
            f"  SELECT 1 FROM message_media mm "
            f"  WHERE mm.group_id = m.group_id AND mm.message_id = m.message_id "
            f"    AND mm.media_type IN ({type_placeholders}) "
            f"    AND mm.status IN ({status_placeholders})"
            f")"
        )
        params.extend(enabled_types)
        params.extend(retry_statuses)
        params.append(max(1, min(10000, int(limit))))

        sql = f"""
            SELECT
                m.id,
                m.group_id,
                m.message_id,
                m.msg_type,
                m.content,
                m.timestamp,
                m.source
            FROM messages m
            WHERE {time_clause}
              AND ({' OR '.join(or_clauses)})
            ORDER BY m.timestamp DESC, m.id DESC
            LIMIT ?
        """
        with self.conn_mgr.read() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def delete_record(self, media_id: int) -> bool:
        with self.conn_mgr.write() as conn:
            cur = conn.execute("DELETE FROM message_media WHERE id = ?", (int(media_id),))
            return cur.rowcount > 0

    def get_by_id(self, media_id: int) -> Optional[Dict[str, Any]]:
        with self.conn_mgr.read() as conn:
            row = conn.execute("SELECT * FROM message_media WHERE id = ?", (int(media_id),)).fetchone()
            return dict(row) if row else None

    def get_by_ids(self, media_ids: Iterable[int]) -> Dict[int, Dict[str, Any]]:
        clean_ids: List[int] = []
        seen = set()
        for raw in media_ids:
            try:
                mid = int(raw)
            except (TypeError, ValueError):
                continue
            if mid > 0 and mid not in seen:
                seen.add(mid)
                clean_ids.append(mid)
        if not clean_ids:
            return {}
        placeholders = ",".join("?" * len(clean_ids))
        with self.conn_mgr.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM message_media WHERE id IN ({placeholders})",
                clean_ids,
            ).fetchall()
        return {int(r["id"]): dict(r) for r in rows}

    def find_ready_by_sha256(self, sha256: str) -> Optional[Dict[str, Any]]:
        digest = str(sha256 or "").strip()
        if not digest:
            return None
        with self.conn_mgr.read() as conn:
            row = conn.execute(
                """
                SELECT * FROM message_media
                WHERE sha256 = ? AND status = 'ready' AND rel_path != ''
                ORDER BY CASE WHEN transcript_text != '' THEN 0 ELSE 1 END, id ASC
                LIMIT 1
                """,
                (digest,),
            ).fetchone()
            return dict(row) if row else None

    def find_cached_ocr(self, digest: str, model: str) -> Optional[str]:
        with self.conn_mgr.read() as conn:
            row = conn.execute(
                """SELECT ocr_text FROM message_media
                   WHERE sha256 = ? AND media_type = 'image' AND status = 'ready'
                     AND analysis_model = ? AND analyzed_at > 0
                   ORDER BY analyzed_at DESC, id DESC LIMIT 1""",
                (digest, model),
            ).fetchone()
            return row[0] if row else None

    def update_ocr(self, media_id: int, digest: str, text: str, model: str) -> bool:
        with self.conn_mgr.write() as conn:
            cur = conn.execute(
                """UPDATE message_media SET ocr_text = ?, analysis_model = ?, analyzed_at = ?
                   WHERE id = ? AND sha256 = ? AND media_type = 'image' AND status = 'ready'""",
                (text, model, int(time.time()), media_id, digest),
            )
            return cur.rowcount > 0

    def update_transcript(
        self,
        media_id: int,
        *,
        transcript_text: str,
        analysis_model: str,
        analyzed_at: Optional[int] = None,
    ) -> bool:
        ts = int(analyzed_at if analyzed_at is not None else time.time())
        with self.conn_mgr.write() as conn:
            cur = conn.execute(
                """
                UPDATE message_media
                SET transcript_text = ?, analysis_model = ?, analyzed_at = ?
                WHERE id = ?
                """,
                (str(transcript_text or "").strip(), str(analysis_model or "").strip(), ts, int(media_id)),
            )
            return cur.rowcount > 0

    def enrich_messages_with_transcripts(
        self,
        items: List[Dict[str, Any]],
        group_id: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """零 N+1 批量为语音消息补全已转写文本，供语料清洗、日报总结、画像与问答直接展开使用。"""
        if not items:
            return items

        by_group: Dict[str, List[str]] = {}
        seen: set[Tuple[str, str]] = set()
        for item in items:
            mtype = str(item.get("msg_type") or "")
            content = str(item.get("content") or "")
            if mtype != "audio" and "[语音]" not in content:
                continue
            gid = str(group_id or item.get("group_id") or "").strip()
            mid = str(item.get("message_id") or "").strip()
            if gid and mid and (gid, mid) not in seen:
                seen.add((gid, mid))
                by_group.setdefault(gid, []).append(mid)

        if not by_group:
            return items

        tx_map: Dict[Tuple[str, str], List[Tuple[float, str]]] = {}
        with self.conn_mgr.read() as conn:
            for gid, mids in by_group.items():
                for i in range(0, len(mids), 200):
                    batch = mids[i : i + 200]
                    placeholders = ",".join(["?"] * len(batch))
                    rows = conn.execute(
                        f"""
                        SELECT message_id, duration_sec, transcript_text
                        FROM message_media
                        WHERE group_id = ?
                          AND message_id IN ({placeholders})
                          AND media_type = 'audio'
                          AND status = 'ready'
                          AND transcript_text != ''
                        ORDER BY media_index ASC, id ASC
                        """,
                        [gid, *batch],
                    ).fetchall()
                    for r in rows:
                        txt = str(r["transcript_text"] or "").strip()
                        if txt:
                            tx_map.setdefault((gid, str(r["message_id"])), []).append(
                                (float(r["duration_sec"] or 0.0), txt)
                            )

        if tx_map:
            for item in items:
                gid = str(group_id or item.get("group_id") or "").strip()
                mid = str(item.get("message_id") or "").strip()
                entries = tx_map.get((gid, mid))
                if entries:
                    item["audio_transcripts"] = entries
                    item["voice_transcript"] = " ".join(t for _, t in entries)
                    item["voice_duration_sec"] = entries[0][0]
        return items

    def list_by_message(
        self, group_id: str, message_id: str, *, ready_only: bool = True
    ) -> List[Dict[str, Any]]:
        sql = "SELECT * FROM message_media WHERE group_id = ? AND message_id = ?"
        if ready_only:
            sql += " AND status = 'ready'"
        sql += " ORDER BY media_index ASC, id ASC"
        with self.conn_mgr.read() as conn:
            rows = conn.execute(sql, (str(group_id), str(message_id))).fetchall()
            return [dict(r) for r in rows]

    def set_keep_forever(self, media_id: int, keep: bool = True) -> bool:
        with self.conn_mgr.write() as conn:
            cur = conn.execute(
                "UPDATE message_media SET keep_forever = ? WHERE id = ?",
                (1 if keep else 0, int(media_id)),
            )
            return cur.rowcount > 0

    def bind_favorite_media(
        self, conn: sqlite3.Connection, favorite_id: int, media_ids: Iterable[int]
    ) -> List[int]:
        """在同一写事务内绑定收藏与媒体记录，并将对应媒体置为永久保留。"""
        unique_ids = list(dict.fromkeys(int(mid) for mid in media_ids if int(mid) > 0))
        if not unique_ids:
            return []
        conn.executemany(
            "INSERT OR IGNORE INTO favorite_media (favorite_id, media_id) VALUES (?, ?)",
            [(int(favorite_id), mid) for mid in unique_ids],
        )
        placeholders = ",".join(["?"] * len(unique_ids))
        conn.execute(
            f"UPDATE message_media SET keep_forever = 1 WHERE id IN ({placeholders})",
            unique_ids,
        )
        return unique_ids

    def release_unreferenced_keep_flags(
        self, conn: sqlite3.Connection, media_ids: Iterable[int]
    ) -> int:
        """删除收藏后，若对应媒体不再被任何收藏引用，则恢复 keep_forever = 0。"""
        unique_ids = list(dict.fromkeys(int(mid) for mid in media_ids if int(mid) > 0))
        if not unique_ids:
            return 0
        placeholders = ",".join(["?"] * len(unique_ids))
        cur = conn.execute(
            f"""
            UPDATE message_media
            SET keep_forever = 0
            WHERE id IN ({placeholders})
              AND NOT EXISTS (
                  SELECT 1 FROM favorite_media fm WHERE fm.media_id = message_media.id
              )
            """,
            unique_ids,
        )
        return cur.rowcount

    def attach_to_messages(
        self,
        items: List[Dict[str, Any]],
        group_id: Optional[str] = None,
        *,
        key: str = "media",
        msg_id_field: str = "message_id",
        group_id_field: str = "group_id",
        media_type: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """零 N+1 批量为消息列表挂载已就绪的媒体 DTO 列表（默认同时挂载图片与语音）。"""
        if not items:
            return items

        by_group: Dict[str, List[str]] = {}
        seen: set[Tuple[str, str]] = set()
        for item in items:
            item[key] = []
            gid = str(group_id or item.get(group_id_field) or "").strip()
            mid = str(item.get(msg_id_field) or "").strip()
            if gid and mid and (gid, mid) not in seen:
                seen.add((gid, mid))
                by_group.setdefault(gid, []).append(mid)

        if not by_group:
            return items

        media_map: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        with self.conn_mgr.read() as conn:
            for gid, mids in by_group.items():
                for i in range(0, len(mids), 200):
                    batch = mids[i : i + 200]
                    placeholders = ",".join(["?"] * len(batch))
                    params: List[Any] = [gid, *batch]
                    type_clause = ""
                    if media_type:
                        type_clause = "AND media_type = ?"
                        params.append(media_type)
                    rows = conn.execute(
                        f"""
                        SELECT * FROM message_media
                        WHERE group_id = ?
                          AND message_id IN ({placeholders})
                          AND status = 'ready'
                          {type_clause}
                        ORDER BY media_index ASC, id ASC
                        """,
                        params,
                    ).fetchall()
                    for r in rows:
                        dto = self.serialize_row(dict(r))
                        media_map.setdefault((gid, str(r["message_id"])), []).append(dto)

        if media_map:
            for item in items:
                gid = str(group_id or item.get(group_id_field) or "").strip()
                mid = str(item.get(msg_id_field) or "").strip()
                attached = media_map.get((gid, mid))
                if attached:
                    item[key] = attached
        return items

    def attach_to_favorites(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """批量为知识收藏列表挂载通过 favorite_media 绑定的永久保留媒体。"""
        if not items:
            return items
        fav_ids = [int(item["id"]) for item in items if item.get("id") is not None]
        for item in items:
            item["media"] = []
        if not fav_ids:
            return items

        fav_map: Dict[int, List[Dict[str, Any]]] = {}
        with self.conn_mgr.read() as conn:
            for i in range(0, len(fav_ids), 200):
                batch = fav_ids[i : i + 200]
                placeholders = ",".join(["?"] * len(batch))
                rows = conn.execute(
                    f"""
                    SELECT fm.favorite_id, m.*
                    FROM favorite_media fm
                    JOIN message_media m ON m.id = fm.media_id
                    WHERE fm.favorite_id IN ({placeholders})
                      AND m.status = 'ready'
                    ORDER BY m.media_index ASC, m.id ASC
                    """,
                    batch,
                ).fetchall()
                for r in rows:
                    row_dict = dict(r)
                    fid = int(row_dict.pop("favorite_id"))
                    fav_map.setdefault(fid, []).append(self.serialize_row(row_dict))

        for item in items:
            fid = int(item["id"])
            if fid in fav_map:
                item["media"] = fav_map[fid]
        return items

    def cleanup_orphaned_media(self, media_dir: Optional[Path] = None) -> Dict[str, int]:
        """
        清理不再被任何有效消息引用、且未标记 keep_forever / 未绑定收藏的媒体记录；
        仅当同一物理路径（sha256 去重文件）不再被任何剩余记录引用时才安全删除磁盘文件。
        """
        candidate_rel_paths: List[str] = []
        deleted_records = 0
        orphan_rel_paths: List[str] = []
        kept_shared_files = 0

        with self.conn_mgr.write() as conn:
            rows = conn.execute(
                """
                SELECT id, rel_path
                FROM message_media
                WHERE keep_forever = 0
                  AND NOT EXISTS (
                      SELECT 1 FROM favorite_media fm WHERE fm.media_id = message_media.id
                  )
                  AND NOT EXISTS (
                      SELECT 1 FROM messages m
                      WHERE m.group_id = message_media.group_id
                        AND m.message_id = message_media.message_id
                  )
                """
            ).fetchall()
            if not rows:
                return {"deleted_records": 0, "deleted_files": 0, "kept_shared_files": 0}

            orphan_ids = [int(r["id"]) for r in rows]
            candidate_rel_paths = list(
                dict.fromkeys(str(r["rel_path"]).strip() for r in rows if str(r["rel_path"] or "").strip())
            )
            for i in range(0, len(orphan_ids), 200):
                batch = orphan_ids[i : i + 200]
                placeholders = ",".join(["?"] * len(batch))
                cur = conn.execute(f"DELETE FROM message_media WHERE id IN ({placeholders})", batch)
                deleted_records += cur.rowcount

            for rel in candidate_rel_paths:
                ref_row = conn.execute(
                    "SELECT COUNT(*) FROM message_media WHERE rel_path = ?",
                    (rel,),
                ).fetchone()
                ref_cnt = int(ref_row[0]) if ref_row else 0
                if ref_cnt == 0:
                    orphan_rel_paths.append(rel)
                else:
                    kept_shared_files += 1

        deleted_files = 0
        if media_dir is not None and orphan_rel_paths:
            for rel in orphan_rel_paths:
                target = resolve_media_path(media_dir, rel)
                if target is None or not target.is_file():
                    continue
                try:
                    target.unlink()
                    deleted_files += 1
                    _prune_empty_parents(target, media_dir)
                except OSError as exc:
                    logger.warning("清理孤立媒体文件失败 (%s): %s", rel, exc)

        return {
            "deleted_records": deleted_records,
            "deleted_files": deleted_files,
            "kept_shared_files": kept_shared_files,
        }

    def get_stats(self) -> Dict[str, Any]:
        """汇总本地多媒体库统计信息（区分图片与语音数量、去重文件与磁盘占用），供系统体检与监控展示。"""
        with self.conn_mgr.read() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_rows,
                    COALESCE(SUM(CASE WHEN status = 'ready' THEN 1 ELSE 0 END), 0) AS ready_count,
                    COALESCE(SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END), 0) AS pending_count,
                    COALESCE(SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END), 0) AS failed_count,
                    COALESCE(SUM(CASE WHEN status = 'ready' AND keep_forever = 1 THEN 1 ELSE 0 END), 0) AS kept_count,
                    COUNT(DISTINCT CASE WHEN status = 'ready' AND rel_path != '' THEN rel_path END) AS unique_files,
                    COALESCE(SUM(CASE WHEN status = 'ready' AND media_type = 'image' THEN 1 ELSE 0 END), 0) AS image_count,
                    COALESCE(SUM(CASE WHEN status = 'ready' AND media_type = 'audio' THEN 1 ELSE 0 END), 0) AS audio_count,
                    COALESCE(SUM(CASE WHEN status = 'ready' AND media_type = 'audio' AND transcript_text != '' THEN 1 ELSE 0 END), 0) AS audio_transcribed_count,
                    COUNT(DISTINCT CASE WHEN status = 'ready' AND media_type = 'image' AND rel_path != '' THEN rel_path END) AS image_unique_files,
                    COUNT(DISTINCT CASE WHEN status = 'ready' AND media_type = 'audio' AND rel_path != '' THEN rel_path END) AS audio_unique_files
                FROM message_media
                """
            ).fetchone()
            size_rows = conn.execute(
                """
                SELECT media_type, COALESCE(SUM(file_size), 0) AS total_bytes
                FROM (
                    SELECT media_type, rel_path, MAX(file_size) AS file_size
                    FROM message_media
                    WHERE status = 'ready' AND rel_path != ''
                    GROUP BY media_type, rel_path
                )
                GROUP BY media_type
                """
            ).fetchall()
        bytes_by_type = {str(r["media_type"]): int(r["total_bytes"] or 0) for r in size_rows}
        return {
            "total_rows": int(row["total_rows"] or 0),
            "ready_count": int(row["ready_count"] or 0),
            "pending_count": int(row["pending_count"] or 0),
            "failed_count": int(row["failed_count"] or 0),
            "kept_count": int(row["kept_count"] or 0),
            "unique_files": int(row["unique_files"] or 0),
            "image_count": int(row["image_count"] or 0),
            "audio_count": int(row["audio_count"] or 0),
            "audio_transcribed_count": int(row["audio_transcribed_count"] or 0),
            "image_unique_files": int(row["image_unique_files"] or 0),
            "audio_unique_files": int(row["audio_unique_files"] or 0),
            "image_bytes": bytes_by_type.get("image", 0),
            "audio_bytes": bytes_by_type.get("audio", 0),
        }
