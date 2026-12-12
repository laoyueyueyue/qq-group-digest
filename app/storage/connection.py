from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, List


class SQLiteConnectionManager:
    """
    线程复用型 SQLite (WAL) 连接管理器：
    - 每个工作线程复用独立连接，只在首次建连时执行 WAL / synchronous / foreign_keys 等 PRAGMA，消除反复开闭连接与重跑 PRAGMA 开销
    - 写事务走可重入写锁保证串行安全，读查询可充分利用 WAL 并发读快照
    - 集中登记所有线程连接，支持 close_all() 优雅关闭（防止 Windows 临时文件占用）
    """

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self._registry_lock = threading.Lock()
        self._local = threading.local()
        self._all_conns: List[sqlite3.Connection] = []

    def _get_thread_conn(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.execute("SELECT 1")
                return conn
            except sqlite3.ProgrammingError:
                self._local.conn = None

        conn = sqlite3.connect(
            str(self.db_path),
            timeout=30.0,
            check_same_thread=False,
            isolation_level=None,  # 显式手动控制事务边界，避免隐式锁竞争
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=30000;")
        self._local.conn = conn
        with self._registry_lock:
            self._all_conns.append(conn)
        return conn

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        conn = self._get_thread_conn()
        yield conn

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            conn = self._get_thread_conn()
            already_in_tx = conn.in_transaction
            if not already_in_tx:
                conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                if not already_in_tx and conn.in_transaction:
                    conn.execute("COMMIT")
            except Exception:
                if not already_in_tx and conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def close_all(self) -> None:
        with self._registry_lock:
            conns = list(self._all_conns)
            self._all_conns.clear()
        for conn in conns:
            try:
                conn.close()
            except Exception:
                pass
        if hasattr(self._local, "conn"):
            self._local.conn = None
