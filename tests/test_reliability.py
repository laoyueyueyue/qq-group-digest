import asyncio
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from app.archive import matches_archive
from app.config import AppConfig, WhitelistGroup
from app.container import AppContainer
from app.database import Database
from app.llm import LLMResult
from app.maintenance import backup, check_archives, restore
from app.storage.migrations import MIGRATIONS
from app.tz import now_in_tz


@pytest.fixture
def digest(isolated_container, monkeypatch):
    c = isolated_container
    c.config_manager.save(AppConfig(whitelist_groups=[WhitelistGroup(group_id="g", name="测试群")]))
    calls = []

    async def summarize(**kwargs):
        calls.append(kwargs["chunks"])
        return LLMResult(content=f"测试正文 {len(calls)}", model="mock", prompt_tokens=1,
                         completion_tokens=2, total_tokens=3, duration_ms=1)

    monkeypatch.setattr(c.llm_client, "summarize_chunks", summarize)
    c.now = int(now_in_tz().timestamp())
    return c


def add(c, mid, offset=0, sender="a"):
    assert c.db.save_message("g", mid, sender, "成员" + sender, "完整测试消息 " + mid, c.now + offset)


def run(c, mode="incremental", **kwargs):
    return asyncio.run(c.digest_service.run_summary("g", mode, **kwargs))


def pending(c):
    count = c.group_service.list_dashboard_groups()[0]["pending_messages"]
    pre = c.digest_service.check_summary_overlap("g")
    assert count == pre["message_count"] == pre["pending_messages"]
    return count


def test_incremental_daily_alternation(digest):
    c = digest
    add(c, "one")
    first = run(c)
    daily = run(c, "today")
    assert first["archive_path"] != daily["archive_path"]
    add(c, "two")
    last = run(c)
    updated = run(c, "today")
    assert updated["summary_id"] == daily["summary_id"]
    assert updated["archive_path"] == daily["archive_path"]
    for rec in (first, updated, last):
        assert Path(rec["archive_path"]).read_text(encoding="utf-8").endswith(rec["content"] + "\n")
    assert c.digest_service.remove_summary(first["summary_id"])
    assert Path(updated["archive_path"]).exists() and Path(last["archive_path"]).exists()


def test_late_and_same_second_messages(digest):
    c = digest
    add(c, "first", -10)
    run(c)
    add(c, "late", -900)
    add(c, "same", -10)
    assert pending(c) == 2
    result = run(c)
    assert result["raw_count"] == 2
    assert pending(c) == 0 and run(c)["empty"]
    src = c.group_service.get_archive_source_messages(result["summary_id"])
    assert [m["message_id"] for m in src["items"]] == ["late", "same"]


def test_member_change_and_range_holes(digest):
    c = digest
    add(c, "yesterday", -86400)
    add(c, "filtered", -10, "b")
    add(c, "today")
    c.group_service.update_allowed_senders("g", ["a"])
    assert run(c, "today")["raw_count"] == 1
    assert pending(c) == 1
    c.group_service.update_allowed_senders("g", ["b", "a"])
    assert pending(c) == 2
    assert run(c, "yesterday")["raw_count"] == 1
    assert c.db.get_last_summary_ts("g") == c.now
    assert pending(c) == 1
    assert run(c)["raw_count"] == 1
    c.group_service.update_allowed_senders("g", [])
    assert pending(c) == 0


def test_inflight_message_and_failed_daily_update(digest, monkeypatch):
    c = digest
    add(c, "existing")
    real = c.llm_client.summarize_chunks

    async def during_completion(**kwargs):
        add(c, "arrived_while_busy")
        return await real(**kwargs)

    monkeypatch.setattr(c.llm_client, "summarize_chunks", during_completion)
    daily = run(c, "today")
    path = Path(daily["archive_path"])
    previous = path.read_bytes()
    assert pending(c) == 1
    monkeypatch.setattr(c.llm_client, "summarize_chunks", real)

    def fail(*args):
        raise RuntimeError("模拟事务失败")

    with monkeypatch.context() as m:
        m.setattr(c.db, "record_coverage", fail)
        for mode in ("today", "incremental"):
            with pytest.raises(RuntimeError, match="模拟事务失败"):
                run(c, mode)
    assert path.read_bytes() == previous
    assert list(c.paths.archives_dir.rglob("*.md")) == [path]
    assert c.db.get_summary_by_id(daily["summary_id"])["content"] == daily["content"]
    assert pending(c) == 1
    assert run(c)["raw_count"] == 1


