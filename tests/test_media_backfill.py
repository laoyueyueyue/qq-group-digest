from __future__ import annotations

import asyncio
import io
import logging
import time
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import pytest
from PIL import Image

from app.config import WhitelistGroup
from app.container import AppContainer
from app.services.media_backfill_service import MediaBackfillService
from app.services.media_service import MediaService


def _make_png(width: int = 320, height: int = 240, color=(40, 120, 210)) -> bytes:
    img = Image.new("RGB", (width, height), color=color)
    for x in range(0, min(width, 32), 4):
        img.putpixel((x, x % height), ((color[0] + x * 5) % 256, color[1], color[2]))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_wav(duration_sec: float = 0.5, sample_rate: int = 16000) -> bytes:
    frames = b"\x00\x10" * int(sample_rate * duration_sec)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(frames)
    return buf.getvalue()


def test_massive_batch_enqueue_overflows_to_db_without_dropping_or_marking_failed(
    isolated_container: AppContainer,
):
    """超大批次入队超出内存队列上限时，自动回落 DB pending 接续消费，0 丢失、0 误标 failed。"""

    async def _run():
        cfg = isolated_container.config_manager.config
        cfg.whitelist_groups = [
            WhitelistGroup(group_id="10001", name="大批量补抓群", enabled=True, save_images=True, save_audio=True),
        ]
        isolated_container.config_manager.save(cfg)

        img_bytes = _make_png(200, 160, color=(90, 140, 200))
        downloaded: List[str] = []

        async def fake_download(url: str) -> Optional[bytes]:
            downloaded.append(url)
            await asyncio.sleep(0.001)
            return img_bytes

        ms = MediaService(
            isolated_container.config_manager,
            isolated_container.db,
            isolated_container.paths.media_dir,
            download_fn=fake_download,
            max_concurrency=4,
            queue_maxsize=8,  # 故意设极小内存水位，强制触发溢出回落
            retry_backoff_base=0.0,
        )
        await ms.start()
        try:
            now = int(time.time())
            total_items = 120
            enqueued_total = 0
            for idx in range(total_items):
                mid = f"bulk_{idx}"
                isolated_container.db.save_message(
                    "10001", mid, "u1", "甲", "[图片]", now - idx, msg_type="image"
                )
                cnt = ms.enqueue_event_media_detailed(
                    "10001",
                    mid,
                    {
                        "post_type": "message",
                        "message_type": "group",
                        "group_id": 10001,
                        "message_id": mid,
                        "message": [
                            {"type": "image", "data": {"url": f"https://img.local/{idx}.png", "file": f"f_{idx}.png"}},
                        ],
                    },
                )
                enqueued_total += cnt["total"]

            assert enqueued_total == total_items
            # 入队瞬间已有部分溢出至 DB pending，但绝不会被标记为 failed
            mid_stats = isolated_container.db.media.get_stats()
            assert mid_stats["failed_count"] == 0

            await ms.drain(timeout=15.0)
        finally:
            await ms.stop()

        final_stats = isolated_container.db.media.get_stats()
        assert final_stats["ready_count"] == total_items
        assert final_stats["pending_count"] == 0
        assert final_stats["failed_count"] == 0
        assert len(downloaded) == total_items

    asyncio.run(_run())


