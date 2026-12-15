from __future__ import annotations

import asyncio
import sqlite3
import time
from contextlib import closing
from pathlib import Path

from fastapi.testclient import TestClient

from app.archive import write_archive_markdown
from app.config import WhitelistGroup
from app.container import AppContainer
from app.database import Database
from app.factory import create_app
from app.llm.types import LLMResult
from app.maintenance import backup, check_archives, restore
from app.storage.migrations import LATEST_SCHEMA_VERSION, MIGRATIONS


def _seed_group_and_data(container: AppContainer):
    cfg = container.config_manager.config
    cfg.whitelist_groups = [
        WhitelistGroup(group_id="1001", name="投研一群"),
        WhitelistGroup(group_id="1002", name="技术二群"),
    ]
    cfg.llm.model = "flagship-model"
    cfg.llm.map_model = "fast-map-model"
    container.config_manager.save(cfg)

    now = int(time.time())
    tz = cfg.timezone

    def add_summary(gid, gname, sdate, rmode, content, offset_sec=0):
        ts = now - 86400 + offset_sec
        path = write_archive_markdown(
            group_id=gid,
            group_name=gname,
            summary_date=sdate,
            start_ts=ts - 3600,
            end_ts=ts,
            message_count=10,
            cleaned_count=8,
            model="test-model",
            total_tokens=100,
            content=content,
            range_mode=rmode,
            overwrite_daily=(rmode == "today"),
            tz_name=tz,
            archives_dir=container.paths.archives_dir,
            created_at=ts,
        )
        return container.db.save_summary_record(
            group_id=gid,
            group_name=gname,
            summary_date=sdate,
            start_ts=ts - 3600,
            end_ts=ts,
            message_count=10,
            cleaned_count=8,
            model="test-model",
            prompt_tokens=60,
            completion_tokens=40,
            total_tokens=100,
            archive_path=str(path),
            content=content,
            range_mode=rmode,
        )

    s1 = add_summary("1001", "投研一群", "2026-12-10", "incremental", "## 半导体周期\n早盘增量讨论：存储芯片报价企稳。", 10)
    s2 = add_summary("1001", "投研一群", "2026-12-10", "today", "## 半导体周期\n全天复盘：存储芯片现货企稳，关注 AI 服务器 HBM 需求。", 20)
    s3 = add_summary("1002", "技术二群", "2026-12-12", "today", "## AI Agent 工程化\n实测多智能体工具调用与 HBM 显存瓶颈。", 30)

    fav = container.knowledge_service.save(
        kind="summary",
        source_id=s2,
        excerpt="存储芯片现货企稳，关注 AI 服务器 HBM 需求。",
        title="HBM 需求观察",
        category="投研",
        tags=["半导体", "HBM"],
        note="持续跟踪下月合约价",
    )

    sess_id = container.db.qa.create_session(
        title="HBM 供应链追问",
        source_type="quote_ask",
        summary_id=s2,
        group_ids=["1001"],
        quoted_text="HBM 需求",
    )["id"]
    container.db.qa.add_message(sess_id, role="user", content="HBM 产能瓶颈何时缓解？")
    container.db.qa.add_message(
        sess_id, role="assistant", content="预计明年下半年随封装良率提升逐步缓解。", reasoning="内部思考过程"
    )
    return s1, s2, s3, fav["id"], sess_id


def test_migration_v5_to_v6_syntheses_and_favorites_link(tmp_path: Path):
    db_path = tmp_path / "v5.db"
    with closing(sqlite3.connect(db_path)) as conn:
        for version, migrate in MIGRATIONS[:5]:
            migrate(conn)
            conn.execute(f"PRAGMA user_version={version}")
        conn.execute(
            "INSERT INTO favorites (fingerprint, kind, title, content, category, tags_json, note, "
            "source_label, source_ts, group_ids_json, created_at, updated_at) "
            "VALUES ('fp1','summary','旧收藏','内容','','[]','','标签',100,'[]',100,100)"
        )
        conn.commit()

    db = Database(db_path)
    try:
        assert db.get_schema_version() == LATEST_SCHEMA_VERSION
        fav = db.knowledge.get(1)
        assert fav is not None
        assert fav["synthesis_id"] is None
        sid = db.syntheses.create(mode="period", title="测试周报", content="核心结论 [D1]")
        assert db.syntheses.get(sid)["title"] == "测试周报"
    finally:
        db.close()


