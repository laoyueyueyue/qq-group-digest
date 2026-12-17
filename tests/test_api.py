from __future__ import annotations

import io
import time
import zipfile
from pathlib import Path

from app.config import AppConfig, WhitelistGroup
from app.container import AppContainer
from app.factory import create_app
from app.tz import fmt_ts


def test_fastapi_routes_smoke_fully_isolated(api_env, tmp_path: Path):
    client, container = api_env
    # 验证容器所有数据目录均严格隔离在 tmp_path 内，绝不触碰生产 data/
    assert str(container.paths.data_dir).startswith(str(tmp_path.resolve()))
    assert str(container.paths.archives_dir).startswith(str(tmp_path.resolve()))

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "QQ 群聊智能总结助手" in r_home.text
    assert "/static/dist/assets/" in r_home.text

    # 验证 Vite 打包生成的 JS / CSS 静态资源均可离线 200 返回
    import re

    assets = re.findall(r'(/static/dist/assets/[^"\']+)', r_home.text)
    assert len(assets) >= 2
    for asset_url in assets:
        r_asset = client.get(asset_url)
        assert r_asset.status_code == 200
        assert len(r_asset.content) > 100

    r_meta = client.get("/api/meta")
    assert r_meta.status_code == 200
    meta = r_meta.json()
    assert any(p["key"] == "kol_qa" for p in meta["style_presets"])
    assert any(tz["key"] == "Asia/Shanghai" for tz in meta["timezone_presets"])
    assert any(rm["key"] == "this_week" for rm in meta["range_modes"])

    r_dash = client.get("/api/dashboard")
    assert r_dash.status_code == 200
    payload = r_dash.json()
    assert "onebot" in payload
    assert "tokens" in payload
    assert payload["onebot"]["safe_readonly_mode"] is True

    r_cfg = client.get("/api/config")
    assert r_cfg.status_code == 200
    assert r_cfg.json()["llm"]["base_url"] == "http://127.0.0.1:3425/v1"

    r_bad_avatar = client.get("/api/avatar/not_a_qq")
    assert r_bad_avatar.status_code == 400

    r_bk = client.get("/api/backup/status")
    assert r_bk.status_code == 200
    assert "reminder_days" in r_bk.json()

    r_zip = client.get("/api/backup/export?include_raw=true")
    assert r_zip.status_code == 200
    assert r_zip.headers["content-type"] == "application/zip"
    assert r_zip.content[:2] == b"PK"


def test_sender_whitelist_api_endpoints(api_env):
    client, container = api_env
    gid = "888002"
    container.config_manager.save(
        AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="API测试群", enabled=True)])
    )
    now = int(time.time())
    container.db.save_message(gid, "m1", "30001", "路人乙", "提问：怎么配代理？", now - 30)
    container.db.save_message(gid, "m2", "30002", "技术大佬", "看文档配本地 3425 端口就行。", now - 10, reply_to_id="m1")

    r_mem = client.get(f"/api/groups/{gid}/members")
    assert r_mem.status_code == 200
    assert len(r_mem.json()["members"]) == 2

    r_put = client.put(
        f"/api/groups/{gid}/allowed-senders",
        json={"allowed_senders": ["30002", "30002", " "]},
    )
    assert r_put.status_code == 200
    assert r_put.json()["allowed_senders"] == ["30002"]
    assert r_put.json()["stats"]["total_messages_7d"] == 1
    assert r_put.json()["stats"]["total_messages_unfiltered"] == 2

    r_msg = client.get(f"/api/groups/{gid}/messages")
    assert r_msg.status_code == 200
    payload = r_msg.json()
    assert payload["sender_whitelist_active"] is True
    assert len(payload["items"]) == 1
    assert payload["items"][0]["sender_id"] == "30002"
    assert "路人乙" in (payload["items"][0]["reply_preview"] or "")

    r_all = client.get(f"/api/groups/{gid}/messages?include_all=true")
    assert r_all.status_code == 200
    assert len(r_all.json()["items"]) == 2

    r_prompt = client.get("/api/config/default-prompt")
    assert r_prompt.status_code == 200
    p_data = r_prompt.json()
    assert "不要输出一级标题" in p_data["summary_prompt"]
    assert "问答因果" in p_data["map_prompt"]
    assert any(item["key"] == "kol_qa" for item in p_data["style_presets"])


