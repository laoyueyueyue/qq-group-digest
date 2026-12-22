from __future__ import annotations

import asyncio
import time
from pathlib import Path

from app.config import AppConfig, ConfigManager, WhitelistGroup
from app.database import Database
from app.llm import LLMClient
from app.onebot import OneBotHub
from app.service import DigestService


def test_onebot_whitelist_and_safe_readonly_guard(tmp_path: Path):
    cfg_mgr = ConfigManager(tmp_path / "cfg.json")
    cfg = AppConfig(
        whitelist_groups=[WhitelistGroup(group_id="666", name="测试白名单群", enabled=True)],
    )
    cfg.onebot.safe_readonly_mode = True
    cfg.onebot.admin_qqs = ["12345"]
    cfg_mgr.save(cfg)

    db = Database(tmp_path / "ob.db")
    llm = LLMClient(db, cache_dir=tmp_path / "cache")
    svc = DigestService(cfg_mgr, db, llm, archives_dir=tmp_path / "archives")
    hub = OneBotHub(cfg_mgr, db, svc)

    async def _run():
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

        sent = await hub.send_private_msg("12345", "测试自动回复")
        assert sent is False

        blocked = await hub.call_action("send_group_msg", {"group_id": 666, "message": "禁止发群"})
        assert blocked is None

    asyncio.run(_run())
    assert len(db.get_recent_messages("666")) == 2
    assert len(db.get_recent_messages("999")) == 0


def test_onebot_paginated_catchup_and_gap_backfill(tmp_path: Path, monkeypatch):
    cfg_mgr = ConfigManager(tmp_path / "pull_cfg.json")
    gid = "962918336"
    cfg = AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="大群测试", enabled=True)])
    cfg.onebot.pull_history_count = 20
    cfg.onebot.pull_max_count = 5000
    cfg.onebot.pull_page_delay_sec = 0.5
    cfg_mgr.save(cfg)

    db = Database(tmp_path / "pull.db")
    llm = LLMClient(db, cache_dir=tmp_path / "cache")
    svc = DigestService(cfg_mgr, db, llm, archives_dir=tmp_path / "archives")
    hub = OneBotHub(cfg_mgr, db, svc)
    hub._forward_ws = object()

    async def fast_sleep(_sec):
        return None

    monkeypatch.setattr("app.onebot.history_puller.asyncio.sleep", fast_sleep)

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
                chunk = all_remote[-cnt:]
            else:
                seq_int = int(seq)
                older = [m for m in all_remote if m["message_seq"] <= seq_int]
                chunk = older[-cnt:]
            return {"status": "ok", "data": {"messages": chunk}}
        return None

    monkeypatch.setattr(hub, "call_action", fake_call_action)

    res_catchup = asyncio.run(hub.pull_group_history(gid, count=20, max_count=5000, stop_on_overlap=True))
    assert res_catchup["ok"] is True
    assert res_catchup["inserted"] == 35
    assert res_catchup["stop_reason"] == "overlapped_existing"
    assert len(db.get_recent_messages(gid, limit=100)) == 60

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
    anchor_mid = str(all_remote[45]["message_id"])
    gap_start_ts = all_remote[19]["time"]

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
    assert res_gap["inserted"] == 25
    assert res_gap["stop_reason"] == "reached_target_start"
    assert res_gap["incomplete"] is False
    assert len(db2.get_recent_messages(gid, limit=100)) == 60


def _make_remote_msgs(count: int, *, start_ts: int, step_sec: int = 60, seq_base: int = 100, mid_base: int = 10000):
    return [
        {
            "message_id": mid_base + i,
            "message_seq": seq_base + i,
            "user_id": 50000 + (i % 5),
            "time": start_ts + i * step_sec,
            "sender": {"nickname": f"群友{i % 5}"},
            "message": [{"type": "text", "data": {"text": f"历史消息 #{i}"}}],
        }
        for i in range(1, count + 1)
    ]


def _seed_db_from_remote(db: Database, gid: str, msgs):
    for m in msgs:
        db.save_message(
            gid,
            str(m["message_id"]),
            str(m["user_id"]),
            m["sender"]["nickname"],
            m["message"][0]["data"]["text"],
            m["time"],
            source="onebot",
        )


