import asyncio
import sqlite3
from contextlib import closing

import pytest

from app.config import AppConfig, WhitelistGroup
from app.container import AppContainer
from app.database import Database
from app.llm import LLMResult
from app.maintenance import backup, restore
from app.storage.migrations import MIGRATIONS
from app.tz import fmt_ts, now_in_tz


TEXT = "把检查点放在写入成功之后"
LINE = "前缀：" + TEXT + "。没有被引用的部分"
GROUP = "study"


@pytest.fixture()
def example(api_env, monkeypatch):
    client, c = api_env
    c.config_manager.save(AppConfig(whitelist_groups=[
        WhitelistGroup(group_id=GROUP, name="读书群", allowed_senders=["a"])
    ]))
    ts = int(now_in_tz().timestamp()) - 86400 * 4
    for mid, sender, body in [
        ("1", "a", "前一条"), ("2", "b", "其他人的内容"), ("3", "a", LINE),
        ("4", "a", "后一条"),
    ]:
        c.db.save_message(GROUP, mid, sender, "青禾", body, ts)
    c.db.save_message("other", "3", "a", "青禾", LINE, ts)
    clock = fmt_ts(ts, "%H:%M")
    archive = [f"## 核心观点\n### 1. 数据可靠性\n检查点需要正确设置。\n> 「{TEXT}」 —— 青禾 ({clock})"]
    prompts = []

    async def mock(**kwargs):
        prompts.append(kwargs["messages"])
        return LLMResult(content=archive[0], model="mock")

    monkeypatch.setattr(c.llm_client, "chat_completion", mock)

    def make():
        data = client.post("/api/summarize", json={
            "group_id": GROUP, "range_mode": "custom", "start_date": fmt_ts(ts, "%Y-%m-%d"), "async_mode": False
        })
        assert data.status_code == 200, data.text
        return client.get(f"/api/archives/{data.json()['summary_id']}").json()

    return client, c, archive, prompts, make, ts


def save(client, kind, row, **kwargs):
    r = client.post("/api/favorites", json={"kind": kind, "source_id": row, **kwargs})
    assert r.is_success, r.text
    return r.json()


def test_verified_quote_context_same_second_and_whitelist(example):
    client, c, archive, prompts, make, _ = example
    rec = make()
    assert len(prompts) == 1 and "连续逐字原文" in prompts[0][0]["content"]
    ref, = rec["citations"]
    assert ref["excerpt"] == TEXT and not ref["legacy"]
    row = ref["message_row"]
    url = f"/api/messages/{row}/context?group_id=study&radius=1"
    result = client.get(url).json()
    assert result["target"] == row and result["filtered"]
    assert [m["message_id"] for m in result["items"]] == ["1", "3", "4"]
    assert result["items"][1]["content"] == LINE
    assert [m["message_id"] for m in client.get(url + "&include_all=true").json()["items"]] == ["2", "3", "4"]
    assert client.get(url.replace("study", "other")).status_code == 404
    c.group_service.update_allowed_senders(GROUP, ["b"])
    assert client.get(url).status_code == 404
    assert client.get(url + "&include_all=true").is_success


@pytest.mark.parametrize("case", ["wrong_name", "wrong_time", "rewrite", "duplicate", "code"])
def test_ambiguous_or_unsupported_quotes_do_not_link(example, case):
    _, c, archive, _, make, ts = example
    if case == "duplicate":
        c.db.save_message(GROUP, "5", "a", "青禾", LINE, ts)
    if case == "wrong_time":
        archive[0] = archive[0].replace(fmt_ts(ts, "%H:%M"), fmt_ts(ts - 60, "%H:%M"))
    if case == "wrong_name":
        archive[0] = archive[0].replace("青禾", "阿云")
    if case == "rewrite":
        archive[0] = archive[0].replace("之后", "以前")
    if case == "code":
        archive[0] = "\x60\x60\x60md\n" + archive[0] + "\n\x60\x60\x60"
    assert not make()["citations"]


def test_expiry_and_independent_favorites(example):
    client, c, _, _, make, _ = example
    rec = make()
    ref, = rec["citations"]
    saved = save(client, "message", ref["message_row"])
    assert saved["content"] == LINE
    assert c.db.cleanup_old_messages(1) == 5
    after = client.get(f"/api/archives/{rec['id']}").json()
    kept, = after["citations"]
    assert kept["message_row"] is None
    assert kept["excerpt"] == TEXT and LINE not in str(after)
    snippet = save(client, "citation", kept["id"])
    assert snippet["content"] == TEXT
    assert client.delete(f"/api/archives/{rec['id']}").is_success
    items = client.get("/api/favorites").json()["items"]
    assert {i["content"] for i in items} == {LINE, TEXT}
    assert all(i["summary_id"] is None and i["message_row"] is None for i in items)
    assert not c.db.knowledge.citations(rec["id"])