def test_group_reorder_and_dashboard_recent_archives(api_env, tmp_path: Path):
    client, container = api_env
    container.config_manager.save(
        AppConfig(
            whitelist_groups=[
                WhitelistGroup(group_id="g1", name="群一", enabled=True),
                WhitelistGroup(group_id="g2", name="群二", enabled=True),
                WhitelistGroup(group_id="g3", name="群三", enabled=True),
            ]
        )
    )
    now = int(time.time())
    sid = container.db.save_summary_record(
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

    r_re = client.put("/api/groups/reorder", json={"group_ids": ["g3", "g2", "g1"]})
    assert r_re.status_code == 200
    assert r_re.json()["order"] == ["g3", "g2", "g1"]

    r_dash = client.get("/api/dashboard")
    assert r_dash.status_code == 200
    dash = r_dash.json()
    assert [g["group_id"] for g in dash["groups"]] == ["g3", "g2", "g1"]
    g2_card = next(g for g in dash["groups"] if g["group_id"] == "g2")
    assert g2_card["latest_summary_id"] == sid
    assert g2_card["latest_summary_date"] == "2026-12-12"
    assert len(dash["recent_archives"]) == 1
    assert dash["recent_archives"][0]["id"] == sid


def test_overlap_guard_api(api_env, tmp_path: Path):
    client, container = api_env
    gid = "ov_group"
    container.config_manager.save(
        AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="重叠检测群", enabled=True)])
    )
    tz = container.config_manager.config.timezone
    now = int(time.time())
    yday_ts = now - 86400
    yday_str = fmt_ts(yday_ts, "%Y-%m-%d", tz)
    today_str = fmt_ts(now, "%Y-%m-%d", tz)

    container.db.save_message(gid, "m_old", "u1", "老王", "昨天的重要观点", yday_ts)
    container.db.save_message(gid, "m_new", "u2", "阿泽", "今天的未读新观点", now - 10)
    container.db.save_summary_record(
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
    container.db.update_last_summary_ts(gid, yday_ts + 600)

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

    r_inc = client.post("/api/summarize/check", json={"group_id": gid, "range_mode": "incremental"})
    assert r_inc.status_code == 200
    assert r_inc.json()["should_warn"] is False
    assert r_inc.json()["message_count"] == 1


def test_config_atomic_save_and_partial_patch_preserves_runtime_fields(api_env):
    client, container = api_env
    init_cfg = container.config_manager.config
    init_cfg.schedule.last_backup_ts = 1765000000
    init_cfg.schedule.backup_snooze_until_ts = 1765086400
    init_cfg.map_prompt = "自定义保留的MapPrompt"
    container.config_manager.save(init_cfg)

    assert list(container.paths.config_path.parent.glob("*.tmp")) == []

    r = client.patch(
        "/api/config",
        json={
            "llm": {"temperature": 0, "model": "deepseek-chat"},
            "schedule": {"cleanup_hour": 0, "auto_summary_hour": 0, "retention_days": 30},
        },
    )
    assert r.status_code == 200
    saved = r.json()["config"]
    assert saved["llm"]["temperature"] == 0.0
    assert saved["schedule"]["cleanup_hour"] == 0
    assert saved["schedule"]["auto_summary_hour"] == 0
    assert saved["schedule"]["retention_days"] == 30
    assert saved["schedule"]["last_backup_ts"] == 1765000000
    assert saved["schedule"]["backup_snooze_until_ts"] == 1765086400
    assert saved["map_prompt"] == "自定义保留的MapPrompt"

    r_bad = client.patch("/api/config", json={"schedule": {"cleanup_hour": 99}})
    assert r_bad.status_code == 422


def test_backup_status_readonly_and_zip_contents(tmp_path: Path, monkeypatch):
    container = AppContainer.from_root(tmp_path)
    assert container.config_manager.config.schedule.last_backup_ts == 0

    now = int(time.time())
    md_dir = container.paths.archives_dir / "测试群_g1"
    md_dir.mkdir(parents=True, exist_ok=True)
    md_file = md_dir / "2026-12-12.md"
    md_file.write_text("# 测试归档", encoding="utf-8")

    container.db.save_message("g1", "m1", "u1", "老陈", "归档备份测试消息", now - 60)
    container.db.save_summary_record(
        group_id="g1",
        group_name="测试群",
        summary_date="2026-12-12",
        start_ts=now - 3600,
        end_ts=now,
        message_count=1,
        cleaned_count=1,
        model="mock",
        prompt_tokens=10,
        completion_tokens=10,
        total_tokens=20,
        archive_path=str(md_file),
        content="很长的正文",
    )

    save_calls = []
    orig_save = container.config_manager.save
    monkeypatch.setattr(container.config_manager, "save", lambda cfg: (save_calls.append(cfg), orig_save(cfg))[1])
    monkeypatch.setattr(
        container.db,
        "list_summaries",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("get_status 不应调用 list_summaries")),
    )

    status = container.backup_service.get_status()
    assert status["archive_count"] == 1
    assert save_calls == []

    # 验证 ZIP 打包内容完整
    zip_bytes, _, _ = container.backup_service.build_backup_zip(include_raw=True)
    with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
        names = zf.namelist()
        assert any(n.endswith("2026-12-12.md") for n in names)
        assert any(n.startswith("raw_messages/") and n.endswith(".txt") for n in names)