def test_pull_all_detects_and_backfills_600min_middle_gap_and_caches_empty_gap(tmp_path: Path, monkeypatch):
    cfg_mgr = ConfigManager(tmp_path / "gap_all_cfg.json")
    gid = "777001"
    cfg = AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="活跃大群", enabled=True)])
    cfg.onebot.pull_history_count = 20
    cfg.onebot.pull_max_count = 5000
    cfg.onebot.pull_page_delay_sec = 0.5
    cfg_mgr.save(cfg)

    db = Database(tmp_path / "gap_all.db")
    llm = LLMClient(db, cache_dir=tmp_path / "cache")
    svc = DigestService(cfg_mgr, db, llm, archives_dir=tmp_path / "archives")
    hub = OneBotHub(cfg_mgr, db, svc)
    hub._forward_ws = object()

    async def fast_sleep(_sec):
        return None

    monkeypatch.setattr("app.onebot.history_puller.asyncio.sleep", fast_sleep)

    now = int(time.time())
    # 构造三段：
    # 1) 夜间真正无人发言的 120 分钟空时段（earlier_night -> pre_gap）
    # 2) 中间离线丢失的 600 分钟断层（35 条缺失消息）
    # 3) 重连后已入库的 25 条最新消息（> 单页 20 条，旧版第 1 页 inserted==0 会立刻误停）
    night_before = _make_remote_msgs(5, start_ts=now - 50000, step_sec=60, seq_base=10, mid_base=10000)
    pre_gap = _make_remote_msgs(10, start_ts=now - 42000, step_sec=60, seq_base=20, mid_base=20000)
    gap_missing = _make_remote_msgs(35, start_ts=now - 40000, step_sec=900, seq_base=40, mid_base=30000)
    latest_existing = _make_remote_msgs(25, start_ts=now - 2000, step_sec=60, seq_base=100, mid_base=40000)
    all_remote = night_before + pre_gap + gap_missing + latest_existing

    # 本地数据库已包含夜前、断层前和最新 25 条（唯独缺中间 600 分钟的 35 条）
    _seed_db_from_remote(db, gid, night_before + pre_gap + latest_existing)

    history_calls = []

    async def fake_call_action(action, params, timeout=15.0):
        if action == "get_msg":
            mid = int(params["message_id"])
            for m in all_remote:
                if m["message_id"] == mid:
                    return {"status": "ok", "data": m}
            return {"status": "failed"}
        if action == "get_group_msg_history":
            history_calls.append(dict(params))
            cnt = int(params.get("count", 20))
            seq = params.get("message_seq")
            if seq is None:
                chunk = all_remote[-cnt:]
            else:
                seq_int = int(seq)
                older = [m for m in all_remote if m["message_seq"] <= seq_int]
                chunk = older[-cnt:]
            return {"status": "ok", "data": {"messages": chunk}}
        return None

    monkeypatch.setattr(hub, "call_action", fake_call_action)

    # 第 1 次一键补抓全部离线：虽然第 1 页最新 20 条全部重复，但应自动扫描出 600 分钟断层并完整回填
    task_id = hub.create_pull_task("all", "全部监听群", mode="all")
    results = asyncio.run(hub.pull_all_whitelisted_history(task_id=task_id))
    assert len(results) == 1
    res = results[0]
    assert res["ok"] is True
    assert res["incomplete"] is False
    assert res["inserted"] == 35
    assert res["gaps_backfilled"] >= 1
    assert len(db.get_recent_messages(gid, limit=200)) == len(all_remote)
    task = hub.get_pull_task(task_id)
    assert task["status"] == "done"
    assert task["incomplete"] is False

    # 第 2 次一键补抓：夜间 120 分钟真正无人发言的空断层已写入空时段缓存，不应再重复锚点拉取
    history_calls.clear()
    results2 = asyncio.run(hub.pull_all_whitelisted_history())
    assert results2[0]["inserted"] == 0
    assert results2[0]["gaps_skipped_cached"] >= 1
    # 仅需 1 次最新页追赶，不再触发空时段锚点翻页
    assert len(history_calls) == 1
    assert "message_seq" not in history_calls[0]


