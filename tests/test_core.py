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


def test_per_group_sender_whitelist_plan_b_with_reply_preview(tmp_path: Path, monkeypatch):
    cfg_mgr = ConfigManager(tmp_path / "cfg.json")
    gid = "777001"
    cfg = AppConfig(
        whitelist_groups=[
            WhitelistGroup(
                group_id=gid,
                name="策略核心群",
                enabled=True,
                allowed_senders=["10086"],
            )
        ]
    )
    cfg_mgr.save(cfg)

    db = Database(tmp_path / "wl.db")
    now = int(time.time())

    # 1) 非白名单路人发问（方案 B：静默入库以便后续被引用摘要回溯）
    db.save_message(gid, "m_q1", "20001", "路人甲", "请问量化回测用什么开源框架比较稳？", now - 120)
    # 2) 非白名单水群（不应出现在统计、预览、总结、问答中）
    db.save_message(gid, "m_spam", "20002", "水群王", "中午吃什么呀哈哈哈，今天好摸鱼", now - 90)
    # 3) 白名单大佬引用回复路人甲（故意不传 reply_preview，测试查询时自动补齐跨成员引用摘要）
    db.save_message(
        gid,
        "m_ans",
        "10086",
        "策略大佬",
        "推荐直接用 NautilusTrader，实盘和回测同一套代码。",
        now - 60,
        reply_to_id="m_q1",
        reply_preview=None,
    )
    # 4) 大佬改了群昵称再发一条，测试按 QQ 号匹配不受改名影响 & 成员列表自动合并
    db.save_message(gid, "m_ans2", "10086", "策略大佬_新名片", "补充一下，记得开启本地 Parquet 缓存。", now - 30)

    allowed = cfg_mgr.config.get_allowed_senders(gid)
    assert allowed == ["10086"]

    # 统计只计白名单成员，同时暴露未过滤总数
    st = db.get_group_stats(gid, allowed_senders=allowed)
    assert st["total_messages_7d"] == 2
    assert st["today_messages"] == 2
    assert st["total_messages_unfiltered"] == 4
    assert st["sender_whitelist_active"] is True

    # 读取过滤后的消息：只有大佬的 2 条，且自动保留被引用路人的摘要
    msgs = db.get_messages(gid, now - 3600, now + 60, allowed_senders=allowed)
    assert len(msgs) == 2
    assert all(m["sender_id"] == "10086" for m in msgs)
    assert msgs[0]["reply_preview"] is not None
    assert "路人甲" in msgs[0]["reply_preview"]
    assert "量化回测" in msgs[0]["reply_preview"]

    # 活跃成员列表不受白名单过滤，且合并同一 QQ 号的改名记录
    members = db.get_group_members(gid)
    assert len(members) == 3
    boss_entry = next(m for m in members if m["sender_id"] == "10086")
    assert boss_entry["msg_count"] == 2
    assert boss_entry["sender_name"] == "策略大佬_新名片"

    # 验证总结与问答严格过滤非白名单成员，同时把被引用摘要喂给 LLM
    llm = LLMClient(db)
    captured_prompts = []

    async def fake_chat_completion(cfg, messages, task_type="summary", group_id="", max_tokens_override=None):
        joined = "\n".join(m["content"] for m in messages)
        captured_prompts.append((task_type, joined))
        return LLMResult(
            content="## 📊 今日概览\n大佬推荐了 NautilusTrader。",
            model="mock-deepseek",
            prompt_tokens=100,
            completion_tokens=50,
            total_tokens=150,
            duration_ms=20,
        )

    monkeypatch.setattr(llm, "chat_completion", fake_chat_completion)
    monkeypatch.setattr("app.archive.ARCHIVES_DIR", tmp_path / "archives")
    monkeypatch.setattr("app.llm.CACHE_DIR", tmp_path / "cache")

    svc = DigestService(cfg_mgr, db, llm)
    res = asyncio.run(svc.run_summary(gid, range_mode="today"))
    assert res["empty"] is False
    assert res["raw_count"] == 2
    assert res["sender_whitelist_active"] is True

    summary_prompt_text = captured_prompts[0][1]
    assert "NautilusTrader" in summary_prompt_text
    assert "路人甲" in summary_prompt_text  # 引用摘要被完整保留
    assert "水群王" not in summary_prompt_text  # 非白名单水群被彻底屏蔽

    # 验证问答可通过被引用摘要里的关键词命中大佬回复，且不包含水群王
    qa_res = asyncio.run(svc.run_qa(gid, "量化回测推荐用什么框架？"))
    assert qa_res["matched_count"] == 2
    qa_prompt_text = captured_prompts[1][1]
    assert "NautilusTrader" in qa_prompt_text
    assert "水群王" not in qa_prompt_text


