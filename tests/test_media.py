from __future__ import annotations

import asyncio
import hashlib
import io
import json
import sqlite3
import time
from pathlib import Path
from typing import Dict, List, Optional

import pytest
from PIL import Image

from app import maintenance
from app.cleaner import is_pure_noise
from app.config import WhitelistGroup
from app.container import AppContainer
from app.database import Database
from app.parsers.onebot_parser import extract_onebot_image_candidates, parse_onebot_group_event
from app.services import media_service as media_mod
from app.services.media_service import MAX_IMAGE_DOWNLOAD_BYTES, MediaService, process_image_bytes
from app.storage.migrations import LATEST_SCHEMA_VERSION, MIGRATIONS


def _make_png(width: int, height: int, color=(64, 128, 220)) -> bytes:
    img = Image.new("RGB", (width, height), color=color)
    # 画一点简单纹理，确保不同参数生成不同内容哈希
    for x in range(0, min(width, 64), 4):
        for y in range(0, min(height, 64), 4):
            img.putpixel((x, y), ((x * 3) % 256, (y * 5) % 256, color[2]))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_animated_gif(width: int, height: int) -> bytes:
    f1 = Image.new("RGB", (width, height), color=(255, 100, 100))
    f2 = Image.new("RGB", (width, height), color=(100, 100, 255))
    buf = io.BytesIO()
    f1.save(buf, format="GIF", save_all=True, append_images=[f2], duration=100, loop=0)
    return buf.getvalue()


def _build_v9_db(db_path: Path) -> None:
    """构造真实运行至 Schema v9 的旧数据库，用于验证 v9 -> v10 无损迁移。"""
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        for ver, fn in MIGRATIONS:
            if ver <= 9:
                fn(conn)
                conn.execute(f"PRAGMA user_version = {ver}")
        now = int(time.time())
        conn.execute(
            """
            INSERT INTO messages (group_id, message_id, sender_id, sender_name, content, msg_type, timestamp, source, created_at)
            VALUES ('10001', 'm_old_1', '1001', '张三', '旧消息保留验证', 'text', ?, 'onebot', ?)
            """,
            (now, now),
        )
        conn.commit()
    finally:
        conn.close()


def test_schema_v9_to_v10_migration_and_media_crud(tmp_path: Path):
    db_path = tmp_path / "data" / "qq_digest.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    _build_v9_db(db_path)

    db = Database(db_path=db_path, media_dir=tmp_path / "data" / "media")
    try:
        assert db.get_schema_version() == LATEST_SCHEMA_VERSION == 10
        assert db.get_message_by_id("10001", "m_old_1")["content"] == "旧消息保留验证"

        with db.conn_mgr.read() as conn:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(message_media)").fetchall()}
            expected_cols = {
                "id", "group_id", "message_id", "media_index", "media_type",
                "sha256", "rel_path", "mime_type", "file_size", "width", "height",
                "duration_sec", "original_name", "source_url", "status", "keep_forever",
                "created_at", "ocr_text", "vlm_caption", "transcript_text",
                "analysis_model", "analyzed_at",
            }
            assert expected_cols.issubset(cols)
            indexes = {
                row[1] for row in conn.execute("PRAGMA index_list(message_media)").fetchall()
            }
            assert "idx_message_media_group_msg" in indexes
            assert "idx_message_media_sha256" in indexes
            assert "idx_message_media_keep" in indexes
            assert "idx_message_media_type" in indexes

        # CRUD 验证
        mid, status = db.media.upsert_pending(
            "10001", "m_old_1", 0, original_name="chart.png", source_url="https://example.com/chart.png"
        )
        assert status == "pending"
        assert db.media.list_by_message("10001", "m_old_1", ready_only=True) == []
        assert len(db.media.list_by_message("10001", "m_old_1", ready_only=False)) == 1

        assert db.media.mark_ready(
            mid,
            sha256="a" * 64,
            rel_path="aa/aa/" + "a" * 64 + ".webp",
            mime_type="image/webp",
            file_size=1234,
            width=800,
            height=600,
        )
        row = db.media.get_by_id(mid)
        assert row is not None
        assert row["status"] == "ready"
        assert row["width"] == 800
        assert row["height"] == 600
        assert row["ocr_text"] == ""
        assert row["transcript_text"] == ""

        # 重复 upsert 不会覆盖 ready 状态
        mid2, status2 = db.media.upsert_pending("10001", "m_old_1", 0, source_url="https://example.com/other.png")
        assert mid2 == mid
        assert status2 == "ready"

        assert db.media.set_keep_forever(mid, True)
        assert db.media.get_by_id(mid)["keep_forever"] == 1
        assert db.media.delete_record(mid)
        assert db.media.get_by_id(mid) is None
    finally:
        db.close()


