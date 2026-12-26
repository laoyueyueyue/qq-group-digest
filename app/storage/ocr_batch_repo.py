from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing, contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.config import ConfigManager
    from app.database import Database


_INIT_LOCK = threading.Lock()
_SCHEMA = """
CREATE TABLE IF NOT EXISTS ocr_queue (
    media_id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL, state TEXT NOT NULL,
    force INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS ocr_batch (
    slot INTEGER PRIMARY KEY CHECK(slot = 1), task_id TEXT NOT NULL, payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ocr_batch_items (
    media_id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL, group_id TEXT NOT NULL
);
"""
_TERMINAL = {"done", "partial", "failed", "cancelled"}
_SOURCE = """
    FROM source.message_media m
    JOIN source.messages msg ON msg.group_id=m.group_id AND msg.message_id=m.message_id
"""
_VISIBLE = """
    m.media_type='image' AND m.status='ready'
    AND visible(m.group_id, msg.sender_id, msg.sender_name)
"""
_RESULT = """
    WHEN has_text(m.ocr_text) THEN 'done'
    WHEN typeof(m.analyzed_at)='integer' AND m.analyzed_at > 0
         AND m.analysis_model GLOB 'rapidocr*' THEN 'empty'
"""


class BatchMissingError(ValueError):
    """The checkpoint no longer belongs to a stored batch."""


