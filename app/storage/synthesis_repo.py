from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from app.storage.connection import SQLiteConnectionManager
from app.storage.migrations import build_fts_or_query

_LIST_COLS = (
    "id, mode, title, topic_query, period_label, start_date, end_date, "
    "group_ids_json, group_names_json, style, model, prompt_tokens, "
    "completion_tokens, total_tokens, source_count, archive_path, pinned, "
    "created_at, updated_at"
)


def _decode(row: Any) -> Dict[str, Any]:
    item = dict(row)
    item["group_ids"] = json.loads(item.pop("group_ids_json", "[]") or "[]")
    item["group_names"] = json.loads(item.pop("group_names_json", "[]") or "[]")
    item["pinned"] = bool(item.get("pinned", 0))
    return item


class SynthesisRepository:
    """跨日报知识整合仓库：管理周期综述、专题整合、来源映射与 FTS5 全文检索。"""

    def __init__(self, conn_mgr: SQLiteConnectionManager):
        self.conn_mgr = conn_mgr

    def create(
        self,
        *,
        mode: str,
        title: str,
        topic_query: str = "",
        period_label: str = "",
        start_date: str = "",
        end_date: str = "",
        group_ids: Optional[List[str]] = None,
        group_names: Optional[List[str]] = None,
        style: str = "auto",
        model: str = "",
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int = 0,
        archive_path: str = "",
        content: str = "",
        sources: Optional[List[Dict[str, Any]]] = None,
    ) -> int:
        now = int(time.time())
        src_list = list(sources or [])
        with self.conn_mgr.write() as conn:
            cur = conn.execute(
                """
                INSERT INTO syntheses (
                    mode, title, topic_query, period_label, start_date, end_date,
                    group_ids_json, group_names_json, style, model,
                    prompt_tokens, completion_tokens, total_tokens,
                    source_count, archive_path, content, pinned, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                """,
                (
                    mode,
                    title.strip(),
                    topic_query.strip(),
                    period_label.strip(),
                    start_date.strip(),
                    end_date.strip(),
                    json.dumps(list(group_ids or []), ensure_ascii=False),
                    json.dumps(list(group_names or []), ensure_ascii=False),
                    style or "auto",
                    model,
                    int(prompt_tokens),
                    int(completion_tokens),
                    int(total_tokens),
                    len(src_list),
                    archive_path,
                    content,
                    now,
                    now,
                ),
            )
            sid = int(cur.lastrowid)
            if src_list:
                conn.executemany(
                    """
                    INSERT INTO synthesis_sources (
                        synthesis_id, ref_key, source_kind, source_id,
                        source_title, source_group_name, source_date, source_excerpt
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            sid,
                            str(s["ref_key"]),
                            str(s["source_kind"]),
                            int(s["source_id"]),
                            str(s.get("source_title", "")),
                            str(s.get("source_group_name", "")),
                            str(s.get("source_date", "")),
                            str(s.get("source_excerpt", "")),
                        )
                        for s in src_list
                    ],
                )
            return sid

    def set_archive_path(self, synthesis_id: int, archive_path: str) -> None:
        with self.conn_mgr.write() as conn:
            conn.execute(
                "UPDATE syntheses SET archive_path = ? WHERE id = ?",
                (str(archive_path), int(synthesis_id)),
            )

    def get(self, synthesis_id: int, *, include_sources: bool = True) -> Optional[Dict[str, Any]]:
        with self.conn_mgr.read() as conn:
            row = conn.execute(
                "SELECT * FROM syntheses WHERE id = ?", (int(synthesis_id),)
            ).fetchone()
            if not row:
                return None
            item = _decode(row)
            if include_sources:
                item["sources"] = self._load_sources(conn, int(synthesis_id))
            return item

    def _load_sources(self, conn: Any, synthesis_id: int) -> List[Dict[str, Any]]:
        rows = conn.execute(
            """
            SELECT s.*,
                CASE s.source_kind
                    WHEN 'summary' THEN EXISTS(SELECT 1 FROM summaries WHERE id = s.source_id)
                    WHEN 'favorite' THEN EXISTS(SELECT 1 FROM favorites WHERE id = s.source_id)
                    WHEN 'qa' THEN EXISTS(SELECT 1 FROM qa_sessions WHERE id = s.source_id)
                    ELSE 0
                END AS source_exists
            FROM synthesis_sources s
            WHERE s.synthesis_id = ?
            ORDER BY s.id ASC
            """,
            (synthesis_id,),
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["exists"] = bool(d.pop("source_exists", 0))
            out.append(d)
        return out

    def update_meta(
        self,
        synthesis_id: int,
        *,
        title: Optional[str] = None,
        pinned: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        sets: List[str] = []
        params: List[Any] = []
        if title is not None:
            clean = title.strip()
            if not clean:
                raise ValueError("整合标题不能为空")
            sets.append("title = ?")
            params.append(clean)
        if pinned is not None:
            sets.append("pinned = ?")
            params.append(1 if pinned else 0)
        if not sets:
            return self.get(synthesis_id)
        sets.append("updated_at = ?")
        params.append(int(time.time()))
        params.append(int(synthesis_id))
        with self.conn_mgr.write() as conn:
            cur = conn.execute(
                f"UPDATE syntheses SET {', '.join(sets)} WHERE id = ?",
                params,
            )
            if cur.rowcount == 0:
                return None
        return self.get(synthesis_id)

    def list_syntheses(
        self,
        *,
        mode: str = "",
        group_id: str = "",
        keyword: str = "",
        pinned_only: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        clauses: List[str] = []
        params: List[Any] = []
        if mode and mode in ("period", "topic"):
            clauses.append("mode = ?")
            params.append(mode)
        if pinned_only:
            clauses.append("pinned = 1")
        if group_id:
            clauses.append("EXISTS (SELECT 1 FROM json_each(group_ids_json) WHERE value = ?)")
            params.append(str(group_id))
        kw = (keyword or "").strip()
        if kw:
            fts_q = build_fts_or_query([kw])
            if fts_q:
                clauses.append(
                    "(id IN (SELECT rowid FROM syntheses_fts WHERE syntheses_fts MATCH ?) "
                    "OR instr(lower(title || char(10) || topic_query || char(10) || period_label || char(10) || group_names_json), lower(?)) > 0)"
                )
                params.extend([fts_q, kw])
            else:
                clauses.append(
                    "instr(lower(title || char(10) || topic_query || char(10) || period_label || char(10) || content || char(10) || group_names_json), lower(?)) > 0"
                )
                params.append(kw)

        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        lim = max(1, min(200, int(limit)))
        off = max(0, int(offset))
        with self.conn_mgr.read() as conn:
            total = conn.execute("SELECT COUNT(*) FROM syntheses" + where, params).fetchone()[0]
            rows = conn.execute(
                f"SELECT {_LIST_COLS} FROM syntheses{where} ORDER BY pinned DESC, updated_at DESC, id DESC LIMIT ? OFFSET ?",
                [*params, lim, off],
            ).fetchall()
        return {"items": [_decode(r) for r in rows], "total": int(total)}

    def search(
        self,
        keywords: List[str],
        *,
        group_ids: Optional[List[str]] = None,
        limit: int = 40,
    ) -> List[Dict[str, Any]]:
        clean_kws = [str(k).strip() for k in keywords if str(k).strip()]
        if not clean_kws:
            return []
        clauses: List[str] = []
        params: List[Any] = []
        if group_ids:
            placeholders = ",".join("?" for _ in group_ids)
            clauses.append(
                f"EXISTS (SELECT 1 FROM json_each(group_ids_json) WHERE value IN ({placeholders}))"
            )
            params.extend(str(g) for g in group_ids)

        fts_q = build_fts_or_query(clean_kws)
        short_kws = [k for k in clean_kws if len(k) < 3]
        kw_parts: List[str] = []
        if fts_q:
            kw_parts.append("id IN (SELECT rowid FROM syntheses_fts WHERE syntheses_fts MATCH ?)")
            params.append(fts_q)
        for sk in short_kws:
            kw_parts.append(
                "instr(lower(title || char(10) || topic_query || char(10) || content), lower(?)) > 0"
            )
            params.append(sk)
        if not kw_parts:
            return []
        clauses.append("(" + " OR ".join(kw_parts) + ")")
        where = " WHERE " + " AND ".join(clauses)
        with self.conn_mgr.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM syntheses{where} ORDER BY pinned DESC, updated_at DESC, id DESC LIMIT ?",
                [*params, max(1, min(100, int(limit)))],
            ).fetchall()
        return [_decode(r) for r in rows]

    def delete(self, synthesis_id: int) -> Optional[Dict[str, Any]]:
        with self.conn_mgr.write() as conn:
            row = conn.execute(
                "SELECT * FROM syntheses WHERE id = ?", (int(synthesis_id),)
            ).fetchone()
            if not row:
                return None
            conn.execute("DELETE FROM syntheses WHERE id = ?", (int(synthesis_id),))
            return _decode(row)