def test_sticker_skip_and_normal_image_extraction():
    event = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 10001,
        "message_id": 9001,
        "user_id": 1001,
        "time": int(time.time()),
        "sender": {"nickname": "测试群友"},
        "message": [
            {"type": "text", "data": {"text": "看下这张图表 "}},
            {"type": "image", "data": {"subType": 1, "url": "https://img/sticker1.gif", "summary": "[动画表情]"}},
            {"type": "image", "data": {"sub_type": "0", "url": "https://img/sticker2.png", "summary": "自定义表情包"}},
            {"type": "image", "data": {"emoji_id": "123", "url": "https://img/market.png"}},
            {"type": "mface", "data": {"summary": "[捂脸]", "url": "https://img/mface.png"}},
            {"type": "bface", "data": {"summary": "[大表情]"}},
            {"type": "marketface", "data": {"summary": "[商城表情]"}},
            {"type": "face", "data": {"id": "14"}},
            {"type": "image", "data": {"subType": 0, "url": "https://img/real1.png", "file": "abc.png"}},
            {"type": "image", "data": {"url": "https://img/real2.jpg", "filename": "screenshot.jpg"}},
        ],
    }

    parsed = parse_onebot_group_event(event)
    assert parsed is not None
    assert "[图片]" in parsed["content"]
    assert "[表情]" in parsed["content"]

    cands = extract_onebot_image_candidates(event)
    assert len(cands) == 2
    assert [c["source_url"] for c in cands] == ["https://img/real1.png", "https://img/real2.jpg"]
    assert [c["media_index"] for c in cands] == [0, 1]


def test_webp_compression_resize_and_pillow_fallback(monkeypatch):
    # 1) 普通大图（2400x1800）压缩为 WebP 且长边 <= 1600
    large_png = _make_png(2400, 1800, color=(30, 100, 180))
    res = process_image_bytes(large_png, use_pillow=True)
    assert res is not None and res["action"] == "store"
    assert res["mime_type"] == "image/webp"
    assert res["ext"] == ".webp"
    assert res["width"] == 1600 and res["height"] == 1200
    assert res["compressed"] is True

    # 2) 长截图（1800x5400, 宽高比 1:3）保持宽 <= 1200 以确保文字清晰
    long_png = _make_png(1800, 5400, color=(20, 20, 40))
    res_long = process_image_bytes(long_png, use_pillow=True)
    assert res_long is not None and res_long["action"] == "store"
    assert res_long["mime_type"] == "image/webp"
    assert res_long["width"] == 1200 and res_long["height"] == 3600

    # 3) 小尺寸动图表情（200x200 2帧 GIF）自动跳过
    small_gif = _make_animated_gif(200, 200)
    res_sticker = process_image_bytes(small_gif, use_pillow=True)
    assert res_sticker == {"action": "skip_sticker"}

    # 4) 大尺寸动图（640x480 2帧 GIF）安全保留原 GIF 格式不破坏动画
    big_gif = _make_animated_gif(640, 480)
    res_big_gif = process_image_bytes(big_gif, use_pillow=True)
    assert res_big_gif is not None and res_big_gif["action"] == "store"
    assert res_big_gif["mime_type"] == "image/gif"
    assert res_big_gif["ext"] == ".gif"
    assert res_big_gif["compressed"] is False

    # 5) 缺少 Pillow 时优雅降级原格式保存不报错，并尽量解析宽高
    monkeypatch.setattr(media_mod, "HAS_PILLOW", False)
    res_fallback = process_image_bytes(large_png)
    assert res_fallback is not None and res_fallback["action"] == "store"
    assert res_fallback["mime_type"] == "image/png"
    assert res_fallback["ext"] == ".png"
    assert res_fallback["data"] == large_png
    assert res_fallback["width"] == 2400 and res_fallback["height"] == 1800
    assert res_fallback["compressed"] is False

    # 6) 无 Pillow 时小尺寸动图 GIF 也能被跳过
    assert process_image_bytes(small_gif) == {"action": "skip_sticker"}