def test_period_candidates_dedup_and_topic_search(tmp_path: Path):
    container = AppContainer.from_root(tmp_path)
    try:
        s1, s2, s3, fid, qid = _seed_group_and_data(container)

        # 周期模式：同群同日有 today 全天日报时，默认跳过 incremental
        period = container.synthesis_service.find_candidates(
            mode="period",
            period_preset="custom",
            start_date="2026-12-09",
            end_date="2026-12-15",
            include_favorites=True,
            include_qa=True,
        )
        by_id = {x["id"]: x for x in period["summaries"]}
        assert by_id[s2]["recommended"] is True
        assert by_id[s1]["recommended"] is False
        assert "全天日报" in by_id[s1]["dedup_hint"]
        assert by_id[s3]["recommended"] is True

        # 专题模式：关键词 HBM 跨群召回日报 + 收藏 + 问答
        topic = container.synthesis_service.find_candidates(
            mode="topic",
            topic_query="HBM",
            include_favorites=True,
            include_qa=True,
        )
        assert {x["id"] for x in topic["summaries"]} == {s2, s3}
        assert [x["id"] for x in topic["favorites"]] == [fid]
        assert [x["id"] for x in topic["qa_sessions"]] == [qid]
        assert topic["favorites"][0]["recommended"] is True
        assert topic["qa_sessions"][0]["recommended"] is True
    finally:
        container.db.close()


def test_generate_synthesis_single_and_map_reduce(tmp_path: Path):
    container = AppContainer.from_root(tmp_path)
    calls = []

    async def fake_chat(*, cfg, messages, task_type="summary", group_id="", max_tokens_override=None):
        calls.append((task_type, cfg.model, messages[0]["content"], messages[1]["content"]))
        if task_type.endswith("_map"):
            return LLMResult(content="分段要点 [D1]", model=cfg.model, prompt_tokens=30, completion_tokens=20, total_tokens=50)
        return LLMResult(
            content="## 专题核心结论\nHBM 需求持续景气 [D1][D2][F1][Q1]。",
            model=cfg.model,
            prompt_tokens=80,
            completion_tokens=40,
            total_tokens=120,
        )

    container.llm_client.chat_completion = fake_chat
    app = create_app(container=container)

    try:
        s1, s2, s3, fid, qid = _seed_group_and_data(container)
        cursor_before = container.db.cursors.get_last_summary_ts("1001")

        with TestClient(app) as client:
            # 1) 单段直出
            r = client.post(
                "/api/syntheses/generate",
                json={
                    "mode": "topic",
                    "title": "HBM 跨群专题",
                    "topic_query": "HBM",
                    "summary_ids": [s2, s3],
                    "favorite_ids": [fid],
                    "qa_session_ids": [qid],
                },
            )
            assert r.status_code == 200
            task_id = r.json()["task_id"]
            task = client.get(f"/api/tasks/{task_id}").json()
            assert task["status"] == "done"
            syn_id = task["result"]["synthesis_id"]

            # 未注入原始聊天 HH:MM 引文指令，且未改动群增量游标
            assert calls[0][0] == "synthesis_direct"
            assert "连续逐字原文" not in calls[0][2]
            assert "内部思考过程" not in calls[0][3]
            assert container.db.cursors.get_last_summary_ts("1001") == cursor_before

            # 详情与来源追溯
            detail = client.get(f"/api/syntheses/{syn_id}").json()
            assert detail["title"] == "HBM 跨群专题"
            assert [s["ref_key"] for s in detail["sources"]] == ["D1", "D2", "F1", "Q1"]
            assert all(s["exists"] for s in detail["sources"])
            assert Path(detail["archive_path"]).is_file()

            # 下载、置顶与重命名
            dl = client.get(f"/api/syntheses/{syn_id}/download")
            assert dl.status_code == 200
            assert "HBM 跨群专题" in dl.text
            assert "## 引用来源清单" in dl.text

            upd = client.patch(f"/api/syntheses/{syn_id}", json={"title": "HBM 深度专题", "pinned": True})
            assert upd.status_code == 200
            assert upd.json()["pinned"] is True

            # 搜索服务覆盖 syntheses
            sr = container.search_service.search("HBM", scope="all")
            assert any(item["id"] == syn_id for item in sr["syntheses"])

            # 2) 多段 Map-Reduce（调小 chunk_max_chars 触发双模型分段）
            calls.clear()
            container.config_manager.config.llm.chunk_max_chars = 3000
            big_text = ("A" * 2200) + "\n\n" + ("B" * 2200)
            s_big = container.db.save_summary_record(
                group_id="1001", group_name="投研一群", summary_date="2026-12-13",
                start_ts=1, end_ts=2, message_count=5, cleaned_count=5, model="m",
                prompt_tokens=1, completion_tokens=1, total_tokens=2,
                archive_path=str(tmp_path / "archives" / "big.md"), content=big_text, range_mode="today",
            )
            r2 = client.post(
                "/api/syntheses/generate",
                json={"mode": "period", "title": "长周期周报", "summary_ids": [s2, s_big]},
            )
            assert r2.status_code == 200
            t2 = client.get(f"/api/tasks/{r2.json()['task_id']}").json()
            assert t2["status"] == "done"
            map_calls = [c for c in calls if c[0] == "synthesis_map"]
            reduce_calls = [c for c in calls if c[0] == "synthesis_reduce"]
            assert len(map_calls) >= 2
            assert all(c[1] == "fast-map-model" for c in map_calls)
            assert len(reduce_calls) == 1
            assert reduce_calls[0][1] == "flagship-model"
    finally:
        container.db.close()


