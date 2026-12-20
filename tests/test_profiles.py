from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import time
import zipfile
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import AppConfig, WhitelistGroup
from app.container import AppContainer
from app.database import Database
from app.factory import create_app
from app.llm import LLMResult
from app.maintenance import backup, check_archives, restore
from app.services.profile_service import parse_profile_llm_output
from app.storage.migrations import LATEST_SCHEMA_VERSION, MIGRATIONS


def _sample_llm_profile_output(
    *,
    one_liner: str = "杭州后端架构师，关注高并发与稳健理财",
    city: str = "杭州",
    city_conf: str = "fact",
    city_ev: str = "2026-12-10 「我刚搬来杭州做后端架构」",
    bio: str = "## 人物速写与整体印象\n\n老王是一位务实的技术从业者。\n\n## 证据边界\n\n以上均来自群内自述。",
    change_log: list | None = None,
) -> str:
    payload = {
        "one_liner": one_liner,
        "tags": ["后端架构", "务实派", "长期主义"],
        "card": {
            "basic_info": {
                "age_range": {"value": "", "confidence": "unknown", "evidence": "", "basis": ""},
                "gender_clue": {"value": "", "confidence": "unknown", "evidence": "", "basis": ""},
                "city": {"value": city, "confidence": city_conf, "evidence": city_ev, "basis": "本人自述"},
                "family_life": {"value": "", "confidence": "unknown", "evidence": "", "basis": ""},
            },
            "career": {
                "industry": {"value": "互联网软件", "confidence": "fact", "evidence": "2026-12-10 「做后端架构」", "basis": ""},
                "role": {"value": "后端架构师", "confidence": "fact", "evidence": "2026-12-10 「我做后端架构」", "basis": ""},
                "level": {"value": "资深", "confidence": "inferred", "evidence": "", "basis": "多次分享高并发实战复盘"},
                "trajectory": {"value": "", "confidence": "unknown", "evidence": "", "basis": ""},
            },
            "finance": {
                "income": {"value": "", "confidence": "unknown", "evidence": "", "basis": ""},
                "investment": {"value": "偏稳健指数基金", "confidence": "inferred", "evidence": "", "basis": "多次提到定投宽基"},
                "consumption": {"value": "", "confidence": "unknown", "evidence": "", "basis": ""},
            },
            "personality": {
                "traits": {"value": "冷静克制", "confidence": "inferred", "evidence": "", "basis": "回复有条理"},
                "speaking_style": {"value": "善用条理化清单", "confidence": "inferred", "evidence": "", "basis": ""},
                "social_role": {"value": "技术答疑者", "confidence": "inferred", "evidence": "", "basis": ""},
            },
            "expertise": {
                "domains": {"value": "分布式系统与数据库", "confidence": "fact", "evidence": "2026-12-10 「数据库分库分表」", "basis": ""},
                "frequent_topics": {"value": "后端架构、指数定投", "confidence": "inferred", "evidence": "", "basis": ""},
                "resources_style": {"value": "实战经验复盘", "confidence": "inferred", "evidence": "", "basis": ""},
            },
        },
        "evidences": [
            {
                "date": "2026-12-10",
                "time": "14:20",
                "quote": "我刚搬来杭州做后端架构，平时也定投点指数",
                "dimension": "职业与工作经历",
                "confidence": "fact",
                "note": "明确自述城市与岗位",
            }
        ],
        "change_log": change_log or [],
    }
    return (
        "<!-- PROFILE_JSON_START -->\n```json\n"
        + json.dumps(payload, ensure_ascii=False, indent=2)
        + "\n```\n<!-- PROFILE_JSON_END -->\n\n"
        + "<!-- PROFILE_BIO_START -->\n"
        + bio
        + "\n<!-- PROFILE_BIO_END -->"
    )


