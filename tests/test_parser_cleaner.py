from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

from app.cleaner import clean_messages, is_pure_noise, split_into_chunks
from app.database import Database
from app.parser import parse_imported_text, parse_onebot_group_event
from app.sample_data import generate_demo_messages
from app.tz import fmt_ts, parse_date_bounds_ts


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
    assert is_pure_noise({"content": "[表情]", "msg_type": "sticker"}) is True
    assert is_pure_noise({"content": "正常消息", "msg_type": "text"}) is False

    _, _, msgs = generate_demo_messages("demo_test")
    cleaned, stats = clean_messages(msgs)

    assert stats["raw_total"] == len(msgs)
    assert stats["dropped_noise"] >= 2
    assert stats["folded_repeats"] >= 4
    assert any("连续刷屏/复读" in ln.text for ln in cleaned)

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


def test_qq_face_parsing_and_noise_filtering():
    now = int(time.time())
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


def test_independent_timezone_beijing_vs_us_eastern():
    utc_ts = int(datetime(2026, 12, 11, 6, 35, 0, tzinfo=timezone.utc).timestamp())
    assert fmt_ts(utc_ts, "%H:%M", "Asia/Shanghai") == "14:35"
    assert fmt_ts(utc_ts, "%H:%M", "America/New_York") == "01:35"

    sample = [{"sender_name": "大佬", "content": "尾盘注意观察量能", "timestamp": utc_ts}]
    lines_bj, _ = clean_messages(sample, tz_name="Asia/Shanghai")
    lines_ny, _ = clean_messages(sample, tz_name="America/New_York")
    assert lines_bj[0].text.startswith("[14:35] 大佬:")
    assert lines_ny[0].text.startswith("[01:35] 大佬:")

    s_bj, e_bj, _, _ = parse_date_bounds_ts("2026-12-11", "2026-12-11", tz_name="Asia/Shanghai")
    s_ny, _, _, _ = parse_date_bounds_ts("2026-12-11", "2026-12-11", tz_name="America/New_York")
    assert s_ny - s_bj == 13 * 3600
    assert e_bj - s_bj == 86399


def test_import_parser_respects_independent_timezone():
    raw_txt = "2026-12-11 14:35:00 老陈(10001)\n尾盘注意观察量能\n"
    rec_bj = parse_imported_text(raw_txt, group_id="g1", tz_name="Asia/Shanghai")
    rec_ny = parse_imported_text(raw_txt, group_id="g1", tz_name="America/New_York")
    assert len(rec_bj) == 1 and len(rec_ny) == 1
    assert rec_ny[0]["timestamp"] - rec_bj[0]["timestamp"] == 13 * 3600

    inline_txt = "[14:35] 大佬: 午后关注成交额变化"
    in_bj = parse_imported_text(inline_txt, group_id="g1", default_date="2026-12-11", tz_name="Asia/Shanghai")
    in_ny = parse_imported_text(inline_txt, group_id="g1", default_date="2026-12-11", tz_name="America/New_York")
    assert in_ny[0]["timestamp"] - in_bj[0]["timestamp"] == 13 * 3600