def test_legacy_conflict_repair_and_qa(digest):
    c = digest
    add(c, "m")
    first, daily = run(c), run(c, "today")
    sid = first["summary_id"]
    qa = c.db.qa.create_session(summary_id=sid, title="引用")
    daily_file = Path(daily["archive_path"])
    original = daily_file.read_bytes()
    with c.db.conn_mgr.write() as conn:
        conn.execute("UPDATE summaries SET archive_path=? WHERE id=?", (str(daily_file), sid))
    root = c.paths.base_dir
    assert check_archives(root) == {sid: "共用路径", daily["summary_id"]: "共用路径"}
    assert len(check_archives(root, repair=True)) == 2
    assert not check_archives(root)
    assert daily_file.read_bytes() == original
    assert c.db.qa.get_session(qa["id"])["summary_id"] == sid
    first_path = Path(c.db.get_summary_by_id(sid)["archive_path"])
    assert first["content"] in first_path.read_text(encoding="utf-8")
    first_path.write_text("手动编辑的内容", encoding="utf-8")
    Path(c.db.get_summary_by_id(daily["summary_id"])["archive_path"]).unlink()
    assert check_archives(root, repair=True) == {sid: "文件内容与数据库不同", daily["summary_id"]: "文件缺失"}
    assert first_path.read_text(encoding="utf-8") == "手动编辑的内容"
    assert not check_archives(root)


def test_delete_shared_or_external_file_keeps_original(digest):
    c = digest
    add(c, "m")
    first, daily = run(c), run(c, "today")
    path = Path(daily["archive_path"])
    with c.db.conn_mgr.write() as conn:
        conn.execute("UPDATE summaries SET archive_path=? WHERE id=?", (str(path), first["summary_id"]))
    assert c.digest_service.remove_summary(daily["summary_id"])
    assert path.exists()
    outside = c.paths.base_dir / "other.md"
    outside.write_text("笔记", encoding="utf-8")
    with c.db.conn_mgr.write() as conn:
        conn.execute("UPDATE summaries SET archive_path=?", (str(outside),))
    assert c.digest_service.remove_summary(first["summary_id"])
    assert outside.exists()


def test_snapshot_restores_qa_sources_filters_and_fts(tmp_path, monkeypatch):
    c = AppContainer.from_root(tmp_path / "source")
    cfg = AppConfig(whitelist_groups=[WhitelistGroup(group_id="g", name="测试群", allowed_senders=["a"])])
    cfg.llm.api_key = "fixture-secret"
    cfg.onebot.access_token = "fixture-token"
    cfg.schedule.auto_summary_enabled = True
    c.config_manager.save(cfg)
    c.now = int(now_in_tz().timestamp())

    async def fake(**kwargs):
        return LLMResult(content="原始归档测试", model="mock")

    monkeypatch.setattr(c.llm_client, "summarize_chunks", fake)
    snapshot, target = tmp_path / "snapshot", tmp_path / "restored"
    try:
        add(c, "first")
        daily = run(c, "today")
        add(c, "late", -300)
        add(c, "ignored", -120, "b")
        sid = daily["summary_id"]
        chat = c.db.qa.create_session(summary_id=sid, title="知识库")
        c.db.qa.add_message(chat["id"], role="user", content="问题")
        backup(c.paths.base_dir, snapshot)
        assert "fixture-" not in (snapshot / "groups.json").read_text(encoding="utf-8")
        restore(snapshot, target)
        with pytest.raises(FileExistsError):
            restore(snapshot, target)
        assert not check_archives(target)
        restored = AppContainer.from_root(target)
        try:
            assert restored.db.get_total_message_count() == 3
            assert pending(restored) == 1
            assert restored.config_manager.config.get_allowed_senders("g") == ["a"]
            assert not restored.config_manager.config.schedule.auto_summary_enabled
            session = restored.db.qa.get_session(chat["id"])
            assert session["messages"][0]["content"] == "问题" and session["summary_id"] == sid
            row = restored.db.search_summaries(["原始归档"])[0]
            assert Path(row["archive_path"]).is_relative_to(target)
            assert matches_archive(Path(row["archive_path"]), row)
            assert restored.group_service.get_archive_source_messages(sid)["actual_count"] == 1
        finally:
            restored.db.close()
        (snapshot / "groups.json").write_bytes(b"{}")
        with pytest.raises(ValueError, match="校验失败"):
            restore(snapshot, tmp_path / "bad")
        assert not (tmp_path / "bad").exists()
    finally:
        c.db.close()


def test_upgrade_v3_cursor_and_cleanup(tmp_path):
    db_path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(db_path)) as conn:
        for version, migrate in MIGRATIONS[:3]:
            migrate(conn)
            conn.execute(f"PRAGMA user_version={version}")
        conn.execute("INSERT INTO group_cursors VALUES ('g', 500, 600)")
        conn.executemany(
            "INSERT INTO messages(group_id,message_id,content,timestamp,created_at) VALUES ('g',?,'测试消息',?,?)",
            [("old", 500, 590), ("backfill", 300, 700), ("new", 501, 590)],
        )
        conn.commit()
    db = Database(db_path)
    try:
        from app.storage.migrations import LATEST_SCHEMA_VERSION
        assert db.get_schema_version() == LATEST_SCHEMA_VERSION
        assert db.get_group_stats("g")["pending_messages"] == 2
        db.save_message("g", "same", "a", "A", "同秒补抓", 500)
        assert db.get_group_stats("g")["pending_messages"] == 3
        assert db.cleanup_old_messages() == 4
        with db.conn_mgr.read() as conn:
            assert conn.execute("SELECT count(*) FROM processed_messages").fetchone()[0] == 0
    finally:
        db.close()