def test_daily_rewrite_keeps_old_favorite(example):
    client, c, archive, _, _, _ = example
    now = int(now_in_tz().timestamp())
    c.db.save_message(GROUP, "6", "a", "青禾", LINE, now)
    archive[0] = f"> 「{TEXT}」 —— 青禾 ({fmt_ts(now, '%H:%M')})"
    first = asyncio.run(c.digest_service.run_summary(GROUP, "today"))
    sid = first["summary_id"]
    rec = client.get(f"/api/archives/{sid}").json()
    save(client, "summary", sid, summary_revision=rec["revision"])
    prior, = rec["citations"]
    archive[0] = "更新版日报"
    second = asyncio.run(c.digest_service.run_summary(GROUP, "today"))
    assert second["summary_id"] == sid
    assert not c.db.knowledge.citations(sid)
    assert client.post("/api/favorites", json={"kind": "citation", "source_id": prior["id"]}).status_code == 404
    assert client.post("/api/favorites", json={
        "kind": "summary", "source_id": sid, "summary_revision": rec["revision"], "excerpt": TEXT
    }).status_code == 409
    assert client.get("/api/favorites").json()["items"][0]["content"] == rec["content"]


def test_library_edit_filter_export_and_delete(example):
    client, _, _, _, make, _ = example
    rec = make()
    first = save(client, "summary", rec["id"], excerpt=TEXT, title="示例", category="工具",
                 tags=["测试", "测试", "经验"], note="保留的备注")
    assert first["tags"] == ["测试", "经验"]
    dup = save(client, "summary", rec["id"], excerpt=TEXT, note="不应被覆盖")
    assert dup["duplicate"] and dup["note"] == "保留的备注"
    save(client, "summary", rec["id"])
    path = f"/api/favorites/{first['id']}"
    assert client.put(path, json={"title": "存储", "category": "技术", "tags": ["SQLite"], "note": "100%_可用"}).is_success
    query = {"category": "技术", "kind": "summary", "tag": "SQLite", "keyword": "%_可用"}
    found = client.get("/api/favorites", params=query).json()
    assert found["total"] == 1 and found["items"][0]["title"] == "存储"
    assert found["categories"] == ["技术"] and found["tags"] == ["SQLite"]
    assert client.get("/api/favorites", params={"tag": "SQL"}).json()["total"] == 0
    assert len(client.get("/api/favorites?limit=1&offset=1").json()["items"]) == 1
    md = client.get("/api/favorites/export", params=query)
    assert md.text.startswith("---\n") and 'tags: ["SQLite"]' in md.text
    assert TEXT in md.text and "100%_可用" in md.text and "核心观点" not in md.text
    assert md.text == client.get("/api/favorites/export", params={"item_id": first["id"]}).text
    assert client.delete(path).is_success and client.delete(path).status_code == 404
    assert client.get(f"/api/archives/{rec['id']}").is_success


def test_qa_snapshot_no_reasoning_and_restore(example, tmp_path):
    client, c, _, _, make, _ = example
    rec = make()
    ref, = rec["citations"]
    session = c.db.qa.create_session(title="数据库问题", group_ids=[GROUP], summary_id=rec["id"])
    for q, a in [("前一问", "前一答"), ("当前问题", "当前回答")]:
        user = c.db.qa.add_message(session["id"], role="user", content=q)
        answer = c.db.qa.add_message(session["id"], role="assistant", content=a, reasoning="隐藏推理")
    assert save(client, "qa", user["id"])["content"] == "当前问题"
    item = save(client, "qa", answer["id"])
    assert "当前问题" in item["content"] and "当前回答" in item["content"]
    assert "前一问" not in item["content"] and "隐藏推理" not in str(item)
    assert client.delete(f"/api/qa/sessions/{session['id']}").is_success
    assert c.db.knowledge.get(item["id"])["session_id"] is None
    snapshot, dest = tmp_path.parent / (tmp_path.name + "-backup"), tmp_path / "copy"
    backup(c.paths.base_dir, snapshot)
    restore(snapshot, dest)
    restored = AppContainer.from_root(dest)
    try:
        assert restored.db.knowledge.get(item["id"])["content"] == item["content"]
        assert restored.db.knowledge.citations(rec["id"]) == [ref]
    finally:
        restored.db.close()