def test_reconnect_snapshot_prevents_early_stop_when_realtime_messages_arrive(tmp_path: Path, monkeypatch):
    cfg_mgr = ConfigManager(tmp_path / "reconn_cfg.json")
    gid = "777002"
    cfg = AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="重连竞态群", enabled=True)])
    cfg.onebot.pull_history_count = 20
    cfg.onebot.pull_max_count = 5000
    cfg.onebot.pull_page_delay_sec = 0.5
    cfg.onebot.auto_pull_history_on_connect = True
    cfg_mgr.save(cfg)

    db = Database(tmp_path / "reconn.db")
    llm = LLMClient(db, cache_dir=tmp_path / "cache")
    svc = DigestService(cfg_mgr, db, llm, archives_dir=tmp_path / "archives")
    hub = OneBotHub(cfg_mgr, db, svc)
    hub._forward_ws = object()

    async def fast_sleep(_sec):
        return None

    monkeypatch.setattr("app.onebot.history_puller.asyncio.sleep", fast_sleep)

    now = int(time.time())
    old_local = _make_remote_msgs(10, start_ts=now - 10800, step_sec=60, seq_base=10, mid_base=10000)
    offline_missed = _make_remote_msgs(25, start_ts=now - 9000, step_sec=120, seq_base=30, mid_base=20000)
    realtime_burst = _make_remote_msgs(25, start_ts=now - 1500, step_sec=30, seq_base=70, mid_base=30000)
    all_remote = old_local + offline_missed + realtime_burst

    # 重连前本地仅有 3 小时前的 10 条旧消息
    _seed_db_from_remote(db, gid, old_local)

    async def fake_call_action(action, params, timeout=15.0):
        if action == "get_group_msg_history":
            cnt = int(params.get("count", 20))
            seq = params.get("message_seq")
            if seq is None:
                chunk = all_remote[-cnt:]
            else:
                seq_int = int(seq)
                older = [m for m in all_remote if m["message_seq"] <= seq_int]
                chunk = older[-cnt:]
            return {"status": "ok", "data": {"messages": chunk}}
        return None

    monkeypatch.setattr(hub, "call_action", fake_call_action)

    async def _scenario():
        # 1) 重连瞬间：记录重连前各群水位（此时最新为 old_local[-1]）
        pre_map = hub.puller.record_pre_connect_snapshot()
        assert pre_map[gid] == old_local[-1]["time"]

        # 2) 自动补抓真正开始前，25 条实时新消息抢先涌入（超过单页 20 条）
        for m in realtime_burst:
            ev = dict(m, post_type="message", message_type="group", group_id=int(gid))
            await hub.handle_event(ev)
        assert len(db.get_recent_messages(gid, limit=100)) == 35

        # 3) 即使关闭断层二次扫描(scan_gaps=False)，仅凭重连前水位保护也必须穿透第 1 页 inserted==0，抓回离线 25 条
        res_list = await hub.pull_all_whitelisted_history(
            pre_connect_latest_ts=pre_map,
            scan_gaps=False,
        )
        return res_list[0]

    res = asyncio.run(_scenario())
    assert res["ok"] is True
    assert res["inserted"] == 25
    assert res["stop_reason"] == "overlapped_existing"
    assert res["incomplete"] is False
    assert len(db.get_recent_messages(gid, limit=200)) == len(all_remote)
    # 覆盖完成后已消费重连水位快照
    assert hub.puller.get_pre_connect_latest_ts(gid) is None


