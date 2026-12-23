from __future__ import annotations

import json
import time

from app.storage.connection import SQLiteConnectionManager
from app.storage.media_repo import serialize_media_dto


def _decode(row):
    item = dict(row)
    item["tags"] = json.loads(item.pop("tags_json"))
    item["group_ids"] = json.loads(item.pop("group_ids_json"))
    item.pop("fingerprint", None)
    item["media"] = []
    return item


def _attach_favorite_media(conn, items):
    if not items:
        return items
    fav_ids = [int(it["id"]) for it in items if it.get("id") is not None]
    if not fav_ids:
        return items
    has_table = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='favorite_media'"
    ).fetchone()
    if not has_table:
        return items
    by_fav = {}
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
            d = dict(r)
            fid = int(d.pop("favorite_id"))
            by_fav.setdefault(fid, []).append(serialize_media_dto(d))
    for it in items:
        fid = int(it["id"])
        if fid in by_fav:
            it["media"] = by_fav[fid]
    return items


class KnowledgeRepository:
    def __init__(self, conn_mgr: SQLiteConnectionManager):
        self.conn_mgr = conn_mgr

    def citations(self, summary_id):
        with self.conn_mgr.read() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM citations WHERE summary_id=? ORDER BY id", (summary_id,)
            )]

    def source(self, kind, source_id):
        queries = {
            "message": "SELECT * FROM messages WHERE id=?",
            "summary": "SELECT * FROM summaries WHERE id=?",
            "citation": """SELECT c.*, s.group_id, s.group_name FROM citations c
                           JOIN summaries s ON s.id=c.summary_id WHERE c.id=?""",
            "qa": """SELECT m.*, s.title, s.group_ids_json, s.summary_id,
                     (SELECT q.content FROM qa_messages q WHERE q.session_id=m.session_id
                      AND q.id<m.id AND q.role='user'
                      AND q.id=COALESCE(json_extract(m.context_refs_json, '$.question_id'), q.id)
                      ORDER BY q.id DESC LIMIT 1) AS question
                     FROM qa_messages m JOIN qa_sessions s ON m.session_id=s.id WHERE m.id=?""",
            "synthesis": "SELECT * FROM syntheses WHERE id=?",
            "media": "SELECT * FROM message_media WHERE id=?",
        }
        with self.conn_mgr.read() as conn:
            row = conn.execute(queries[kind], (source_id,)).fetchone()
            return dict(row) if row else None

    def get(self, item_id):
        with self.conn_mgr.read() as conn:
            row = conn.execute("SELECT * FROM favorites WHERE id=?", (item_id,)).fetchone()
            if not row:
                return None
            item = _decode(row)
            _attach_favorite_media(conn, [item])
            return item

    def add(self, fields, *, media_ids=()):
        with self.conn_mgr.write() as conn:
            now = int(time.time())
            cur = conn.execute("""
                INSERT INTO favorites (
                    fingerprint, kind, title, content, category, tags_json, note,
                    source_label, source_ts, group_ids_json, summary_id, message_row,
                    session_id, synthesis_id, created_at, updated_at
                ) VALUES (
                    :fingerprint, :kind, :title, :content, :category, :tags_json, :note,
                    :source_label, :source_ts, :group_ids_json, :summary_id, :message_row,
                    :session_id, :synthesis_id, :now, :now
                ) ON CONFLICT(fingerprint) DO NOTHING
            """, {**fields, "now": now})
            row = conn.execute("SELECT * FROM favorites WHERE fingerprint=?", (fields["fingerprint"],)).fetchone()
            item = _decode(row)
            unique_media_ids = list(dict.fromkeys(int(mid) for mid in (media_ids or ()) if int(mid) > 0))
            if unique_media_ids:
                conn.executemany(
                    "INSERT OR IGNORE INTO favorite_media (favorite_id, media_id) VALUES (?, ?)",
                    [(int(item["id"]), mid) for mid in unique_media_ids],
                )
                placeholders = ",".join(["?"] * len(unique_media_ids))
                conn.execute(
                    f"UPDATE message_media SET keep_forever = 1 WHERE id IN ({placeholders})",
                    unique_media_ids,
                )
            _attach_favorite_media(conn, [item])
            return {**item, "duplicate": cur.rowcount == 0}

    def edit(self, item_id, fields):
        with self.conn_mgr.write() as conn:
            conn.execute("""
                UPDATE favorites SET title=:title, category=:category, tags_json=:tags_json,
                note=:note, updated_at=:now WHERE id=:id
            """, {**fields, "id": item_id, "now": int(time.time())})
            return self.get(item_id)

    def delete(self, item_id):
        with self.conn_mgr.write() as conn:
            linked_media = [
                int(r[0])
                for r in conn.execute(
                    "SELECT media_id FROM favorite_media WHERE favorite_id=?", (item_id,)
                ).fetchall()
            ]
            deleted = conn.execute("DELETE FROM favorites WHERE id=?", (item_id,)).rowcount > 0
            if deleted and linked_media:
                placeholders = ",".join(["?"] * len(linked_media))
                conn.execute(
                    f"""
                    UPDATE message_media
                    SET keep_forever = 0
                    WHERE id IN ({placeholders})
                      AND NOT EXISTS (
                          SELECT 1 FROM favorite_media fm WHERE fm.media_id = message_media.id
                      )
                    """,
                    linked_media,
                )
            return deleted

    def find(self, *, keyword="", kind="", category="", tag="", limit=30, offset=0):
        clauses, args = [], []
        for field, value in (("kind", kind), ("category", category)):
            if value:
                clauses.append(f"{field}=?")
                args.append(value)
        if tag:
            clauses.append("EXISTS (SELECT 1 FROM json_each(tags_json) WHERE value=?)")
            args.append(tag)
        if keyword.strip():
            clauses.append("""instr(lower(title||char(10)||content||char(10)||note||char(10)||
                            category||char(10)||tags_json||char(10)||source_label),lower(?))>0""")
            args.append(keyword.strip())
        where = " WHERE " + " AND ".join(clauses) if clauses else ""
        with self.conn_mgr.read() as conn:
            total = conn.execute("SELECT COUNT(*) FROM favorites" + where, args).fetchone()[0]
            rows = conn.execute(
                "SELECT * FROM favorites" + where + " ORDER BY updated_at DESC,id DESC LIMIT ? OFFSET ?",
                [*args, limit, offset],
            )
            items = [_decode(row) for row in rows]
            _attach_favorite_media(conn, items)
            categories = [r[0] for r in conn.execute(
                "SELECT DISTINCT category FROM favorites WHERE category!='' ORDER BY category")]
            tags = [r[0] for r in conn.execute(
                "SELECT DISTINCT value FROM favorites,json_each(tags_json) ORDER BY value")]
        return {"items": items, "total": total, "categories": categories, "tags": tags}
