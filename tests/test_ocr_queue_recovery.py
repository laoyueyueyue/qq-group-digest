import asyncio
from contextlib import closing
import hashlib
import sqlite3

import pytest
from PIL import Image

from app.config import WhitelistGroup
from app.services.ocr_engine import OCRError
from app.services.ocr_service import MODEL, OCRService
from app.storage.ocr_batch_repo import OCRBatchRepository


class Engine:
    def __init__(self):
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.calls = []
        self.result = "识别"
        self.closed = 0

    async def recognize(self, path):
        self.calls.append(path.name)
        self.entered.set()
        await self.release.wait()
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    async def close(self):
        self.closed += 1


@pytest.fixture
def env(isolated_container):
    c = isolated_container
    config = c.config_manager.config
    config.whitelist_groups = [WhitelistGroup(group_id="123", name="群")]
    config.ocr.enabled = True
    media = c.db.media

    def service():
        worker = OCRService(c.config_manager, media, c.paths.media_dir, engine=Engine())
        media.set_ocr_status_provider(worker.get_status_for_media)
        return worker

    def image(i, *, color=None, rel=None):
        path = c.paths.media_dir / f"{i}.png"
        Image.new("RGB", (16, 16), color or i).save(path)
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        mid = media.create_ready(
            group_id="123", message_id=str(i), media_type="image", rel_path=rel or path.name,
            file_size=len(data), mime_type="image/png", sha256=digest,
        )
        return mid, digest

    def states():
        with closing(sqlite3.connect(media.conn_mgr.db_path.with_name("ocr_jobs.sqlite3"))) as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            return dict(conn.execute("SELECT media_id, state FROM ocr_queue"))

    return service, image, states


def run(coro):
    async def bounded():
        await asyncio.wait_for(coro, 8)

    asyncio.run(bounded())


