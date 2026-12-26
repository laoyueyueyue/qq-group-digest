"""与历史批次共用旁库。每次操作都在返回前释放写锁。"""
import asyncio
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


OCR_QUEUE_SCHEMA = """CREATE TABLE IF NOT EXISTS ocr_queue (
    media_id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL, state TEXT NOT NULL,
    force INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT ''
);"""


class OCRQueue:
    def __init__(self, path: Path):
        self.path = path
        self._submission = None

    def _open(self, timeout):
        conn = sqlite3.connect(self.path, timeout=timeout)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(OCR_QUEUE_SCHEMA)
        except Exception:
            conn.close()
            raise
        return conn

    def _close_submission(self):
        self._submission.close()
        self._submission = None

    @contextmanager
    def _connect(self, *, submitting=False):
        if submitting:
            # 下载回调是同步的。同一轮事件循环复用连接，每条仍独立提交，不等待写锁。
            if self._submission is None:
                loop = asyncio.get_running_loop()
                self._submission = self._open(0)
                loop.call_soon(self._close_submission)
            with self._submission as conn:
                yield conn
        else:
            with closing(self._open(3)) as conn, conn:
                yield conn

    def save(self, mid, digest, state, force=False, error="", *, submitting=False):
        with self._connect(submitting=submitting) as conn:
            conn.execute(
                """INSERT INTO ocr_queue(media_id, sha256, state, force, error)
                   VALUES (?, ?, ?, ?, ?) ON CONFLICT(media_id) DO UPDATE SET
                   sha256=excluded.sha256, state=excluded.state,
                   force=excluded.force, error=excluded.error
                   WHERE excluded.state != 'failed' OR ocr_queue.sha256=excluded.sha256
                         OR ocr_queue.state='failed'""",
                (mid, digest, state, int(force), error),
            )

    def remove(self, pairs, *, failed_only=False):
        with self._connect() as conn:
            if failed_only:
                # 纯批次没有单图排队记录，通常只需读取，无需竞争写锁。
                mid, digest = pairs[0]
                where = "media_id=? AND sha256=? AND state='failed'"
                if conn.execute(f"SELECT 1 FROM ocr_queue WHERE {where}", (mid, digest)).fetchone():
                    conn.execute(f"DELETE FROM ocr_queue WHERE {where}", (mid, digest))
                return
            conn.executemany("DELETE FROM ocr_queue WHERE media_id=? AND sha256=?", pairs)

    def page(self, after):
        with self._connect() as conn:
            return conn.execute(
                """SELECT media_id, sha256, state, force FROM ocr_queue
                   WHERE media_id > ? ORDER BY media_id LIMIT 256""", (after,),
            ).fetchall()