def test_sender_whitelist_api_endpoints(tmp_path: Path, monkeypatch):
    import app.main as main_mod

    test_cfg_mgr = ConfigManager(tmp_path / "api_cfg.json")
    gid = "888002"
    test_cfg_mgr.save(
        AppConfig(
            whitelist_groups=[WhitelistGroup(group_id=gid, name="API测试群", enabled=True)]
        )
    )
    test_db = Database(tmp_path / "api.db")
    now = int(time.time())
    test_db.save_message(gid, "m1", "30001", "路人乙", "提问：怎么配代理？", now - 30)
    test_db.save_message(gid, "m2", "30002", "技术大佬", "看文档配本地 3425 端口就行。", now - 10, reply_to_id="m1")

    monkeypatch.setattr(main_mod, "config_manager", test_cfg_mgr)
    monkeypatch.setattr(main_mod, "db", test_db)

    with TestClient(main_mod.app) as client:
        # 1) 拉取成员列表
        r_mem = client.get(f"/api/groups/{gid}/members")
        assert r_mem.status_code == 200
        assert len(r_mem.json()["members"]) == 2

        # 2) 设置成员白名单只看 30002
        r_put = client.put(
            f"/api/groups/{gid}/allowed-senders",
            json={"allowed_senders": ["30002", "30002", " "]},
        )
        assert r_put.status_code == 200
        assert r_put.json()["allowed_senders"] == ["30002"]
        assert r_put.json()["stats"]["total_messages_7d"] == 1
        assert r_put.json()["stats"]["total_messages_unfiltered"] == 2

        # 3) 默认预览原消息：只返回白名单成员，且自动保留被引用摘要
        r_msg = client.get(f"/api/groups/{gid}/messages")
        assert r_msg.status_code == 200
        payload = r_msg.json()
        assert payload["sender_whitelist_active"] is True
        assert len(payload["items"]) == 1
        assert payload["items"][0]["sender_id"] == "30002"
        assert "路人乙" in (payload["items"][0]["reply_preview"] or "")

        # 4) 临时展开全员预览 (include_all=true)
        r_all = client.get(f"/api/groups/{gid}/messages?include_all=true")
        assert r_all.status_code == 200
        assert len(r_all.json()["items"]) == 2

        # 5) 默认提示词接口同时返回 summary_prompt、map_prompt 和 style_presets
        r_prompt = client.get("/api/config/default-prompt")
        assert r_prompt.status_code == 200
        p_data = r_prompt.json()
        assert "不要输出一级标题" in p_data["summary_prompt"]
        assert "问答因果" in p_data["map_prompt"]
        assert any(item["key"] == "kol_qa" for item in p_data["style_presets"])


def test_style_presets_and_auto_whitelist_prompt_injection():
    # auto + 白名单 -> 自动注入核心人物 Q&A 语录指导
    extra_auto_wl = LLMClient.build_extra_instructions(
        custom_focus="关注宏观判断",
        summary_style="auto",
        allowed_senders_count=1,
    )
    assert "成员白名单模式自动适配" in extra_auto_wl
    assert "Q（提问摘要）→ A（核心回答）" in extra_auto_wl
    assert "关注宏观判断" in extra_auto_wl

    # investment + 无白名单 -> 注入投研表格与周期风格
    extra_inv = LLMClient.build_extra_instructions(
        custom_focus="",
        summary_style="investment",
        allowed_senders_count=0,
    )
    assert "投研财经" in extra_inv
    assert "Markdown 表格" in extra_inv
    assert "成员白名单模式" not in extra_inv

    # tech + 白名单 -> 同时注入技术风格与白名单回复说明
    extra_tech_wl = LLMClient.build_extra_instructions(
        custom_focus="",
        summary_style="tech",
        allowed_senders_count=2,
    )
    assert "技术 / AI 实战" in extra_tech_wl
    assert "成员白名单模式说明" in extra_tech_wl


