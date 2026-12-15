import asyncio
import time

from app.config import AppConfig, WhitelistGroup
from app.llm import LLMResult
from app.services.member_reports import _prepare
from app.tz import parse_date_bounds_ts


def test_group_filters_and_reversible_history(api_env):
    client, c = api_env
    c.config_manager.save(AppConfig(whitelist_groups=[
        WhitelistGroup(group_id="a", name="甲", featured_senders=["12345", "23456"]),
        WhitelistGroup(group_id="b", name="乙"),
    ]))
    now = int(time.time()) - 20
    for gid in ("a", "b"):
        c.db.save_message(gid, "1", "12345", "小陈", "关键词广告", now)
        c.db.save_message(gid, "2", "23456", "小陈", "关键词讨论", now + 1,
                          reply_to_id="1", reply_preview="小陈: 关键词广告")
    c.db.save_message("a", "3", "12345", "换名", "关键词推广", now + 2)
    c.db.save_message("a", "4", "34567", "12345", "关键词发言", now + 3, reply_to_id="3")
    c.db.save_message("a", "5", "", "导入", "关键词灌水", now + 4)
    url = "/api/groups/a"
    filters = url + "/allowed-senders"
    r = client.put(filters, json={"allowed_senders": ["12345", "23456"],
                                  "blocked_senders": [" 12345 ", "导入", "12345", ""]}).json()
    assert r["blocked_senders"] == ["12345", "导入"]
    assert r["stats"]["pending_messages"] == 1
    assert c.config_manager.reload().get_group("a").blocked_senders == r["blocked_senders"]
    assert client.get(url + "/members").json()["blocked_senders"] == r["blocked_senders"]
    data = client.get(url + "/messages").json()
    assert [x["message_id"] for x in data["items"]] == ["2"]
    assert data["items"][0]["reply_preview"] is None
    all_rows = client.get(url + "/messages?include_all=true").json()["items"]
    assert [x["message_id"] for x in all_rows] == ["2", "4"]
    assert not any(x["reply_preview"] for x in all_rows)
    hist = client.get(url + "/featured-history?sender=12345").json()
    assert hist["total"] == 0 and hist["items"] == []
    assert client.post(url + "/member-reports", json={
        "sender": "12345", "start_date": "2026-01-01", "end_date": "2026-01-02",
    }).status_code == 400
    found = c.db.search_messages_cross_group(keywords=["关键词"])
    assert [(x["group_id"], x["message_id"]) for x in found] == [
        ("b", "1"), ("a", "2"), ("b", "2"), ("a", "4"),
    ]
    assert not found[1]["reply_preview"] and "广告" in found[2]["reply_preview"]
    # 旧接口只更新白名单时不能清空已保存的黑名单。
    client.put(filters, json={"allowed_senders": []})
    assert len(c.db.get_recent_messages("a")) == 2
    assert not c.db.get_group_stats("a")["sender_whitelist_active"]
    client.put(filters, json={"allowed_senders": [], "blocked_senders": []})
    assert len(c.db.get_recent_messages("a")) == 5
    assert "广告" in c.db.get_recent_messages("a")[1]["reply_preview"]


def test_blocked_content_excluded_before_summary_and_report(isolated_container, monkeypatch):
    c = isolated_container
    group = WhitelistGroup(group_id="a", name="甲", featured_senders=["12345", "23456"],
                           blocked_senders=["12345"])
    c.config_manager.save(AppConfig(whitelist_groups=[group]))
    start, end, *_ = parse_date_bounds_ts("2026-12-10")
    c.db.save_message("a", "1", "12345", "刷屏者", "无效推广", start)
    c.db.save_message("a", "2", "23456", "小李", "本周先试点，下周再推广。", start + 1,
                      reply_to_id="1", reply_preview="刷屏者: 无效推广")
    c.db.save_message("a", "3", "34567", "小王", "下周确认进度", start + 2, reply_to_id="2")
    c.db.save_message("a", "4", "12345", "刷屏者", "重复广告", start + 3, reply_to_id="2")
    c.db.save_message("a", "5", "45678", "小孙", "月底再评估", start + 4,
                      reply_to_id="expired", reply_preview="刷屏者: 过期广告")
    bodies = []

    async def chat(messages, **kwargs):
        bodies.append(messages[1]["content"])
        return LLMResult(content="## 今日概览\n本周先试点。", model="mock")

    monkeypatch.setattr(c.llm_client, "chat_completion", chat)
    result = asyncio.run(c.digest_service.run_summary("a", "custom", "2026-12-10"))
    assert result["raw_count"] == 3
    assert bodies and "本周先试点" in bodies[0] and "下周确认进度" in bodies[0]
    assert "刷屏者" not in str(bodies) and "无效推广" not in str(bodies) and "广告" not in str(bodies)
    rows = c.db.get_messages("a", start, end)
    assert "小李" in rows[1]["reply_preview"]
    _, own, replies, lines = _prepare(c, group, "23456", start, end, True, "Asia/Shanghai")
    assert (own, replies) == (1, 1)
    assert "刷屏者" not in str(lines)
    c.group_service.update_allowed_senders("a", [], ["12345", "23456", "34567", "45678"])
    archive = c.group_service.get_archive_source_messages(result["summary_id"], include_all=True)
    assert not archive["items"] and not archive["expired"]
    assert not c.db.get_group_stats("a")["pending_messages"]
    assert asyncio.run(c.digest_service.run_summary("a", "custom", "2026-12-10"))["empty"]
    assert len(bodies) == 1