def _seed_group_messages(container: AppContainer, gid: str = "80001") -> int:
    now = int(time.time())
    # u1: 老王（达标：22 条有效发言，含改名与互动回复）
    container.db.save_message(gid, "peer_q1", "u2", "阿泽", "请问高并发写入 SQLite WAL 怎么调优？", now - 7200)
    container.db.save_message(gid, "peer_q2", "u3", "小李", "周末杭州西湖骑行吗？", now - 7000)
    container.db.save_message(gid, "blk_m1", "u_blk", "广告号", "我是屏蔽广告号的敏感词内容", now - 6900)

    for i in range(22):
        name = "老王(旧名片)" if i < 5 else "老王架构"
        ts = now - 6000 + i * 120
        reply_to = "peer_q1" if i == 0 else ("peer_q2" if i == 1 else ("blk_m1" if i == 2 else None))
        container.db.save_message(
            gid,
            f"u1_m{i}",
            "u1",
            name,
            f"第{i + 1}条技术干货分享：我在杭州做后端架构，平时重点看分布式事务和定投策略，编号{i + 1}。",
            ts,
            reply_to_id=reply_to,
        )
    # 有人回复 u1
    container.db.save_message(gid, "peer_r1", "u2", "阿泽", "太详细了，感谢老王！", now - 5800, reply_to_id="u1_m0")
    container.db.save_message(gid, "peer_r2", "u2", "阿泽", "顺便再请教一下 checkpoint 阈值怎么设？", now - 5700, reply_to_id="u1_m1")

    # u4: 潜水员（不达标：仅 2 条短消息）
    container.db.save_message(gid, "u4_m1", "u4", "潜水小王", "今天天气还不错呀", now - 5000)
    container.db.save_message(gid, "u4_m2", "u4", "潜水小王", "刚路过看一眼", now - 4900)
    return now


def test_sqlite_v7_to_v8_migration_and_cleanup_isolation(tmp_path: Path):
    """验证 SQLite v7 -> v8 无损升级、sender_id 索引、FTS5 及过期消息清理不删除画像。"""
    db_path = tmp_path / "legacy_v7.db"
    with closing(sqlite3.connect(db_path)) as conn:
        for ver, fn in MIGRATIONS:
            if ver > 7:
                break
            fn(conn)
            conn.execute(f"PRAGMA user_version = {ver}")
        conn.execute(
            "INSERT INTO messages (group_id, message_id, sender_id, sender_name, content, timestamp, created_at) "
            "VALUES ('g1', 'old_1', '10001', '老王', '十天前的历史消息', ?, ?)",
            (int(time.time()) - 10 * 86400, int(time.time()) - 10 * 86400),
        )
        conn.commit()

    db = Database(db_path)
    try:
        assert db.get_schema_version() == LATEST_SCHEMA_VERSION == 9
        with db.conn_mgr.read() as conn:
            idxs = {r[1] for r in conn.execute("PRAGMA index_list(member_profiles)").fetchall()}
            assert "idx_member_profiles_sender" in idxs

        pid = db.profiles.upsert_generated(
            group_id="g1",
            group_name="技术群",
            sender_id="10001",
            display_name="老王",
            aliases=[{"name": "老王", "first_ts": 100, "last_ts": 200, "count": 5}],
            one_liner="独立持久化测试画像",
            tags=["后端"],
            card={},
            biography_md="## 人物速写\n不会因原消息过期而丢失。",
            evidences=[],
            change_log=[],
            behavior_stats={"total_msgs": 5, "effective_msgs": 5},
            last_analyzed_msg_ts=200,
            last_analyzed_msg_id=1,
            analyzed_msg_count=5,
            analyzed_char_count=100,
            first_msg_ts=100,
            last_msg_ts=200,
            model="mock",
            prompt_tokens=10,
            completion_tokens=20,
            total_tokens=30,
        )
        # 清理 7 天前原消息后，画像完整保留且 FTS5 仍可检索
        deleted = db.cleanup_old_messages(retention_days=7)
        assert deleted == 1
        assert db.get_total_message_count() == 0
        kept = db.profiles.get(pid)
        assert kept is not None
        assert kept["one_liner"] == "独立持久化测试画像"
        found = db.profiles.list_profiles(group_id="g1", keyword="持久化")
        assert found["total"] == 1
    finally:
        db.close()


