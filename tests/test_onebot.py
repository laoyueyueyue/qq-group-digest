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
    assert len(db2.get_recent_messages(gid, limit=100)) == 60