def test_silent_members_reopen_rename_timeout_and_offline(api_env, monkeypatch):
    client, c = api_env
    c.config_manager.save(AppConfig(whitelist_groups=[WhitelistGroup(group_id="90001", name="测试群")]))
    url = "/api/groups/90001"
    assert client.put(url + "/allowed-senders", json={"allowed_senders": ["1002", "1001"]}).is_success
    assert c.config_manager.reload().get_allowed_senders("90001") == ["1002", "1001"]
    assert client.get(url + "/members").json()["allowed_senders"] == ["1002", "1001"]
    for i, name in enumerate(["旧名", "新名"]):
        c.db.save_message("90001", str(i), "1001", name, "资料", 100)
    card = client.get("/api/dashboard").json()["groups"][0]
    assert card["allowed_sender_names"] == ["1002", "新名"]
    assert card["pending_messages"] == 2

    async def roster(*args, **kwargs):
        return {"ok": True, "members": [
            {"sender_id": "1002", "sender_name": "静默", "card": "静默"},
            {"sender_id": "1001", "sender_name": "最新名片", "card": "最新名片"},
        ]}

    async def timeout(*args, **kwargs):
        raise asyncio.TimeoutError()

    monkeypatch.setattr(c.onebot_hub, "fetch_group_member_list", roster)
    assert client.post(url + "/members/sync").is_success
    monkeypatch.setattr(c.onebot_hub, "fetch_group_member_list", timeout)
    assert client.post(url + "/members/sync").status_code == 400
    card = client.get("/api/dashboard").json()["groups"][0]
    assert card["allowed_sender_names"] == ["静默", "最新名片"]
    assert card["allowed_senders"] == ["1002", "1001"]
    assert client.get(url + "/members").json()["members"][0]["sender_name"] == "最新名片"


def test_daily_preflight_ignores_pending_outside_today(digest):
    c = digest
    add(c, "today")
    run(c, "today")
    add(c, "old", -86400)
    check = c.digest_service.check_summary_overlap("g", "today")
    assert check["should_warn"] and check["pending_messages"] == 1
    assert check["pending_in_range"] == 0
    add(c, "late_today")
    assert not c.digest_service.check_summary_overlap("g", "today")["should_warn"]
    day = now_in_tz().strftime("%Y-%m-%d")
    assert run(c, "custom", start_date=day)["raw_count"] == 2
    assert pending(c) == 1


def test_expired_sources_do_not_fall_back_to_another_message(digest):
    c = digest
    add(c, "old", -3 * 86400)
    result = run(c)
    assert c.db.cleanup_old_messages(1) == 1
    add(c, "other", -3 * 86400)
    src = c.group_service.get_archive_source_messages(result["summary_id"])
    assert src["expired"] and src["items"] == []
    assert pending(c) == 1


def test_empty_model_result_does_not_consume_progress(digest, monkeypatch):
    c = digest
    add(c, "first")

    async def empty(**kwargs):
        return LLMResult(content=" ", model="mock")

    monkeypatch.setattr(c.llm_client, "summarize_chunks", empty)
    with pytest.raises(ValueError, match="空总结"):
        run(c)
    assert pending(c) == 1 and c.db.count_summaries() == 0


def test_unmatched_archive_download_is_read_only(api_env):
    client, c = api_env
    path = c.paths.archives_dir / "shared.md"
    path.write_text("其他归档", encoding="utf-8")
    sid = c.db.save_summary_record("g", "测试群", "2026-01-01", 1, 2, 1, 1, "mock",
                                   1, 1, 2, str(path), "当前归档")
    result = client.get(f"/api/archives/{sid}/download")
    assert result.is_success and "当前归档" in result.text and "其他归档" not in result.text
    assert path.read_text(encoding="utf-8") == "其他归档"


def test_numeric_nickname_cannot_impersonate_selected_account(digest):
    c = digest
    c.group_service.update_allowed_senders("g", ["1002"])
    c.db.save_message("g", "a", "1001", "1002", "别人的消息", c.now)
    c.db.save_message("g", "b", "1002", "成员", "选中成员的消息", c.now)
    assert pending(c) == 1
    assert run(c)["raw_count"] == 1
    assert c.db.get_total_message_count() == 2


def test_latest_roster_response_wins(digest, monkeypatch):
    c = digest

    async def exercise():
        wait = asyncio.Event()

        async def fetch(group_id, no_cache):
            if not no_cache:
                await wait.wait()
            name = "新名片" if no_cache else "旧名片"
            return {"ok": True, "members": [{"sender_id": "1001", "sender_name": name, "card": name}]}

        monkeypatch.setattr(c.onebot_hub, "fetch_group_member_list", fetch)
        sync = c.group_service.sync_members_from_onebot
        older = asyncio.create_task(sync("g", c.onebot_hub))
        await asyncio.sleep(0)
        assert (await sync("g", c.onebot_hub, no_cache=True))["ok"]
        wait.set()
        assert not (await older)["ok"]
        assert c.group_service.list_members("g")["members"][0]["sender_name"] == "新名片"

    asyncio.run(exercise())
