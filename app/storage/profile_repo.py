from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from app.storage.connection import SQLiteConnectionManager
from app.storage.migrations import build_fts_or_query

_LIST_COLS = (
    "id, group_id, group_name, sender_id, display_name, aliases_json, "
    "one_liner, tags_json, user_tags_json, user_note, pinned, version, "
    "last_analyzed_msg_ts, last_analyzed_msg_id, analyzed_msg_count, analyzed_char_count, "
    "first_msg_ts, last_msg_ts, model, prompt_tokens, completion_tokens, total_tokens, "
    "archive_path, created_at, updated_at"
)


def _loads_json(raw: Any, default: Any) -> Any:
    if raw is None or raw == "":
        return default
    if isinstance(raw, (dict, list)):
        return raw
    try:
        parsed = json.loads(raw)
        if isinstance(default, dict) and isinstance(parsed, dict):
            return parsed
        if isinstance(default, list) and isinstance(parsed, list):
            return parsed
        return default
    except (TypeError, ValueError):
        return default


def _decode(row: Any, *, full: bool = True) -> Dict[str, Any]:
    item = dict(row)
    item["aliases"] = _loads_json(item.pop("aliases_json", "[]"), [])
    item["tags"] = _loads_json(item.pop("tags_json", "[]"), [])
    item["user_tags"] = _loads_json(item.pop("user_tags_json", "[]"), [])
    item["pinned"] = bool(item.get("pinned", 0))
    if full:
        item["card"] = _loads_json(item.pop("card_json", "{}"), {})
        item["evidences"] = _loads_json(item.pop("evidences_json", "[]"), [])
        item["change_log"] = _loads_json(item.pop("change_log_json", "[]"), [])
        item["behavior_stats"] = _loads_json(item.pop("behavior_stats_json", "{}"), {})
    return item


def _clean_tags(tags: Optional[List[str]]) -> List[str]:
    seen = set()
    out: List[str] = []
    for raw in tags or []:
        val = str(raw or "").strip()[:32]
        if val and val not in seen:
            seen.add(val)
            out.append(val)
    return out[:24]