def test_synthesis_source_deletion_favorites_and_maintenance(tmp_path: Path):
    container = AppContainer.from_root(tmp_path)

    async def fake_chat(*, cfg, messages, task_type="summary", group_id="", max_tokens_override=None):
        return LLMResult(content="## 本期主线与核心结论\n关键总结 [D1][Q1]。", model=cfg.model, total_tokens=50)

    container.llm_client.chat_completion = fake_chat
    app = create_app(container=container)

    try:
        s1, s2, s3, fid, qid = _seed_group_and_data(container)
        with TestClient(app) as client:
            r = client.post(
                "/api/syntheses/generate",
                json={"mode": "period", "title": "本周汇总", "summary_ids": [s2], "qa_session_ids": [qid]},
            )
            syn_id = client.get(f"/api/tasks/{r.json()['task_id']}").json()["result"]["synthesis_id"]

            # 收藏整合片段
            fav_res = client.post(
                "/api/favorites",
                json={
                    "kind": "synthesis",
                    "source_id": syn_id,
                    "excerpt": "关键总结 [D1][Q1]。",
                    "title": "整合摘录",
                    "tags": ["周报"],
                },
            )
            assert fav_res.status_code == 200
            fav_id = fav_res.json()["id"]
            assert fav_res.json()["synthesis_id"] == syn_id

            exp = client.get(f"/api/favorites/export?item_id={fav_id}")
            assert exp.status_code == 200
            assert "知识整合" in exp.text

            # 维护检查：初始 0 异常；损坏整合归档文件后能被检出并无覆盖修复
            assert check_archives(tmp_path) == {}
            syn_detail = client.get(f"/api/syntheses/{syn_id}").json()
            Path(syn_detail["archive_path"]).write_text("corrupted", encoding="utf-8")
            issues = check_archives(tmp_path)
            assert f"S{syn_id}" in issues
            check_archives(tmp_path, repair=True)
            assert check_archives(tmp_path) == {}

            # 快照备份与恢复
            snap_dir = tmp_path.parent / f"snap_{tmp_path.name}"
            restored_dir = tmp_path.parent / f"restored_{tmp_path.name}"
            backup(tmp_path, snap_dir)
            restore(snap_dir, restored_dir)
            assert check_archives(restored_dir) == {}
            restored_db = Database(restored_dir / "data" / "qq_digest.db")
            try:
                assert restored_db.syntheses.get(syn_id)["title"] == "本周汇总"
            finally:
                restored_db.close()

            # 删除来源日报与问答后，整合来源仍保留快照元信息并标记 exists=False
            client.delete(f"/api/archives/{s2}")
            client.delete(f"/api/qa/sessions/{qid}")
            after = client.get(f"/api/syntheses/{syn_id}").json()
            assert len(after["sources"]) == 2
            assert all(s["exists"] is False for s in after["sources"])
            assert after["sources"][0]["source_group_name"] == "投研一群"

            # 删除整合记录：文件被删，已收藏条目保留且 synthesis_id 置空
            del_r = client.delete(f"/api/syntheses/{syn_id}")
            assert del_r.status_code == 200
            assert container.db.knowledge.get(fav_id)["synthesis_id"] is None
    finally:
        container.db.close()


def test_synthesis_cancel_stops_without_saving(tmp_path: Path):
    container = AppContainer.from_root(tmp_path)

    async def fake_chat(*, cfg, messages, task_type="summary", group_id="", max_tokens_override=None):
        return LLMResult(content="不应保存", model=cfg.model, total_tokens=10)

    container.llm_client.chat_completion = fake_chat

    try:
        _, s2, _, _, _ = _seed_group_and_data(container)
        started = container.synthesis_service.start_generate(
            mode="period", title="待取消任务", summary_ids=[s2]
        )
        tid = started["task_id"]
        container.task_manager.request_cancel(tid, "手动停止")
        asyncio.run(container.synthesis_service.run_generate_task(tid))
        task = container.task_manager.get_task(tid)
        assert task["status"] == "cancelled"
        assert container.db.syntheses.list_syntheses()["total"] == 0
    finally:
        container.db.close()
