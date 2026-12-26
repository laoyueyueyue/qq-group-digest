"""批量历史识字的 API、共享队列、进程重建和任务控制联测。"""
from __future__ import annotations

import asyncio
import hashlib
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.container import AppContainer
from app.factory import create_app
from app.services.ocr_engine import OCRError
from app.tz import parse_date_bounds_ts

URL = "/api/ocr/batch"
ALL = {"hours": 0}


class Engine:
    def __init__(self, block=None):
        self.calls = []
        self.block = block
        self.gate = asyncio.Event()

    async def recognize(self, path):
        self.calls.append(path.name)
        if path.name == self.block:
            await self.gate.wait()
        if path.name == "bad.png":
            raise OCRError("C:/private/qq/image.png?credential=secret")
        return "" if path.name == "empty.png" else "本地识字 " + path.name

    async def close(self):
        pass


def seed(root, names, *, start=None, groups=None):
    c = AppContainer.from_root(root)
    try:
        c.config_manager.update_partial({
            "whitelist_groups": [{"group_id": gid, "name": "群" + gid} for gid in ("a", "b")],
        })
        for i, name in enumerate(names):
            path = c.paths.media_dir / name
            if not path.exists():
                Image.new("RGB", (350, 180), (5, 10, i % 256)).save(path)
            gid = groups[i] if groups else "a"
            ts = (start or int(time.time()) - 90) + i
            c.db.save_message(gid, str(i), "123", "甲", "[图片]", ts, msg_type="image")
            c.db.media.create_ready(
                group_id=gid, message_id=str(i), sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                rel_path=name, file_size=path.stat().st_size, mime_type="image/png",
            )
    finally:
        c.db.close()


@contextmanager
def session(root, block=None):
    c = AppContainer.from_root(root)
    engine = Engine(block)
    c.ocr_service.engine = engine
    with TestClient(create_app(container=c)) as client:
        yield client, c, engine


def post(client, body=ALL):
    r = client.post(URL, json=body)
    assert r.status_code == 200, r.text
    return r.json()["job"]["task_id"]


def until(client, predicate):
    limit = time.monotonic() + 8
    while True:
        job = client.get(URL).json()["job"]
        if predicate(job):
            return job
        assert time.monotonic() < limit, job
        time.sleep(0.02)


def test_mixed_batch_cache_errors_and_failed_only_retry(tmp_path):
    seed(tmp_path, ["ok.png", "empty.png", "ok.png", "bad.png", "gone.png"])
    with session(tmp_path) as (client, c, engine):
        (c.paths.media_dir / "gone.png").unlink()
        assert client.get(URL).json() == {"job": None}
        preview = client.post(URL + "/preview", json=ALL).json()
        assert (preview["selected"], preview["unique_images"]) == (5, 4) and not engine.calls
        tid = post(client)
        job = until(client, lambda j: j["status"] == "partial")
        assert (job["current"], job["done"], job["empty"], job["failed"], job["cached"]) == (5, 2, 1, 2, 1)
        assert len(engine.calls) == 3
        assert "secret" not in str(job) and "last_id" not in job and len(job["errors"]) == 2
        assert client.get(f"/api/tasks/{tid}").json()["status"] == "partial"
        assert client.post(URL, json=ALL).status_code == 409
        hits = client.get("/api/search", params={"q": "本地识字", "scope": "messages"}).json()
        assert len(hits["messages"]) == 2
        assert c.db.get_schema_version() == 10

    with session(tmp_path) as (client, c, engine):
        assert client.get(URL).json()["job"]["task_id"] == tid
        opts = {**ALL, "mode": "failed"}
        preview = client.post(URL + "/preview", json=opts).json()
        assert (preview["done"], preview["empty"], preview["failed"], preview["selected"]) == (2, 1, 2, 2)
        Image.new("RGB", (350, 180), (5, 10, 4)).save(c.paths.media_dir / "gone.png")
        post(client, opts)
        job = until(client, lambda j: j["status"] == "partial")
        assert (job["total"], job["done"], job["failed"]) == (2, 1, 1)
        assert engine.calls == ["bad.png", "gone.png"]
        assert client.post(f"{URL}/{tid}/cancel").status_code == 404