def test_http_transient_retry_and_permanent_404_fallback_to_local_and_get_msg(
    isolated_container: AppContainer,
    tmp_path: Path,
    monkeypatch,
    caplog,
):
    """验证瞬断退避重试成功、404 不做无效重试并走本地路径/get_image/get_msg 兜底、以及彻底过期清晰日志。"""

    async def _run():
        cfg = isolated_container.config_manager.config
        cfg.whitelist_groups = [
            WhitelistGroup(group_id="10001", name="重试测试群", enabled=True, save_images=True),
        ]
        isolated_container.config_manager.save(cfg)

        img_ok = _make_png(220, 180, color=(30, 180, 110))
        img_local = _make_png(240, 160, color=(180, 90, 40))
        img_fresh = _make_png(260, 160, color=(110, 60, 210))

        local_file = tmp_path / "cached_napcat.png"
        local_file.write_bytes(img_local)

        url_attempts: Dict[str, int] = {}

        class _FakeResp:
            def __init__(self, status_code: int, body: bytes = b""):
                self.status_code = status_code
                self._body = body
                self.headers = {"content-length": str(len(body))} if body else {}

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def aiter_bytes(self, chunk_size: int = 65536):
                if self._body:
                    yield self._body

        class _FakeClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def stream(self, method: str, url: str):
                url_attempts[url] = url_attempts.get(url, 0) + 1
                n = url_attempts[url]
                if url == "https://cdn.example/flaky.png":
                    if n == 1:
                        raise httpx.ReadTimeout("timeout")
                    if n == 2:
                        return _FakeResp(503)
                    return _FakeResp(200, img_ok)
                if url in ("https://cdn.example/expired.png", "https://cdn.example/dead.png"):
                    return _FakeResp(404)
                if url == "https://cdn.example/fresh_from_get_msg.png":
                    return _FakeResp(200, img_fresh)
                return _FakeResp(404)

        monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

        get_msg_calls: List[str] = []

        async def fake_resolve_msg(mid: str) -> Optional[Dict[str, Any]]:
            get_msg_calls.append(mid)
            if mid == "m_expired_fallback":
                return {
                    "message_id": mid,
                    "message": [
                        {"type": "image", "data": {"url": "https://cdn.example/fresh_from_get_msg.png"}},
                    ],
                }
            return None

        ms = MediaService(
            isolated_container.config_manager,
            isolated_container.db,
            isolated_container.paths.media_dir,
            resolve_onebot_msg=fake_resolve_msg,
            download_max_retries=2,
            retry_backoff_base=0.0,
        )

        # 1) 瞬断 2 次后第 3 次成功
        id_flaky, _ = isolated_container.db.media.upsert_pending(
            "10001", "m_flaky", 0, source_url="https://cdn.example/flaky.png"
        )
        res_flaky = await ms.process_job(
            {
                "media_id": id_flaky,
                "media_type": "image",
                "group_id": "10001",
                "message_id": "m_flaky",
                "media_index": 0,
                "source_url": "https://cdn.example/flaky.png",
                "file_key": "",
            }
        )
        assert res_flaky["status"] == "ready"
        assert url_attempts["https://cdn.example/flaky.png"] == 3

        # 2) file 本身是本机有效路径，即使 source_url 缺失也能直接读取落盘
        id_local, _ = isolated_container.db.media.upsert_pending("10001", "m_local", 0)
        res_local = await ms.process_job(
            {
                "media_id": id_local,
                "media_type": "image",
                "group_id": "10001",
                "message_id": "m_local",
                "media_index": 0,
                "source_url": "",
                "file_key": str(local_file),
            }
        )
        assert res_local["status"] == "ready"

        # 3) 404 永久过期不浪费重试（只发 1 次 HTTP），立即走只读 get_msg 兜底拿到新鲜链接
        id_exp, _ = isolated_container.db.media.upsert_pending(
            "10001", "m_expired_fallback", 0, source_url="https://cdn.example/expired.png"
        )
        res_exp = await ms.process_job(
            {
                "media_id": id_exp,
                "media_type": "image",
                "group_id": "10001",
                "message_id": "m_expired_fallback",
                "media_index": 0,
                "source_url": "https://cdn.example/expired.png",
                "file_key": "stale_key.png",
            }
        )
        assert res_exp["status"] == "ready"
        assert url_attempts["https://cdn.example/expired.png"] == 1
        assert "m_expired_fallback" in get_msg_calls

        # 4) 彻底过期（HTTP 404 + get_msg 无结果）-> 标 failed 且有清晰排障日志
        id_dead, _ = isolated_container.db.media.upsert_pending(
            "10001", "m_dead", 0, source_url="https://cdn.example/dead.png"
        )
        with caplog.at_level(logging.WARNING, logger="qq_digest.media"):
            res_dead = await ms.process_job(
                {
                    "media_id": id_dead,
                    "media_type": "image",
                    "group_id": "10001",
                    "message_id": "m_dead",
                    "media_index": 0,
                    "source_url": "https://cdn.example/dead.png",
                    "file_key": "",
                }
            )
        assert res_dead["status"] == "failed"
        assert "404" in res_dead["reason"]
        assert url_attempts["https://cdn.example/dead.png"] == 1
        assert any("m_dead" in rec.message and "http_404_expired" in rec.message for rec in caplog.records)

    asyncio.run(_run())


