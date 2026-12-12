from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from app.storage.connection import SQLiteConnectionManager
from app.storage.migrations import build_fts_or_query


def _deserialize_session(row: Any) -> Dict[str, Any]:
    d = dict(row)
    try:
        d["tags"] = json.loads(d.pop("tags_json", "[]") or "[]")
    except Exception:
        d["tags"] = []
    try:
        d["group_ids"] = json.loads(d.pop("group_ids_json", "[]") or "[]")
    except Exception:
        d["group_ids"] = []
    d["pinned"] = bool(d.get("pinned"))
    return d


def _deserialize_message(row: Any) -> Dict[str, Any]:
    d = dict(row)
    try:
        d["context_refs"] = json.loads(d.pop("context_refs_json", "{}") or "{}")
    except Exception:
        d["context_refs"] = {}
    return d


class QASessionRepository:
    """
    多轮问答历史与日报划词追问仓库（为 Phase 4 历史问答库与引用追问铺好完整数据底座）：
    - 支持挂载到某篇归档日报（summary_id），或独立单群/跨群问答
    - 支持来源分类、自定义专题分类、多标签、按模型/按群/按收藏筛选及 FTS5 全文搜索
    """

    def __init__(self, conn_mgr: SQLiteConnectionManager):
        self.conn_mgr = conn_mgr

    def create_session(
        self,
        *,
        title: str = "",
        source_type: str = "group_qa",
        category: str = "",
        tags: Optional[List[str]] = None,
        summary_id: Optional[int] = None,
        group_ids: Optional[List[str]] = None,
        quoted_text: str = "",
        quote_section: str = "",
        context_mode: str = "hybrid",
        default_model: str = "",
        pinned: bool = False,
    ) -> Dict[str, Any]:
        now = int(time.time())
        norm_tags = list(dict.fromkeys(str(t).strip() for t in (tags or []) if str(t).strip()))
        norm_gids = list(dict.fromkeys(str(g).strip() for g in (group_ids or []) if str(g).strip()))
        with self.conn_mgr.write() as conn:
            cur = conn.execute(
                """
                INSERT INTO qa_sessions (
                    title, source_type, category, tags_json, summary_id,
                    group_ids_json, quoted_text, quote_section, context_mode,
                    default_model, pinned, turn_count, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    title.strip()[:160],
                    source_type or "group_qa",
                    category.strip()[:60],
                    json.dumps(norm_tags, ensure_ascii=False),
                    int(summary_id) if summary_id is not None else None,
                    json.dumps(norm_gids, ensure_ascii=False),
                    quoted_text,
                    quote_section.strip()[:120],
                    context_mode or "hybrid",
                    default_model.strip(),
                    1 if pinned else 0,
                    now,
                    now,
                ),
            )
            sid = int(cur.lastrowid)
        return self.get_session(sid, include_messages=True)  # type: ignore[return-value]

    def get_session(self, session_id: int, *, include_messages: bool = True) -> Optional[Dict[str, Any]]:
        with self.conn_mgr.read() as conn:
            row = conn.execute(
                "SELECT * FROM qa_sessions WHERE id = ?",
                (int(session_id),),
            ).fetchone()
            if not row:
                return None
            session = _deserialize_session(row)
            if include_messages:
                msg_rows = conn.execute(
                    "SELECT * FROM qa_messages WHERE session_id = ? ORDER BY id ASC",
                    (int(session_id),),
                ).fetchall()
                session["messages"] = [_deserialize_message(m) for m in msg_rows]
            return session

    def add_message(
        self,
        session_id: int,
        *,
        role: str,
        content: str,
        reasoning: str = "",
        quoted_text: str = "",
        model: str = "",
        context_refs: Optional[Dict[str, Any]] = None,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
        duration_ms: int = 0,
    ) -> Dict[str, Any]:
        now = int(time.time())
        with self.conn_mgr.write() as conn:
            cur = conn.execute(
                """
                INSERT INTO qa_messages (
                    session_id, role, content, reasoning, quoted_text, model,
                    context_refs_json, prompt_tokens, completion_tokens,
                    total_tokens, duration_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(session_id),
                    role,
                    content,
                    reasoning or "",
                    quoted_text or "",
                    model or "",
                    json.dumps(context_refs or {}, ensure_ascii=False),
                    int(prompt_tokens),
                    int(completion_tokens),
                    int(total_tokens),
                    int(duration_ms),
                    now,
                ),
            )
            mid = int(cur.lastrowid)
            turn_inc = 1 if role == "user" else 0
            conn.execute(
                """
                UPDATE qa_sessions
                SET turn_count = turn_count + ?,
                    updated_at = ?,
                    default_model = CASE WHEN ? != '' THEN ? ELSE default_model END
                WHERE id = ?
                """,
                (turn_inc, now, model or "", model or "", int(session_id)),
            )
            row = conn.execute("SELECT * FROM qa_messages WHERE id = ?", (mid,)).fetchone()
            return _deserialize_message(row)

    def update_session(
        self,
        session_id: int,
        *,
        title: Optional[str] = None,
        category: Optional[str] = None,
        tags: Optional[List[str]] = None,
        pinned: Optional[bool] = None,
        default_model: Optional[str] = None,
        context_mode: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        updates: List[str] = []
        params: List[Any] = []
        if title is not None:
            updates.append("title = ?")
            params.append(title.strip()[:160])
        if category is not None:
            updates.append("category = ?")
            params.append(category.strip()[:60])
        if tags is not None:
            norm_tags = list(dict.fromkeys(str(t).strip() for t in tags if str(t).strip()))
            updates.append("tags_json = ?")
            params.append(json.dumps(norm_tags, ensure_ascii=False))
        if pinned is not None:
            updates.append("pinned = ?")
            params.append(1 if pinned else 0)
        if default_model is not None:
            updates.append("default_model = ?")
            params.append(default_model.strip())
        if context_mode is not None:
            updates.append("context_mode = ?")
            params.append(context_mode.strip())

        if not updates:
            return self.get_session(session_id, include_messages=False)

        updates.append("updated_at = ?")
        params.append(int(time.time()))
        params.append(int(session_id))

        with self.conn_mgr.write() as conn:
            cur = conn.execute(
                f"UPDATE qa_sessions SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            if cur.rowcount == 0:
                return None
        return self.get_session(session_id, include_messages=False)

    def delete_session(self, session_id: int) -> bool:
        with self.conn_mgr.write() as conn:
            cur = conn.execute("DELETE FROM qa_sessions WHERE id = ?", (int(session_id),))
            return cur.rowcount > 0

    def list_sessions(
        self,
        *,
        summary_id: Optional[int] = None,
        group_id: Optional[str] = None,
        source_type: Optional[str] = None,
        category: Optional[str] = None,
        tag: Optional[str] = None,
        model: Optional[str] = None,
        pinned_only: bool = False,
        keyword: Optional[str] = None,
        limit: int = 100,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []

        if summary_id is not None:
            clauses.append("s.summary_id = ?")
            params.append(int(summary_id))
        if group_id:
            clauses.append("s.group_ids_json LIKE ?")
            params.append(f'%"{str(group_id).strip()}"%')
        if source_type and source_type != "all":
            clauses.append("s.source_type = ?")
            params.append(source_type.strip())
        if category:
            clauses.append("s.category = ?")
            params.append(category.strip())
        if tag:
            clauses.append("s.tags_json LIKE ?")
            params.append(f'%"{tag.strip()}"%')
        if model:
            clauses.append(
                "(s.default_model = ? OR EXISTS (SELECT 1 FROM qa_messages qm WHERE qm.session_id = s.id AND qm.model = ?))"
            )
            params.extend([model.strip(), model.strip()])
        if pinned_only:
            clauses.append("s.pinned = 1")
        if keyword and keyword.strip():
            kw_clean = keyword.strip()
            pat = f"%{kw_clean}%"
            if len(kw_clean) >= 3:
                fts_expr = build_fts_or_query([kw_clean])
                clauses.append(
                    "(s.title LIKE ? OR s.quoted_text LIKE ? OR s.category LIKE ? "
                    "OR s.id IN (SELECT qm.session_id FROM qa_messages qm "
                    "JOIN qa_messages_fts f ON f.rowid = qm.id WHERE qa_messages_fts MATCH ?))"
                )
                params.extend([pat, pat, pat, fts_expr])
            else:
                clauses.append(
                    "(s.title LIKE ? OR s.quoted_text LIKE ? OR s.category LIKE ? "
                    "OR EXISTS (SELECT 1 FROM qa_messages qm WHERE qm.session_id = s.id "
                    "AND (qm.content LIKE ? OR qm.quoted_text LIKE ?)))"
                )
                params.extend([pat, pat, pat, pat, pat])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT s.*
            FROM qa_sessions s
            {where}
            ORDER BY s.pinned DESC, s.updated_at DESC, s.id DESC
            LIMIT ?
        """
        params.append(int(limit))
        with self.conn_mgr.read() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [_deserialize_session(r) for r in rows]

    def count_sessions_by_summary(self, summary_ids: List[int]) -> Dict[int, int]:
        clean = [int(sid) for sid in summary_ids if sid is not None]
        if not clean:
            return {}
        placeholders = ",".join(["?"] * len(clean))
        with self.conn_mgr.read() as conn:
            rows = conn.execute(
                f"SELECT summary_id, COUNT(*) AS cnt FROM qa_sessions WHERE summary_id IN ({placeholders}) GROUP BY summary_id",
                clean,
            ).fetchall()
            return {int(r["summary_id"]): int(r["cnt"]) for r in rows}