def test_page2_retries_with_backoff_shrinking_count_and_partial_warning(tmp_path: Path, monkeypatch):
    cfg_mgr = ConfigManager(tmp_path / "retry_cfg.json")
    gid = "777003"
    cfg = AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="重试测试群", enabled=True)])
    cfg.onebot.pull_history_count = 80
    cfg.onebot.pull_max_count = 5000
    cfg.onebot.pull_page_delay_sec = 0.5
    cfg_mgr.save(cfg)

    db = Database(tmp_path / "retry.db")
    llm = LLMClient(db, cache_dir=tmp_path / "cache")
    svc = DigestService(cfg_mgr, db, llm, archives_dir=tmp_path / "archives")
    hub = OneBotHub(cfg_mgr, db, svc)
    hub._forward_ws = object()

    sleep_delays = []

    async def fake_sleep(sec):
        sleep_delays.append(sec)

    monkeypatch.setattr("app.onebot.history_puller.asyncio.sleep", fake_sleep)

    now = int(time.time())
    all_remote = _make_remote_msgs(150, start_ts=now - 10000, step_sec=30, seq_base=100, mid_base=50000)
    # 本地只有最早的 20 条，需多页回溯抓回后 130 条
    _seed_db_from_remote(db, gid, all_remote[:20])

    # 场景 A：第 2 页前 2 次超时（count=80、40），第 3 次缩小到 count=20 后成功并抓完全部消息
    page2_attempts = []

    async def flaky_call_action(action, params, timeout=15.0):
        if action != "get_group_msg_history":
            return None
        cnt = int(params.get("count", 80))
        seq = params.get("message_seq")
        if seq is not None:
            # 对第 2 页初始游标（seq=171）前两次模拟超时返回 None
            if int(seq) == all_remote[-80]["message_seq"] and len(page2_attempts) < 2:
                page2_attempts.append(cnt)
                return None
            if int(seq) == all_remote[-80]["message_seq"]:
                page2_attempts.append(cnt)
            older = [m for m in all_remote if m["message_seq"] <= int(seq)]
            chunk = older[-cnt:]
        else:
            chunk = all_remote[-cnt:]
        return {"status": "ok", "data": {"messages": chunk}}

    monkeypatch.setattr(hub, "call_action", flaky_call_action)

    res = asyncio.run(hub.pull_group_history(gid, count=80, max_count=5000, stop_on_overlap=True, scan_gaps=False))
    assert res["ok"] is True
    assert res["incomplete"] is False
    assert res["inserted"] == 130
    assert page2_attempts == [80, 40, 20]
    assert 1.0 in sleep_delays and 2.0 in sleep_delays
    assert len(db.get_recent_messages(gid, limit=200)) == 150

    # 场景 B：第 2 页持续失败耗尽所有重试（含 alt_cursor），应标记任务为 partial 并给出醒目未完全补齐告警，且保留第 1 页已入库消息
    db_partial = Database(tmp_path / "partial.db")
    hub.db = db_partial
    _seed_db_from_remote(db_partial, gid, all_remote[:20])

    failed_cursors = []

    async def persistent_fail_on_page2(action, params, timeout=15.0):
        if action != "get_group_msg_history":
            return None
        seq = params.get("message_seq")
        if seq is None:
            return {"status": "ok", "data": {"messages": all_remote[-80:]}}
        failed_cursors.append((seq, int(params.get("count", 0))))
        return None

    monkeypatch.setattr(hub, "call_action", persistent_fail_on_page2)

    tid = hub.create_pull_task(gid, "重试测试群", mode="catchup")
    res_partial = asyncio.run(
        hub.pull_group_history(gid, count=80, max_count=5000, stop_on_overlap=True, task_id=tid, scan_gaps=False)
    )
    assert res_partial["ok"] is True
    assert res_partial["stop_reason"] == "api_error"
    assert res_partial["incomplete"] is True
    assert "未完全补齐（已保存已拉取部分）" in res_partial["warning"]
    assert "未完全补齐（已保存已拉取部分）" in res_partial["message"]
    assert res_partial["inserted"] == 80
    # 验证第 2 页依次缩小了 count 并在最后一次重试切换了 alt_cursor (message_id)
    assert [c for _, c in failed_cursors] == [80, 40, 20, 20]
    assert failed_cursors[-1][0] == all_remote[-80]["message_id"]

    task = hub.get_pull_task(tid)
    assert task["status"] == "partial"
    assert task["incomplete"] is True
    assert len(db_partial.get_recent_messages(gid, limit=200)) == 100

    # 场景 C：pull_all_whitelisted_history 在任一群第 2 页接口失败未完全补齐时，整体任务也必须标记为 partial 而非 done
    db_all_partial = Database(tmp_path / "all_partial.db")
    hub.db = db_all_partial
    _seed_db_from_remote(db_all_partial, gid, all_remote[:20])

    all_tid = hub.create_pull_task("all", "全部监听群", mode="all")
    asyncio.run(hub.pull_all_whitelisted_history(task_id=all_tid, scan_gaps=False))
    all_task = hub.get_pull_task(all_tid)
    assert all_task["status"] == "partial"
    assert all_task["incomplete"] is True
    assert "未完全补齐（已保存已拉取部分）" in all_task["message"]