def test_async_collection_dedup_group_switch_and_fallback(isolated_container: AppContainer):
    async def _run():
        cfg = isolated_container.config_manager.config
        cfg.whitelist_groups = [
            WhitelistGroup(group_id="10001", name="开启图片群", enabled=True, save_images=True),
            WhitelistGroup(group_id="10002", name="跨群去重群", enabled=True, save_images=True),
            WhitelistGroup(group_id="10003", name="关闭图片群", enabled=True, save_images=False),
        ]
        isolated_container.config_manager.save(cfg)

        img_bytes = _make_png(1000, 800, color=(80, 150, 200))
        small_sticker_gif = _make_animated_gif(180, 180)
        requested_urls: List[str] = []

        async def fake_download(url: str) -> Optional[bytes]:
            requested_urls.append(url)
            if url == "https://img/chart.png":
                return img_bytes
            if url == "https://img/resolved.png":
                return img_bytes
            if url == "https://img/small_anim.gif":
                return small_sticker_gif
            if url == "https://img/too_big.png":
                return b"\x89PNG\r\n\x1a\n" + b"0" * (MAX_IMAGE_DOWNLOAD_BYTES + 10)
            if url == "https://img/broken.png":
                return None
            return None

        resolved_keys: List[str] = []

        async def fake_resolve_image(file_key: str):
            resolved_keys.append(file_key)
            if file_key == "file_need_lookup.png":
                return {"url": "https://img/resolved.png"}
            return None

        ms = isolated_container.media_service
        ms._download_fn = fake_download
        ms.set_onebot_image_resolver(fake_resolve_image)
        await ms.start()
        try:
            now = int(time.time())
            # 群 10001 收到正经图 + 小动图表情 + 失败图
            await isolated_container.onebot_hub.handle_event({
                "post_type": "message",
                "message_type": "group",
                "group_id": 10001,
                "message_id": 101,
                "user_id": 2001,
                "time": now,
                "sender": {"nickname": "甲"},
                "message": [
                    {"type": "image", "data": {"url": "https://img/chart.png", "filename": "chart.png"}},
                    {"type": "image", "data": {"url": "https://img/small_anim.gif"}},
                    {"type": "image", "data": {"url": "https://img/broken.png"}},
                    {"type": "image", "data": {"url": "https://img/too_big.png"}},
                ],
            })
            # 群 10002 跨群转发同一张图（仅给 file key，验证只读 get_image 兜底 + SHA-256 去重）
            await isolated_container.onebot_hub.handle_event({
                "post_type": "message",
                "message_type": "group",
                "group_id": 10002,
                "message_id": 202,
                "user_id": 2002,
                "time": now + 1,
                "sender": {"nickname": "乙"},
                "message": [
                    {"type": "image", "data": {"file": "file_need_lookup.png"}},
                ],
            })
            # 群 10003 关闭 save_images：消息照常入库，但绝不下载图片
            await isolated_container.onebot_hub.handle_event({
                "post_type": "message",
                "message_type": "group",
                "group_id": 10003,
                "message_id": 303,
                "user_id": 2003,
                "time": now + 2,
                "sender": {"nickname": "丙"},
                "message": [
                    {"type": "image", "data": {"url": "https://img/should_not_download.png"}},
                ],
            })

            await ms.drain(timeout=5.0)
        finally:
            await ms.stop()

        # 验证关闭开关的群未触发下载，但消息正常入库
        assert "https://img/should_not_download.png" not in requested_urls
        assert isolated_container.db.get_message_by_id("10003", "303") is not None
        assert isolated_container.db.media.list_by_message("10003", "303", ready_only=False) == []

        # 验证 get_image 兜底触发
        assert resolved_keys == ["file_need_lookup.png"]

        # 验证群 10001：1 张 ready、小动图已跳过删除、失败与超大记录为 failed（且原消息完好）
        m1_all = isolated_container.db.media.list_by_message("10001", "101", ready_only=False)
        assert len(m1_all) == 3  # 小动图记录被撤销删除
        assert [r["status"] for r in m1_all] == ["ready", "failed", "failed"]
        assert isolated_container.db.get_message_by_id("10001", "101") is not None

        # 验证跨群 SHA-256 去重：两条 DB 记录指向同一份物理文件
        m1_ready = isolated_container.db.media.list_by_message("10001", "101", ready_only=True)
        m2_ready = isolated_container.db.media.list_by_message("10002", "202", ready_only=True)
        assert len(m1_ready) == 1 and len(m2_ready) == 1
        assert m1_ready[0]["sha256"] == m2_ready[0]["sha256"]
        assert m1_ready[0]["rel_path"] == m2_ready[0]["rel_path"]
        assert m1_ready[0]["mime_type"] == "image/webp"

        disk_files = [p for p in isolated_container.paths.media_dir.rglob("*") if p.is_file()]
        assert len(disk_files) == 1

    asyncio.run(_run())