def test_async_summarize_dedup_and_cancel_endpoint(api_env):
    client, container = api_env
    gid = "g_dedup"
    container.config_manager.save(
        AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="防重测试群", enabled=True)])
    )
    # 预先放入一个运行中的总结任务
    active_tid = container.digest_service.create_task(gid, "防重测试群", "today")

    # 再次异步触发同群总结应复用已有任务 ID，不产生重复后台任务
    r_dup = client.post("/api/summarize", json={"group_id": gid, "range_mode": "today", "async_mode": True})
    assert r_dup.status_code == 200
    assert r_dup.json()["task_id"] == active_tid
    assert r_dup.json()["already_running"] is True

    # 通过统一接口查询与取消任务
    r_get = client.get(f"/api/tasks/{active_tid}")
    assert r_get.status_code == 200
    assert r_get.json()["status"] == "running"

    r_cancel = client.post(f"/api/tasks/{active_tid}/cancel")
    assert r_cancel.status_code == 200
    assert container.task_manager.is_cancelled(active_tid) is True


def test_cross_group_fts5_search_and_archive_qa_count_badge(api_env, tmp_path: Path):
    client, container = api_env
    container.config_manager.save(
        AppConfig(
            whitelist_groups=[
                WhitelistGroup(group_id="g_pig", name="养猪群", enabled=True, allowed_senders=["1001"]),
                WhitelistGroup(group_id="g_tech", name="AI技术群", enabled=True),
            ]
        )
    )
    now = int(time.time())
    # g_pig：1001 在白名单，1002 不在白名单
    container.db.save_message("g_pig", "m1", "1001", "大佬A", "东瑞股份在能繁母猪去化周期弹性很大", now - 120)
    container.db.save_message("g_pig", "m2", "1002", "路人B", "能繁母猪我也不懂", now - 110)
    # g_tech：无白名单限制
    container.db.save_message("g_tech", "m3", "2001", "极客C", "腾讯混元与AI资本开支分析报告", now - 60)

    sid = container.db.save_summary_record(
        group_id="g_pig",
        group_name="养猪群",
        summary_date="2026-12-12",
        start_ts=now - 3600,
        end_ts=now,
        message_count=2,
        cleaned_count=2,
        model="deepseek-chat",
        prompt_tokens=50,
        completion_tokens=30,
        total_tokens=80,
        archive_path=str(tmp_path / "pig.md"),
        content="## 💡 核心干货\n能繁母猪去化与东瑞风控拆解。",
        range_mode="today",
    )
    sess = container.db.qa.create_session(
        title="能繁母猪口径追问",
        source_type="summary_quote",
        summary_id=sid,
        group_ids=["g_pig"],
        quoted_text="收储、冻库库存与终端消费口径如何统一？",
    )
    container.db.qa.add_message(sess["id"], role="assistant", content="建议以农业农村部能繁母猪数据为核心口径。")

    # 1) 归档列表应省略大正文 content，并附带 qa_count 徽章数
    r_list = client.get("/api/archives")
    assert r_list.status_code == 200
    items = r_list.json()["items"]
    assert len(items) == 1
    assert "content" not in items[0]
    assert items[0]["qa_count"] == 1

    # 归档详情仍返回完整正文
    r_detail = client.get(f"/api/archives/{sid}")
    assert r_detail.status_code == 200
    assert "东瑞风控拆解" in r_detail.json()["content"]

    # 2) 跨群 FTS5 检索（3字词“能繁母猪”）：同时命中消息（遵守白名单过滤路人B）、归档日报与历史问答
    r_search = client.get("/api/search", params={"q": "能繁母猪", "scope": "all"})
    assert r_search.status_code == 200
    sdata = r_search.json()
    assert len(sdata["messages"]) == 1
    assert sdata["messages"][0]["sender_id"] == "1001"  # 路人B被白名单屏蔽
    assert len(sdata["summaries"]) == 1
    assert len(sdata["qa_sessions"]) == 1

    # 3) 2字短词跨群检索（“腾讯”仅在 g_tech，“东瑞”仅在 g_pig）
    r_short = client.get("/api/search", params={"q": "腾讯", "scope": "messages"})
    assert r_short.status_code == 200
    assert len(r_short.json()["messages"]) == 1
    assert r_short.json()["messages"][0]["group_id"] == "g_tech"

    r_multi = client.get("/api/search", params={"q": "东瑞 腾讯", "scope": "messages", "group_ids": "g_pig,g_tech"})
    assert r_multi.status_code == 200
    assert len(r_multi.json()["messages"]) == 2


