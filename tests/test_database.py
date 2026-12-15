from __future__ import annotations

import asyncio
import time
from pathlib import Path

from app.config import AppConfig, ConfigManager, WhitelistGroup
from app.database import Database
from app.llm import LLMClient, LLMResult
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


def test_count_summaries(tmp_path: Path):
    db = Database(tmp_path / "cnt.db")
    now = int(time.time())
    assert db.count_summaries() == 0
    db.save_summary_record(
        group_id="g1",
        group_name="群一",
        summary_date="2026-12-12",
        start_ts=now - 3600,
        end_ts=now,
        message_count=10,
        cleaned_count=8,
        model="mock",
        prompt_tokens=10,
        completion_tokens=10,
        total_tokens=20,
        archive_path=str(tmp_path / "a.md"),
        content="很长的正文",
    )
    assert db.count_summaries() == 1
    assert db.count_summaries("g1") == 1
    assert db.count_summaries("other") == 0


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

    db.save_message(gid, "m_q1", "20001", "路人甲", "请问量化回测用什么开源框架比较稳？", now - 120)
    db.save_message(gid, "m_spam", "20002", "水群王", "中午吃什么呀哈哈哈，今天好摸鱼", now - 90)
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
    db.save_message(gid, "m_ans2", "10086", "策略大佬_新名片", "补充一下，记得开启本地 Parquet 缓存。", now - 30)

    allowed = cfg_mgr.config.get_allowed_senders(gid)
    assert allowed == ["10086"]

    st = db.get_group_stats(gid, allowed_senders=allowed)
    assert st["total_messages_7d"] == 2
    assert st["today_messages"] == 2
    assert st["total_messages_unfiltered"] == 4
    assert st["sender_whitelist_active"] is True

    msgs = db.get_messages(gid, now - 3600, now + 60, allowed_senders=allowed)
    assert len(msgs) == 2
    assert all(m["sender_id"] == "10086" for m in msgs)
    assert msgs[0]["reply_preview"] is not None
    assert "路人甲" in msgs[0]["reply_preview"]
    assert "量化回测" in msgs[0]["reply_preview"]

    members = db.get_group_members(gid)
    assert len(members) == 3
    boss_entry = next(m for m in members if m["sender_id"] == "10086")
    assert boss_entry["msg_count"] == 2
    assert boss_entry["sender_name"] == "策略大佬_新名片"

    llm = LLMClient(db, cache_dir=tmp_path / "cache")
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

    svc = DigestService(cfg_mgr, db, llm, archives_dir=tmp_path / "archives")
    res = asyncio.run(svc.run_summary(gid, range_mode="today"))
    assert res["empty"] is False
    assert res["raw_count"] == 2
    assert res["sender_whitelist_active"] is True

    summary_prompt_text = captured_prompts[0][1]
    assert "NautilusTrader" in summary_prompt_text
    assert "路人甲" in summary_prompt_text
    assert "水群王" not in summary_prompt_text

    qa_res = asyncio.run(svc.run_qa(gid, "量化回测推荐用什么框架？"))
    assert qa_res["matched_count"] == 2
    qa_prompt_text = captured_prompts[1][1]
    assert "NautilusTrader" in qa_prompt_text
    assert "水群王" not in qa_prompt_text