def test_boundary_duplicate_page_probes_alt_cursor_and_seq_minus_one(tmp_path: Path, monkeypatch):
    cfg_mgr = ConfigManager(tmp_path / "cursor_cfg.json")
    gid = "777004"
    cfg = AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="游标容错群", enabled=True)])
    cfg.onebot.pull_history_count = 20
    cfg.onebot.pull_max_count = 5000
    cfg.onebot.pull_page_delay_sec = 0.5
    cfg_mgr.save(cfg)

    db = Database(tmp_path / "cursor.db")
    llm = LLMClient(db, cache_dir=tmp_path / "cache")
    svc = DigestService(cfg_mgr, db, llm, archives_dir=tmp_path / "archives")
    hub = OneBotHub(cfg_mgr, db, svc)
    hub._forward_ws = object()

    async def fast_sleep(_sec):
        return None

    monkeypatch.setattr("app.onebot.history_puller.asyncio.sleep", fast_sleep)

    now = int(time.time())
    all_remote = _make_remote_msgs(50, start_ts=now - 5000, step_sec=30, seq_base=100, mid_base=90000)

    # 场景 A：协议端对边界 seq 返回重复页（导致 unseen_raw 为空），且不识别 message_id，
    # 必须自动通过 oldest_seq - 1 向前探测并抓完所有更早消息，并在真正到头后确认 reached_history_end
    seen_cursors = []

    async def sticky_boundary_call_action(action, params, timeout=15.0):
        if action != "get_group_msg_history":
            return None
        cnt = int(params.get("count", 20))
        seq = params.get("message_seq")
        seen_cursors.append(seq)
        if seq is None:
            return {"status": "ok", "data": {"messages": all_remote[-cnt:]}}
        seq_int = int(seq)
        # 模拟不认识 message_id(>=90000) 返回空页
        if seq_int >= 90000:
            return {"status": "ok", "data": {"messages": []}}
        # 模拟传入恰好等于上一页最老 seq (131) 时，协议端返回了同一批边界重复页 [131..150]
        if seq_int == 131:
            return {"status": "ok", "data": {"messages": all_remote[-cnt:]}}
        older = [m for m in all_remote if m["message_seq"] <= seq_int]
        return {"status": "ok", "data": {"messages": older[-cnt:]}}

    monkeypatch.setattr(hub, "call_action", sticky_boundary_call_action)

    res = asyncio.run(hub.pull_group_history(gid, count=20, max_count=5000, stop_on_overlap=False, scan_gaps=False))
    assert res["ok"] is True
    assert res["inserted"] == 50
    assert res["stop_reason"] == "reached_history_end"
    assert res["incomplete"] is False
    # 应尝试了边界游标 131 -> alt_cursor 90031 -> seq-1 探针 130
    assert 131 in seen_cursors
    assert 90031 in seen_cursors
    assert 130 in seen_cursors
    assert len(db.get_recent_messages(gid, limit=100)) == 50

    # 场景 B：边界重复页时，alt_cursor（message_id）可用，直接通过备用游标继续抓完
    db2 = Database(tmp_path / "cursor_alt.db")
    hub.db = db2
    alt_cursors_seen = []

    async def alt_cursor_rescue_call_action(action, params, timeout=15.0):
        if action != "get_group_msg_history":
            return None
        cnt = int(params.get("count", 20))
        seq = params.get("message_seq")
        alt_cursors_seen.append(seq)
        if seq is None:
            return {"status": "ok", "data": {"messages": all_remote[-cnt:]}}
        seq_int = int(seq)
        if seq_int == 131:
            return {"status": "ok", "data": {"messages": all_remote[-cnt:]}}
        # 当使用 alt_cursor (message_id == 90031) 时返回更早一页
        if seq_int >= 90000:
            older = [m for m in all_remote if m["message_id"] < seq_int]
            return {"status": "ok", "data": {"messages": older[-cnt:]}}
        older = [m for m in all_remote if m["message_seq"] <= seq_int]
        return {"status": "ok", "data": {"messages": older[-cnt:]}}

    monkeypatch.setattr(hub, "call_action", alt_cursor_rescue_call_action)
    res_alt = asyncio.run(hub.pull_group_history(gid, count=20, max_count=5000, stop_on_overlap=False, scan_gaps=False))
    assert res_alt["ok"] is True
    assert res_alt["inserted"] == 50
    assert 90031 in alt_cursors_seen
    assert len(db2.get_recent_messages(gid, limit=100)) == 50


