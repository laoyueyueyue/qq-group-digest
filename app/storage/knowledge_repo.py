from __future__ import annotations

import json
import time

from app.storage.connection import SQLiteConnectionManager


def _decode(row):
    item = dict(row)
    item["tags"] = json.loads(item.pop("tags_json"))
    item["group_ids"] = json.loads(item.pop("group_ids_json"))
    item.pop("fingerprint", None)
    return item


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
        }
        with self.conn_mgr.read() as conn:
            row = conn.execute(queries[kind], (source_id,)).fetchone()
            return dict(row) if row else None

    def get(self, item_id):
        with self.conn_mgr.read() as conn:
            row = conn.execute("SELECT * FROM favorites WHERE id=?", (item_id,)).fetchone()
            return _decode(row) if row else None

    def add(self, fields):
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
            return {**_decode(row), "duplicate": cur.rowcount == 0}

    def edit(self, item_id, fields):
        with self.conn_mgr.write() as conn:
            conn.execute("""
                UPDATE favorites SET title=:title, category=:category, tags_json=:tags_json,
                note=:note, updated_at=:now WHERE id=:id
            """, {**fields, "id": item_id, "now": int(time.time())})
            return self.get(item_id)

    def delete(self, item_id):
        with self.conn_mgr.write() as conn:
            return conn.execute("DELETE FROM favorites WHERE id=?", (item_id,)).rowcount > 0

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
            categories = [r[0] for r in conn.execute(
                "SELECT DISTINCT category FROM favorites WHERE category!='' ORDER BY category")]
            tags = [r[0] for r in conn.execute(
                "SELECT DISTINCT value FROM favorites,json_each(tags_json) ORDER BY value")]
        return {"items": items, "total": total, "categories": categories, "tags": tags}
