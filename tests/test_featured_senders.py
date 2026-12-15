import asyncio
from pathlib import Path

from app.cleaner import clean_messages
from app.config import AppConfig, WhitelistGroup
from app.llm import LLMResult
from app.tz import parse_date_bounds_ts


def test_featured_settings_and_history_are_independent_of_whitelist(api_env):
    client, container = api_env
    cfg = AppConfig(timezone="Asia/Shanghai", whitelist_groups=[
        WhitelistGroup(group_id="a", name="甲群"),
        WhitelistGroup(group_id="b", name="乙群"),
    ])
    container.config_manager.save(cfg)
    db = container.db
    start, end, *_ = parse_date_bounds_ts("2026-12-10")
    db.save_message("a", "1", "12345", "旧名", "早前的记录", start - 1)
    db.save_message("a", "2", "67890", "小王", "怎么处理缓存？", start)
    db.save_message("a", "3", "12345", "新名", "试试 Redis", start, reply_to_id="2")
    db.save_message("a", "4", "12345", "新名", "先测一下", end)
    db.save_message("a", "5", "67890", "新名", "同名路人", end)
    db.save_message("a", "6", "67890", "12345", "数字昵称", end)
    db.save_message("a", "7", "", "小李", "导入的发言", end + 1)
    db.save_message("b", "8", "12345", "新名", "另一个群", end)

    url = "/api/groups/a"
    assert client.get(url + "/members").json()["featured_senders"] == []
    r = client.put(url + "/featured-senders", json={"featured_senders": [" 12345 ", "", "小李", "12345"]})
    assert r.json()["featured_senders"] == ["12345", "小李"]
    assert container.config_manager.reload().get_group("a").featured_senders == ["12345", "小李"]
    group, other = client.get("/api/dashboard").json()["groups"]
    assert group["featured_members"][0] == {"identifier": "12345", "name": "新名"}
    assert group["allowed_senders"] == [] and not other["featured_senders"]
    assert len(client.get(url + "/messages").json()["items"]) == 7
    assert client.get(url + "/members").json()["featured_senders"] == ["12345", "小李"]

    client.put(url + "/allowed-senders", json={"allowed_senders": ["67890"]})
    assert len(client.get(url + "/messages").json()["items"]) == 3
    history = url + "/featured-history"
    first = client.get(history, params={"sender": "12345", "limit": 2}).json()
    assert first["total"] == 3
    assert [m["message_id"] for m in first["items"]] == ["3", "4"]
    assert "怎么处理缓存" in first["items"][0]["reply_preview"]
    second = client.get(history, params={"sender": "12345", "limit": 2, "offset": 2}).json()
    assert [m["sender_name"] for m in second["items"]] == ["旧名"]
    assert second["items"][0]["floor"] == 1
    date = {"sender": "12345", "start_date": "2026-12-10", "end_date": "2026-12-10"}
    assert client.get(history, params=date).json()["total"] == 2
    assert client.get(history, params={**date, "keyword": "redis"}).json()["total"] == 1
    assert client.get(history, params={"sender": "小李"}).json()["total"] == 1
    assert client.get(history, params={"sender": "67890"}).status_code == 404
    assert client.get(history, params={**date, "end_date": "2026-12-09"}).status_code == 400
    assert client.put(url + "/featured-senders", json={"featured_senders": []}).json()["featured_senders"] == []
    assert client.get(history, params=date).status_code == 404
    assert container.config_manager.config.get_allowed_senders("a") == ["67890"]


def test_archive_history_matches_exact_interval_and_group(api_env):
    client, container = api_env
    container.config_manager.save(AppConfig(whitelist_groups=[
        WhitelistGroup(group_id=gid, name=gid, featured_senders=["12345"]) for gid in ("a", "b")
    ]))
    start = parse_date_bounds_ts("2026-12-10")[0] + 3600
    for offset in (-1, 0, 1, 2):
        container.db.save_message("a", str(offset), "12345", "老陈", "发言", start + offset)
    summary_id = container.db.save_summary_record(
        group_id="a", group_name="a", summary_date="2026-12-10", start_ts=start, end_ts=start + 1,
        message_count=2, cleaned_count=2, model="mock", prompt_tokens=0, completion_tokens=0,
        total_tokens=0, archive_path="", content="总结",
    )
    params = {"sender": "12345", "summary_id": summary_id}
    result = client.get("/api/groups/a/featured-history", params=params).json()
    assert [item["message_id"] for item in result["items"]] == ["0", "1"]
    assert client.get("/api/groups/b/featured-history", params=params).status_code == 404
    # 新版增量归档有逐条来源，同一秒补入的消息不能混进本篇。
    db = container.db
    db.record_coverage(summary_id, "a", db.get_messages("a", start, start + 1), update_cursor=False)
    db.save_message("a", "late", "12345", "老陈", "后来补抓的原话", start)
    result = client.get("/api/groups/a/featured-history", params=params).json()
    assert [item["message_id"] for item in result["items"]] == ["0", "1"]
    assert client.get("/api/groups/a/featured-history", params={"sender": "12345"}).json()["total"] == 5