def test_retention_cleanup_favorite_immunity_and_shared_sha256(api_env):
    client, container = api_env
    cfg = container.config_manager.config
    cfg.whitelist_groups = [WhitelistGroup(group_id="g1", name="测试群", enabled=True, save_images=True)]
    container.config_manager.save(cfg)

    now = int(time.time())
    old_ts = now - 20 * 86400
    fresh_ts = now - 60

    # 准备 4 份图片字节（A: 过期未收藏; B: 过期但消息已收藏; C: 过期+未过期共享 SHA-256; D: 过期但单独收藏图片）
    def _write_blob(raw: bytes, ext: str = ".webp"):
        digest = hashlib.sha256(raw).hexdigest()
        rel = f"{digest[:2]}/{digest[2:4]}/{digest}{ext}"
        full = container.paths.media_dir / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(raw)
        return digest, rel, full

    sha_a, rel_a, path_a = _write_blob(_make_png(400, 300, color=(10, 20, 30)))
    sha_b, rel_b, path_b = _write_blob(_make_png(400, 300, color=(40, 50, 60)))
    sha_c, rel_c, path_c = _write_blob(_make_png(400, 300, color=(70, 80, 90)))
    sha_d, rel_d, path_d = _write_blob(_make_png(400, 300, color=(100, 110, 120)))

    container.db.save_message("g1", "m_expired_plain", "u1", "甲", "[图片]", old_ts, msg_type="image")
    container.db.save_message("g1", "m_expired_fav", "u1", "甲", "重要数据图表 [图片]", old_ts, msg_type="text")
    container.db.save_message("g1", "m_expired_shared", "u1", "甲", "[图片]", old_ts, msg_type="image")
    container.db.save_message("g1", "m_fresh_shared", "u2", "乙", "[图片]", fresh_ts, msg_type="image")
    container.db.save_message("g1", "m_expired_solo_img", "u2", "乙", "[图片]", old_ts, msg_type="image")

    id_a = container.db.media.create_ready(
        group_id="g1", message_id="m_expired_plain", sha256=sha_a, rel_path=rel_a, mime_type="image/webp", file_size=100, width=400, height=300
    )
    id_b = container.db.media.create_ready(
        group_id="g1", message_id="m_expired_fav", sha256=sha_b, rel_path=rel_b, mime_type="image/webp", file_size=100, width=400, height=300
    )
    id_c1 = container.db.media.create_ready(
        group_id="g1", message_id="m_expired_shared", sha256=sha_c, rel_path=rel_c, mime_type="image/webp", file_size=100, width=400, height=300
    )
    id_c2 = container.db.media.create_ready(
        group_id="g1", message_id="m_fresh_shared", sha256=sha_c, rel_path=rel_c, mime_type="image/webp", file_size=100, width=400, height=300
    )
    id_d = container.db.media.create_ready(
        group_id="g1", message_id="m_expired_solo_img", sha256=sha_d, rel_path=rel_d, mime_type="image/webp", file_size=100, width=400, height=300
    )

    # 通过 API 收藏带图消息 m_expired_fav
    msg_fav_row = container.db.get_message_by_id("g1", "m_expired_fav")
    resp_fav_msg = client.post("/api/favorites", json={
        "kind": "message",
        "source_id": msg_fav_row["id"],
        "title": "关键图表收藏",
        "tags": ["图表"],
    })
    assert resp_fav_msg.status_code == 200
    assert len(resp_fav_msg.json()["media"]) == 1
    assert container.db.media.get_by_id(id_b)["keep_forever"] == 1

    # 通过 API 单独收藏图片 D
    resp_fav_media = client.post("/api/favorites", json={
        "kind": "media",
        "source_id": id_d,
        "title": "单图永久收藏",
    })
    assert resp_fav_media.status_code == 200
    solo_fav_id = resp_fav_media.json()["id"]
    assert resp_fav_media.json()["kind"] == "media"
    assert len(resp_fav_media.json()["media"]) == 1
    assert container.db.media.get_by_id(id_d)["keep_forever"] == 1

    # 执行过期清理（保留 7 天）
    deleted_msgs = container.db.cleanup_old_messages(retention_days=7)
    assert deleted_msgs == 4

    # 1) 未收藏过期图片 A：记录与物理文件同步删除
    assert container.db.media.get_by_id(id_a) is None
    assert not path_a.exists()

    # 2) 已收藏消息图片 B：记录与物理文件永久免疫，且收藏列表仍能完整展示图片
    assert container.db.media.get_by_id(id_b) is not None
    assert path_b.is_file()
    fav_list = client.get("/api/favorites").json()["items"]
    fav_by_title = {item["title"]: item for item in fav_list}
    assert len(fav_by_title["关键图表收藏"]["media"]) == 1
    assert fav_by_title["关键图表收藏"]["media"][0]["id"] == id_b
    assert fav_by_title["关键图表收藏"]["media"][0]["keep_forever"] is True
    assert client.get(f"/api/media/files/{id_b}").status_code == 200

    # 3) 单独收藏图片 D：永久免疫
    assert container.db.media.get_by_id(id_d) is not None
    assert path_d.is_file()
    assert len(fav_by_title["单图永久收藏"]["media"]) == 1

    # 4) 共享 SHA-256 图片 C：过期记录 c1 已删，但因为未过期消息 c2 仍在引用，物理文件 C 绝不被误删
    assert container.db.media.get_by_id(id_c1) is None
    assert container.db.media.get_by_id(id_c2) is not None
    assert path_c.is_file()

    # 5) 取消单独收藏图片 D 后，keep_forever 释放为 0；再次清理即可回收其孤立物理文件
    assert client.delete(f"/api/favorites/{solo_fav_id}").status_code == 200
    assert container.db.media.get_by_id(id_d)["keep_forever"] == 0
    container.db.media.cleanup_orphaned_media(container.paths.media_dir)
    assert container.db.media.get_by_id(id_d) is None
    assert not path_d.exists()


