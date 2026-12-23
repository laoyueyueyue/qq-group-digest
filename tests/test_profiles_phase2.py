from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import time
import zipfile
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import AppConfig, WhitelistGroup
from app.container import AppContainer
from app.database import Database
from app.factory import create_app
from app.llm import LLMResult
from app.maintenance import backup, check_archives, restore
from app.services.profile_service import parse_profile_llm_output
from app.storage.migrations import LATEST_SCHEMA_VERSION, MIGRATIONS
from test_profiles import _sample_llm_profile_output


def output():
    raw = _sample_llm_profile_output(one_liner="在杭州做后端，正在自学 Rust")
    differences = [{"group_id": "a", "summary": "分享 Rust 入门笔记"},
                   {"group_id": "b", "summary": "关注天气和户外徒步"}]
    return raw.replace('"tags":', '"group_differences": ' + json.dumps(differences) + ', "tags":', 1)


def seed(c, gid, sid, name):
    data = parse_profile_llm_output(output())
    pid = c.db.profiles.upsert_generated(
        **data, group_id=gid, group_name=gid.upper(), sender_id=sid, display_name=name,
        aliases=[{"name": name + "旧名"}], behavior_stats={"total_msgs": 55},
        last_analyzed_msg_ts=5, last_analyzed_msg_id=1, analyzed_msg_count=20, analyzed_char_count=500,
        first_msg_ts=1, last_msg_ts=5, model="mock", prompt_tokens=10, completion_tokens=2, total_tokens=12,
    )
    c.profile_service._sync_archive(c.db.profiles.get(pid))
    return pid


@pytest.fixture
def container(tmp_path):
    c = AppContainer.from_root(tmp_path / "prod")
    cfg = AppConfig(whitelist_groups=[WhitelistGroup(group_id=g, name=g.upper(), auto_profile=True,
                                                     blocked_senders=["屏蔽"]) for g in ("a", "b")])
    cfg.llm.model = "main-model"
    cfg.llm.map_model = "other-map"
    cfg.schedule.auto_profile_enabled = True
    cfg.schedule.auto_profile_min_new_msgs = 2
    c.config_manager.save(cfg)
    seed(c, "a", "10001", "晓星")
    seed(c, "b", "10001", "星星")
    seed(c, "a", "10002", "小王")
    try:
        yield c
    finally:
        c.db.close()


def test_migrate_v8_to_v9(tmp_path):
    path = tmp_path / "v8.sqlite"
    with closing(sqlite3.connect(path)) as db:
        for n, migration in MIGRATIONS:
            if n == 9:
                break
            migration(db)
            db.execute(f"PRAGMA user_version={n}")
        db.execute("INSERT INTO member_profiles(group_id,sender_id,user_note,created_at,updated_at)"
                   " VALUES('g','12345','旧档案',1,1)")
        db.commit()
    db = Database(path)
    try:
        assert db.get_schema_version() == LATEST_SCHEMA_VERSION
        assert db.profiles.search(["旧档案"])[0]["user_note"] == "旧档案"
        assert not db.profiles.count_cross_group()
    finally:
        db.close()