def test_reached_cap_marks_task_partial_with_warning(tmp_path: Path, monkeypatch):
    cfg_mgr = ConfigManager(tmp_path / "cap_cfg.json")
    gid = "777005"
    cfg = AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="上限告警群", enabled=True)])
    cfg.onebot.pull_history_count = 20
    cfg.onebot.pull_max_count = 40
    cfg.onebot.pull_page_delay_sec = 0.5
    cfg_mgr.save(cfg)

    db = Database(tmp_path / "cap.db")
    llm = LLMClient(db, cache_dir=tmp_path / "cache")
    svc = DigestService(cfg_mgr, db, llm, archives_dir=tmp_path / "archives")
    hub = OneBotHub(cfg_mgr, db, svc)
    hub._forward_ws = object()

    async def fast_sleep(_sec):
        return None

    monkeypatch.setattr("app.onebot.history_puller.asyncio.sleep", fast_sleep)

    now = int(time.time())
    all_remote = _make_remote_msgs(100, start_ts=now - 8000, step_sec=30, seq_base=100, mid_base=60000)

    async def fake_call_action(action, params, timeout=15.0):
        if action != "get_group_msg_history":
            return None
        cnt = int(params.get("count", 20))
        seq = params.get("message_seq")
        if seq is None:
            chunk = all_remote[-cnt:]
        else:
            older = [m for m in all_remote if m["message_seq"] <= int(seq)]
            chunk = older[-cnt:]
        return {"status": "ok", "data": {"messages": chunk}}

    monkeypatch.setattr(hub, "call_action", fake_call_action)

    tid = hub.create_pull_task(gid, "上限告警群", mode="gap")
    res = asyncio.run(
        hub.pull_group_history(
            gid,
            count=20,
            max_count=40,
            target_start_ts=all_remote[0]["time"],
            stop_on_overlap=False,
            task_id=tid,
        )
    )
    assert res["ok"] is True
    assert res["stop_reason"] == "reached_cap"
    assert res["incomplete"] is True
    assert "未完全补齐（已保存已拉取部分）" in res["warning"]
    task = hub.get_pull_task(tid)
    assert task["status"] == "partial"
    assert task["incomplete"] is True
    assert task["inserted"] == 40


def test_on_connected_hook_snapshots_before_realtime_and_auto_pulls(tmp_path: Path, monkeypatch):
    cfg_mgr = ConfigManager(tmp_path / "hook_cfg.json")
    gid = "777006"
    cfg = AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="自动重连钩子群", enabled=True)])
    cfg.onebot.pull_history_count = 20
    cfg.onebot.pull_max_count = 5000
    cfg.onebot.pull_page_delay_sec = 0.5
    cfg.onebot.auto_pull_history_on_connect = True
    cfg_mgr.save(cfg)

    db = Database(tmp_path / "hook.db")
    llm = LLMClient(db, cache_dir=tmp_path / "cache")
    svc = DigestService(cfg_mgr, db, llm, archives_dir=tmp_path / "archives")
    hub = OneBotHub(cfg_mgr, db, svc)
    hub._forward_ws = object()

    async def fast_sleep(_sec):
        return None

    monkeypatch.setattr("app.onebot.history_puller.asyncio.sleep", fast_sleep)

    now = int(time.time())
    before_offline = _make_remote_msgs(8, start_ts=now - 14400, step_sec=60, seq_base=10, mid_base=10000)
    during_offline = _make_remote_msgs(22, start_ts=now - 10800, step_sec=120, seq_base=30, mid_base=20000)
    after_reconnect = _make_remote_msgs(24, start_ts=now - 900, step_sec=20, seq_base=70, mid_base=30000)
    all_remote = before_offline + during_offline + after_reconnect

    _seed_db_from_remote(db, gid, before_offline)

    async def fake_call_action(action, params, timeout=15.0):
        if action != "get_group_msg_history":
            return None
        cnt = int(params.get("count", 20))
        seq = params.get("message_seq")
        if seq is None:
            chunk = all_remote[-cnt:]
        else:
            older = [m for m in all_remote if m["message_seq"] <= int(seq)]
            chunk = older[-cnt:]
        return {"status": "ok", "data": {"messages": chunk}}

    monkeypatch.setattr(hub, "call_action", fake_call_action)

    spawned = []
    orig_create_task = asyncio.create_task

    def capture_task(coro):
        t = orig_create_task(coro)
        spawned.append(t)
        return t

    monkeypatch.setattr("app.onebot.hub.asyncio.create_task", capture_task)

    async def _run():
        # 连接建立瞬间触发 _on_connected（在 ws.receive_text 收到任何实时消息之前）
        await hub._on_connected()
        assert len(spawned) == 1
        assert hub.puller.get_pre_connect_latest_ts(gid) == before_offline[-1]["time"]

        # 在后台自动补抓执行前，24 条实时消息抢先入库（超过单页 20 条）
        for m in after_reconnect:
            await hub.handle_event(dict(m, post_type="message", message_type="group", group_id=int(gid)))

        await spawned[0]

    asyncio.run(_run())
    assert len(db.get_recent_messages(gid, limit=200)) == len(all_remote)