class OCRBatchRepository:
    def __init__(self, db: Database, config_manager: ConfigManager):
        self._source = db.media.conn_mgr.db_path.resolve().as_uri() + "?mode=ro"
        self._path = db.media.conn_mgr.db_path.with_name("ocr_jobs.sqlite3").resolve()
        self._config = config_manager

    @contextmanager
    def _connect(self, mode="ro"):
        # Reading a fresh installation must not create a jobs database.
        target = self._path.as_uri() + f"?mode={mode}"
        if mode == "ro" and not self._path.exists():
            target = ":memory:"
        with closing(sqlite3.connect(target, uri=True, isolation_level=None, timeout=10)) as conn:
            conn.row_factory = sqlite3.Row
            if mode == "rwc":
                with _INIT_LOCK:
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.executescript(_SCHEMA)
            yield conn

    @staticmethod
    def _exists(conn, table):
        return conn.execute(
            "SELECT 1 FROM main.sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone() is not None

    def _attach(self, conn, group_id=None):
        conn.execute("ATTACH DATABASE ? AS source", (self._source,))
        conn.create_function("has_text", 1, lambda value: bool(value and value.strip()))
        cfg = self._config.config
        groups = cfg.whitelist_groups if group_id is None else [cfg.get_group(group_id)]
        rules = {}
        seen = set()
        for group in groups:
            # Match AppConfig.get_group even if a config contains duplicate IDs.
            if group is None or group.group_id in seen:
                continue
            seen.add(group.group_id)
            if group.enabled and group.save_images:
                rules[group.group_id] = (set(group.normalized_allowed_senders()), set(group.blocked_senders))

        def visible(gid, sender_id, name):
            if gid not in rules:
                return False
            allowed, blocked = rules[gid]
            # Same numeric nickname rule as MessageRepository._sender_filter_clause.
            use_name = not sender_id or not (name.isascii() and name.isdigit())
            if sender_id in blocked or (use_name and name in blocked):
                return False
            return not allowed or sender_id in allowed or (use_name and name in allowed)

        conn.create_function("visible", 3, visible)

    def _candidates(self, conn, filters):
        conn.execute("PRAGMA temp_store=FILE")
        self._attach(conn, filters.get("group_id"))
        where = [_VISIBLE]
        params = {}
        for key, column in (
            ("group_id", "m.group_id="),
            ("start_ts", "msg.timestamp>="),
            ("end_ts", "msg.timestamp<="),
        ):
            if filters.get(key) is not None:
                where.append(f"{column}:{key}")
                params[key] = filters[key]
        join = ""
        state = "NULL"
        if self._exists(conn, "ocr_queue"):
            join = "LEFT JOIN main.ocr_queue q ON q.media_id=m.id AND q.sha256=m.sha256"
            state = "q.state"
        mode = filters.get("mode", "missing")
        if mode not in ("missing", "failed", "all"):
            raise ValueError("识别范围无效")
        params["mode"] = mode
        # OFFSET prevents SQLite flattening this CTE and evaluating the OCR
        # classification (including text decoding) again for every counter.
        return f"""
            WITH classified AS (
                SELECT m.id AS media_id, m.sha256, m.group_id,
                    CASE {_RESULT}
                         WHEN {state} IN ('manual','auto') THEN 'queued'
                         WHEN {state}='failed' THEN 'failed'
                         ELSE 'missing' END AS kind
                {_SOURCE} {join} WHERE {' AND '.join(where)}
                LIMIT -1 OFFSET 0
            ), candidates AS (
                SELECT *, kind IN ('missing','failed') AND (:mode='all' OR :mode=kind) AS selected
                FROM classified
            )
        """, params

    def preview(self, filters: dict) -> dict:
        with self._connect() as conn:
            sql, params = self._candidates(conn, filters)
            return dict(conn.execute(sql + """
                SELECT count(*) AS total,
                       count(*) FILTER (WHERE kind='done') AS done,
                       count(*) FILTER (WHERE kind='empty') AS empty,
                       count(*) FILTER (WHERE kind='failed') AS failed,
                       count(*) FILTER (WHERE kind='queued') AS queued,
                       count(*) FILTER (WHERE kind='missing') AS missing,
                       count(*) FILTER (WHERE selected) AS selected,
                       count(DISTINCT CASE WHEN sha256='' THEN media_id ELSE sha256 END)
                           FILTER (WHERE selected) AS unique_images
                FROM candidates
            """, params).fetchone())

    @staticmethod
    def _load(conn):
        row = conn.execute("SELECT payload FROM ocr_batch WHERE slot=1").fetchone()
        return json.loads(row[0]) if row else None

    def load(self) -> dict | None:
        with self._connect() as conn:
            return self._load(conn) if self._exists(conn, "ocr_batch") else None

    @classmethod
    def _check_idle(cls, conn):
        previous = cls._load(conn)
        if previous is not None and previous.get("status") not in _TERMINAL:
            raise ValueError("已有批量识别任务未结束")

    def create(self, filters: dict, job: dict) -> dict:
        with self._connect("rwc") as conn:
            self._check_idle(conn)
            sql, params = self._candidates(conn, filters)
            # Stage on disk without holding the queue writer lock during the history scan.
            conn.execute("CREATE TEMP TABLE staged AS " + sql + """
                SELECT media_id, sha256, group_id FROM candidates WHERE selected
            """, params)
            conn.execute("DETACH DATABASE source")
            total = conn.execute("SELECT count(*) FROM staged").fetchone()[0]
            if not total:
                raise ValueError("没有符合条件的图片")
            result = {**job, "total": total}
            payload = json.dumps(result, ensure_ascii=False)
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                self._check_idle(conn)
                conn.execute("DELETE FROM ocr_batch_items")
                conn.execute("INSERT INTO ocr_batch_items SELECT media_id, sha256, group_id FROM staged")
                conn.execute("INSERT OR REPLACE INTO ocr_batch VALUES (1, ?, ?)", (job["task_id"], payload))
            return result

    def save(self, job: dict) -> None:
        # mode=rw never creates a missing file, even if removed just before open.
        try:
            with self._connect("rw") as conn:
                updated = conn.execute(
                    "UPDATE ocr_batch SET payload=? WHERE slot=1 AND task_id=?",
                    (json.dumps(job, ensure_ascii=False), job["task_id"]),
                )
                if updated.rowcount != 1:
                    raise BatchMissingError("批量识别任务已变更")
        except sqlite3.OperationalError as exc:
            if not self._path.exists() or str(exc) == "no such table: ocr_batch":
                raise BatchMissingError("批量识别任务不存在") from None
            raise

    def page(self, task_id: str, after_id: int, limit: int = 64) -> list[dict]:
        with self._connect() as conn:
            if limit <= 0 or not self._exists(conn, "ocr_batch"):
                return []
            rows = conn.execute("""
                SELECT media_id, sha256, group_id FROM ocr_batch_items
                WHERE media_id > ? AND EXISTS (SELECT 1 FROM ocr_batch WHERE slot=1 AND task_id=?)
                ORDER BY media_id LIMIT ?
            """, (after_id, task_id, limit))
            return [dict(row) for row in rows]

    def inspect_item(self, media_id: int, sha256: str, group_id: str) -> str:
        """Reconcile a snapshot against the visible source row in one read."""
        with closing(sqlite3.connect(":memory:", uri=True, timeout=10)) as conn:
            self._attach(conn, group_id)
            row = conn.execute(f"""
                SELECT CASE {_RESULT} ELSE 'pending' END
                {_SOURCE}
                WHERE m.id=? AND m.sha256=? AND m.group_id=? AND {_VISIBLE}
            """, (media_id, sha256, group_id)).fetchone()
            return row[0] if row else "skipped"