def test_llm_sse_streaming_and_timeout_error_formatting(tmp_path: Path, monkeypatch):
    import httpx
    from app.config import LLMConfig
    from app.llm import _format_request_error

    # 1) ReadTimeout("") 不得为空字符串，必须给出清晰的中文超时原因
    msg = _format_request_error(httpx.ReadTimeout(""), 300, "http://127.0.0.1:3425/v1")
    assert "300 秒" in msg
    assert "499" in msg

    # 2) SSE 流式响应拼接与 usage 统计
    db = Database(tmp_path / "sse.db")
    llm = LLMClient(db)

    class _FakeStreamResp:
        status_code = 200
        headers = {"content-type": "text/event-stream; charset=utf-8"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            yield 'data: {"model":"codex/gpt-6.3-astra","choices":[{"delta":{"content":"## 📊 今日概览\\n"}}]}'
            yield 'data: {"model":"codex/gpt-6.3-astra","choices":[{"delta":{"content":"流式总结成功。"}}]}'
            yield 'data: {"model":"codex/gpt-6.3-astra","choices":[],"usage":{"prompt_tokens":120,"completion_tokens":30,"total_tokens":150}}'
            yield "data: [DONE]"

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers=None, json=None):
            assert json["stream"] is True
            return _FakeStreamResp()

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    res = asyncio.run(
        llm.chat_completion(
            cfg=LLMConfig(model="codex/gpt-6.3-astra", timeout_seconds=300),
            messages=[{"role": "user", "content": "hi"}],
            task_type="summary_direct",
            group_id="g1",
        )
    )
    assert res.content == "## 📊 今日概览\n流式总结成功。"
    assert res.total_tokens == 150
    assert res.model == "codex/gpt-6.3-astra"