def test_history_puller_counts_enqueued_media_and_normalizes_history_events(
    isolated_container: AppContainer,
    monkeypatch,
):
    """验证离线补抓能正确识别历史分页里的非表情图与语音，并在完成摘要中告知后台下载数。"""

    async def _run():
        cfg = isolated_container.config_manager.config
        cfg.whitelist_groups = [
            WhitelistGroup(group_id="10001", name="历史媒体群", enabled=True, save_images=True, save_audio=True),
        ]
        cfg.onebot.pull_page_delay_sec = 0.5
        isolated_container.config_manager.save(cfg)

        img_bytes = _make_png(240, 180)
        wav_bytes = _make_wav(0.6)

        async def fake_download(url: str) -> Optional[bytes]:
            if url.endswith(".png"):
                return img_bytes
            if url.endswith(".wav"):
                return wav_bytes
            return None

        isolated_container.media_service._download_fn = fake_download
        await isolated_container.media_service.start()

        now = int(time.time())
        hub = isolated_container.onebot_hub
        hub.transport._forward_ws = object()  # 模拟在线连接

        async def fake_call_action(action: str, params: Dict[str, Any], timeout: float = 15.0):
            if action == "get_group_msg_history":
                if params.get("message_seq") is not None:
                    return {"status": "ok", "data": {"messages": []}}
                return {
                    "status": "ok",
                    "data": {
                        "messages": [
                            {
                                # 模拟部分协议端 post_type 为空字符串的历史消息
                                "post_type": "",
                                "message_type": "",
                                "group_id": 10001,
                                "message_id": 5001,
                                "message_seq": 5001,
                                "user_id": 2001,
                                "time": now - 60,
                                "sender": {"nickname": "甲"},
                                "message": [
                                    {"type": "image", "data": {"url": "https://img/hist1.png", "subType": 0}},
                                    {"type": "image", "data": {"url": "https://img/sticker.gif", "subType": 1}},
                                ],
                            },
                            {
                                "group_id": 10001,
                                "message_id": 5002,
                                "message_seq": 5002,
                                "user_id": 2002,
                                "time": now - 30,
                                "sender": {"nickname": "乙"},
                                "message": [
                                    {"type": "record", "data": {"url": "https://img/voice1.wav", "file": "v1.wav"}},
                                ],
                            },
                        ]
                    },
                }
            return {"status": "failed"}

        monkeypatch.setattr(hub, "call_action", fake_call_action)
        try:
            res = await hub.pull_group_history("10001", scan_gaps=False)
            assert res["ok"] is True
            assert res["inserted"] == 2
            assert res["media_enqueued"] == 2
            assert res["media_images"] == 1
            assert res["media_audio"] == 1
            assert "后台正在下载 2 项媒体（1 张图片 / 1 条语音）" in res["message"]

            await isolated_container.media_service.drain(timeout=5.0)
        finally:
            await isolated_container.media_service.stop()

        assert len(isolated_container.db.media.list_by_message("10001", "5001", ready_only=True)) == 1
        assert len(isolated_container.db.media.list_by_message("10001", "5002", ready_only=True)) == 1

    asyncio.run(_run())


