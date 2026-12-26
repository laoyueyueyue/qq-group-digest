from __future__ import annotations

import asyncio
import hashlib

import pytest
from PIL import Image

from app.config import AppConfig
from app.services import ocr_service
from app.services.ocr_engine import MAX_TEXT


class FakeEngine:
    def __init__(self):
        self.calls = []
        self.result = "  图片\n文字  "
        self.gate = asyncio.Event()
        self.gate.set()
        self.closed = 0

    async def recognize(self, path):
        self.calls.append(path)
        await self.gate.wait()
        if isinstance(self.result, Exception):
            raise self.result
        return self.result

    async def close(self):
        self.closed += 1


@pytest.fixture
def env(api_env):
    client, c = api_env
    engine = FakeEngine()
    c.ocr_service.engine = engine
    return client, c, engine


def ready(c, msg="1", *, kind="image", rel="local.png", color="white"):
    path = c.paths.media_dir / "local.png"
    Image.new("RGB", (240, 100), color).save(path)
    data = path.read_bytes()
    return c.db.media.create_ready(
        group_id="123", message_id=msg, media_type=kind, rel_path=rel,
        file_size=len(data), mime_type="image/png", sha256=hashlib.sha256(data).hexdigest(),
        original_name=str(path), source_url="https://secret.invalid/token",
    )


def status(client, mid):
    return client.get("/api/media/ocr-status", params={"ids": mid}).json()["items"][0]


def test_manual_queue_cache_and_force(env):
    client, c, engine = env
    assert AppConfig().ocr.model_dump() == {"enabled": False, "include_in_summary": False}
    first, second = ready(c), ready(c, "2")
    before = c.db.media.get_by_id(first)
    engine.gate.clear()
    for mid in (first, first, second):
        res = client.post(f"/api/media/{mid}/ocr", json={"force": False})
        assert res.json()["ok"] and res.json()["media"]["ocr_status"] in ("queued", "processing")
        assert "local.png" not in res.text and "secret.invalid" not in res.text
    assert client.get("/api/ocr/status").json()["queue_size"] == 2
    assert status(client, first)["ocr_status"] == "processing"
    assert status(client, second)["ocr_status"] == "queued"
    client.portal.call(engine.gate.set)
    client.portal.call(c.ocr_service.drain)
    assert len(engine.calls) == 1
    assert status(client, second) == {
        "id": second, "ocr_status": "done", "ocr_text": "图片\n文字", "ocr_error": "",
    }
    after = c.db.media.get_by_id(first)
    assert {k for k in before if before[k] != after[k]} == {"ocr_text", "analysis_model", "analyzed_at"}
    engine.result = "x" * (MAX_TEXT + 50)
    client.post(f"/api/media/{first}/ocr", json={"force": True})
    client.portal.call(c.ocr_service.drain)
    assert len(status(client, first)["ocr_text"]) == MAX_TEXT
    assert len(engine.calls) == 2


def test_failure_timeout_retry_and_empty(env):
    client, c, engine = env
    mid = ready(c)
    url = f"/api/media/{mid}/ocr"
    engine.result = RuntimeError("secret.invalid/token")
    assert client.post(url).is_success
    client.portal.call(c.ocr_service.drain)
    item = status(client, mid)
    assert item["ocr_status"] == "failed" and "secret" not in item["ocr_error"]
    assert c.db.media.get_by_id(mid)["analyzed_at"] == 0
    engine.gate.clear()
    c.ocr_service.timeout = 0.05
    client.post(url, json={"force": True})
    client.portal.call(c.ocr_service.drain)
    assert "超时" in status(client, mid)["ocr_error"]
    client.portal.call(engine.gate.set)
    engine.result = " \n "
    client.post(url, json={"force": True})
    client.portal.call(c.ocr_service.drain)
    assert status(client, mid)["ocr_status"] == "empty"
    assert c.db.media.get_by_id(mid)["ocr_text"] == ""
    second = ready(c, "2")
    client.post(f"/api/media/{second}/ocr")
    client.portal.call(c.ocr_service.drain)
    assert status(client, second)["ocr_status"] == "empty"
    assert len(engine.calls) == 3