def test_onebot_paginated_catchup_and_gap_backfill(tmp_path: Path, monkeypatch):
    cfg_mgr = ConfigManager(tmp_path / "pull_cfg.json")
    gid = "962918336"
    cfg = AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="大群测试", enabled=True)])
    cfg.onebot.pull_history_count = 20
    cfg.onebot.pull_max_count = 5000
    cfg.onebot.pull_page_delay_sec = 0.5
    cfg_mgr.save(cfg)

    db = Database(tmp_path / "pull.db")
    llm = LLMClient(db)
    svc = DigestService(cfg_mgr, db, llm)
    hub = OneBotHub(cfg_mgr, db, svc)
    hub._forward_ws = object()  # 模拟已连接状态

    # 避免测试等待 sleep
    async def fast_sleep(_sec):
        return None

    monkeypatch.setattr("app.onebot.asyncio.sleep", fast_sleep)

    # 构造 60 条历史消息（seq 101..160，时间间隔 60s）
    base_ts = int(time.time()) - 7200
    all_remote = [
        {
            "message_id": 10000 + i,
            "message_seq": 100 + i,
            "user_id": 50000 + (i % 5),
            "time": base_ts + i * 60,
            "sender": {"nickname": f"群友{i % 5}"},
            "message": [{"type": "text", "data": {"text": f"历史消息 #{i}"}}],
        }
        for i in range(1, 61)
    ]

    # 预先写入 seq 101..120（旧记录）以及 seq 156..160（刚上线收到的 5 条实时消息）
    # 中间 seq 121..155 是关机漏掉的断层！
    for m in all_remote[:20] + all_remote[55:]:
        db.save_message(
            gid,
            str(m["message_id"]),
            str(m["user_id"]),
            m["sender"]["nickname"],
            m["message"][0]["data"]["text"],
            m["time"],
        )

    async def fake_call_action(action, params, timeout=15.0):
        if action == "get_msg":
            mid = int(params["message_id"])
            for m in all_remote:
                if m["message_id"] == mid:
                    return {"status": "ok", "data": m}
            return {"status": "failed"}
        if action == "get_group_msg_history":
            cnt = int(params.get("count", 20))
            seq = params.get("message_seq")
            if seq is None:
                # 返回最新 cnt 条
                chunk = all_remote[-cnt:]
            else:
                seq_int = int(seq)
                # 模拟协议端包含边界消息的向前翻页
                older = [m for m in all_remote if m["message_seq"] <= seq_int]
                chunk = older[-cnt:]
            return {"status": "ok", "data": {"messages": chunk}}
        return None

    monkeypatch.setattr(hub, "call_action", fake_call_action)

    # 场景 1：智能分页续抓（从最新往前翻，跨过刚收到的 5 条，直到撞上 seq 101..120 整页重叠自动停止）
    res_catchup = asyncio.run(hub.pull_group_history(gid, count=20, max_count=5000, stop_on_overlap=True))
    assert res_catchup["ok"] is True
    assert res_catchup["inserted"] == 35  # 精准补齐 seq 121..155
    assert res_catchup["stop_reason"] == "overlapped_existing"
    assert len(db.get_recent_messages(gid, limit=100)) == 60

    # 场景 2：精准断层回填（清掉中间 seq 121..145，锚定 seq 146 的 message_id，目标回到 seq 120 时间戳）
    db2 = Database(tmp_path / "gap.db")
    hub.db = db2
    for m in all_remote[:20] + all_remote[45:]:
        db2.save_message(
            gid,
            str(m["message_id"]),
            str(m["user_id"]),
            m["sender"]["nickname"],
            m["message"][0]["data"]["text"],
            m["time"],
        )
    anchor_mid = str(all_remote[45]["message_id"])  # seq 146
    gap_start_ts = all_remote[19]["time"]  # seq 120

    res_gap = asyncio.run(
        hub.pull_group_history(
            gid,
            count=20,
            max_count=5000,
            anchor_message_id=anchor_mid,
            target_start_ts=gap_start_ts,
            stop_on_overlap=False,
        )
    )
    assert res_gap["ok"] is True
    assert res_gap["inserted"] == 25  # 精准回填 seq 121..145
    assert res_gap["stop_reason"] == "reached_target_start"
    assert len(db2.get_recent_messages(gid, limit=100)) == 60


def test_dual_model_map_reduce_routing_and_per_model_token_stats(tmp_path: Path, monkeypatch):
    from app.config import LLMConfig

    db = Database(tmp_path / "dual.db")
    llm = LLMClient(db)
    monkeypatch.setattr("app.llm.CACHE_DIR", tmp_path / "dual_cache")

    recorded_calls = []

    async def fake_chat_completion(cfg, messages, task_type="summary", group_id="", max_tokens_override=None):
        recorded_calls.append((task_type, cfg.model))
        tok = 500 if task_type == "summary_map" else 1200
        db.record_token_usage(task_type, group_id, cfg.model, tok - 100, 100, tok, 50)
        return LLMResult(
            content=f"output from {cfg.model} ({task_type})",
            model=cfg.model,
            prompt_tokens=tok - 100,
            completion_tokens=100,
            total_tokens=tok,
            duration_ms=50,
        )

    monkeypatch.setattr(llm, "chat_completion", fake_chat_completion)

    cfg = LLMConfig(model="codex/gpt-6.3-astra", map_model="deepseek-chat")
    res = asyncio.run(
        llm.summarize_chunks(
            cfg=cfg,
            group_id="g_dual",
            group_name="双模型测试群",
            time_range_label="今天",
            chunks=["第一段聊天记录", "第二段聊天记录"],
            summary_prompt="最终总结",
            map_prompt="分段提炼",
        )
    )

    assert recorded_calls == [
        ("summary_map", "deepseek-chat"),
        ("summary_map", "deepseek-chat"),
        ("summary_reduce", "codex/gpt-6.3-astra"),
    ]
    assert "codex/gpt-6.3-astra" in res.model
    assert "deepseek-chat" in res.model

    stats = db.get_token_stats()
    assert stats["today_tokens"] == 2200
    by_model = {item["model"]: item for item in stats["today_by_model"]}
    assert by_model["deepseek-chat"]["tokens"] == 1000
    assert by_model["deepseek-chat"]["calls"] == 2
    assert by_model["codex/gpt-6.3-astra"]["tokens"] == 1200
    assert by_model["codex/gpt-6.3-astra"]["calls"] == 1