def test_parse_profile_output_resilience():
    """验证双段输出解析器对未知置信度留空约束及普通代码块降级的处理。"""
    raw = _sample_llm_profile_output()
    parsed = parse_profile_llm_output(raw)
    assert parsed["one_liner"].startswith("杭州后端架构师")
    assert parsed["card"]["basic_info"]["city"]["confidence"] == "fact"
    assert parsed["card"]["basic_info"]["age_range"]["confidence"] == "unknown"
    assert parsed["card"]["basic_info"]["age_range"]["value"] == ""
    assert "## 人物速写与整体印象" in parsed["biography_md"]

    # 降级：无注释定界符、仅有 ```json 与后续 Markdown
    fallback_raw = '```json\n{"one_liner":"测试","tags":["A"],"card":{"basic_info":{"city":{"value":"北京","confidence":"bogus"}}}}\n```\n\n## 正文\n内容在此'
    p2 = parse_profile_llm_output(fallback_raw)
    assert p2["one_liner"] == "测试"
    assert p2["card"]["basic_info"]["city"]["confidence"] == "unknown"
    assert p2["card"]["basic_info"]["city"]["value"] == ""
    assert "## 正文" in p2["biography_md"]


def test_zero_token_stats_preflight_force_and_anti_contamination(tmp_path: Path, monkeypatch):
    """验证 0 Token 行为面板、预检、无视门槛强制分析与防串味/黑名单隔离。"""
    c = AppContainer.from_root(tmp_path)
    try:
        gid = "80001"
        c.config_manager.save(
            AppConfig(
                whitelist_groups=[
                    WhitelistGroup(
                        group_id=gid,
                        name="架构师交流群",
                        blocked_senders=["u_blk"],
                    )
                ]
            )
        )
        _seed_group_messages(c, gid)

        # 1) 0 Token 成员名册与门槛状态
        roster = c.profile_service.list_group_members_status(gid, min_effective_msgs=20, min_chars=300)
        by_sid = {x["sender_id"]: x for x in roster["items"]}
        assert "u_blk" not in by_sid
        assert by_sid["u1"]["qualified"] is True
        assert by_sid["u1"]["effective_msgs"] == 22
        assert by_sid["u1"]["aliases_count"] == 2
        assert by_sid["u4"]["qualified"] is False

        # 2) 0 Token 单人客观行为面板（曾用名 + 24h 分布 + 高频互动 Top 5 不含屏蔽成员）
        stats = c.profile_service.compute_member_objective_stats(gid, "u1")
        assert [a["name"] for a in stats["aliases"]] == ["老王(旧名片)", "老王架构"]
        assert sum(stats["hourly_distribution"]) == 22
        inter_ids = [x["sender_id"] for x in stats["top_interactions"]]
        assert inter_ids[0] == "u2"  # 阿泽：回他1次 + 他回2次 = 3次
        assert stats["top_interactions"][0]["total_count"] == 3
        assert "u_blk" not in inter_ids

        # 3) 0 Token 预检：默认门槛拦截 u4，开启 force 后放行；支持 Top N
        pf_block = c.profile_service.preflight(group_id=gid, sender_ids=["u4"], force=False)
        assert pf_block["runnable_count"] == 0
        assert pf_block["items"][0]["status"] == "below_threshold"

        pf_force = c.profile_service.preflight(group_id=gid, sender_ids=["u4"], force=True)
        assert pf_force["runnable_count"] == 1
        assert pf_force["items"][0]["status"] == "ready"
        assert pf_force["items"][0]["low_data"] is True

        pf_top = c.profile_service.preflight(group_id=gid, top_n=2, force=False)
        assert pf_top["runnable_count"] == 1
        assert pf_top["items"][0]["sender_id"] == "u1"

        # 4) 验证防串味语料装配与强制分析真正落库
        captured_calls = []

        async def fake_summarize_chunks(**kwargs):
            captured_calls.append(kwargs)
            return LLMResult(
                content=_sample_llm_profile_output(),
                model="mock-main",
                prompt_tokens=120,
                completion_tokens=200,
                total_tokens=320,
                duration_ms=50,
            )

        monkeypatch.setattr(c.llm_client, "summarize_chunks", fake_summarize_chunks)

        # 生成 u1 画像，核对【精选1】、【回应精选1】及屏蔽成员内容不泄露
        started_u1 = c.profile_service.start_generate(group_id=gid, sender_ids=["u1"])
        asyncio.run(c.profile_service.run_generate_task(started_u1["task_id"]))
        t1 = c.task_manager.get_task(started_u1["task_id"])
        assert t1["status"] == "done"
        joined_u1 = "\n".join(captured_calls[0]["chunks"])
        assert "【精选1】" in joined_u1
        assert "【回应精选1】" in joined_u1
        assert "屏蔽广告号的敏感词内容" not in joined_u1
        assert captured_calls[0]["task_type_prefix"] == "member_profile"

        # 无视门槛强制分析 u4
        started_u4 = c.profile_service.start_generate(group_id=gid, sender_ids=["u4"], force=True)
        asyncio.run(c.profile_service.run_generate_task(started_u4["task_id"]))
        assert c.task_manager.get_task(started_u4["task_id"])["status"] == "done"
        assert "低语料特别提醒" in captured_calls[1]["summary_prompt"]
        assert c.db.profiles.get_by_member(gid, "u4") is not None
    finally:
        c.db.close()