class ProfileRepository:
    """群友画像存储仓库：管理长期个人画像、(group_id, sender_id) 增量水位线与 FTS5 检索。"""

    def __init__(self, conn_mgr: SQLiteConnectionManager):
        self.conn_mgr = conn_mgr

    def upsert_generated(
        self,
        *,
        group_id: str,
        group_name: str,
        sender_id: str,
        display_name: str,
        aliases: List[Dict[str, Any]],
        one_liner: str,
        tags: List[str],
        card: Dict[str, Any],
        biography_md: str,
        evidences: List[Dict[str, Any]],
        change_log: List[Dict[str, Any]],
        behavior_stats: Dict[str, Any],
        last_analyzed_msg_ts: int,
        last_analyzed_msg_id: int,
        analyzed_msg_count: int,
        analyzed_char_count: int,
        first_msg_ts: int,
        last_msg_ts: int,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        archive_path: str = "",
    ) -> int:
        """写入或更新 AI 生成画像；若已存在则递增版本并严格保留 user_note / user_tags / pinned。"""
        now = int(time.time())
        gid = str(group_id).strip()
        sid = str(sender_id).strip()
        dname = str(display_name or sid or "群友").strip()
        gname = str(group_name or f"群{gid}").strip()

        aliases_s = json.dumps(list(aliases or []), ensure_ascii=False)
        tags_s = json.dumps(_clean_tags(tags), ensure_ascii=False)
        card_s = json.dumps(card or {}, ensure_ascii=False)
        evidences_s = json.dumps(list(evidences or []), ensure_ascii=False)
        change_log_s = json.dumps(list(change_log or []), ensure_ascii=False)
        behavior_s = json.dumps(behavior_stats or {}, ensure_ascii=False)

        with self.conn_mgr.write() as conn:
            existing = conn.execute(
                "SELECT id, version, archive_path, first_msg_ts FROM member_profiles WHERE group_id = ? AND sender_id = ?",
                (gid, sid),
            ).fetchone()
            if existing is None:
                cur = conn.execute(
                    """
                    INSERT INTO member_profiles (
                        group_id, group_name, sender_id, display_name, aliases_json,
                        one_liner, tags_json, card_json, biography_md,
                        evidences_json, change_log_json, behavior_stats_json,
                        user_note, user_tags_json, pinned, version,
                        last_analyzed_msg_ts, last_analyzed_msg_id,
                        analyzed_msg_count, analyzed_char_count,
                        first_msg_ts, last_msg_ts,
                        model, prompt_tokens, completion_tokens, total_tokens,
                        archive_path, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '', '[]', 0, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        gid, gname, sid, dname, aliases_s,
                        str(one_liner or "").strip(), tags_s, card_s, str(biography_md or "").strip(),
                        evidences_s, change_log_s, behavior_s,
                        int(last_analyzed_msg_ts or 0), int(last_analyzed_msg_id or 0),
                        max(0, int(analyzed_msg_count or 0)), max(0, int(analyzed_char_count or 0)),
                        int(first_msg_ts or 0), int(last_msg_ts or 0),
                        str(model or ""), max(0, int(prompt_tokens or 0)),
                        max(0, int(completion_tokens or 0)), max(0, int(total_tokens or 0)),
                        str(archive_path or ""), now, now,
                    ),
                )
                return int(cur.lastrowid)

            pid = int(existing["id"])
            next_version = int(existing["version"] or 0) + 1
            kept_archive = str(archive_path or existing["archive_path"] or "")
            old_first = int(existing["first_msg_ts"] or 0)
            eff_first = min(old_first, int(first_msg_ts)) if (old_first > 0 and first_msg_ts > 0) else (int(first_msg_ts) or old_first)

            # 注意：故意不触碰 user_note、user_tags_json、pinned、created_at
            conn.execute(
                """
                UPDATE member_profiles
                SET group_name = ?,
                    display_name = ?,
                    aliases_json = ?,
                    one_liner = ?,
                    tags_json = ?,
                    card_json = ?,
                    biography_md = ?,
                    evidences_json = ?,
                    change_log_json = ?,
                    behavior_stats_json = ?,
                    version = ?,
                    last_analyzed_msg_ts = ?,
                    last_analyzed_msg_id = ?,
                    analyzed_msg_count = ?,
                    analyzed_char_count = ?,
                    first_msg_ts = ?,
                    last_msg_ts = ?,
                    model = ?,
                    prompt_tokens = ?,
                    completion_tokens = ?,
                    total_tokens = ?,
                    archive_path = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    gname, dname, aliases_s,
                    str(one_liner or "").strip(), tags_s, card_s, str(biography_md or "").strip(),
                    evidences_s, change_log_s, behavior_s,
                    next_version,
                    int(last_analyzed_msg_ts or 0), int(last_analyzed_msg_id or 0),
                    max(0, int(analyzed_msg_count or 0)), max(0, int(analyzed_char_count or 0)),
                    eff_first, int(last_msg_ts or 0),
                    str(model or ""), max(0, int(prompt_tokens or 0)),
                    max(0, int(completion_tokens or 0)), max(0, int(total_tokens or 0)),
                    kept_archive, now, pid,
                ),
            )
            return pid

    def set_archive_path(self, profile_id: int, archive_path: str) -> None:
        with self.conn_mgr.write() as conn:
            conn.execute(
                "UPDATE member_profiles SET archive_path = ? WHERE id = ?",
                (str(archive_path or ""), int(profile_id)),
            )

    def get(self, profile_id: int) -> Optional[Dict[str, Any]]:
        with self.conn_mgr.read() as conn:
            row = conn.execute(
                "SELECT * FROM member_profiles WHERE id = ?", (int(profile_id),)
            ).fetchone()
            return _decode(row, full=True) if row else None

    def get_by_member(self, group_id: str, sender_id: str) -> Optional[Dict[str, Any]]:
        with self.conn_mgr.read() as conn:
            row = conn.execute(
                "SELECT * FROM member_profiles WHERE group_id = ? AND sender_id = ?",
                (str(group_id).strip(), str(sender_id).strip()),
            ).fetchone()
            return _decode(row, full=True) if row else None

    def list_by_group(self, group_id: str) -> List[Dict[str, Any]]:
        with self.conn_mgr.read() as conn:
            rows = conn.execute(
                "SELECT * FROM member_profiles WHERE group_id = ? ORDER BY pinned DESC, updated_at DESC, id DESC",
                (str(group_id).strip(),),
            ).fetchall()
            return [_decode(r, full=True) for r in rows]

    def list_profiles(
        self,
        *,
        group_id: str = "",
        keyword: str = "",
        pinned_only: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> Dict[str, Any]:
        clauses: List[str] = []
        params: List[Any] = []
        if group_id and str(group_id).strip():
            clauses.append("group_id = ?")
            params.append(str(group_id).strip())
        if pinned_only:
            clauses.append("pinned = 1")
        kw = (keyword or "").strip()
        if kw:
            fts_q = build_fts_or_query([kw])
            if fts_q:
                clauses.append(
                    "(id IN (SELECT rowid FROM member_profiles_fts WHERE member_profiles_fts MATCH ?) "
                    "OR instr(lower(display_name || char(10) || sender_id || char(10) || aliases_json || char(10) || tags_json || char(10) || user_tags_json || char(10) || user_note), lower(?)) > 0)"
                )
                params.extend([fts_q, kw])
            else:
                clauses.append(
                    "instr(lower(display_name || char(10) || sender_id || char(10) || aliases_json || char(10) || one_liner || char(10) || tags_json || char(10) || user_tags_json || char(10) || user_note || char(10) || card_json || char(10) || biography_md), lower(?)) > 0"
                )
                params.append(kw)

        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        lim = max(1, min(300, int(limit)))
        off = max(0, int(offset))
        with self.conn_mgr.read() as conn:
            total = int(conn.execute("SELECT COUNT(*) FROM member_profiles" + where, params).fetchone()[0])
            rows = conn.execute(
                f"SELECT {_LIST_COLS} FROM member_profiles{where} ORDER BY pinned DESC, updated_at DESC, id DESC LIMIT ? OFFSET ?",
                [*params, lim, off],
            ).fetchall()
        return {"items": [_decode(r, full=False) for r in rows], "total": total}

    def update_user_fields(
        self,
        profile_id: int,
        *,
        user_note: Optional[str] = None,
        user_tags: Optional[List[str]] = None,
        pinned: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        sets: List[str] = []
        params: List[Any] = []
        if user_note is not None:
            sets.append("user_note = ?")
            params.append(str(user_note).strip()[:4000])
        if user_tags is not None:
            sets.append("user_tags_json = ?")
            params.append(json.dumps(_clean_tags(user_tags), ensure_ascii=False))
        if pinned is not None:
            sets.append("pinned = ?")
            params.append(1 if pinned else 0)
        if not sets:
            return self.get(profile_id)
        sets.append("updated_at = ?")
        params.append(int(time.time()))
        params.append(int(profile_id))
        with self.conn_mgr.write() as conn:
            cur = conn.execute(
                f"UPDATE member_profiles SET {', '.join(sets)} WHERE id = ?",
                params,
            )
            if cur.rowcount == 0:
                return None
        return self.get(profile_id)

    def delete(self, profile_id: int) -> Optional[Dict[str, Any]]:
        with self.conn_mgr.write() as conn:
            row = conn.execute(
                "SELECT * FROM member_profiles WHERE id = ?", (int(profile_id),)
            ).fetchone()
            if not row:
                return None
            conn.execute("DELETE FROM member_profiles WHERE id = ?", (int(profile_id),))
            return _decode(row, full=True)

    def count(self, group_id: Optional[str] = None) -> int:
        with self.conn_mgr.read() as conn:
            if group_id:
                row = conn.execute(
                    "SELECT COUNT(*) FROM member_profiles WHERE group_id = ?",
                    (str(group_id).strip(),),
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) FROM member_profiles").fetchone()
            return int(row[0]) if row else 0