def test_cross_api_fts_search_qa_and_maintenance(container, monkeypatch, tmp_path):
    c = container
    calls = []

    async def chat(**kwargs):
        calls.append(kwargs)
        return LLMResult(content=output(), model=kwargs["cfg"].model, total_tokens=35)

    monkeypatch.setattr(c.llm_client, "chat_completion", chat)
    c.profile_service.update_user_annotations(1, user_note="仅限自己阅读")
    for gid in ("a", "b"):
        c.db.save_message(gid, "r1", "alias", "晓星", "我也叫这个名字", int(time.time()))
    url = "/api/profiles/cross-group"
    with TestClient(create_app(container=c)) as client:
        items = client.get(url + "/candidates").json()["items"]
        assert len(items) == 1 and items[0]["profile_count"] == 2
        assert client.post(url + "/generate", json={"sender_id": "alias"}).status_code == 400
        assert client.post(url + "/generate", json={"sender_id": "10002"}).status_code == 400
        for i in range(2):
            r = client.post(url + "/generate", json={"sender_id": "10001"}).json()
            task = client.get("/api/tasks/" + r["task_id"]).json()
            assert task["status"] == "done", task
            assert calls[-1]["task_type"] == "member_profile_cross_merge"
            assert calls[-1]["cfg"].model == "main-model"
            assert "仅限自己阅读" not in str(calls[-1]["messages"])
            item = client.get(url + "/by-sender/10001").json()
            assert item["version"] == i + 1 and len(item["group_differences"]) == 2
            if i == 0:
                assert client.patch(url + "/1", json={"user_note": "跨群独有", "user_tags": ["单独标签"],
                                                      "pinned": True}).status_code == 200
        assert item["user_tags"] == ["单独标签"] and item["pinned"] and item["user_note"] == "跨群独有"
        assert client.get(url + "?pinned_only=true").json()["total"] == 1
        assert "各群表现与身份差异" in client.get(url + "/1/download").text
        for scope in ("profiles", "all"):
            hits = client.get("/api/search", params={"q": "Rust", "scope": scope}).json()["profiles"]
            assert len(hits) == 4 and sum(p["cross_group"] for p in hits) == 1
        assert not client.get("/api/search?q=跨群独有&group_ids=a").json()["profiles"]
        assert len(client.get("/api/search?q=杭州&scope=profiles&group_ids=a").json()["profiles"]) == 2
        for mode, query, gids, expected in [("cross_group", "群里谁懂 Rust", [], 4),
                                            ("hybrid", "谁在杭州做后端", ["a"], 2)]:
            text, refs = c.qa_service._build_context_bundle({"group_ids": gids}, query, context_mode=mode)
            assert refs["matched_profiles"] == expected and "自述" in text
            assert ("跨群独有" in text) == (mode == "cross_group")
        idx = client.get("/api/profiles/mini-index?group_id=a").json()
        assert idx["by_name"]["a"]["晓星旧名"] == "10001"
        assert "晓星" not in idx["by_name"]["a"]
        assert idx["by_sender_id"]["a"]["10001"]["has_cross_group"]
        assert client.post("/api/profiles/compare", json={"profile_ids": [1, 1]}).status_code == 400
        assert "后端架构" in client.post("/api/profiles/compare", json={"profile_ids": [1, 3]}).json()["common_tags"]
        assert len(calls) == 2
        raw = c.backup_service.build_backup_zip()[0]
        assert not any("群友画像" in n for n in zipfile.ZipFile(io.BytesIO(raw)).namelist())
        assert not check_archives(tmp_path / "prod")
        path = Path(item["archive_path"])
        path.write_text("用户另存", encoding="utf8")
        assert "C1" in check_archives(tmp_path / "prod", repair=True)
        assert path.read_text(encoding="utf8") == "用户另存"
        assert not check_archives(tmp_path / "prod")
        backup(tmp_path / "prod", tmp_path / "snap")
        restore(tmp_path / "snap", tmp_path / "restored")
        assert not check_archives(tmp_path / "restored")
        restored = AppContainer.from_root(tmp_path / "restored")
        try:
            assert not restored.config_manager.config.schedule.auto_profile_enabled
            assert not any(g.auto_profile for g in restored.config_manager.config.whitelist_groups)
            row = restored.db.profiles.search_cross_group(["跨群独有"])[0]
            assert Path(row["archive_path"]).is_relative_to(tmp_path / "restored")
        finally:
            restored.db.close()
        group = c.config_manager.config.get_group("b")
        group.blocked_senders.append("10001")
        assert not client.get("/api/search?q=跨群独有").json()["profiles"]
        assert client.get(url + "/1").status_code == 404
        group.blocked_senders.clear()
        assert client.delete(url + "/1").status_code == 200
        assert not c.db.profiles.search_cross_group(["跨群独有"])


def test_graph_and_cancel(container):
    c = container
    for i, (sid, name, parent) in enumerate([
        ("10001", "晓星", None), ("10002", "小王", "0"), ("10001", "晓星", "1"),
        ("10001", "晓星", "0"), ("10003", "屏蔽", "0"), ("10002", "小王", "2"),
    ]):
        c.db.save_message("a", str(i), sid, name, "一段回复", 100+i, reply_to_id=parent)
    g = c.profile_service.compute_interaction_graph("a", 1, 24)
    assert len(g["nodes"]) == 2
    assert g["edges"] == [{"source": "10001", "target": "10002", "weight": 3, "a_to_b": 1, "b_to_a": 2}]
    tid = c.cross_profiles.start("10001")["task_id"]
    c.task_manager.request_cancel(tid)
    asyncio.run(c.cross_profiles.run(tid))
    assert c.task_manager.get_task(tid)["status"] == "cancelled"
    assert not c.db.profiles.count_cross_group()