def test_media_backfill_pagination_get_msg_fallback_switches_asr_and_cancel(
    isolated_container: AppContainer,
    monkeypatch,
):
    """
    全链路验证近期缺失媒体补拉：
    - 精准找出库里已有文本但缺 message_media 的老消息、pending 项、failed 项；
    - 优先历史分页批量匹配，少数未命中再节流走 get_msg 兜底；
    - 尊重 retry_failed 与按群 save_images/save_audio 开关；
    - 补回语音自动衔接 ASR 回调；
    - 支持中途安全取消。
    """

    async def _run():
        cfg = isolated_container.config_manager.config
        cfg.whitelist_groups = [
            WhitelistGroup(group_id="10001", name="全开媒体群", enabled=True, save_images=True, save_audio=True),
            WhitelistGroup(group_id="10002", name="仅图禁语音群", enabled=True, save_images=True, save_audio=False),
        ]
        isolated_container.config_manager.save(cfg)

        img_a = _make_png(300, 200, color=(20, 100, 200))
        img_b = _make_png(300, 200, color=(120, 80, 180))
        img_c = _make_png(300, 200, color=(40, 180, 80))
        wav_a = _make_wav(0.8)

        asr_triggered: List[int] = []
        isolated_container.media_service.set_audio_ready_callback(lambda mid: asr_triggered.append(mid))

        async def fake_download(url: str) -> Optional[bytes]:
            mapping = {
                "https://fresh/old_img.png": img_a,
                "https://fresh/failed_img.png": img_b,
                "https://fresh/pending_img.png": img_c,
                "https://fresh/get_msg_img.png": img_a,
                "https://fresh/old_voice.wav": wav_a,
                "https://fresh/g2_img.png": img_b,
                "https://fresh/g2_voice.wav": wav_a,
            }
            return mapping.get(url)

        isolated_container.media_service._download_fn = fake_download
        isolated_container.media_service.retry_backoff_base = 0.0

        now = int(time.time())
        db = isolated_container.db

        # 群 10001 预置老消息：
        # 1) 上线前老图片消息（无 message_media 记录）
        db.save_message("10001", "101", "u1", "甲", "分享一张老截图 [图片]", now - 100, msg_type="text")
        # 2) 上线前老语音消息（无 message_media 记录）
        db.save_message("10001", "102", "u2", "乙", "[语音]", now - 200, msg_type="audio")
        # 3) 曾下载失败的图片
        db.save_message("10001", "103", "u1", "甲", "[图片]", now - 300, msg_type="image")
        id_failed, _ = db.media.upsert_pending("10001", "103", 0, source_url="https://stale/103.png")
        db.media.mark_failed(id_failed)
        # 4) 停留在 pending 的图片
        db.save_message("10001", "104", "u1", "甲", "[图片]", now - 400, msg_type="image")
        db.media.upsert_pending("10001", "104", 0, source_url="https://stale/104.png")
        # 5) 已经 ready 的图片（不应重复拉取）
        db.save_message("10001", "105", "u1", "甲", "[图片]", now - 500, msg_type="image")
        db.media.create_ready(
            group_id="10001", message_id="105", sha256="a" * 64, rel_path="aa/aa/" + "a" * 64 + ".webp",
            mime_type="image/webp", file_size=50,
        )
        # 6) 历史分页漏掉但 get_msg 能兜底查到的老图
        db.save_message("10001", "106", "u1", "甲", "[图片]", now - 600, msg_type="image")
        # 7) 链接与消息均已彻底过期的老图
        db.save_message("10001", "107", "u1", "甲", "[图片]", now - 700, msg_type="image")
        # 8) 超出 24h 时间窗的远古消息（不应被纳入）
        db.save_message("10001", "108", "u1", "甲", "[图片]", now - 90 * 3600, msg_type="image")

        # 校验 retry_failed=False 时，103 (failed) 被排除、105 (ready) 被排除、108 (超窗) 被排除
        targets_no_retry = db.media.find_backfill_targets(
            "10001", since_ts=now - 24 * 3600, include_images=True, include_audio=True, include_failed=False
        )
        ids_no_retry = {r["message_id"] for r in targets_no_retry}
        assert ids_no_retry == {"101", "102", "104", "106", "107"}

        # 校验 retry_failed=True 时包含 103
        targets_with_retry = db.media.find_backfill_targets(
            "10001", since_ts=now - 24 * 3600, include_images=True, include_audio=True, include_failed=True
        )
        ids_with_retry = {r["message_id"] for r in targets_with_retry}
        assert ids_with_retry == {"101", "102", "103", "104", "106", "107"}

        hub = isolated_container.onebot_hub
        hub.transport._forward_ws = object()
        action_log: List[tuple[str, Dict[str, Any]]] = []

        async def fake_call_action(action: str, params: Dict[str, Any], timeout: float = 15.0):
            action_log.append((action, dict(params)))
            if action == "get_group_msg_history":
                gid = str(params.get("group_id"))
                if gid == "10001":
                    if params.get("message_seq") is not None:
                        return {"status": "ok", "data": {"messages": []}}
                    return {
                        "status": "ok",
                        "data": {
                            "messages": [
                                {
                                    "message_id": 101, "message_seq": 101, "time": now - 100, "user_id": 1,
                                    "message": [{"type": "image", "data": {"url": "https://fresh/old_img.png"}}],
                                },
                                {
                                    "message_id": 102, "message_seq": 102, "time": now - 200, "user_id": 2,
                                    "message": [{"type": "record", "data": {"url": "https://fresh/old_voice.wav"}}],
                                },
                                {
                                    "message_id": 103, "message_seq": 103, "time": now - 300, "user_id": 1,
                                    "message": [{"type": "image", "data": {"url": "https://fresh/failed_img.png"}}],
                                },
                                {
                                    "message_id": 104, "message_seq": 104, "time": now - 400, "user_id": 1,
                                    "message": [{"type": "image", "data": {"url": "https://fresh/pending_img.png"}}],
                                },
                            ]
                        },
                    }
                if gid == "10002":
                    if params.get("message_seq") is not None:
                        return {"status": "ok", "data": {"messages": []}}
                    return {
                        "status": "ok",
                        "data": {
                            "messages": [
                                {
                                    "message_id": 201, "message_seq": 201, "time": now - 100, "user_id": 1,
                                    "message": [
                                        {"type": "image", "data": {"url": "https://fresh/g2_img.png"}},
                                        {"type": "record", "data": {"url": "https://fresh/g2_voice.wav"}},
                                    ],
                                }
                            ]
                        },
                    }
            if action == "get_msg":
                mid = str(params.get("message_id"))
                if mid == "106":
                    return {
                        "status": "ok",
                        "data": {
                            "message_id": 106,
                            "message": [{"type": "image", "data": {"url": "https://fresh/get_msg_img.png"}}],
                        },
                    }
                if mid == "107":
                    return {"status": "failed", "wording": "message expired"}
            return {"status": "failed"}

        monkeypatch.setattr(hub, "call_action", fake_call_action)

        backfill = MediaBackfillService(
            isolated_container.config_manager,
            db,
            hub,
            isolated_container.media_service,
            isolated_container.task_manager,
            page_delay_sec=0.0,
            get_msg_delay_sec=0.0,
        )

        # 执行群 10001 补拉
        res1 = await backfill.run_backfill(group_id="10001", hours=24, retry_failed=True)
        assert res1["ok"] is True
        assert res1["target_messages"] == 6
        assert res1["matched_messages"] == 5  # 101, 102, 103, 104 (分页) + 106 (get_msg)
        assert res1["recovered_images"] == 4  # 101, 103, 104, 106
        assert res1["recovered_audio"] == 1   # 102
        assert res1["expired_or_failed"] == 1  # 107
        assert res1["get_msg_calls"] == 2      # 仅对分页未命中的 106/107 调 get_msg，而非全量 6 条！
        assert len(asr_triggered) == 1         # 补回语音自动衔接 ASR

        # 验证群 10002（仅开图、禁语音）严格尊重群开关
        db.save_message("10002", "201", "u1", "甲", "[图片][语音]", now - 100, msg_type="image")
        res2 = await backfill.run_backfill(group_id="10002", hours=24, retry_failed=True)
        assert res2["ok"] is True
        assert res2["recovered_images"] == 1
        assert res2["recovered_audio"] == 0
        m201 = db.media.list_by_message("10002", "201", ready_only=True)
        assert len(m201) == 1 and m201[0]["media_type"] == "image"

        # 验证中途取消安全停止且已补回媒体保留
        db.save_message("10001", "301", "u1", "甲", "[图片]", now - 50, msg_type="image")
        db.save_message("10001", "302", "u1", "甲", "[图片]", now - 60, msg_type="image")
        task_id = backfill.create_backfill_task("10001", "全开媒体群", hours=24, retry_failed=True)

        async def fake_cancel_action(action: str, params: Dict[str, Any], timeout: float = 15.0):
            if action == "get_group_msg_history":
                return {"status": "ok", "data": {"messages": []}}
            if action == "get_msg":
                mid = str(params.get("message_id"))
                if mid == "301":
                    # 处理完第 1 条后模拟用户点击停止
                    backfill.cancel_backfill_task(task_id)
                    return {
                        "status": "ok",
                        "data": {
                            "message_id": 301,
                            "message": [{"type": "image", "data": {"url": "https://fresh/old_img.png"}}],
                        },
                    }
                return {
                    "status": "ok",
                    "data": {
                        "message_id": 302,
                        "message": [{"type": "image", "data": {"url": "https://fresh/failed_img.png"}}],
                    },
                }
            return {"status": "failed"}

        monkeypatch.setattr(hub, "call_action", fake_cancel_action)
        res_cancel = await backfill.run_backfill(group_id="10001", hours=24, retry_failed=True, task_id=task_id)
        assert res_cancel["cancelled"] is True
        assert res_cancel["recovered_images"] == 1
        assert isolated_container.task_manager.get_task(task_id)["status"] == "cancelled"
        assert len(db.media.list_by_message("10001", "301", ready_only=True)) == 1
        assert len(db.media.list_by_message("10001", "302", ready_only=True)) == 0

    asyncio.run(_run())