def test_sync_group_members_from_onebot_merges_silent_members(api_env, monkeypatch):
    client, container = api_env
    gid = "90001"
    container.config_manager.save(
        AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="测试群", enabled=True)])
    )
    now = int(time.time())
    container.db.save_message(gid, "m1", "1001", "老发言人", "我已经发过言了", now - 60)

    # 1) 未连接 OneBot 时应返回友好 400 提示
    r_unconn = client.post(f"/api/groups/{gid}/members/sync")
    assert r_unconn.status_code == 400
    assert "尚未连接" in r_unconn.json()["detail"]

    # 2) 模拟 OneBot 已连接并返回包含未发言成员 1002 的完整群名册
    monkeypatch.setattr(type(container.onebot_hub.transport), "is_connected", property(lambda self: True))

    async def fake_call_action(action, params, timeout=15.0):
        assert action == "get_group_member_list"
        assert params["group_id"] == 90001
        return {
            "status": "ok",
            "data": [
                {"user_id": 1001, "card": "老发言人-群名片", "nickname": "老王", "role": "admin", "last_sent_time": now - 60},
                {"user_id": 1002, "card": "潜水大佬", "nickname": "阿杰", "role": "member", "last_sent_time": 0},
            ],
        }

    monkeypatch.setattr(container.onebot_hub, "call_action", fake_call_action)

    r_sync = client.post(f"/api/groups/{gid}/members/sync")
    assert r_sync.status_code == 200
    sdata = r_sync.json()
    assert sdata["ok"] is True
    assert sdata["qq_roster_synced"] is True
    assert sdata["qq_member_count"] == 2
    ids = [m["sender_id"] for m in sdata["members"]]
    assert ids == ["1001", "1002"]  # 本地发过言的排在前面，潜水成员也能搜到
    silent = sdata["members"][1]
    assert silent["sender_name"] == "潜水大佬"
    assert silent["nickname"] == "阿杰"
    assert silent["msg_count"] == 0

    # 3) 再次打开 GET /members 应自动复用已同步的群名册缓存
    r_list = client.get(f"/api/groups/{gid}/members")
    assert r_list.status_code == 200
    assert r_list.json()["qq_roster_synced"] is True
    assert len(r_list.json()["members"]) == 2


def test_preview_messages_supports_up_to_10000_limit(api_env, monkeypatch):
    client, container = api_env
    captured = []
    orig_get = container.db.get_recent_messages

    def spy_get(group_id, limit=100, allowed_senders=None):
        captured.append(limit)
        return orig_get(group_id, limit=limit, allowed_senders=allowed_senders)

    monkeypatch.setattr(container.db, "get_recent_messages", spy_get)

    assert client.get("/api/groups/90001/messages?limit=5000").status_code == 200
    assert client.get("/api/groups/90001/messages?limit=10000").status_code == 200
    assert client.get("/api/groups/90001/messages?limit=99999").status_code == 200
    assert captured == [5000, 10000, 10000]