def test_group_reorder_and_dashboard_recent_archives(tmp_path: Path, monkeypatch):
    import app.main as main_mod

    test_cfg_mgr = ConfigManager(tmp_path / "reorder_cfg.json")
    test_cfg_mgr.save(
        AppConfig(
            whitelist_groups=[
                WhitelistGroup(group_id="g1", name="群一", enabled=True),
                WhitelistGroup(group_id="g2", name="群二", enabled=True),
                WhitelistGroup(group_id="g3", name="群三", enabled=True),
            ]
        )
    )
    test_db = Database(tmp_path / "reorder.db")
    now = int(time.time())
    sid = test_db.save_summary_record(
        group_id="g2",
        group_name="群二",
        summary_date="2026-12-12",
        start_ts=now - 3600,
        end_ts=now,
        message_count=50,
        cleaned_count=40,
        model="mock-model",
        prompt_tokens=100,
        completion_tokens=50,
        total_tokens=150,
        archive_path=str(tmp_path / "a.md"),
        content="## 📊 今日概览\n测试。",
        range_mode="today",
    )

    monkeypatch.setattr(main_mod, "config_manager", test_cfg_mgr)
    monkeypatch.setattr(main_mod, "db", test_db)

    with TestClient(main_mod.app) as client:
        # 1) 拖动排序：把 g3 放到第一位，g1 放到最后
        r_re = client.put("/api/groups/reorder", json={"group_ids": ["g3", "g2", "g1"]})
        assert r_re.status_code == 200
        assert r_re.json()["order"] == ["g3", "g2", "g1"]

        # 2) 验证持久化与仪表盘返回顺序、latest_summary_id、recent_archives
        r_dash = client.get("/api/dashboard")
        assert r_dash.status_code == 200
        dash = r_dash.json()
        assert [g["group_id"] for g in dash["groups"]] == ["g3", "g2", "g1"]
        g2_card = next(g for g in dash["groups"] if g["group_id"] == "g2")
        assert g2_card["latest_summary_id"] == sid
        assert g2_card["latest_summary_date"] == "2026-12-12"
        assert len(dash["recent_archives"]) == 1
        assert dash["recent_archives"][0]["id"] == sid


