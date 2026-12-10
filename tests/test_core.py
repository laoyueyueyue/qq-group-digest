from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.archive import write_archive_markdown
from app.cleaner import clean_messages, split_into_chunks
from app.config import AppConfig, ConfigManager, WhitelistGroup
from app.database import Database
from app.llm import LLMClient, LLMResult
from app.onebot import OneBotHub
from app.parser import parse_imported_text, parse_onebot_group_event
from app.sample_data import generate_demo_messages
from app.service import DigestService


def test_database_dedup_and_7day_cleanup(tmp_path: Path):
    db = Database(tmp_path / "test.db")
    now = int(time.time())
    old_ts = now - 9 * 86400

    inserted1 = db.save_message("10001", "m1", "u1", "老王", "一条9天前的旧消息", old_ts)
    inserted2 = db.save_message("10001", "m1", "u1", "老王", "重复消息应忽略", old_ts)
    inserted3 = db.save_message("10001", "m2", "u2", "阿泽", "今天的新干货消息", now)

    assert inserted1 is True
    assert inserted2 is False
    assert inserted3 is True

    deleted = db.cleanup_old_messages(retention_days=7)
    assert deleted == 1
    remained = db.get_recent_messages("10001", limit=10)
    assert len(remained) == 1
    assert remained[0]["message_id"] == "m2"


def test_onebot_parser_reply_card_and_file(tmp_path: Path):
    db = Database(tmp_path / "parse.db")
    now = int(time.time())
    db.save_message("888", "orig_1", "u1", "架构师", "推荐 SQLite 开 WAL 模式", now - 60)

    # 引用回复 + 文本 + 链接
    evt = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 888,
        "message_id": 2002,
        "user_id": 999,
        "time": now,
        "sender": {"card": "全栈小周", "nickname": "小周"},
        "message": [
            {"type": "reply", "data": {"id": "orig_1"}},
            {"type": "text", "data": {"text": "太有用了，官方文档看 https://sqlite.org/wal.html"}},
        ],
    }
    parsed = parse_onebot_group_event(evt, lookup_message=db.get_message_by_id)
    assert parsed is not None
    assert parsed["sender_name"] == "全栈小周"
    assert "架构师" in (parsed["reply_preview"] or "")
    assert "https://sqlite.org/wal.html" in json.loads(parsed["extracted_links"])

    # JSON 分享卡片
    card_json = json.dumps(
        {"meta": {"news": {"title": "Magpie 本地网关", "desc": "聚合多模型", "jumpUrl": "https://usemagpie.ai"}}}
    )
    card_evt = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 888,
        "message_id": 2003,
        "user_id": 999,
        "time": now,
        "sender": {"nickname": "琳琳"},
        "message": [{"type": "json", "data": {"data": card_json}}],
    }
    parsed_card = parse_onebot_group_event(card_evt)
    assert parsed_card is not None
    assert parsed_card["msg_type"] == "card"
    assert "Magpie 本地网关" in parsed_card["content"]
    assert "https://usemagpie.ai" in json.loads(parsed_card["extracted_links"])

    # 群文件上传事件
    file_evt = {
        "post_type": "notice",
        "notice_type": "group_upload",
        "group_id": 888,
        "user_id": 777,
        "time": now,
        "file": {"name": "DeepSeek指南.pdf", "size": 2 * 1024 * 1024},
    }
    parsed_file = parse_onebot_group_event(file_evt)
    assert parsed_file is not None
    assert parsed_file["msg_type"] == "file"
    assert "DeepSeek指南.pdf" in parsed_file["content"]


def test_cleaner_noise_folding_and_chunking():
    _, _, msgs = generate_demo_messages("demo_test")
    cleaned, stats = clean_messages(msgs)

    assert stats["raw_total"] == len(msgs)
    assert stats["dropped_noise"] >= 2  # 过滤了纯 [表情]
    assert stats["folded_repeats"] >= 4  # 折叠了连续早安/+1/感谢大佬
    assert any("连续刷屏/复读" in ln.text for ln in cleaned)

    # 测试强制切段（故意调小 max_chars 验证分段生效）
    chunks = split_into_chunks(cleaned, max_chars=500, silence_minutes=20)
    assert len(chunks) >= 3