def test_pull_history_api_exposes_partial_status_on_page2_error(api_env, monkeypatch):
    client, container = api_env
    gid = "777007"
    container.config_manager.save(
        AppConfig(whitelist_groups=[WhitelistGroup(group_id=gid, name="API告警测试群", enabled=True)])
    )
    hub = container.onebot_hub
    hub._forward_ws = object()

    async def fast_sleep(_sec):
        return None

    monkeypatch.setattr("app.onebot.history_puller.asyncio.sleep", fast_sleep)

    now = int(time.time())
    all_remote = _make_remote_msgs(40, start_ts=now - 3600, step_sec=30, seq_base=200, mid_base=80000)

    async def fail_page2(action, params, timeout=15.0):
        if action != "get_group_msg_history":
            return None
        if params.get("message_seq") is None:
            return {"status": "ok", "data": {"messages": all_remote[-20:]}}
        return None

    monkeypatch.setattr(hub, "call_action", fail_page2)

    r_start = client.post(
        "/api/onebot/pull-history",
        json={"group_id": gid, "count": 20, "max_count": 200, "stop_on_overlap": True, "async_mode": True},
    )
    assert r_start.status_code == 200
    body = r_start.json()
    assert body["ok"] is True
    tid = body["task_id"]

    r_task = client.get(f"/api/onebot/pull-tasks/{tid}")
    assert r_task.status_code == 200
    tdata = r_task.json()
    assert tdata["status"] == "partial"
    assert tdata["incomplete"] is True
    assert tdata["inserted"] == 20
    assert "未完全补齐（已保存已拉取部分）" in tdata["message"]


def test_pull_max_count_default_and_cap_raised_to_10000(tmp_path: Path, monkeypatch):
    cfg_mgr = ConfigManager(tmp_path / "cap10k_cfg.json")
    assert cfg_mgr.config.onebot.pull_max_count == 10000

    gid = "777008"
    cfg = cfg_mgr.config
    cfg.whitelist_groups = [WhitelistGroup(group_id=gid, name="万条上限群", enabled=True)]
    cfg.onebot.pull_max_count = 10000
    cfg_mgr.save(cfg)

    db = Database(tmp_path / "cap10k.db")
    llm = LLMClient(db, cache_dir=tmp_path / "cache")
    svc = DigestService(cfg_mgr, db, llm, archives_dir=tmp_path / "archives")
    hub = OneBotHub(cfg_mgr, db, svc)
    hub._forward_ws = object()

    async def empty_history(action, params, timeout=15.0):
        return {"status": "ok", "data": {"messages": []}}

    monkeypatch.setattr(hub, "call_action", empty_history)

    tid = hub.create_pull_task(gid, "万条上限群", mode="catchup")
    assert hub.get_pull_task(tid)["max_count"] == 10000

    res = asyncio.run(hub.pull_group_history(gid, max_count=10000, task_id=tid, scan_gaps=False))
    assert res["ok"] is True
    assert hub.get_pull_task(tid)["max_count"] == 10000