def test_migration_of_v4_quote_with_exact_sources(tmp_path):
    path = tmp_path / "old.db"
    with closing(sqlite3.connect(path)) as conn:
        for version, migrate in MIGRATIONS[:4]:
            migrate(conn)
            conn.execute(f"PRAGMA user_version={version}")
        for mid in ("a", "b"):
            conn.execute("INSERT INTO messages(group_id,message_id,sender_name,content,timestamp,created_at) "
                         "VALUES ('g',?,'名字',?,100,100)", (mid, TEXT))
        conn.execute("INSERT INTO summaries(group_id,group_name,summary_date,start_ts,end_ts,archive_path,"
                     "content,created_at,exact_sources) VALUES ('g','群','1970-01-01',1,101,'x.md',?,110,1)",
                     (f"> 「{TEXT}」 —— 名字 ({fmt_ts(100, '%H:%M', 'UTC')})",))
        conn.execute("INSERT INTO summary_sources VALUES (1,2)")
        conn.commit()
    db = Database(path, tz_name='UTC')
    try:
        from app.storage.migrations import LATEST_SCHEMA_VERSION
        assert db.get_schema_version() == LATEST_SCHEMA_VERSION
        ref, = db.knowledge.citations(1)
        assert ref["message_row"] == 2 and ref["excerpt"] == TEXT
    finally:
        db.close()


def test_pair_parallel_questions_by_explicit_id(api_env):
    client, c = api_env
    sid = c.db.qa.create_session(title="并发问答")["id"]
    q1 = c.db.qa.add_message(sid, role="user", content="第一个问题")
    c.db.qa.add_message(sid, role="user", content="第二个问题")
    answer = c.db.qa.add_message(sid, role="assistant", content="第一条回答",
                                 context_refs={"question_id": q1["id"]})
    result = save(client, "qa", answer["id"])
    assert "第一个问题" in result["content"] and "第二个问题" not in result["content"]


def test_v3_historical_attribution_requires_sender_and_time(tmp_path):
    path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(path)) as conn:
        for version, migrate in MIGRATIONS[:3]:
            migrate(conn)
            conn.execute(f"PRAGMA user_version={version}")
        conn.execute("INSERT INTO messages(group_id,message_id,sender_name,content,timestamp,created_at) "
                     "VALUES ('g','m','小七',?,100,100)", (TEXT,))
        for anchor in (f"> 「{TEXT}」 —— 小七 ({fmt_ts(100, '%H:%M')})", f"> 「{TEXT}」"):
            conn.execute("INSERT INTO summaries(group_id,group_name,summary_date,start_ts,end_ts,archive_path,"
                         "content,created_at) VALUES ('g','群','1970-01-01',1,101,'x.md',?,110)", (anchor,))
        conn.commit()
    db = Database(path)
    try:
        ref, = db.knowledge.citations(1)
        assert ref["message_row"] == 1 and ref["legacy"] == 1
        assert not db.knowledge.citations(2)
    finally:
        db.close()


def test_map_reduce_quote_no_extra_requests_and_cache(example, monkeypatch):
    client, c, archive, _, make, ts = example
    c.config_manager.update_partial({"llm": {"chunk_max_chars": 3000}})
    c.db.save_message(GROUP, "long", "a", "青禾", "长文本" * 800, ts)
    c.db.save_message(GROUP, "more", "a", "青禾", "另一条" * 800, ts)
    calls = []

    async def mock(**kwargs):
        assert "连续逐字原文" in kwargs["messages"][0]["content"]
        calls.append(kwargs["task_type"])
        return LLMResult(content=archive[0], model="mock")

    monkeypatch.setattr(c.llm_client, "chat_completion", mock)
    assert make()["citations"][0]["excerpt"] == TEXT
    assert calls == ["summary_map", "summary_map", "summary_reduce"]
    calls.clear()
    assert make()["citations"][0]["excerpt"] == TEXT
    assert calls == ["summary_reduce"]


def test_context_default_radius_15(example):
    client, c, _, _, _, ts = example
    c.group_service.update_allowed_senders(GROUP, [])
    for i in range(40):
        c.db.save_message(GROUP, f"ctx_{i}", "a", "青禾", f"第{i}条上下文消息", ts + 100 + i)
    with c.db.conn_mgr.read() as conn:
        mid_row = conn.execute(
            "SELECT id FROM messages WHERE group_id=? AND message_id=?", (GROUP, "ctx_20")
        ).fetchone()[0]

    res = client.get(f"/api/messages/{mid_row}/context", params={"group_id": GROUP})
    assert res.status_code == 200
    body = res.json()
    assert body["target"] == mid_row
    assert len(body["items"]) == 31
    assert body["items"][0]["message_id"] == "ctx_5"
    assert body["items"][15]["message_id"] == "ctx_20"
    assert body["items"][30]["message_id"] == "ctx_35"

    # 边界校验保持 1~30
    assert client.get(f"/api/messages/{mid_row}/context", params={"group_id": GROUP, "radius": 0}).status_code == 422
    assert client.get(f"/api/messages/{mid_row}/context", params={"group_id": GROUP, "radius": 31}).status_code == 422