def test_media_status_backfill_api_dashboard_and_health_ready_pending_failed(api_env, monkeypatch):
    """验证 /api/media/status、/api/media/backfill、/api/dashboard 与 /api/monitor/health 的完整契约。"""
    client, container = api_env
    cfg = container.config_manager.config
    cfg.whitelist_groups = [
        WhitelistGroup(group_id="10001", name="接口验证群", enabled=True, save_images=True, save_audio=True),
    ]
    container.config_manager.save(cfg)

    now = int(time.time())
    container.db.save_message("10001", "m_ready", "u1", "甲", "[图片]", now - 30, msg_type="image")
    container.db.save_message("10001", "m_pend", "u1", "甲", "[图片]", now - 20, msg_type="image")
    container.db.save_message("10001", "m_fail", "u1", "甲", "[图片]", now - 10, msg_type="image")

    container.db.media.create_ready(
        group_id="10001", message_id="m_ready", sha256="c" * 64, rel_path="cc/cc/" + "c" * 64 + ".webp",
        mime_type="image/webp", file_size=256, width=100, height=100,
    )
    container.db.media.upsert_pending("10001", "m_pend", 0, source_url="https://img/pend.png")
    fail_id, _ = container.db.media.upsert_pending("10001", "m_fail", 0, source_url="https://img/fail.png")
    container.db.media.mark_failed(fail_id)

    # 1) /api/media/status 准确返回 ready / pending / failed
    st = client.get("/api/media/status")
    assert st.status_code == 200
    st_json = st.json()
    assert st_json["ready_count"] == 1
    assert st_json["pending_count"] == 1
    assert st_json["failed_count"] == 1

    # 2) /api/dashboard 包含 media_queue
    dash = client.get("/api/dashboard")
    assert dash.status_code == 200
    assert "media_queue" in dash.json()
    assert dash.json()["media_queue"]["ready_count"] == 1

    # 3) /api/monitor/health 包含 ready / pending / failed 明细
    health = client.get("/api/monitor/health")
    assert health.status_code == 200
    h_json = health.json()
    assert h_json["media"]["ready_count"] == 1
    assert h_json["media"]["pending_count"] == 1
    assert h_json["media"]["failed_count"] == 1
    media_chk = next(c for c in h_json["checks"] if c["key"] == "media")
    assert media_chk["metrics"]["ready_count"] == 1
    assert media_chk["metrics"]["pending_count"] == 1
    assert media_chk["metrics"]["failed_count"] == 1
    assert "就绪(ready) 1" in media_chk["detail"]
    assert "队列待处理(pending) 1" in media_chk["detail"]
    assert "失败(failed) 1" in media_chk["detail"]

    # 4) 未连接 OneBot 时触发 /api/media/backfill 返回友好提示
    r_offline = client.post("/api/media/backfill", json={"group_id": "10001", "hours": 72, "retry_failed": True})
    assert r_offline.status_code == 200
    assert r_offline.json()["ok"] is False
    assert "未连接" in r_offline.json()["message"]

    # 5) 模拟在线后异步触发补拉，验证任务查询与通用取消接口
    container.onebot_hub.transport._forward_ws = object()
    img_raw = _make_png(200, 150)

    async def fake_download(url: str) -> Optional[bytes]:
        return img_raw

    async def fake_call_action(action: str, params: Dict[str, Any], timeout: float = 15.0):
        if action == "get_group_msg_history":
            if params.get("message_seq") is not None:
                return {"status": "ok", "data": {"messages": []}}
            return {
                "status": "ok",
                "data": {
                    "messages": [
                        {
                            "message_id": "m_pend", "message_seq": 10, "time": now - 20, "user_id": 1,
                            "message": [{"type": "image", "data": {"url": "https://img/ok_pend.png"}}],
                        },
                        {
                            "message_id": "m_fail", "message_seq": 11, "time": now - 10, "user_id": 1,
                            "message": [{"type": "image", "data": {"url": "https://img/ok_fail.png"}}],
                        },
                    ]
                },
            }
        return {"status": "failed"}

    container.media_service._download_fn = fake_download
    container.media_backfill_service._page_delay_sec = 0.0
    container.media_backfill_service.get_msg_delay_sec = 0.0
    monkeypatch.setattr(container.onebot_hub, "call_action", fake_call_action)

    r_start = client.post(
        "/api/media/backfill",
        json={"group_id": "10001", "hours": 24, "retry_failed": True, "async_mode": True},
    )
    assert r_start.status_code == 200
    start_data = r_start.json()
    assert start_data["ok"] is True
    task_id = start_data["task_id"]

    r_task = client.get(f"/api/media/backfill-tasks/{task_id}")
    assert r_task.status_code == 200
    t_json = r_task.json()
    assert t_json["status"] == "done"
    assert t_json["recovered_images"] == 2

    # 验证通用 /api/tasks/{task_id}/cancel 路由支持 media_backfill 类型
    r_cancel = client.post(f"/api/tasks/{task_id}/cancel")
    assert r_cancel.status_code == 200
    assert r_cancel.json()["ok"] is True