def add_new(c, sid, count, content="我在杭州学习 Rust 编程"):
    for i in range(count):
        c.db.save_message("a", sid + str(i), sid, "群友" + sid, content + str(i), 1000 + i)


def test_refresh_deepseek_only_unlimited_and_scheduler(container, monkeypatch):
    c = container
    calls = []
    cfg = c.config_manager.config
    cfg.llm.chunk_max_chars = 3000
    c.profile_service.update_user_annotations(1, user_note="保留", user_tags=["留存"])
    add_new(c, "10001", 2)
    add_new(c, "10002", 6, "学习 Rust 项目实践" * 140)
    add_new(c, "99999", 3)

    async def fake(**kw):
        calls.append((kw["task_type"], kw["cfg"].model))
        return LLMResult(content=output(), model=kw["cfg"].model, total_tokens=70000)

    monkeypatch.setattr(c.llm_client, "chat_completion", fake)
    scheduler = c.digest_scheduler

    async def run():
        scheduler.start()
        try:
            assert scheduler.scheduler.get_job("auto_profile_refresh")
            return await scheduler.run_auto_profile_refresh()
        finally:
            scheduler.shutdown()

    result = asyncio.run(run())
    assert result["refreshed"] == 2 and result["tokens_used"] == len(calls)*70000, result
    assert {t for t, _ in calls} == {"member_profile_map", "member_profile_reduce", "member_profile_direct"}
    assert all(m == "workbuddy/deepseek-v4.1-flash" for _, m in calls)
    assert cfg.llm.model == "main-model" and cfg.llm.map_model == "other-map"
    assert c.db.profiles.get(1)["user_note"] == "保留"
    assert c.db.profiles.get(1)["user_tags"] == ["留存"]
    assert not c.db.profiles.get_by_member("a", "99999")
    assert asyncio.run(c.profile_service.run_scheduled_auto_refresh())["refreshed"] == 0


def test_bad_refresh_preserves_watermark_and_limit(container, monkeypatch):
    c = container
    cfg = c.config_manager.config
    cfg.schedule.auto_profile_max_members_per_run = 1
    for sid in ("10001", "10002"):
        add_new(c, sid, 2)
    calls = []

    async def invalid(**kw):
        calls.append((kw["task_type"], kw["cfg"].model))
        return LLMResult(content="格式错误", model=kw["cfg"].model, total_tokens=1)

    monkeypatch.setattr(c.llm_client, "chat_completion", invalid)
    with TestClient(create_app(container=c)) as client:
        tid = client.post("/api/profiles/auto-refresh/run-now").json()["task_id"]
        task = client.get("/api/tasks/" + tid).json()
        assert task["status"] == "failed" and task["result"]["stopped_reason"] == "member_limit"
        assert task["result"]["tokens_used"] == 2
        assert calls == [(k, cfg.schedule.auto_profile_model) for k in ("member_profile_direct", "member_profile_repair")]
        assert all(c.db.profiles.get(i)["last_analyzed_msg_ts"] == 5 for i in (1, 3))
        c.config_manager.config.schedule.auto_profile_model = "main-model"
        assert asyncio.run(c.profile_service.run_scheduled_auto_refresh())["failed"]
        assert len(calls) == 2


def test_refresh_opt_in_conflicts_and_unavailable_model(container, monkeypatch):
    c = container
    svc = c.profile_service
    cfg = c.config_manager.config
    calls = []

    async def unavailable(**kw):
        calls.append(kw["cfg"].model)
        raise RuntimeError("DeepSeek unavailable")

    monkeypatch.setattr(c.llm_client, "chat_completion", unavailable)
    add_new(c, "10001", 1)
    assert asyncio.run(svc.run_scheduled_auto_refresh())["refreshed"] == 0
    c.db.save_message("a", "another", "10001", "晓星", "这里是一条有效新消息", 1300)
    cfg.schedule.auto_profile_enabled = False
    assert asyncio.run(svc.run_scheduled_auto_refresh())["stopped_reason"] == "disabled"
    cfg.schedule.auto_profile_enabled = True
    group = cfg.get_group("a")
    group.auto_profile = False
    assert asyncio.run(svc.run_scheduled_auto_refresh())["refreshed"] == 0
    group.auto_profile = True
    tid = c.task_manager.create_task(kind="member_profile", group_id="a", group_name="A")
    assert asyncio.run(svc.run_scheduled_auto_refresh())["skipped"] == 1
    c.task_manager.update_task(tid, status="done")
    assert not calls
    result = asyncio.run(svc.run_scheduled_auto_refresh())
    assert result["failed"][0]["error"] == "DeepSeek unavailable"
    assert calls == [cfg.schedule.auto_profile_model]
    assert c.db.profiles.get(1)["version"] == 1