def test_qq_txt_import_parser():
    raw_txt = """
================================================================
消息分组:我的群聊
消息对象:AI实战群(123456)
================================================================

2026-12-10 09:15:30 老陈(10001)
今天分享一个 DeepSeek 长文本分段总结的技巧：先清洗再 Map-Reduce。

2026-12-10 09:18:10 小周(10002)
可以配合 https://usemagpie.ai 一起用，非常丝滑！
"""
    records = parse_imported_text(raw_txt, group_id="123456")
    assert len(records) == 2
    assert records[0]["sender_name"] == "老陈"
    assert "Map-Reduce" in records[0]["content"]
    assert "https://usemagpie.ai" in json.loads(records[1]["extracted_links"])


def test_onebot_whitelist_and_safe_readonly_guard(tmp_path: Path):
    cfg_mgr = ConfigManager(tmp_path / "cfg.json")
    cfg = AppConfig(
        whitelist_groups=[WhitelistGroup(group_id="666", name="测试白名单群", enabled=True)],
    )
    cfg.onebot.safe_readonly_mode = True
    cfg.onebot.admin_qqs = ["12345"]
    cfg_mgr.save(cfg)

    db = Database(tmp_path / "ob.db")
    llm = LLMClient(db)
    svc = DigestService(cfg_mgr, db, llm)
    hub = OneBotHub(cfg_mgr, db, svc)

    async def _run():
        # 非白名单群应被丢弃
        r1 = await hub.handle_event(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 999,
                "message_id": 1,
                "user_id": 11,
                "time": int(time.time()),
                "sender": {"nickname": "路人"},
                "message": [{"type": "text", "data": {"text": "不该入库"}}],
            }
        )
        assert r1["action"] == "ignored_not_whitelisted"

        # 白名单群应静默入库
        r2 = await hub.handle_event(
            {
                "post_type": "message",
                "message_type": "group",
                "group_id": 666,
                "message_id": 2,
                "user_id": 22,
                "time": int(time.time()),
                "sender": {"nickname": "群大佬"},
                "message": [{"type": "text", "data": {"text": "这是白名单干货"}}],
            }
        )
        assert r2["action"] == "saved_group_msg"
        assert r2["inserted"] is True

        # 自己发出的群消息 (message_sent) 也必须正确入库
        r3 = await hub.handle_event(
            {
                "post_type": "message_sent",
                "message_type": "group",
                "group_id": 666,
                "message_id": 3,
                "user_id": 12345,
                "time": int(time.time()),
                "sender": {"nickname": "我自己"},
                "message": [{"type": "text", "data": {"text": "我也来补充一条观点"}}],
            }
        )
        assert r3["action"] == "saved_group_msg"
        assert r3["inserted"] is True

        # 大号安全只读模式下，send_private_msg 必须被拦截返回 False
        sent = await hub.send_private_msg("12345", "测试自动回复")
        assert sent is False

        # call_action 严禁调用 send_group_msg
        blocked = await hub.call_action("send_group_msg", {"group_id": 666, "message": "禁止发群"})
        assert blocked is None

    asyncio.run(_run())
    assert len(db.get_recent_messages("666")) == 2
    assert len(db.get_recent_messages("999")) == 0