def test_cleaner_keeps_featured_identity_and_direct_replies():
    def msg(mid, sender, name, text, reply=None):
        return dict(message_id=mid, sender_id=sender, sender_name=name, content=text,
                    timestamp=1700000000, reply_to_id=reply)

    messages = [
        msg("1", "12345", "老李", "我的判断是先试点"),
        msg("2", "45678", "老李", "我的判断是先试点", "1"),
        msg("3", "56789", "12345", "我的判断是先试点"),
        msg("4", "12345", "换名", "试点通过才推广"),
        msg("5", "", "小王", "建议先验证性能"),
    ]
    lines, stats = clean_messages(messages, featured_senders=["12345", "小王"])
    assert stats["featured_messages"] == 3
    assert "【精选1】老李" in lines[0].text
    assert "老李【回应精选1】" in lines[1].text
    assert "精选" not in lines[2].text
    assert "【精选1】换名" in lines[3].text
    assert "【精选2】小王" in lines[4].text


def test_summary_only_marks_eligible_speakers_in_range(isolated_container, monkeypatch):
    c = isolated_container
    c.config_manager.save(AppConfig(whitelist_groups=[
        WhitelistGroup(group_id="a", name="讨论组", featured_senders=["10001"])
    ]))
    start, end, *_ = parse_date_bounds_ts("2026-12-10")
    c.db.save_message("a", "1", "10001", "老陈", "昨天的判断", start - 1)
    c.db.save_message("a", "2", "10002", "小王", "听说老陈建议试点？", start, reply_to_id="1")
    c.db.save_message("a", "3", "10001", "老陈", "[图片]", start + 1)
    c.db.save_message("a", "4", "10001", "老陈", "哈哈", start + 2)
    c.db.save_message("a", "5", "10001", "老陈", "后一天的判断", end + 1)
    calls = []
    section = "## ⭐ 精选群友 · 观点与预期"

    async def chat(messages, task_type, **kwargs):
        calls.append((task_type, messages[0]["content"], messages[1]["content"]))
        content = "## 今日概览\n讨论了试点。"
        if section in calls[-1][1]:
            content += f"\n{section}\n### 老陈 · 试点\n- 通过后再推广。"
        return LLMResult(content=content, model="mock")

    monkeypatch.setattr(c.llm_client, "chat_completion", chat)

    def summarize():
        return asyncio.run(c.digest_service.run_summary("a", "custom", "2026-12-10"))

    assert section not in summarize()["content"]
    assert "精选" not in calls[0][1] and "【精选" not in calls[0][2]
    c.db.save_message("a", "6", "10001", "老陈", "通过后再推广", end - 1, reply_to_id="2")
    c.db.save_message("a", "7", "10003", "阿明", "成本会升高", end, reply_to_id="6")
    result = summarize()
    assert len(calls) == 2
    task, prompt, body = calls[-1]
    assert task == "summary_direct" and section in prompt
    assert "【精选1】老陈" in body and "阿明【回应精选1】" in body and "小王" in body
    assert "10001" not in body and "后一天的判断" not in body
    assert result["raw_count"] == 5
    assert section in Path(result["archive_path"]).read_text(encoding="utf-8")
    assert section in c.db.get_summary_by_id(result["summary_id"])["content"]

    c.group_service.update_allowed_senders("a", ["10002"])
    assert summarize()["raw_count"] == 1
    assert section not in calls[-1][1] and "通过后再推广" not in calls[-1][2]


def test_featured_map_reduce_and_cache(isolated_container, monkeypatch):
    c = isolated_container
    cfg = AppConfig(whitelist_groups=[WhitelistGroup(group_id="a", name="讨论组")])
    cfg.llm.chunk_max_chars = 3000
    c.config_manager.save(cfg)
    start, *_ = parse_date_bounds_ts("2026-12-10")
    c.db.save_message("a", "1", "10001", "老陈", "先试点" + "甲" * 1600, start)
    c.db.save_message("a", "2", "10002", "小王", "我有异议" + "乙" * 1600, start + 1, reply_to_id="1")
    calls = []

    async def chat(messages, task_type, **kwargs):
        calls.append((task_type, messages[0]["content"], messages[1]["content"]))
        return LLMResult(content=messages[1]["content"][:200], model="mock")

    monkeypatch.setattr(c.llm_client, "chat_completion", chat)

    def run():
        calls.clear()
        asyncio.run(c.digest_service.run_summary("a", "custom", "2026-12-10"))
        return [t for t, _, _ in calls]

    full = ["summary_map", "summary_map", "summary_reduce"]
    assert run() == full
    c.group_service.update_featured_senders("a", ["10001"])
    assert run() == full
    assert all("精选群友素材" in prompt for _, prompt, _ in calls[:2])
    assert "【精选1】老陈" in calls[0][2] and "小王【回应精选1】" in calls[1][2]
    assert "精选群友 · 观点与预期" in calls[2][1]
    assert "【精选1】老陈" in calls[2][2] and "小王【回应精选1】" in calls[2][2]
    assert run() == ["summary_reduce"]
    c.group_service.update_featured_senders("a", ["10002"])
    assert run() == full
    assert "【精选1】小王" in calls[1][2]
