"""与历史批次共用旁库。每次操作都在返回前释放连接和写锁。"""
from contextlib import closing, contextmanager
from pathlib import Path
import sqlite3


class OCRQueue:
    def __init__(self, path: Path):
        self.path = path

    @contextmanager
    def _connect(self):
        with closing(sqlite3.connect(self.path, timeout=0.5)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("""CREATE TABLE IF NOT EXISTS ocr_queue (
                media_id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL, state TEXT NOT NULL,
                force INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '')""")
            with conn:
                yield conn

    def save(self, mid, digest, state, force=False, error=""):
        with self._connect() as conn:
            conn.execute(
                """INSERT INTO ocr_queue(media_id, sha256, state, force, error)
                   VALUES (?, ?, ?, ?, ?) ON CONFLICT(media_id) DO UPDATE SET
                   sha256=excluded.sha256, state=excluded.state,
                   force=excluded.force, error=excluded.error""",
                (mid, digest, state, int(force), error),
            )

    def remove(self, pairs):
        with self._connect() as conn:
            conn.executemany("DELETE FROM ocr_queue WHERE media_id=? AND sha256=?", pairs)

    def page(self, after):
        with self._connect() as conn:
            return conn.execute(
                """SELECT media_id, sha256, state, force FROM ocr_queue
                   WHERE media_id > ? ORDER BY media_id LIMIT 256""", (after,),
            ).fetchall()