def test_incremental_snowball_preserves_manual_notes_and_tracks_changes(tmp_path: Path, monkeypatch):
    """验证增量滚雪球更新、水位线推进、手动备注/标签永不覆盖及全量重算保护。"""
    c = AppContainer.from_root(tmp_path)
    try:
        gid = "80002"
        c.config_manager.save(AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="投研技术群")]))
        now = _seed_group_messages(c, gid)

        calls = []

        async def fake_summarize(**kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                content = _sample_llm_profile_output(city="杭州")
            else:
                content = _sample_llm_profile_output(
                    one_liner="已转战上海的新架构负责人",
                    city="上海",
                    city_ev="2026-12-18 「刚跳槽搬回上海带团队了」",
                    change_log=[
                        {
                            "date": "2026-12-18",
                            "dimension": "所在城市 / 地区",
                            "previous": "杭州",
                            "current": "上海",
                            "evidence": "2026-12-18 「刚跳槽搬回上海带团队了」",
                        }
                    ],
                )
            return LLMResult(content=content, model="mock-deepseek", prompt_tokens=80, completion_tokens=120, total_tokens=200, duration_ms=40)

        monkeypatch.setattr(c.llm_client, "summarize_chunks", fake_summarize)

        # 初次建档 v1
        s1 = c.profile_service.start_generate(group_id=gid, sender_ids=["u1"])
        asyncio.run(c.profile_service.run_generate_task(s1["task_id"]))
        p1 = c.db.profiles.get_by_member(gid, "u1")
        assert p1["version"] == 1
        assert p1["analyzed_msg_count"] == 22

        # 写入用户手动备注、自定义标签和置顶
        c.profile_service.update_user_annotations(
            p1["id"],
            user_note="线下喝过咖啡，非常靠谱的架构师",
            user_tags=["核心好友", "架构专家"],
            pinned=True,
        )

        # 无新消息时增量预检应跳过
        pf_empty = c.profile_service.preflight(group_id=gid, sender_ids=["u1"], mode="incremental")
        assert pf_empty["runnable_count"] == 0
        assert pf_empty["items"][0]["status"] == "no_new_messages"

        # 新增 2 条发言后执行增量更新
        c.db.save_message(gid, "u1_new_1", "u1", "老王架构", "刚跳槽搬回上海带团队了，准备招两名 Rust 研发。", now + 60)
        c.db.save_message(gid, "u1_new_2", "u1", "老王架构", "上海这边通勤确实比杭州远一点，但机会多。", now + 120)

        pf_inc = c.profile_service.preflight(group_id=gid, sender_ids=["u1"], mode="incremental")
        assert pf_inc["runnable_count"] == 1
        assert pf_inc["items"][0]["effective_mode"] == "incremental"
        assert pf_inc["items"][0]["effective_msg_count"] == 2

        s2 = c.profile_service.start_generate(group_id=gid, sender_ids=["u1"], mode="incremental")
        asyncio.run(c.profile_service.run_generate_task(s2["task_id"]))

        # 验证仅向模型喂了新增 2 条消息 + 旧画像上下文（未把旧备注交给模型）
        inc_chunk = "\n".join(calls[1]["chunks"])
        assert "刚跳槽搬回上海带团队了" in inc_chunk
        assert "第1条技术干货分享" not in inc_chunk
        assert "增量滚雪球融合任务说明" in calls[1]["summary_prompt"]
        assert "线下喝过咖啡" not in calls[1]["summary_prompt"]

        p2 = c.db.profiles.get_by_member(gid, "u1")
        assert p2["version"] == 2
        assert p2["analyzed_msg_count"] == 24
        assert p2["card"]["basic_info"]["city"]["value"] == "上海"
        assert len(p2["change_log"]) == 1
        # 手动备注、自定义标签、置顶 100% 保留
        assert p2["user_note"] == "线下喝过咖啡，非常靠谱的架构师"
        assert p2["user_tags"] == ["核心好友", "架构专家"]
        assert p2["pinned"] is True

        # 全量重算同样不得覆盖手动备注与标签
        s3 = c.profile_service.start_generate(group_id=gid, sender_ids=["u1"], mode="full")
        asyncio.run(c.profile_service.run_generate_task(s3["task_id"]))
        p3 = c.db.profiles.get_by_member(gid, "u1")
        assert p3["version"] == 3
        assert p3["user_note"] == "线下喝过咖啡，非常靠谱的架构师"
        assert p3["user_tags"] == ["核心好友", "架构专家"]
        assert p3["pinned"] is True
    finally:
        c.db.close()


def test_batch_generation_cancellation_preserves_completed_members(tmp_path: Path, monkeypatch):
    """验证批量生成中途取消：已完成成员保留落库与归档，任务状态为 cancelled。"""
    c = AppContainer.from_root(tmp_path)
    try:
        gid = "80003"
        c.config_manager.save(AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="批量测试群")]))
        now = int(time.time())
        for uid, uname in [("u1", "甲"), ("u2", "乙"), ("u3", "丙")]:
            for i in range(21):
                c.db.save_message(gid, f"{uid}_{i}", uid, uname, f"{uname}的详细发言内容第{i + 1}条，用于达到活跃门槛。", now - 1000 + i * 10)

        call_count = 0
        task_id_holder = {}

        async def fake_summarize(**kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                # 在处理第 2 位成员时触发取消
                c.task_manager.request_cancel(task_id_holder["id"], "测试中途停止")
                if kwargs.get("should_cancel") and kwargs["should_cancel"]():
                    from app.services.task_manager import TaskCancelledError
                    raise TaskCancelledError("已停止")
            return LLMResult(content=_sample_llm_profile_output(), model="mock", prompt_tokens=10, completion_tokens=20, total_tokens=30, duration_ms=10)

        monkeypatch.setattr(c.llm_client, "summarize_chunks", fake_summarize)

        started = c.profile_service.start_generate(group_id=gid, sender_ids=["u1", "u2", "u3"])
        task_id_holder["id"] = started["task_id"]
        asyncio.run(c.profile_service.run_generate_task(started["task_id"]))

        task = c.task_manager.get_task(started["task_id"])
        assert task["status"] == "cancelled"
        assert len(task["completed_members"]) == 1
        assert c.db.profiles.get_by_member(gid, "u1") is not None
        assert Path(c.db.profiles.get_by_member(gid, "u1")["archive_path"]).is_file()
        assert c.db.profiles.get_by_member(gid, "u2") is None
        assert c.db.profiles.get_by_member(gid, "u3") is None
    finally:
        c.db.close()


def test_api_privacy_zip_monitor_and_maintenance_full_roundtrip(tmp_path: Path, monkeypatch):
    """验证 REST API 全链路、普通导出 ZIP 排除画像、监控 task_type 归类与 maintenance backup/check/restore。"""
    root = tmp_path / "prod"
    c = AppContainer.from_root(root)
    try:
        gid = "80004"
        c.config_manager.save(AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="隐私验收群")]))
        _seed_group_messages(c, gid)

        # Mock transport so token_usage telemetry is genuinely recorded via LLMClient!
        async def fake_chat_completion(cfg, messages, task_type="summary", group_id="", max_tokens_override=None):
            res = LLMResult(
                content=_sample_llm_profile_output(),
                model=cfg.model,
                prompt_tokens=150,
                completion_tokens=250,
                total_tokens=400,
                duration_ms=120,
            )
            c.db.record_token_usage(
                task_type=task_type,
                group_id=group_id,
                model=cfg.model,
                prompt_tokens=res.prompt_tokens,
                completion_tokens=res.completion_tokens,
                total_tokens=res.total_tokens,
                duration_ms=res.duration_ms,
            )
            return res

        monkeypatch.setattr(c.llm_client, "chat_completion", fake_chat_completion)

        app = create_app(container=c)
        with TestClient(app) as client:
            # 1) 列表与预检 API
            r_members = client.get(f"/api/profiles/groups/{gid}/members")
            assert r_members.status_code == 200
            assert r_members.json()["summary"]["qualified_members"] >= 1

            r_pf = client.post("/api/profiles/preflight", json={"group_id": gid, "sender_ids": ["u1"]})
            assert r_pf.status_code == 200
            assert r_pf.json()["runnable_count"] == 1

            # 2) 触发生成 API（TestClient 会自动运行 BackgroundTasks）
            r_gen = client.post("/api/profiles/generate", json={"group_id": gid, "sender_ids": ["u1"]})
            assert r_gen.status_code == 200
            tid = r_gen.json()["task_id"]
            t_state = client.get(f"/api/tasks/{tid}").json()
            assert t_state["status"] == "done"

            # 3) 查询工作区、编辑备注、下载 Markdown
            r_ws = client.get(f"/api/profiles/by-member?group_id={gid}&sender_id=u1")
            assert r_ws.status_code == 200
            prof = r_ws.json()["profile"]
            assert prof is not None
            pid = prof["id"]
            assert Path(prof["archive_path"]).is_file()
            assert "群友画像" in prof["archive_path"]

            r_patch = client.patch(f"/api/profiles/{pid}", json={"user_note": "重要联系人", "user_tags": ["VIP"], "pinned": True})
            assert r_patch.status_code == 200
            assert r_patch.json()["user_note"] == "重要联系人"

            r_dl = client.get(f"/api/profiles/{pid}/download")
            assert r_dl.status_code == 200
            assert "重要联系人" in r_dl.text

            # 4) 监控遥测正确识别 member_profile 分类
            r_mon = client.get("/api/monitor/overview?days=7")
            assert r_mon.status_code == 200
            cats = {x["category"]: x["label"] for x in r_mon.json()["by_task_type"]}
            assert cats.get("member_profile") == "群友画像"

            r_logs = client.get("/api/monitor/logs?task_type=member_profile*")
            assert r_logs.status_code == 200
            assert r_logs.json()["total"] >= 1

            # 5) 普通控制台 ZIP 导出默认不包含群友画像
            r_zip = client.get("/api/backup/export?include_raw=false")
            assert r_zip.status_code == 200
            with zipfile.ZipFile(io.BytesIO(r_zip.content)) as zf:
                names = zf.namelist()
                assert not any("群友画像" in n for n in names)

        # 6) maintenance.py 检查、修复与私密快照备份恢复全链路
        assert check_archives(root) == {}
        # 故意删除画像归档验证 check & repair
        Path(prof["archive_path"]).unlink()
        issues = check_archives(root)
        assert f"P{pid}" in issues
        repaired = check_archives(root, repair=True)
        assert f"P{pid}" in repaired
        assert check_archives(root) == {}

        snap = tmp_path / "private_snapshot"
        restored_root = tmp_path / "restored_prod"
        backup(root, snap)
        restore(snap, restored_root)
        assert check_archives(restored_root) == {}
        restored_db = Database(restored_root / "data" / "qq_digest.db")
        try:
            restored_prof = restored_db.profiles.get(pid)
            assert restored_prof is not None
            assert restored_prof["user_note"] == "重要联系人"
            assert Path(restored_prof["archive_path"]).is_file()
        finally:
            restored_db.close()
    finally:
        c.db.close()