def test_automatic_ready_duplicate_and_config(env, tmp_path):
    client, c, engine = env
    group = {"group_id": "123", "name": "群"}
    client.patch("/api/config", json={"whitelist_groups": [group], "ocr": {"include_in_summary": True}})
    path = tmp_path / "sample.png"
    Image.new("RGB", (320, 200)).save(path)

    def save(msg):
        mid, _ = c.db.media.upsert_pending("123", msg)
        result = client.portal.call(c.media_service.process_job, {
            "group_id": "123", "message_id": msg, "media_id": mid, "local_path": str(path),
        })
        assert result["status"] == "ready"
        client.portal.call(c.ocr_service.drain)
        return mid

    first = save("1")
    assert status(client, first)["ocr_status"] == "idle"
    cfg = client.patch("/api/config", json={"ocr": {"enabled": True}}).json()["config"]
    assert cfg["ocr"] == {"enabled": True, "include_in_summary": True}
    for msg in ("2", "3"):
        assert status(client, save(msg))["ocr_status"] == "done"
    for key in ("enabled", "save_images"):
        client.patch("/api/config", json={"whitelist_groups": [{**group, key: False}]})
        client.portal.call(c.ocr_service.enqueue_if_enabled, first)
        client.portal.call(c.ocr_service.drain)
        assert status(client, first)["ocr_status"] == "idle"
    assert len(engine.calls) == 1


def test_invalid_media_and_ids(env):
    client, c, engine = env
    audio = ready(c, "a", kind="audio")
    pending, _ = c.db.media.upsert_pending("123", "b")
    for mid in (audio, pending, 99999, ready(c, "c", rel="../escape"), ready(c, "d", rel="missing")):
        res = client.post(f"/api/media/{mid}/ocr")
        assert res.status_code == 400 and "escape" not in res.text
    assert client.get(f"/api/media/ocr-status?ids={audio}").json()["items"] == []
    assert client.get("/api/media/ocr-status?ids=9223372036854775808").status_code == 400
    mid = ready(c)
    path = c.paths.media_dir / "local.png"
    path.write_bytes(b"bad")
    assert client.post(f"/api/media/{mid}/ocr").status_code == 400
    Image.new("RGB", (12001, 1)).save(path)
    assert client.post(f"/api/media/{mid}/ocr").status_code == 400
    assert not engine.calls


def test_missing_dependency(api_env, monkeypatch):
    client, c = api_env

    def missing():
        raise ImportError("secret")

    monkeypatch.setattr(ocr_service, "model_paths", missing)
    mid = ready(c)
    info = client.get("/api/ocr/status").json()
    assert not info["available"] and "requirements-ocr.txt" in info["error"]
    response = client.post(f"/api/media/{mid}/ocr")
    assert response.status_code == 400 and "requirements-ocr.txt" in response.text
    assert "secret" not in response.text
    assert client.get(f"/api/media/files/{mid}").is_success


def test_burst_dedup_and_stale_result(env):
    client, c, engine = env
    client.patch("/api/config", json={
        "whitelist_groups": [{"group_id": "123", "name": "群"}], "ocr": {"enabled": True},
    })
    mids = [ready(c, str(i)) for i in range(100)]
    engine.gate.clear()

    async def burst():
        for mid in mids * 2:
            c.ocr_service.enqueue_if_enabled(mid)

    client.portal.call(burst)
    assert client.get("/api/ocr/status").json()["queue_size"] == len(mids)
    # 旧任务不能把结果写到新哈希上。
    c.db.media.mark_ready(mids[0], sha256="new", rel_path="other.png", mime_type="image/png", file_size=1)
    client.portal.call(engine.gate.set)
    client.portal.call(c.ocr_service.drain)
    assert c.db.media.get_by_id(mids[0])["analyzed_at"] == 0
    assert len(engine.calls) == 2
    assert all(c.db.media.get_by_id(mid)["ocr_text"] == "图片\n文字" for mid in mids[1:])


def test_stop_cancels_active_and_queued(env):
    client, c, engine = env
    engine.gate.clear()
    mids = [ready(c, str(i)) for i in range(2)]
    for mid in mids:
        assert client.post(f"/api/media/{mid}/ocr").is_success
    client.portal.call(c.ocr_service.stop)
    client.portal.call(c.ocr_service.drain)
    assert engine.closed == 1
    assert client.get("/api/ocr/status").json()["queue_size"] == 0
    assert all(status(client, mid)["ocr_status"] == "idle" for mid in mids)
