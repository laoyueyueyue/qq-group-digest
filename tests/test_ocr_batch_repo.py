import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from app.config import ConfigManager, WhitelistGroup
from app.database import Database
from app.storage.ocr_batch_repo import BatchMissingError, OCRBatchRepository


@pytest.fixture
def store(tmp_path):
    db = Database(tmp_path / "聊天 #1.db")
    cfg = ConfigManager(tmp_path / "config.json")
    cfg.config.whitelist_groups = [
        WhitelistGroup(group_id=gid, name=gid) for gid in ("a", "b", "c", "d")
    ]
    cfg.config.get_group("c").enabled = False
    cfg.config.get_group("d").save_images = False
    try:
        yield db, cfg, OCRBatchRepository(db, cfg), tmp_path / "ocr_jobs.sqlite3"
    finally:
        db.close()


def add(db, key, gid="a", ts=100, sender="1", name="Alice", sha="same",
        status="ready", kind="image", text="", model="", analyzed=0):
    if ts is not None:
        db.save_message(gid, str(key), sender, name, "image", ts)
    with db.conn_mgr.write() as conn:
        return conn.execute("""
            INSERT INTO message_media
            (group_id,message_id,sha256,status,media_type,ocr_text,analysis_model,analyzed_at,created_at)
            VALUES (?,?,?,?,?,?,?,?,9999)
        """, (gid, str(key), sha, status, kind, text, model, analyzed)).lastrowid


def job(key="one"):
    return dict(task_id=key, status="running", last_id=0, current=0, errors=[])


def test_scope_message_time_and_sender_rules(store):
    db, cfg, repo, path = store
    a = cfg.config.get_group("a")
    a.allowed_senders = [" 1 ", "Bob", "123"]
    a.blocked_senders = ["blocked", "9"]
    first = add(db, 1)
    last = add(db, 2, ts=200, sender="2", name="Bob")
    imported = add(db, 3, sender="", name="123")
    add(db, 4, sender="2", name="123")
    add(db, 5, name="blocked")
    add(db, 6, sender="9", name="Bob")
    add(db, 7, sender="2")
    add(db, 8, status="failed")
    add(db, 9, kind="audio")
    add(db, 10, ts=None)
    add(db, 10, gid="b", ts=201)
    add(db, 1, gid="b", ts=99)
    add(db, 1, gid="c")
    add(db, 1, gid="d")
    add(db, 1, gid="unknown")
    filters = dict(start_ts=100, end_ts=200, group_id=None, mode="missing")
    assert repo.load() is None and repo.page("one", 0) == []
    assert repo.preview(filters)["total"] == 3
    assert repo.preview({})["total"] == 5
    assert repo.preview({"group_id": "b"})["total"] == 2
    assert repo.preview({"group_id": "unknown"})["total"] == 0
    assert not path.exists()
    assert repo.create(filters, job())["total"] == 3
    assert [x["media_id"] for x in repo.page("one", 0)] == [first, last, imported]
    with db.conn_mgr.read() as conn:
        assert not conn.execute("SELECT name FROM sqlite_master WHERE name LIKE 'ocr_%'").fetchall()
    assert db.get_schema_version() == 10