def test_schema_migration_from_legacy_v0_and_fts5_rebuild(tmp_path: Path):
    import sqlite3

    db_path = tmp_path / "legacy.db"
    now = int(time.time())
    # 模拟旧版无 user_version、无 range_mode、无 FTS5、无 qa_* 表的生产数据库
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id TEXT NOT NULL,
            message_id TEXT NOT NULL,
            sender_id TEXT NOT NULL DEFAULT '',
            sender_name TEXT NOT NULL DEFAULT '群友',
            content TEXT NOT NULL,
            msg_type TEXT NOT NULL DEFAULT 'text',
            reply_to_id TEXT DEFAULT NULL,
            reply_preview TEXT DEFAULT NULL,
            extracted_links TEXT DEFAULT NULL,
            timestamp INTEGER NOT NULL,
            source TEXT NOT NULL DEFAULT 'onebot',
            created_at INTEGER NOT NULL,
            UNIQUE(group_id, message_id)
        );
        CREATE TABLE summaries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            group_id TEXT NOT NULL,
            group_name TEXT NOT NULL,
            summary_date TEXT NOT NULL,
            start_ts INTEGER NOT NULL,
            end_ts INTEGER NOT NULL,
            message_count INTEGER NOT NULL DEFAULT 0,
            cleaned_count INTEGER NOT NULL DEFAULT 0,
            model TEXT NOT NULL DEFAULT '',
            prompt_tokens INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            archive_path TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at INTEGER NOT NULL
        );
        """
    )
    conn.execute(
        "INSERT INTO messages (group_id, message_id, sender_id, sender_name, content, timestamp, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        ("g1", "legacy_m1", "u1", "投研老陈", "能繁母猪存栏数据是猪周期验证的核心锚点", now - 100, now - 100),
    )
    conn.execute(
        "INSERT INTO summaries (group_id, group_name, summary_date, start_ts, end_ts, message_count, cleaned_count, model, prompt_tokens, completion_tokens, total_tokens, archive_path, content, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("g1", "养猪群", "2026-12-10", now - 3600, now, 1, 1, "deepseek", 10, 10, 20, "a.md", "猪周期验证与东瑞风控分析", now),
    )
    conn.commit()
    conn.close()

    # 打开新版 Database：自动无损升级至最新版本，补齐 range_mode、创建 qa_* / knowledge / syntheses 表，并自动 rebuild FTS5 索引
    db = Database(db_path)
    try:
        from app.storage.migrations import LATEST_SCHEMA_VERSION
        assert db.get_schema_version() == LATEST_SCHEMA_VERSION
        # 旧数据应立即被 FTS5 (3字词) 和短词混合检索 (2字词) 命中
        hits_3char = db.search_messages("g1", ["能繁母猪"], days=7)
        assert len(hits_3char) == 1
        hits_sum_3char = db.search_summaries(["猪周期"])
        assert len(hits_sum_3char) == 1
        hits_sum_2char = db.search_summaries(["东瑞"])
        assert len(hits_sum_2char) == 1
        assert hits_sum_2char[0]["range_mode"] == "incremental"
    finally:
        db.close()


def test_qa_session_repository_multiturn_filtering_and_summary_unbind(tmp_path: Path):
    db = Database(tmp_path / "qa_repo.db")
    try:
        now = int(time.time())
        sid = db.save_summary_record(
            group_id="g_pig",
            group_name="养猪认知提升群",
            summary_date="2026-12-12",
            start_ts=now - 3600,
            end_ts=now,
            message_count=30,
            cleaned_count=20,
            model="deepseek-chat",
            prompt_tokens=100,
            completion_tokens=50,
            total_tokens=150,
            archive_path=str(tmp_path / "pig.md"),
            content="## ❓ 待跟进的好问题\n- 东瑞风控：回调 10%~30% 的融资强平测算",
            range_mode="today",
        )

        sess = db.qa.create_session(
            title="东瑞回调融资强平测算",
            source_type="summary_quote",
            category="投研风控",
            tags=["东瑞", "杠杆风控"],
            summary_id=sid,
            group_ids=["g_pig"],
            quoted_text="若东瑞从20元回调10%甚至30%，不同融资比例的实际回撤和强平风险分别有多大？",
            quote_section="❓ 待跟进的好问题",
            context_mode="hybrid",
            default_model="deepseek-chat",
            pinned=True,
        )
        assert sess["id"] > 0
        assert sess["tags"] == ["东瑞", "杠杆风控"]
        assert sess["pinned"] is True

        # 多轮问答 + 中途切换推理模型
        db.qa.add_message(sess["id"], role="user", content="按 1:1 融资比例帮我列出 10%/20%/30% 回调后的维持担保比例。")
        db.qa.add_message(
            sess["id"],
            role="assistant",
            content="1:1 融资在股价回调 30% 时维持担保比例降至 140%，接近平仓预警线。",
            reasoning="先设初始自有资金 100 万，融资 100 万，总资产 200 万...",
            model="codex/gpt-6.3-astra",
            prompt_tokens=300,
            completion_tokens=200,
            total_tokens=500,
        )

        loaded = db.qa.get_session(sess["id"], include_messages=True)
        assert loaded is not None
        assert loaded["turn_count"] == 1
        assert len(loaded["messages"]) == 2
        assert "维持担保比例" in loaded["messages"][1]["content"]
        assert "100 万" in loaded["messages"][1]["reasoning"]
        assert loaded["default_model"] == "codex/gpt-6.3-astra"

        # 统计每篇总结关联的追问数量
        assert db.qa.count_sessions_by_summary([sid]) == {sid: 1}

        # 多维度筛选（按归档、分类、标签、模型、收藏、FTS5 关键词）
        assert len(db.qa.list_sessions(summary_id=sid)) == 1
        assert len(db.qa.list_sessions(source_type="summary_quote", category="投研风控", tag="杠杆风控")) == 1
        assert len(db.qa.list_sessions(model="codex/gpt-6.3-astra", pinned_only=True)) == 1
        assert len(db.qa.list_sessions(keyword="维持担保比例")) == 1
        assert len(db.qa.list_sessions(keyword="东瑞")) == 1
        assert len(db.qa.list_sessions(category="不存在分类")) == 0

        # 删除原归档时，宝贵的历史问答记录不得级联丢失，而是自动将 summary_id 置空保留
        db.delete_summary(sid)
        survived = db.qa.get_session(sess["id"], include_messages=True)
        assert survived is not None
        assert survived["summary_id"] is None
        assert len(survived["messages"]) == 2

        # 删除会话时，级联清理其所有消息
        assert db.qa.delete_session(sess["id"]) is True
        assert db.qa.get_session(sess["id"]) is None
    finally:
        db.close()