def test_natural_week_modes_and_overlap_guard(tmp_path: Path, monkeypatch):
    from datetime import datetime
    import app.main as main_mod

    test_cfg_mgr = ConfigManager(tmp_path / "ov_cfg.json")
    gid = "ov_group"
    test_cfg_mgr.save(
        AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="重叠检测群", enabled=True)])
    )
    test_db = Database(tmp_path / "ov.db")
    test_llm = LLMClient(test_db)
    test_svc = DigestService(test_cfg_mgr, test_db, test_llm)

    # 1) 验证本周 / 上周时间区间边界严格落在所配置时区（北京时间）的自然周周一 00:00 ~ 周日 23:59:59
    from app.tz import dt_from_ts

    s_tw, e_tw, _, lbl_tw = test_svc.resolve_time_range(gid, "this_week")
    assert dt_from_ts(s_tw, "Asia/Shanghai").weekday() == 0
    assert dt_from_ts(s_tw, "Asia/Shanghai").hour == 0
    assert "本周" in lbl_tw and e_tw >= s_tw

    s_lw, e_lw, _, lbl_lw = test_svc.resolve_time_range(gid, "last_week")
    assert dt_from_ts(s_lw, "Asia/Shanghai").weekday() == 0
    assert dt_from_ts(e_lw, "Asia/Shanghai").weekday() == 6
    assert "上周" in lbl_lw and e_lw > s_lw and e_lw < s_tw

    # 2) 验证重叠防呆检测：写入昨天已总结消息 + 今天新未读消息
    now = int(time.time())
    yday_ts = now - 86400
    yday_str = datetime.fromtimestamp(yday_ts).strftime("%Y-%m-%d")
    today_str = datetime.fromtimestamp(now).strftime("%Y-%m-%d")

    test_db.save_message(gid, "m_old", "u1", "老王", "昨天的重要观点", yday_ts)
    test_db.save_message(gid, "m_new", "u2", "阿泽", "今天的未读新观点", now - 10)
    test_db.save_summary_record(
        group_id=gid,
        group_name="重叠检测群",
        summary_date=yday_str,
        start_ts=yday_ts - 600,
        end_ts=yday_ts + 600,
        message_count=1,
        cleaned_count=1,
        model="mock",
        prompt_tokens=10,
        completion_tokens=10,
        total_tokens=20,
        archive_path=str(tmp_path / "yday.md"),
        content="昨日归档",
        range_mode="today",
    )
    test_db.update_last_summary_ts(gid, yday_ts + 600)

    monkeypatch.setattr(main_mod, "config_manager", test_cfg_mgr)
    monkeypatch.setattr(main_mod, "db", test_db)
    monkeypatch.setattr(main_mod, "digest_service", test_svc)

    with TestClient(main_mod.app) as client:
        # 自定义包含昨天和今天 -> 应触发重叠防呆提醒，且提示有 1 条未读增量
        r_chk = client.post(
            "/api/summarize/check",
            json={
                "group_id": gid,
                "range_mode": "custom",
                "start_date": yday_str,
                "end_date": today_str,
            },
        )
        assert r_chk.status_code == 200
        data = r_chk.json()
        assert data["should_warn"] is True
        assert data["has_overlap"] is True
        assert data["message_count"] == 2
        assert data["pending_messages"] == 1
        assert len(data["overlap_items"]) == 1

        # 改用 incremental -> 不应弹窗打扰
        r_inc = client.post(
            "/api/summarize/check",
            json={"group_id": gid, "range_mode": "incremental"},
        )
        assert r_inc.status_code == 200
        assert r_inc.json()["should_warn"] is False
        assert r_inc.json()["message_count"] == 1


def test_independent_timezone_beijing_vs_us_eastern():
    from datetime import datetime, timezone
    from app.tz import fmt_ts, parse_date_bounds_ts

    # 2026-12-11 06:35:00 UTC == 北京时间 14:35 == 美东标准时间 01:35
    utc_ts = int(datetime(2026, 12, 11, 6, 35, 0, tzinfo=timezone.utc).timestamp())
    assert fmt_ts(utc_ts, "%H:%M", "Asia/Shanghai") == "14:35"
    assert fmt_ts(utc_ts, "%H:%M", "America/New_York") == "01:35"

    # 清洗喂给 LLM 的聊天记录行必须严格按所选时区输出 [HH:MM]
    sample = [{"sender_name": "大佬", "content": "尾盘注意观察量能", "timestamp": utc_ts}]
    lines_bj, _ = clean_messages(sample, tz_name="Asia/Shanghai")
    lines_ny, _ = clean_messages(sample, tz_name="America/New_York")
    assert lines_bj[0].text.startswith("[14:35] 大佬:")
    assert lines_ny[0].text.startswith("[01:35] 大佬:")

    # 按天切分边界：同一自然日北京时间起点比美东时间早 13 小时
    s_bj, e_bj, _, _ = parse_date_bounds_ts("2026-12-11", "2026-12-11", tz_name="Asia/Shanghai")
    s_ny, _, _, _ = parse_date_bounds_ts("2026-12-11", "2026-12-11", tz_name="America/New_York")
    assert s_ny - s_bj == 13 * 3600
    assert e_bj - s_bj == 86399