def test_refresh_repair_preserves_history_and_cancel(container, monkeypatch):
    c = container
    add_new(c, "10001", 2)
    add_new(c, "10002", 2)
    calls = []
    first = c.profile_service.start_refresh()
    assert c.profile_service.start_refresh()["already_running"]

    async def chat(**kw):
        calls.append(kw["task_type"])
        if len(calls) == 3:
            c.task_manager.request_cancel(first["task_id"])
        if len(calls) == 1:
            content = "缺少定界符"
        else:
            content = _sample_llm_profile_output(city="", city_conf="unknown", city_ev="")
        return LLMResult(content=content, model=kw["cfg"].model, total_tokens=100)

    monkeypatch.setattr(c.llm_client, "chat_completion", chat)
    result = asyncio.run(c.profile_service.run_scheduled_auto_refresh(first["task_id"]))
    assert result["refreshed"] == 1 and result["tokens_used"] == 300
    assert result["stopped_reason"] == "cancelled"
    assert calls[1] == "member_profile_repair"
    profiles = [c.db.profiles.get(pid) for pid in [1, 3]]
    assert sorted(p["version"] for p in profiles) == [1, 2]
    assert all(p["card"]["basic_info"]["city"]["value"] == "杭州" for p in profiles)


def test_single_group_qa_profile_sources_respect_allowed_and_blocked(container, monkeypatch):
    from app.llm import LLMStreamEvent

    c = container
    group = c.config_manager.config.get_group("a")
    group.allowed_senders = ["10001"]
    group.blocked_senders = ["10002"]
    assert len(c.search_service.search("杭州", group_ids=["a"], respect_sender_whitelist=False)["profiles"]) == 1
    contexts = []

    async def fake_stream(**kw):
        contexts.append(kw["messages"])
        yield LLMStreamEvent(kind="content", delta="根据长期画像，晓星在学习 Rust。")
        yield LLMStreamEvent(kind="done", result=LLMResult(content="测试结果", model=kw["cfg"].model))

    monkeypatch.setattr(c.llm_client, "stream_chat_completion", fake_stream)

    async def ask():
        s = c.qa_service.create_session(source_type="group_qa", group_ids=["a"], context_mode="chat_strict")
        return [e async for e in c.qa_service.stream_turn(s["id"], "群里谁懂 Rust？")]

    events = asyncio.run(ask())
    assert events[-1]["assistant_message"]["context_refs"]["matched_profiles"] == 1
    assert "晓星" in str(contexts) and "小王" not in str(contexts) and "星星" not in str(contexts)


def test_interaction_replies_bidirectional_pagination_and_blocked(container):
    c = container
    # 构造双向互回 + 自回 + 屏蔽成员回复
    msgs = [
        ("m0", "10001", "晓星", "今天有人研究异步图谱吗？", 1000, None),
        ("m1", "10002", "小王", "我在看力导向布局，弹性手感挺好", 1010, "m0"),
        ("m2", "10001", "晓星", "要不要再加一个 3D 星空视角？", 1020, "m1"),
        ("m3", "10001", "晓星", "自己补充一条", 1025, "m0"),
        ("m4", "10003", "屏蔽", "屏蔽成员的回复不应可见", 1028, "m0"),
        ("m5", "10002", "小王", "好主意，点击连线还能看原话！", 1030, "m2"),
    ]
    for mid, sid, name, content, ts, parent in msgs:
        c.db.save_message("a", mid, sid, name, content, ts, reply_to_id=parent)

    with TestClient(create_app(container=c)) as client:
        # 默认时间正序，双向互回共 3 条：b->a 2 条，a->b 1 条
        res = client.get(
            "/api/profiles/groups/a/interaction-replies",
            params={"member_a": "10001", "member_b": "10002"},
        )
        assert res.status_code == 200
        body = res.json()
        assert body["group_id"] == "a"
        assert body["total"] == 3
        assert body["a_to_b"] == 1
        assert body["b_to_a"] == 2
        assert body["has_more"] is False
        assert [x["message_id"] for x in body["items"]] == ["m1", "m2", "m5"]
        assert [x["direction"] for x in body["items"]] == ["b_to_a", "a_to_b", "b_to_a"]
        assert body["items"][0]["from_name"] == "小王"
        assert body["items"][0]["to_name"] == "晓星"
        assert body["items"][0]["target_content"] == "今天有人研究异步图谱吗？"
        assert body["items"][0]["target_row_id"] > 0

        # 倒序 + 分页
        page1 = client.get(
            "/api/profiles/groups/a/interaction-replies",
            params={"member_a": "10001", "member_b": "10002", "order": "desc", "limit": 2, "offset": 0},
        ).json()
        assert [x["message_id"] for x in page1["items"]] == ["m5", "m2"]
        assert page1["has_more"] is True

        page2 = client.get(
            "/api/profiles/groups/a/interaction-replies",
            params={"member_a": "10001", "member_b": "10002", "order": "desc", "limit": 2, "offset": 2},
        ).json()
        assert [x["message_id"] for x in page2["items"]] == ["m1"]
        assert page2["has_more"] is False

        # 同成员查询或命中屏蔽名单均拒绝
        assert client.get(
            "/api/profiles/groups/a/interaction-replies",
            params={"member_a": "10001", "member_b": "10001"},
        ).status_code == 400
        assert client.get(
            "/api/profiles/groups/a/interaction-replies",
            params={"member_a": "10001", "member_b": "10003"},
        ).status_code == 400