def test_running_restart_resumes_fixed_snapshot_and_keeps_task_id(tmp_path):
    seed(tmp_path, ["one.png", "two.png", "three.png"])
    with session(tmp_path, "two.png") as (client, c, engine):
        tid = post(client)
        job = until(client, lambda j: len(engine.calls) == 2)
        assert job["current"] == 1 and job["status"] == "running"
        assert client.post(URL, json=ALL).status_code == 409
        c.db.save_message("a", "later", "123", "甲", "[图片]", int(time.time()))
        c.db.media.create_ready(group_id="a", message_id="later", sha256="new", rel_path="one.png",
                                mime_type="image/png", file_size=200)
        # 正常退出 lifespan 时，第 2 张仍在识别，绝不能被计为失败或丢弃。
    with session(tmp_path) as (client, c, engine):
        job = until(client, lambda j: j["status"] == "done")
        assert job["task_id"] == tid and job["done"] == job["total"] == 3
        assert engine.calls == ["two.png", "three.png"]
        assert client.post(URL + "/preview", json=ALL).json()["missing"] == 1


@pytest.mark.parametrize("action", ["pause", "cancel"])
def test_interrupted_control_does_not_resume_automatically(tmp_path, action):
    seed(tmp_path, ["one.png", "two.png"])
    with session(tmp_path, "one.png") as (client, _, engine):
        tid = post(client)
        until(client, lambda _: bool(engine.calls))
        assert client.post(f"{URL}/{tid}/{action}").is_success
    with session(tmp_path) as (client, _, engine):
        job = client.get(URL).json()["job"]
        assert job["status"] == ("paused" if action == "pause" else "cancelled")
        assert not engine.calls
        if action == "pause":
            assert client.post(URL, json=ALL).status_code == 409
            assert client.post(f"{URL}/{tid}/resume").is_success
            assert until(client, lambda j: j["status"] == "done")["done"] == 2
        else:
            assert client.post(f"{URL}/{tid}/resume").status_code == 409


def test_pause_acknowledges_running_image_and_rechecks_visibility(tmp_path):
    seed(tmp_path, ["one.png", "two.png", "three.png"], groups=["a", "b", "a"])
    with session(tmp_path, "one.png") as (client, c, engine):
        tid = post(client)
        until(client, lambda _: bool(engine.calls))
        assert client.post(f"{URL}/{tid}/pause").json()["job"]["status"] == "pausing"
        client.portal.call(engine.gate.set)
        assert until(client, lambda j: j["status"] == "paused")["current"] == 1
        assert engine.calls == ["one.png"]
        c.config_manager.config.get_group("b").blocked_senders = ["甲"]
        assert client.post(f"{URL}/{tid}/resume").is_success
        job = until(client, lambda j: j["status"] == "done")
        assert job["skipped"] == 1 and job["done"] == 2 and "two.png" not in engine.calls


def test_cancel_current_image_preserves_completed_text(tmp_path):
    seed(tmp_path, ["one.png", "two.png"])
    with session(tmp_path, "one.png") as (client, c, engine):
        tid = post(client)
        until(client, lambda _: bool(engine.calls))
        assert client.post(f"/api/tasks/{tid}/cancel").is_success
        client.portal.call(engine.gate.set)
        job = until(client, lambda j: j["status"] == "cancelled")
        assert job["done"] == 1 and engine.calls == ["one.png"]
        assert c.db.media.get_by_id(1)["ocr_text"]
        assert client.post(URL + "/preview", json=ALL).json()["selected"] == 1


def test_missing_checkpoint_ends_task_and_allows_new_snapshot(tmp_path):
    seed(tmp_path, ["one.png", "two.png"])
    with session(tmp_path, "one.png") as (client, c, engine):
        tid = post(client)
        until(client, lambda _: bool(engine.calls))
        with closing(sqlite3.connect(tmp_path / "data" / "ocr_jobs.sqlite3", isolation_level=None)) as conn:
            conn.execute("DELETE FROM ocr_batch")
        client.portal.call(engine.gate.set)
        job = until(client, lambda j: j["status"] == "failed")
        assert "重新预检" in job["error"]
        assert client.post(f"{URL}/{tid}/resume").status_code == 409
        assert post(client) != tid
        assert until(client, lambda j: j["status"] == "done")["total"] == 1
        assert engine.calls == ["one.png", "two.png"]