def test_end_to_end_summary_with_mock_llm(tmp_path: Path, monkeypatch):
    cfg_mgr = ConfigManager(tmp_path / "cfg.json")
    db = Database(tmp_path / "e2e.db")
    llm = LLMClient(db)

    async def fake_chat_completion(cfg, messages, task_type="summary", group_id="", max_tokens_override=None):
        return LLMResult(
            content="## 📊 今日概览\n测试通过。\n\n## 💡 核心干货与深度讨论\n### 1. SQLite WAL\n> 「开启 WAL 模式丝滑得一批」 —— 架构师老陈 (09:16)\n",
            model="mock-deepseek",
            prompt_tokens=320,
            completion_tokens=180,
            total_tokens=500,
            duration_ms=120,
        )

    monkeypatch.setattr(llm, "chat_completion", fake_chat_completion)
    monkeypatch.setattr("app.archive.ARCHIVES_DIR", tmp_path / "archives")
    monkeypatch.setattr("app.llm.CACHE_DIR", tmp_path / "cache")

    gid, gname, msgs = generate_demo_messages("demo_e2e")
    cfg = cfg_mgr.config
    cfg.whitelist_groups.append(WhitelistGroup(group_id=gid, name=gname, enabled=True))
    cfg.llm.chunk_max_chars = 600  # 强制触发多段 Map-Reduce
    cfg_mgr.save(cfg)
    db.save_messages_bulk(msgs)

    svc = DigestService(cfg_mgr, db, llm)
    res = asyncio.run(svc.run_summary(gid, range_mode="today"))

    assert res["empty"] is False
    assert res["chunks_count"] >= 2
    assert res["total_tokens"] >= 500
    assert Path(res["archive_path"]).exists()
    md_text = Path(res["archive_path"]).read_text(encoding="utf-8")
    assert "group_id: \"demo_e2e\"" in md_text
    assert "架构师老陈" in md_text

    # 测试问答
    qa_res = asyncio.run(svc.run_qa(gid, "群里推荐的离线 OCR 工具是什么？"))
    assert qa_res["matched_count"] > 0
    assert qa_res["answer"]

    # 测试通过归档时间段精准查回原始聊天记录（阅读原文）
    rec = db.get_summary_by_id(res["summary_id"])
    assert rec is not None
    source_msgs = db.get_messages(rec["group_id"], rec["start_ts"], rec["end_ts"])
    assert len(source_msgs) == res["raw_count"]

    # 再次执行“今天全天”总结：应合并覆盖同一条 today 记录，不产生重复今天全天卡片
    res_today2 = asyncio.run(svc.run_summary(gid, range_mode="today"))
    assert res_today2["merged_today"] is True
    assert res_today2["summary_id"] == res["summary_id"]
    assert len(db.list_summaries(group_id=gid, range_mode="today")) == 1

    # 执行“3days”其他模式：应独立保留，不与 today 合并，且可通过 other 筛选出来
    res_3d = asyncio.run(svc.run_summary(gid, range_mode="3days"))
    assert res_3d["merged_today"] is False
    assert res_3d["summary_id"] != res["summary_id"]
    assert len(db.list_summaries(group_id=gid, range_mode="today")) == 1
    assert len(db.list_summaries(group_id=gid, range_mode="other")) == 1
    assert len(db.list_summaries(group_id=gid)) == 2


def test_fastapi_routes_smoke():
    from app.main import app

    with TestClient(app) as client:
        r_home = client.get("/")
        assert r_home.status_code == 200
        assert "QQ 群聊智能总结助手" in r_home.text

        r_dash = client.get("/api/dashboard")
        assert r_dash.status_code == 200
        payload = r_dash.json()
        assert "onebot" in payload
        assert "tokens" in payload
        assert payload["onebot"]["safe_readonly_mode"] is True

        r_cfg = client.get("/api/config")
        assert r_cfg.status_code == 200
        assert r_cfg.json()["llm"]["base_url"] == "http://127.0.0.1:3425/v1"

        # 头像接口非法参数安全校验
        r_bad_avatar = client.get("/api/avatar/not_a_qq")
        assert r_bad_avatar.status_code == 400

        # 网盘备份状态与 ZIP 导出接口校验
        r_bk = client.get("/api/backup/status")
        assert r_bk.status_code == 200
        assert "reminder_days" in r_bk.json()

        r_zip = client.get("/api/backup/export?include_raw=true")
        assert r_zip.status_code == 200
        assert r_zip.headers["content-type"] == "application/zip"
        assert r_zip.content[:2] == b"PK"


def test_qq_face_parsing_and_noise_filtering():
    now = int(time.time())
    # 文字 + 小黄脸：保留语义且不被当作噪音过滤
    evt_mixed = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 888,
        "message_id": 3001,
        "user_id": 10001,
        "time": now,
        "sender": {"nickname": "老陈"},
        "message": [
            {"type": "text", "data": {"text": "明天全仓梭哈 "}},
            {"type": "face", "data": {"id": "277"}},
        ],
    }
    parsed_mixed = parse_onebot_group_event(evt_mixed)
    assert parsed_mixed is not None
    assert "🐶[狗头]" in parsed_mixed["content"]

    # 纯小黄脸：保留映射内容，但清洗器识别为纯表情噪音
    evt_only_face = {
        "post_type": "message",
        "message_type": "group",
        "group_id": 888,
        "message_id": 3002,
        "user_id": 10002,
        "time": now + 10,
        "sender": {"nickname": "阿泽"},
        "message": [
            {"type": "face", "data": {"id": "271"}},
        ],
    }
    parsed_only = parse_onebot_group_event(evt_only_face)
    assert parsed_only is not None
    assert "🍉[吃瓜]" in parsed_only["content"]

    cleaned, stats = clean_messages([parsed_mixed, parsed_only])
    assert stats["dropped_noise"] == 1
    assert len(cleaned) == 1
    assert "🐶[狗头]" in cleaned[0].text