def test_media_api_security_cache_headers_and_ui_attachments(api_env):
    client, container = api_env
    cfg = container.config_manager.config
    cfg.whitelist_groups = [
        WhitelistGroup(
            group_id="g1",
            name="测试群",
            enabled=True,
            save_images=True,
            featured_senders=["1001"],
        )
    ]
    container.config_manager.save(cfg)

    now = int(time.time())
    # 纯图片消息 m1 + 回复它的消息 m2（均带图）
    container.db.save_message("g1", "m1", "1001", "张三", "[图片]", now - 60, msg_type="image")
    container.db.save_message(
        "g1", "m2", "1002", "李四", "同意上面截图 [图片]", now - 30,
        msg_type="text", reply_to_id="m1", reply_preview="张三: [图片]",
    )
    m1_row = container.db.get_message_by_id("g1", "m1")
    assert is_pure_noise(m1_row) is True  # LLM cleaner 逻辑保持 0 改动

    raw_img = _make_png(320, 240, color=(15, 160, 90))
    sha = hashlib.sha256(raw_img).hexdigest()
    rel = f"{sha[:2]}/{sha[2:4]}/{sha}.png"
    full = container.paths.media_dir / rel
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_bytes(raw_img)

    id1 = container.db.media.create_ready(
        group_id="g1", message_id="m1", sha256=sha, rel_path=rel,
        mime_type="image/png", file_size=len(raw_img), width=320, height=240, original_name="report.png",
    )
    id2 = container.db.media.create_ready(
        group_id="g1", message_id="m2", sha256=sha, rel_path=rel,
        mime_type="image/png", file_size=len(raw_img), width=320, height=240, original_name="reply.png",
    )

    # 1) 正常读取 + ETag + Cache-Control + 304 + 下载头
    r = client.get(f"/api/media/files/{id1}")
    assert r.status_code == 200
    assert r.content == raw_img
    assert r.headers["content-type"] == "image/png"
    assert r.headers["etag"] == f'"{sha}"'
    assert "immutable" in r.headers["cache-control"]
    assert r.headers["x-content-type-options"] == "nosniff"

    r304 = client.get(f"/api/media/files/{id1}", headers={"If-None-Match": f'"{sha}"'})
    assert r304.status_code == 304

    r_dl = client.get(f"/api/media/files/{id1}?download=1")
    assert r_dl.status_code == 200
    assert "attachment" in r_dl.headers.get("content-disposition", "").lower()

    # 2) 路径穿越防护（向数据库注入非法 rel_path 测试防御）
    bad_paths = ["../config.json", "/etc/passwd", "aa\\bb\\evil.png", "aa/../../secret.txt"]
    for idx, bad in enumerate(bad_paths, start=10):
        bad_id = container.db.media.create_ready(
            group_id="g1", message_id=f"bad_{idx}", sha256="b" * 64, rel_path=bad,
            mime_type="image/png", file_size=10,
        )
        resp_bad = client.get(f"/api/media/files/{bad_id}")
        assert resp_bad.status_code == 403

    # 3) 验证各 UI 接口正确挂载 media（且纯图消息在 UI 展示层不再被标记为噪音）
    preview = client.get("/api/groups/g1/messages").json()["items"]
    by_mid = {item["message_id"]: item for item in preview}
    assert len(by_mid["m1"]["media"]) == 1
    assert by_mid["m1"]["is_noise"] is False
    assert by_mid["m1"]["media"][0]["url"] == f"/api/media/files/{id1}"

    hist = client.get("/api/groups/g1/member-history", params={"sender": "1001"}).json()["items"]
    assert len(hist) == 1 and hist[0]["media"][0]["id"] == id1

    ctx = client.get(f"/api/messages/{m1_row['id']}/context", params={"group_id": "g1"}).json()["items"]
    assert len(ctx[0]["media"]) == 1 and len(ctx[1]["media"]) == 1

    pair = client.get(
        "/api/profiles/groups/g1/interaction-replies",
        params={"member_a": "1001", "member_b": "1002"},
    ).json()["items"]
    assert len(pair) == 1
    assert pair[0]["media"][0]["id"] == id2
    assert pair[0]["target_media"][0]["id"] == id1

    # 4) 验证系统体检磁盘占用与媒体卡片
    health = client.get("/api/monitor/health").json()
    assert health["storage"]["media_files"] == 1
    assert health["storage"]["media_bytes"] == len(raw_img)
    assert any(chk["key"] == "media" for chk in health["checks"])