def test_mini_index_unprofiled_fallback_and_member_history(container):
    c = container
    # 给已建档成员补充备注与真实消息，并添加未建档成员、屏蔽成员及无画像群成员
    c.profile_service.update_user_annotations(1, user_note="核心后端大佬，回复质量很高")
    c.db.save_message("a", "mh1", "10001", "晓星", "这是晓星的本地发言一", 2001)
    c.db.save_message("a", "mh2", "10001", "晓星", "这是晓星的本地发言二", 2002)
    c.db.save_message("a", "mh3", "288888", "首阳二一", "还未建档但很活跃的发言", 2003)
    c.db.save_message("a", "mh4", "288888", "首阳二一", "第二条本地发言", 2004)
    c.db.save_message("a", "mh5", "399999", "屏蔽", "被屏蔽成员不应出现在索引和历史", 2005)
    # 建一个 0 画像的群，验证仍会返回未建档群友兜底索引
    cfg = c.config_manager.config
    cfg.whitelist_groups.append(WhitelistGroup(group_id="c", name="纯新群"))
    c.config_manager.save(cfg)
    c.db.save_message("c", "mc1", "556677", "新群友", "大家好", 2010)

    with TestClient(create_app(container=c)) as client:
        idx_a = client.get("/api/profiles/mini-index?group_id=a").json()
        prof = idx_a["by_sender_id"]["a"]["10001"]
        assert prof["has_profile"] is True
        assert prof["sender_id"] == "10001"
        assert prof["user_note"] == "核心后端大佬，回复质量很高"
        assert prof["msg_count"] == 2
        assert len(prof["facts"]) <= 2

        unprof = idx_a["by_sender_id"]["a"]["288888"]
        assert unprof["has_profile"] is False
        assert unprof["sender_id"] == "288888"
        assert unprof["display_name"] == "首阳二一"
        assert unprof["msg_count"] == 2
        assert idx_a["by_name"]["a"]["首阳二一"] == "288888"
        assert "399999" not in idx_a["by_sender_id"]["a"]
        assert "屏蔽" not in idx_a["by_name"]["a"]

        # 0 画像群同样返回未建档成员兜底
        idx_c = client.get("/api/profiles/mini-index?group_id=c").json()
        assert idx_c["by_sender_id"]["c"]["556677"]["has_profile"] is False
        assert idx_c["by_name"]["c"]["新群友"] == "556677"

        # 任意未屏蔽成员均可查询 member-history（无需加入精选）
        mh = client.get("/api/groups/a/member-history", params={"sender": "288888"}).json()
        assert mh["total"] == 2
        assert [m["message_id"] for m in mh["items"]] == ["mh3", "mh4"]
        # 关键字过滤生效
        mh_kw = client.get("/api/groups/a/member-history", params={"sender": "288888", "keyword": "第二条"}).json()
        assert mh_kw["total"] == 1
        # 屏蔽成员历史为空
        mh_blocked = client.get("/api/groups/a/member-history", params={"sender": "399999"}).json()
        assert mh_blocked["total"] == 0
        # 原有 featured-history 仍对非精选成员返回 404
        assert client.get("/api/groups/a/featured-history", params={"sender": "288888"}).status_code == 404
