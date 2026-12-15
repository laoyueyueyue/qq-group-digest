import io
import zipfile

import pytest

from app.config import AppConfig, WhitelistGroup
from app.llm import LLMResult
from app.tz import parse_date_bounds_ts

URL = "/api/groups/a/member-reports"
REQUEST = {"sender": "12345", "start_date": "2026-12-10", "end_date": "2026-12-11"}


@pytest.fixture
def reports(api_env, monkeypatch):
    client, c = api_env
    cfg = AppConfig(timezone="America/New_York", whitelist_groups=[
        WhitelistGroup(group_id=gid, name=gid, featured_senders=["12345", "老陈", "其他", "空"])
        for gid in ("a", "b")
    ])
    c.config_manager.save(cfg)
    db = c.db
    start, end, *_ = parse_date_bounds_ts(REQUEST["start_date"], REQUEST["end_date"], cfg.timezone)
    db.save_message("a", "p", "12345", "老陈", "区间外原话", start - 1)
    db.save_message("a", "1", "12345", "老陈", "先验证方案", start, reply_to_id="p")
    db.save_message("a", "2", "43210", "老陈", "同名无关内容", start + 1)
    db.save_message("a", "3", "67890", "其他", "如何衡量性能", start + 2, reply_to_id="1")
    db.save_message("a", "4", "76543", "小王", "是否考虑成本", end - 1)
    db.save_message("a", "5", "12345", "陈工", "成本达标才会采用", end, reply_to_id="4")
    db.save_message("a", "6", "12345", "陈工", "次日补充", end + 1)
    db.save_message("b", "1", "12345", "老陈", "跨群内容", start)
    db.save_message("a", "7", "", "空", "哈哈", start)
    calls = []

    async def chat(messages, task_type, **kwargs):
        calls.append((task_type, messages[0]["content"], messages[1]["content"]))
        return LLMResult(content="## 核心判断\n先试点，再推广", model="test", total_tokens=99)

    monkeypatch.setattr(c.llm_client, "chat_completion", chat)
    return client, c, calls


def run(client, **kwargs):
    response = client.post(URL, json={**REQUEST, **kwargs})
    assert response.status_code == 200, response.text
    return client.get("/api/tasks/" + response.json()["task_id"]).json()


def test_personal_report_scope_archive_and_no_daily_side_effects(reports):
    client, c, calls = reports
    before = c.db.get_group_stats("a")["pending_messages"]
    task = run(client)
    assert task["status"] == "done", task
    assert len(calls) == 1
    _, prompt, body = calls[0]
    assert "独立深度分析报告" in prompt
    assert "【精选1】老陈" in body and "【精选1】陈工" in body
    assert "12-10 00:00" in body and "12-11 23:59" in body
    assert "如何衡量性能" in body and "是否考虑成本" in body
    assert all(word not in body for word in ("区间外原话", "跨群内容", "同名无关内容", "次日补充"))
    rid = task["result"]["report_id"]
    item, = client.get(URL, params={"sender": "12345"}).json()["items"]
    assert (item["id"], item["message_count"], item["context_count"]) == (rid, 2, 2)
    assert item["total_tokens"] == 99
    path = URL + "/" + rid
    assert "先试点，再推广" in client.get(path, params={"sender": "12345"}).json()["content"]
    assert client.get(path, params={"sender": "其他"}).status_code == 404
    assert client.get(path.replace("/a/", "/b/"), params={"sender": "12345"}).status_code == 404
    download = client.get(path, params={"sender": "12345", "download": True})
    assert "先试点，再推广" in download.content.decode()
    assert "attachment" in download.headers["content-disposition"]
    backup = client.get("/api/backup/export?include_raw=false")
    with zipfile.ZipFile(io.BytesIO(backup.content)) as zf:
        assert any(rid in name for name in zf.namelist())
    assert c.db.get_last_summary_ts("a") == 0 and c.db.count_summaries() == 0
    assert c.db.get_group_stats("a")["pending_messages"] == before


def test_report_only_self_and_filtered_direct_replies(reports):
    client, c, calls = reports
    first = run(client, discussion=False)
    assert first["status"] == "done"
    assert "如何衡量性能" not in calls[0][2] and "是否考虑成本" not in calls[0][2]
    c.group_service.update_allowed_senders("a", ["67890"])
    second = run(client)
    assert second["status"] == "done"
    assert "如何衡量性能" in calls[1][2] and "是否考虑成本" not in calls[1][2]
    assert first["result"]["report_id"] != second["result"]["report_id"]
    assert len(client.get(URL, params={"sender": "12345"}).json()["items"]) == 2


def test_no_model_call_for_empty_ambiguous_or_invalid_report(reports):
    client, c, calls = reports
    assert client.post(URL, json={**REQUEST, "sender": "路人"}).status_code == 404
    assert client.post(URL, json={**REQUEST, "end_date": "2026-12-09"}).status_code == 400
    assert client.post(URL, json={**REQUEST, "end_date": "bad-date"}).status_code == 422
    assert "多个账号" in run(client, sender="老陈")["error"]
    assert "没有可分析" in run(client, sender="空")["error"]
    assert run(client, start_date="2025-01-01", end_date="2025-01-01")["status"] == "failed"
    assert not calls


def test_long_personal_report_and_cancel(reports, monkeypatch):
    client, c, calls = reports
    c.config_manager.config.llm.chunk_max_chars = 50
    assert run(client)["status"] == "done"
    assert calls[-1][0] == "summary_reduce" and "独立深度分析报告" in calls[-1][1]
    assert all(t == "summary_map" and "个人深度分析" in prompt for t, prompt, _ in calls[:-1])
    assert len(calls) >= 3

    async def cancel(**kwargs):
        task = c.task_manager.find_running("member_report", "a")
        c.task_manager.request_cancel(task["task_id"])
        return LLMResult(content="不应写入", model="mock")

    monkeypatch.setattr(c.llm_client, "chat_completion", cancel)
    assert run(client)["status"] == "cancelled"
    assert len(client.get(URL, params={"sender": "12345"}).json()["items"]) == 1