def test_roster_368_members_performance_cache_and_indexed_member_lookup(tmp_path: Path):
    """验证 368 人规模下成员列表聚合性能、缓存自动失效、快速清洗等价性与纯数字 QQ 索引查询。"""
    from app.services.profile_service import _is_effective_msg, _is_effective_raw

    # 1) 快速清洗与原清洗语义完全一致
    samples = [
        {"content": "", "msg_type": "text", "reply_preview": None, "extracted_links": None},
        {"content": "[表情]", "msg_type": "sticker", "reply_preview": None, "extracted_links": None},
        {"content": "[动画表情]", "msg_type": "text", "reply_preview": None, "extracted_links": None},
        {"content": "[图片]", "msg_type": "image", "reply_preview": "老王: 看图", "extracted_links": None},
        {"content": "🐶[狗头]", "msg_type": "text", "reply_preview": None, "extracted_links": None},
        {"content": "+1", "msg_type": "text", "reply_preview": None, "extracted_links": None},
        {"content": "哈哈哈", "msg_type": "text", "reply_preview": None, "extracted_links": None},
        {"content": "正常技术讨论内容[附注]", "msg_type": "text", "reply_preview": None, "extracted_links": None},
    ]
    for sample in samples:
        expected = _is_effective_msg(sample)
        actual, ch_len = _is_effective_raw(
            sample["content"], sample["msg_type"], sample["reply_preview"], sample["extracted_links"]
        )
        assert actual is expected
        assert ch_len == (len(sample["content"].strip()) if expected else 0)

    c = AppContainer.from_root(tmp_path)
    try:
        gid = "88888"
        c.config_manager.save(AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="368人大群")]))
        now = int(time.time())
        bulk = []
        # 368 人：前 226 人各 25 条有效发言（达标），后 142 人各 3 条短发言（未达标）
        for i in range(368):
            sid = str(100000000 + i)
            count = 25 if i < 226 else 3
            for j in range(count):
                sname = f"旧名_{i}" if (i == 0 and j == 0) else f"群友_{i}"
                bulk.append(
                    {
                        "group_id": gid,
                        "message_id": f"m_{i}_{j}",
                        "sender_id": sid,
                        "sender_name": sname,
                        "content": f"成员{i}的第{j}条有效发言内容讨论架构与投资策略",
                        "timestamp": now - 10000 + j * 10 + i,
                    }
                )
        c.db.save_messages_bulk(bulk)

        # 前 10 人已建档（第 0 人留 5 条未分析新发言）
        for i in range(10):
            sid = str(100000000 + i)
            rows = c.profile_service._fetch_member_rows(c.config_manager.config.get_group(gid), sid)
            wm_row = rows[-6] if i == 0 else rows[-1]
            c.db.profiles.upsert_generated(
                group_id=gid,
                group_name="368人大群",
                sender_id=sid,
                display_name=f"群友_{i}",
                aliases=[{"name": f"群友_{i}", "first_ts": rows[0]["timestamp"], "last_ts": wm_row["timestamp"], "count": len(rows)}],
                one_liner=f"简介_{i}",
                tags=["核心"],
                card={},
                biography_md="## 人物志\n测试",
                evidences=[],
                change_log=[],
                behavior_stats={"total_msgs": len(rows), "effective_msgs": len(rows)},
                last_analyzed_msg_ts=wm_row["timestamp"],
                last_analyzed_msg_id=wm_row["id"],
                analyzed_msg_count=len(rows) - (5 if i == 0 else 0),
                analyzed_char_count=500,
                first_msg_ts=rows[0]["timestamp"],
                last_msg_ts=wm_row["timestamp"],
                model="mock",
                prompt_tokens=1,
                completion_tokens=1,
                total_tokens=2,
            )

        # 2) 冷加载 & 缓存命中耗时检查
        t0 = time.perf_counter()
        cold = c.profile_service.list_group_members_status(gid)
        cold_ms = (time.perf_counter() - t0) * 1000
        assert cold["summary"] == {"total_members": 368, "qualified_members": 226, "profiled_members": 10}
        assert len(cold["items"]) == 368
        first_item = next(x for x in cold["items"] if x["sender_id"] == "100000000")
        assert first_item["new_effective_since_profile"] == 5
        assert set(first_item["aliases"]) == {"旧名_0", "群友_0"}

        t1 = time.perf_counter()
        warm = c.profile_service.list_group_members_status(gid, filter_mode="has_new")
        warm_ms = (time.perf_counter() - t1) * 1000
        assert [x["sender_id"] for x in warm["items"]] == ["100000000"]
        assert cold_ms < 2000
        assert warm_ms < 200

        # 3) 插入新消息后聚合缓存自动失效并反映最新计数
        c.db.save_message(gid, "m_0_extra", "100000000", "群友_0_新名", "新增一条有效技术发言用于验证缓存刷新", now + 500)
        refreshed = c.profile_service.list_group_members_status(gid)
        updated_first = next(x for x in refreshed["items"] if x["sender_id"] == "100000000")
        assert updated_first["display_name"] == "群友_0_新名"
        assert updated_first["new_effective_since_profile"] == 6
        assert "群友_0_新名" in updated_first["aliases"]

        # 4) 验证纯数字 QQ 查询命中 idx_messages_sender 索引、反向回复查询命中 idx_messages_group_reply 索引
        with c.db.conn_mgr.read() as conn:
            plan = [
                r[3]
                for r in conn.execute(
                    "EXPLAIN QUERY PLAN "
                    "SELECT * FROM messages WHERE group_id = ? AND sender_id = ? "
                    "UNION ALL "
                    "SELECT * FROM messages WHERE group_id = ? AND sender_id = '' AND sender_name = ? "
                    "ORDER BY timestamp ASC, id ASC",
                    (gid, "100000001", gid, "100000001"),
                ).fetchall()
            ]
            reply_plan = [
                r[3]
                for r in conn.execute(
                    "EXPLAIN QUERY PLAN "
                    "SELECT sender_id, sender_name, COUNT(*) AS cnt "
                    "FROM messages INDEXED BY idx_messages_group_reply "
                    "WHERE group_id = ? AND reply_to_id IN (?, ?) "
                    "GROUP BY sender_id, sender_name",
                    (gid, "m_0_0", "m_0_1"),
                ).fetchall()
            ]
        assert any("idx_messages_sender" in line for line in plan)
        assert not any("SCAN messages" in line for line in plan)
        assert any("idx_messages_group_reply" in line for line in reply_plan)
    finally:
        c.db.close()