def test_sender_blocked_while_queued_behind_manual_image(tmp_path):
    seed(tmp_path, ["one.png", "two.png"])
    with session(tmp_path, "one.png") as (client, c, engine):
        assert client.post("/api/media/1/ocr").is_success
        until(client, lambda _: bool(engine.calls))
        post(client)
        until(client, lambda _: c.ocr_service.get_status_for_media(2) == {"status": "queued"})
        c.config_manager.config.get_group("a").blocked_senders.append("123")
        client.portal.call(engine.gate.set)
        job = until(client, lambda j: j["status"] == "done")
        assert job["total"] == job["skipped"] == 1 and engine.calls == ["one.png"]


def test_preflight_and_start_with_unavailable_engine(tmp_path, monkeypatch):
    seed(tmp_path, ["one.png"])
    with session(tmp_path) as (client, c, engine):
        monkeypatch.setattr(c.ocr_service, "_engine_error", "本地识别引擎不可用")
        preview = client.post(URL + "/preview", json=ALL).json()
        assert preview["selected"] == 1 and not preview["available"]
        assert client.post(URL, json=ALL).status_code == 503
        assert client.get(URL).json()["job"] is None and not engine.calls


@pytest.mark.parametrize(("name", "counter"), [("one.png", "done"), ("empty.png", "empty")])
def test_restart_reconciles_written_text_with_uncommitted_progress(tmp_path, monkeypatch, name, counter):
    seed(tmp_path, [name])
    with session(tmp_path) as (client, c, engine):
        def interrupted(job):
            assert job["current"] == 1
            raise OSError("disk full")

        monkeypatch.setattr(c.ocr_batch.repo, "save", interrupted)
        tid = post(client)
        assert until(client, lambda j: j["status"] == "paused")["current"] == 0
        assert engine.calls == [name]
    with session(tmp_path) as (client, _, engine):
        job = until(client, lambda j: j["status"] == "done")
        assert job["task_id"] == tid and job[counter] == job["current"] == 1
        assert job["skipped"] == 0 and not engine.calls


@pytest.mark.parametrize(("action", "transition", "target"), [
    ("pause", "pausing", "paused"), ("cancel", "cancelling", "cancelled"),
])
def test_control_blocks_dispatch_during_checkpoint_write(tmp_path, monkeypatch, action, transition, target):
    seed(tmp_path, ["one.png", "two.png"])
    with session(tmp_path, "one.png") as (client, c, engine):
        assert client.post("/api/media/1/ocr").is_success
        until(client, lambda _: bool(engine.calls))
        tid = post(client)
        until(client, lambda _: c.ocr_service.get_status_for_media(2) == {"status": "queued"})
        entered = threading.Event()
        release = threading.Event()
        save = c.ocr_batch.repo.save

        def delayed(job):
            save(job)
            if job["status"] == transition:
                entered.set()
                assert release.wait(8)

        monkeypatch.setattr(c.ocr_batch.repo, "save", delayed)
        with ThreadPoolExecutor(max_workers=1) as pool:
            request = pool.submit(client.post, f"{URL}/{tid}/{action}")
            try:
                assert entered.wait(5)
                client.portal.call(engine.gate.set)
                client.portal.call(c.ocr_service.drain)
                assert engine.calls == ["one.png"]
            finally:
                release.set()
            assert request.result().is_success
        assert until(client, lambda j: j["status"] == target)["current"] == 0
        assert not c.db.media.get_by_id(2)["ocr_text"]


def test_dates_selection_and_validation(tmp_path):
    _, end, *_ = parse_date_bounds_ts("2025-03-31")
    seed(tmp_path, ["one.png", "two.png", "three.png"], start=end, groups=["a", "a", "b"])
    with session(tmp_path) as (client, c, engine):
        dates = {"start_date": "2025-04-01", "end_date": "2025-04-01", "hours": 0}
        assert client.post(URL + "/preview", json={"hours": 24}).json()["selected"] == 0
        assert client.post(URL + "/preview", json=dates).json()["selected"] == 2
        for options in [{"hours": 5}, {"mode": "force"}, {"group_id": ""}, {"group_id": "x"},
                        {"start_date": "2025-03-31"}, {**dates, "hours": 24},
                        {**dates, "end_date": "2025-03-31"}, {**dates, "end_date": "2025-04-31"}]:
            assert client.post(URL, json=options).status_code in (400, 422)
        post(client, {**dates, "group_id": "a"})
        assert until(client, lambda j: j["status"] == "done")["total"] == 1
        assert engine.calls == ["two.png"] and not c.config_manager.config.ocr.enabled