def test_queue_matching_ocr_precedence_and_distinct(store):
    db, _, repo, path = store
    done = add(db, 1, text="文字")
    empty = add(db, 2, text=" \n\t", analyzed=100, model="rapidocr-cpu")
    failed = add(db, 3)
    stale = add(db, 4, model="rapidocr")
    add(db, 5, model="other", analyzed=100)
    auto = add(db, 6)
    manual = add(db, 7)
    add(db, 8, sha="")
    add(db, 9, sha="")
    queue = [(done, "same", "failed"), (empty, "same", "manual"), (failed, "same", "failed"),
             (stale, "old", "auto"), (auto, "same", "auto"), (manual, "same", "manual")]
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.execute("""CREATE TABLE ocr_queue (media_id INTEGER PRIMARY KEY, sha256 TEXT NOT NULL,
                     state TEXT NOT NULL, force INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '')""")
        conn.executemany("INSERT INTO ocr_queue(media_id,sha256,state) VALUES(?,?,?)", queue)
        for mode, selected, unique in [("all", 5, 3), ("failed", 1, 1), ("missing", 4, 3)]:
            assert repo.preview({"mode": mode}) == dict(
                total=9, done=1, empty=1, failed=1, queued=2, missing=4,
                selected=selected, unique_images=unique,
            )
        repo.create({"mode": "failed"}, job())
        assert repo.page("one", 0) == [dict(media_id=failed, sha256="same", group_id="a")]
        assert conn.execute("SELECT media_id,sha256,state FROM ocr_queue ORDER BY media_id").fetchall() == queue
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert repo.inspect_item(done, "same", "a") == "done"
    assert repo.inspect_item(empty, "same", "a") == "empty"
    for mid in (failed, stale, auto, manual):
        assert repo.inspect_item(mid, "same", "a") == "pending"


def test_recheck_and_frozen_snapshot(store):
    db, cfg, repo, _ = store
    mid = add(db, 1)
    repo.create({}, job())
    snapshot = repo.page("one", 0)
    add(db, 2)
    assert repo.inspect_item(**snapshot[0]) == "pending"
    assert repo.inspect_item(mid, "other", "a") == "skipped"
    assert repo.inspect_item(mid, "same", "b") == "skipped"
    group = cfg.config.get_group("a")
    for field, value in [("save_images", False), ("enabled", False),
                         ("allowed_senders", ["2"]), ("blocked_senders", ["Alice"])]:
        old = getattr(group, field)
        setattr(group, field, value)
        assert repo.inspect_item(**snapshot[0]) == "skipped"
        setattr(group, field, old)
    with db.conn_mgr.write() as conn:
        conn.execute("UPDATE message_media SET sha256='new' WHERE id=?", (mid,))
        conn.execute("DELETE FROM messages WHERE message_id='2'")
    assert repo.inspect_item(**snapshot[0]) == "skipped"
    assert repo.inspect_item(mid + 1, "same", "a") == "skipped"
    assert repo.page("one", 0) == snapshot


def test_invalid_markers_and_duplicate_configuration(store):
    db, cfg, repo, path = store
    cfg.config.whitelist_groups.append(WhitelistGroup(group_id="c", name="duplicate"))
    add(db, 1, gid="c")
    mid = add(db, 2, analyzed="invalid", model="rapidocr")
    assert repo.inspect_item(mid, "same", "a") == "pending"
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
    assert repo.preview({}) == dict(
        total=1, done=0, empty=0, failed=0, queued=0, missing=1, selected=1, unique_images=1,
    )
    with pytest.raises(ValueError):
        repo.create({"mode": "invalid"}, job())
    assert repo.load() is None
    assert repo.create({}, job())["total"] == 1
    assert repo.page("one", 0)[0]["media_id"] == mid


def test_conflicts_restart_and_replacement(store):
    db, cfg, repo, path = store
    first = add(db, 1)
    original = job()
    saved = repo.create({}, original)
    assert original == job()
    for state in ("running", "pausing", "paused", "cancelling"):
        progress = dict(saved, status=state, last_id=first, current=1, errors=[{"reason": "测试"}])
        repo.save(progress)
        repo = OCRBatchRepository(db, cfg)
        assert repo.load() == progress
        with pytest.raises(ValueError):
            repo.create({}, job("two"))
    final = dict(progress, status="cancelled")
    repo.save(final)
    with pytest.raises(ValueError):
        repo.create({"group_id": "b"}, job("two"))
    assert repo.load() == final
    second = add(db, 1, gid="b")
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.execute("""CREATE TRIGGER fail BEFORE INSERT ON ocr_batch_items
                        BEGIN SELECT RAISE(ABORT, 'test rollback'); END""")
        with pytest.raises(sqlite3.IntegrityError):
            repo.create({}, job("two"))
        assert repo.load() == final and repo.page("one", 0)[0]["media_id"] == first
        conn.execute("DROP TRIGGER fail")
    new = repo.create({"group_id": "b"}, job("two"))
    with pytest.raises(BatchMissingError):
        repo.save(final)
    assert repo.load() == new
    assert repo.page("one", 0) == []
    assert repo.page("two", 0) == [dict(media_id=second, group_id="b", sha256="same")]