def test_maintenance_backup_check_restore_with_media(tmp_path: Path):
    src_root = tmp_path / "src_app"
    snapshot_dir = tmp_path / "private_snapshot"
    restored_root = tmp_path / "restored_app"

    container = AppContainer.from_root(src_root)
    try:
        cfg = container.config_manager.config
        cfg.whitelist_groups = [WhitelistGroup(group_id="g1", name="快照测试群", enabled=True, save_images=True)]
        container.config_manager.save(cfg)

        now = int(time.time())
        container.db.save_message("g1", "m_snap", "1001", "甲", "带图快照 [图片]", now, msg_type="text")
        raw = _make_png(300, 200, color=(200, 120, 50))
        sha = hashlib.sha256(raw).hexdigest()
        rel = f"{sha[:2]}/{sha[2:4]}/{sha}.png"
        full = container.paths.media_dir / rel
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_bytes(raw)

        mid = container.db.media.create_ready(
            group_id="g1", message_id="m_snap", sha256=sha, rel_path=rel,
            mime_type="image/png", file_size=len(raw), width=300, height=200,
        )
    finally:
        container.db.close()

    # 1) check 无异常
    assert maintenance.check_archives(src_root) == {}

    # 2) backup 包含 data/media/ 与 sha256.json 记录
    maintenance.backup(src_root, snapshot_dir)
    manifest = json.loads((snapshot_dir / "sha256.json").read_text(encoding="utf-8"))
    assert f"media/{rel}" in manifest
    assert manifest[f"media/{rel}"] == sha
    assert (snapshot_dir / "media" / rel).is_file()

    # 3) restore 到全新目录并验证媒体文件完整还原
    maintenance.restore(snapshot_dir, restored_root)
    restored_media = restored_root / "data" / "media" / rel
    assert restored_media.is_file()
    assert restored_media.read_bytes() == raw
    assert maintenance.check_archives(restored_root) == {}

    # 4) 破坏恢复目录中的媒体文件 -> check_archives 精准报告 M{id}
    restored_media.write_bytes(b"corrupted-bytes")
    issues = maintenance.check_archives(restored_root)
    assert f"M{mid}" in issues

    # 5) 破坏快照中的媒体文件 -> restore 拒绝恢复并抛出校验错误
    (snapshot_dir / "media" / rel).write_bytes(b"tampered")
    with pytest.raises(ValueError, match="快照校验失败"):
        maintenance.restore(snapshot_dir, tmp_path / "restored_tampered")