def test_locked_failure_is_retryable(env, isolated_container):
    service, image, states = env
    db = isolated_container.db
    db.save_message("123", "1", "42", "Alice", "image", 100)
    repo = OCRBatchRepository(db, isolated_container.config_manager)

    async def scenario():
        s = service()
        mid, _ = image(1)
        s.engine.release.clear()
        s.engine.result = RuntimeError("private")
        await s.submit(mid, False)
        await s.engine.entered.wait()
        with closing(sqlite3.connect(s._store.path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            unlock = asyncio.get_running_loop().call_later(0.02, writer.rollback)
            s.engine.release.set()
            await s.drain()
            unlock.cancel()
            assert not writer.in_transaction
        assert states() == {mid: "failed"}
        preview = repo.preview({"mode": "failed"})
        assert preview["failed"] == preview["selected"] == 1
        assert preview["queued"] == 0
        await s.stop()

    run(scenario())


@pytest.mark.parametrize("action", ["stop", "retry"])
def test_finish_orders_shutdown_and_resubmission(env, action):
    service, image, states = env

    async def scenario():
        s = service()
        mid, _ = image(1)
        s.engine.release.clear()
        s.engine.result = RuntimeError("private")
        await s.submit(mid, False)
        await s.engine.entered.wait()
        with closing(sqlite3.connect(s._store.path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            s.engine.release.set()
            while not s._pending[mid].finishing:
                await asyncio.sleep(0.001)
            s.engine.result = "重试"
            request = asyncio.create_task(s.stop() if action == "stop" else s.submit(mid, True))
            await asyncio.sleep(0.02)
            assert not request.done()
            writer.rollback()
            await request
        await s.drain()
        if action == "stop":
            assert states() == {mid: "failed"}
        else:
            assert states() == {}
            assert s.media.get_by_id(mid)["ocr_text"] == "重试"
            assert len(s.engine.calls) == 2
            await s.stop()

    run(scenario())


def test_batch_success_without_failure_needs_no_write_lock(env):
    service, image, states = env

    async def scenario():
        s = service()
        await s.restore_pending()
        with closing(sqlite3.connect(s._store.path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            result = await asyncio.wait_for(s.process_batch_item(*image(1), lambda: True), 1)
            assert result["status"] == "done"
            assert writer.in_transaction
            writer.rollback()
        assert not states()
        await s.stop()

    run(scenario())


def test_finish_error_keeps_worker_running(env, caplog, monkeypatch):
    service, image, states = env

    async def scenario():
        s = service()
        first, second = image(1), image(2)
        s.engine.release.clear()
        s.engine.result = RuntimeError("private")
        await s.submit(first[0], False)
        await s.submit(second[0], False)
        original = s._store.save

        def fail_first(mid, *args, **kwargs):
            if mid == first[0]:
                raise sqlite3.OperationalError("private database path")
            return original(mid, *args, **kwargs)

        monkeypatch.setattr(s._store, "save", fail_first)
        s.engine.release.set()
        await s.drain()
        assert s.get_status_for_media(first[0])["status"] == "failed"
        assert states()[second[0]] == "failed"
        assert "OCR 队列状态更新失败" in caplog.text and "private" not in caplog.text
        await s.stop()

    run(scenario())


@pytest.mark.parametrize("disabled", [None, "global", "enabled", "save_images"])
def test_restore_interrupted_singles_only(env, disabled):
    service, image, states = env

    async def scenario():
        s = service()
        s.engine.release.clear()
        a, b, batch = image(1), image(2), image(3)
        await s.submit(a[0], False)
        await s.engine.entered.wait()
        s.enqueue_if_enabled(b[0])
        s.enqueue_if_enabled(b[0])
        queued = asyncio.create_task(s.process_batch_item(*batch, lambda: True))
        await asyncio.sleep(0)
        assert states() == {a[0]: "manual", b[0]: "auto"}
        await s.stop()
        assert (await queued)["status"] == "deferred"
        await s.drain()
        new = service()
        if disabled == "global":
            new.config.config.ocr.enabled = False
        elif disabled:
            setattr(new.config.config.whitelist_groups[0], disabled, False)
        await new.restore_pending()
        await new.drain()
        assert new.engine.calls == (["1.png"] if disabled else ["1.png", "2.png"])
        assert states() == {}
        await new.stop()

    run(scenario())


def test_restore_discards_completed_deleted_and_replaced(env):
    service, image, states = env

    async def scenario():
        s = service()
        items = [image(i) for i in range(1, 5)]
        for mid, digest in items:
            s._store.save(mid, digest, "manual", force=True)
        s.media.update_ocr(*items[0], "已有", MODEL)
        s.media.update_ocr(*items[1], "", MODEL)
        s.media.delete_record(items[2][0])
        s.media.mark_ready(items[3][0], sha256="new", rel_path="4.png", mime_type="image/png", file_size=1)
        await s.restore_pending()
        await s.drain()
        assert not s.engine.calls and not states()
        for item in items:
            assert (await s.process_batch_item(*item, lambda: True))["status"] == "skipped"
        await s.stop()

    run(scenario())


def test_timeout_failure_and_cached_retry(env):
    service, image, states = env

    async def scenario():
        s = service()
        a, b = image(1), image(2, color=1)
        s.timeout = 0.03
        s.engine.release.clear()
        result = await s.process_batch_item(*a, lambda: True)
        assert result["status"] == "failed" and "超时" in result["error"]
        assert s.engine.closed == 1
        await s.stop()
        new = service()
        await new.restore_pending()
        await new.drain()
        assert states() == {a[0]: "failed"} and not new.engine.calls
        new.engine.result = OCRError("https://secret.invalid/private")
        await new.submit(a[0], False)
        await new.drain()
        assert states() == {a[0]: "failed"}
        assert "secret" not in new.get_status_for_media(a[0])["error"]
        new.engine.result = " "
        for item, cached in ((a, False), (b, True)):
            assert await new.process_batch_item(*item, lambda: True) == {
                "status": "empty", "cached": cached, "error": "",
            }
            assert new.media.get_by_id(item[0])["analyzed_at"]
        assert len(new.engine.calls) == 2 and not states()
        await new.stop()

    run(scenario())


def test_overlap_pause_and_skip_deleted(env):
    service, image, states = env

    async def scenario():
        s = service()
        a, b = image(1), image(2)
        s.engine.release.clear()
        active = asyncio.create_task(s.process_batch_item(*a, lambda: True))
        await s.engine.entered.wait()
        await s.submit(a[0], False)
        enabled = True
        queued = asyncio.create_task(s.process_batch_item(*b, lambda: enabled))
        await asyncio.sleep(0)
        enabled = False
        s.engine.release.set()
        assert (await active)["status"] == "done"
        assert (await queued)["status"] == "deferred"
        assert s.engine.calls == ["1.png"] and not states()
        s.engine.entered.clear()
        s.engine.release.clear()
        item = asyncio.create_task(s.process_batch_item(*b, lambda: True))
        await s.engine.entered.wait()
        s.media.delete_record(b[0])
        s.engine.release.set()
        assert (await item)["status"] == "skipped"
        assert not states()
        await s.stop()

    run(scenario())


def test_invalid_files_and_unavailable_queue(env, caplog):
    service, image, states = env

    async def scenario():
        s = service()
        a, b, c = image(1, rel="../secret"), image(2, rel="secret"), image(3)
        (s.media_dir / "3.png").write_bytes(b"broken")
        for item in (a, b, c):
            result = await s.process_batch_item(*item, lambda: True)
            assert result["status"] == "failed" and "secret" not in result["error"]
        assert states() == {item[0]: "failed" for item in (a, b, c)}
        s._store.path = s.media_dir
        await s.restore_pending()
        mid, _ = image(4)
        s.enqueue_if_enabled(mid)
        with pytest.raises(OCRError):
            await s.submit(mid, False)
        await s.drain()
        assert s.engine.calls == ["4.png"]
        assert "OCR 队列读取失败" in caplog.text and "OCR 队列写入失败" in caplog.text
        assert str(s.media_dir) not in caplog.text
        await s.stop()

    run(scenario())


def test_pause_detaches_waiters_before_manual_finishes(env):
    service, image, states = env

    async def scenario():
        s = service()
        a, b, c = image(1), image(2), image(3)
        s.engine.release.clear()
        await s.submit(a[0], False)
        await s.engine.entered.wait()
        enabled = True
        waiters = [asyncio.create_task(s.process_batch_item(*item, lambda: enabled)) for item in (a, b, c)]
        await asyncio.sleep(0)
        waiters.pop().cancel()
        enabled = False
        results = await asyncio.wait_for(asyncio.gather(*waiters), 1)
        assert [r["status"] for r in results] == ["deferred", "deferred"]
        assert states() == {a[0]: "manual"}
        enabled = True
        s.engine.release.set()
        await s.drain()
        assert s.engine.calls == ["1.png"]
        assert (await s.process_batch_item(*b, lambda: enabled))["status"] == "done"
        assert s.engine.calls == ["1.png", "2.png"]
        await s.stop()

    run(scenario())


def test_stop_active_batch_never_restarts_it(env):
    service, image, states = env

    async def scenario():
        s = service()
        s.engine.release.clear()
        enabled = True
        batch = asyncio.create_task(s.process_batch_item(*image(1), lambda: enabled))
        await s.engine.entered.wait()
        enabled = False
        await asyncio.sleep(0.3)
        assert not batch.done()
        await s.stop()
        assert (await batch)["status"] == "deferred"
        new = service()
        await new.restore_pending()
        await new.drain()
        assert not new.engine.calls and not states()
        await new.stop()

    run(scenario())