def test_restart_inspects_latest_results_and_releases_files(store, monkeypatch):
    db, cfg, repo, path = store
    for i in range(5):
        add(db, i)
    saved = repo.create({}, job())
    with db.conn_mgr.write() as conn:
        conn.execute("UPDATE message_media SET analyzed_at=2, analysis_model='rapidocr'")
        conn.execute("UPDATE message_media SET ocr_text='文字' WHERE message_id='0'")
        conn.execute("UPDATE message_media SET status='failed' WHERE message_id='2'")
        conn.execute("UPDATE message_media SET media_type='audio' WHERE message_id='3'")
        conn.execute("DELETE FROM message_media WHERE message_id='4'")
    repo = OCRBatchRepository(db, cfg)
    snapshot = repo.page("one", 0)
    db.close()
    statements = []
    connect = sqlite3.connect

    def traced(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.set_trace_callback(lambda sql: statements.append(sql.strip().split()[0]))
        return conn

    monkeypatch.setattr(sqlite3, "connect", traced)
    assert [repo.inspect_item(**row) for row in snapshot] == [
        "done", "empty", "skipped", "skipped", "skipped",
    ]
    assert statements.count("SELECT") == len(snapshot)
    statements.clear()
    repo.save(dict(saved, last_id=1))
    repo.save(dict(saved, last_id=2))
    assert statements == ["UPDATE", "UPDATE"]
    assert repo.load()["last_id"] == 2
    # Windows rejects renames if a connection still holds either database.
    for file in (path, db.db_path):
        file.rename(file.with_suffix(".moved")).rename(file)


def test_save_missing_file_table_or_row_never_recreates(store):
    db, _, repo, path = store
    add(db, 1)
    saved = repo.create({}, job())
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.execute("DELETE FROM ocr_batch")
        with pytest.raises(BatchMissingError):
            repo.save(saved)
        assert repo.load() is None
        conn.execute("DROP TABLE ocr_batch")
        with pytest.raises(BatchMissingError):
            repo.save(saved)
        assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name='ocr_batch'").fetchone()
    path.unlink()
    with pytest.raises(BatchMissingError):
        repo.save(saved)
    assert not path.exists()


def test_concurrent_create_and_large_pages(store):
    db, cfg, repo, _ = store
    count = 10003
    with db.conn_mgr.write() as conn:
        conn.executemany("""INSERT INTO messages(group_id,message_id,content,timestamp,created_at)
                            VALUES ('a',?,'',1,2)""", ((str(i),) for i in range(count)))
        conn.execute("""INSERT INTO message_media(group_id,message_id,created_at,status)
                        SELECT group_id,message_id,2,'ready' FROM messages""")
    assert repo.preview({})["unique_images"] == count
    barrier = Barrier(4)

    def start(i):
        barrier.wait()
        try:
            return OCRBatchRepository(db, cfg).create({}, job(str(i)))
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        winners = [result for result in pool.map(start, range(4)) if result]
    assert winners == [repo.load()]
    assert winners[0]["total"] == count
    key = winners[0]["task_id"]
    assert repo.page(key, 0, -1) == []
    cursor = 0
    while rows := repo.page(key, cursor):
        assert len(rows) <= 64
        assert [r["media_id"] for r in rows] == list(range(cursor + 1, cursor + len(rows) + 1))
        cursor = rows[-1]["media_id"]
    assert cursor == count
