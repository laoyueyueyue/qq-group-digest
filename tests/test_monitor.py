from __future__ import annotations

import asyncio
import os
import sqlite3
import time
from pathlib import Path

import httpx
import pytest

from app.archive import write_archive_markdown
from app.config import AppConfig, LLMConfig, WhitelistGroup
from app.database import Database
from app.llm import ChunkCache, LLMClient, LLMResult, classify_request_error
from app.maintenance import backup, check_archives, restore
from app.storage.migrations import LATEST_SCHEMA_VERSION, MIGRATIONS


def test_sqlite_v6_to_v7_migration_and_maintenance_snapshot(tmp_path: Path):
    """验证 v6 旧库无损升级至 v7（保留历史 token_usage 并补齐遥测列）及 maintenance 快照恢复。"""
    root = tmp_path / "app_root"
    data_dir = root / "data"
    data_dir.mkdir(parents=True)
    db_path = data_dir / "qq_digest.db"
    (data_dir / "config.json").write_text(AppConfig().model_dump_json(), encoding="utf-8")

    # 构建 v6 数据库并写入一条旧格式 token_usage
    conn = sqlite3.connect(str(db_path))
    for ver, fn in MIGRATIONS:
        if ver <= 6:
            fn(conn)
            conn.execute(f"PRAGMA user_version = {ver}")
    conn.execute(
        """
        INSERT INTO token_usage (
            task_type, group_id, model, prompt_tokens, completion_tokens, total_tokens, duration_ms, created_at
        ) VALUES ('summary_direct', '10001', 'deepseek-chat', 1200, 300, 1500, 2400, ?)
        """,
        (int(time.time()),),
    )
    conn.commit()
    conn.close()

    # 打开 Database 触发 v6 -> 最新版本无损迁移
    db = Database(db_path)
    try:
        assert db.get_schema_version() == LATEST_SCHEMA_VERSION
        total, logs = db.tokens.query_call_logs(limit=10)
        assert total == 1
        row = logs[0]
        assert row["status"] == "ok"
        assert row["ttft_ms"] == 0
        assert row["retries"] == 0
        assert row["error_type"] == ""
        assert row["cache_hit"] == 0

        # 新遥测字段正常写入
        db.record_token_usage(
            "qa_stream",
            "10001",
            "deepseek-reasoner",
            0,
            0,
            0,
            4500,
            status="error",
            ttft_ms=0,
            retries=2,
            error_type="timeout",
            error_message="等待模型响应超时",
        )
        stats = db.get_token_stats()
        assert stats["today_calls"] == 1
        assert stats["today_errors"] == 1
        assert stats["today_tokens"] == 1500
    finally:
        db.close()

    # maintenance 快照备份与恢复兼容 v7
    snap = tmp_path / "snapshot.zip"
    backup(root, snap)
    restored_root = tmp_path / "restored"
    restore(snap, restored_root)
    assert check_archives(restored_root) == {}


def test_llm_transport_records_ttft_retries_errors_and_cache_hits(tmp_path: Path, monkeypatch):
    """验证真实传输层自动记录成功 TTFT/重试、失败分类，以及 Map-Reduce 缓存命中遥测。"""
    db = Database(tmp_path / "telemetry.db")
    cache_dir = tmp_path / "cache"
    llm = LLMClient(db, cache_dir=cache_dir)

    # 1) 第一次 503，第二次流式成功 -> retries=1, ttft_ms>=1, status='ok'
    call_counter = {"n": 0}

    class _FakeResp503:
        status_code = 503
        headers = {"content-type": "application/json"}
        request = httpx.Request("POST", "http://127.0.0.1:3425/v1/chat/completions")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aread(self):
            return b'{"error": "temporary overloaded"}'

    class _FakeStreamOk:
        status_code = 200
        headers = {"content-type": "text/event-stream"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            yield 'data: {"model":"deepseek-chat","choices":[{"delta":{"content":"OK"}}]}'
            yield 'data: {"model":"deepseek-chat","choices":[{"finish_reason":"stop"}],"usage":{"prompt_tokens":20,"completion_tokens":10,"total_tokens":30}}'
            yield "data: [DONE]"

    class _FakeRetryClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers=None, json=None):
            call_counter["n"] += 1
            return _FakeResp503() if call_counter["n"] == 1 else _FakeStreamOk()

    async def _fast_sleep(_sec):
        return None

    monkeypatch.setattr(httpx, "AsyncClient", _FakeRetryClient)
    monkeypatch.setattr(asyncio, "sleep", _fast_sleep)

    cfg = LLMConfig(model="deepseek-chat", max_retries=2, timeout_seconds=30)
    res = asyncio.run(
        llm.chat_completion(
            cfg=cfg,
            messages=[{"role": "user", "content": "hi"}],
            task_type="summary_direct",
            group_id="g1",
        )
    )
    assert res.content == "OK"
    assert res.retries == 1
    assert res.ttft_ms >= 1

    # 2) 持续超时失败 -> 记录 status='error', error_type='timeout', retries=1
    class _FakeTimeoutClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers=None, json=None):
            raise httpx.ReadTimeout("")

    monkeypatch.setattr(httpx, "AsyncClient", _FakeTimeoutClient)
    with pytest.raises(RuntimeError, match="超时"):
        asyncio.run(
            llm.chat_completion(
                cfg=cfg,
                messages=[{"role": "user", "content": "slow"}],
                task_type="qa_stream",
                group_id="g1",
            )
        )

    # 3) Map-Reduce 命中 ChunkCache -> 自动记录 status='cache_hit'
    chunks = ["分段A内容", "分段B内容"]
    cache = ChunkCache(cache_dir)
    key_a = cache.build_key(
        model="deepseek-chat",
        map_prompt="map prompt",
        summary_style="auto",
        whitelist_active=False,
        custom_focus="",
        chunk=chunks[0],
    )
    cache.set(key_a, "缓存好的片段A提炼")

    async def _fake_chat(cfg, messages, task_type="summary", group_id="", max_tokens_override=None):
        db.record_token_usage(task_type, group_id, cfg.model, 100, 50, 150, 500, ttft_ms=120)
        return LLMResult(content="提炼结果", model=cfg.model, prompt_tokens=100, completion_tokens=50, total_tokens=150, duration_ms=500)

    monkeypatch.setattr(llm, "chat_completion", _fake_chat)
    asyncio.run(
        llm.summarize_chunks(
            cfg=cfg,
            group_id="g1",
            group_name="投研交流群",
            time_range_label="今日",
            chunks=chunks,
            summary_prompt="sum prompt",
            map_prompt="map prompt",
            append_citation_instruction=False,
        )
    )

    total, logs = db.tokens.query_call_logs(limit=20)
    assert total == 5  # 1重试成功 + 1超时失败 + 1cache_hit + 1map + 1reduce
    statuses = [item["status"] for item in logs]
    assert statuses.count("ok") == 3
    assert statuses.count("error") == 1
    assert statuses.count("cache_hit") == 1

    err_log = next(x for x in logs if x["status"] == "error")
    assert err_log["error_type"] == "timeout"
    assert err_log["retries"] == 1

    retry_ok = next(x for x in logs if x["task_type"] == "summary_direct")
    assert retry_ok["retries"] == 1
    assert retry_ok["ttft_ms"] >= 1
    db.close()


def test_classify_request_error_variants():
    assert classify_request_error(httpx.ReadTimeout("")) == "timeout"
    assert classify_request_error(httpx.ConnectError("refused")) == "connect"
    assert classify_request_error(RuntimeError("模型接口请求失败 (HTTP 401): invalid api key")) == "auth_error"
    assert classify_request_error(RuntimeError("模型接口请求失败 (HTTP 429): rate limit")) == "rate_limit"
    assert classify_request_error(RuntimeError("模型接口请求失败 (HTTP 400): context_length")) == "bad_request"
    assert classify_request_error(RuntimeError("模型返回内容为空")) == "empty_response"
    assert classify_request_error(httpx.RemoteProtocolError("EOF")) == "stream_abort"


def test_monitor_api_overview_logs_health_repair_and_cache(api_env, monkeypatch):
    """端到端覆盖 /api/monitor/* 全套监控、日志排障、系统体检修复与分段缓存接口。"""
    client, container = api_env
    container.config_manager.save(
        AppConfig(
            whitelist_groups=[
                WhitelistGroup(group_id="10001", name="投研交流群", enabled=True),
                WhitelistGroup(group_id="10002", name="AI 实战群", enabled=True),
            ]
        )
    )

    now = int(time.time())
    yesterday = now - 86400

    # 写入多维度样本数据
    container.db.record_token_usage(
        "summary_direct", "10001", "deepseek-chat", 2000, 500, 2500, 2500,
        status="ok", ttft_ms=650, retries=0, created_at=now,
    )
    container.db.record_token_usage(
        "synthesis_reduce", "10001,10002", "deepseek-reasoner", 4000, 1000, 5000, 10000,
        status="ok", ttft_ms=2200, retries=1, created_at=now - 300,
    )
    container.db.record_token_usage(
        "qa_stream", "10002", "deepseek-chat", 0, 0, 0, 1800,
        status="error", ttft_ms=0, retries=2, error_type="rate_limit",
        error_message="HTTP 429 Too Many Requests", created_at=yesterday,
    )
    container.db.record_token_usage(
        "summary_map", "10001", "deepseek-chat", 0, 0, 0, 0,
        status="cache_hit", cache_hit=True, created_at=now - 100,
    )

    # 1) 总览接口
    r_ov = client.get("/api/monitor/overview?days=7")
    assert r_ov.status_code == 200
    ov = r_ov.json()
    assert ov["days"] == 7
    assert len(ov["daily_trend"]) == 7
    assert ov["kpi"]["total_tokens"] == 7500
    assert ov["kpi"]["ok_calls"] == 2
    assert ov["kpi"]["error_calls"] == 1
    assert ov["kpi"]["cache_hits"] == 1
    assert ov["kpi"]["total_calls"] == 3
    assert ov["kpi"]["success_rate"] == 66.7
    assert ov["kpi"]["retry_calls"] == 2
    assert ov["kpi"]["avg_ttft_ms"] == 1425
    assert len(ov["models"]) == 2
    assert len(ov["error_breakdown"]) == 1
    assert ov["error_breakdown"][0]["error_type"] == "rate_limit"
    assert "限流" in ov["error_breakdown"][0]["label"]
    assert any(g["group_name"] == "投研交流群" for g in ov["by_group"])

    # 2) 调用流水筛选与排障建议
    r_err = client.get("/api/monitor/logs?status=error")
    assert r_err.status_code == 200
    err_data = r_err.json()
    assert err_data["total"] == 1
    assert err_data["items"][0]["error_type"] == "rate_limit"
    assert err_data["items"][0]["group_name"] == "AI 实战群"
    assert "配额" in err_data["items"][0]["suggestion"]

    r_model = client.get("/api/monitor/logs?model=deepseek-reasoner")
    assert r_model.status_code == 200
    assert r_model.json()["total"] == 1

    # 3) 写入一条日报并删掉磁盘归档 -> 体检检测到异常 -> 一键无损修复
    md_path = write_archive_markdown(
        group_id="10001",
        group_name="投研交流群",
        summary_date="2026-12-15",
        start_ts=now - 3600,
        end_ts=now,
        message_count=5,
        cleaned_count=5,
        model="deepseek-chat",
        total_tokens=2500,
        content="## 今日概览\n测试归档内容。",
        archives_dir=container.paths.archives_dir,
        tz_name="Asia/Shanghai",
    )
    container.db.save_summary_record(
        group_id="10001",
        group_name="投研交流群",
        summary_date="2026-12-15",
        start_ts=now - 3600,
        end_ts=now,
        message_count=5,
        cleaned_count=5,
        model="deepseek-chat",
        prompt_tokens=2000,
        completion_tokens=500,
        total_tokens=2500,
        archive_path=str(md_path),
        content="## 今日概览\n测试归档内容。",
    )
    md_path.unlink()  # 制造文件缺失

    async def _fake_list_models(_cfg):
        return ["deepseek-chat", "deepseek-reasoner"]

    monkeypatch.setattr(container.llm_client, "list_models", _fake_list_models)
    r_health = client.get("/api/monitor/health?probe_llm=true")
    assert r_health.status_code == 200
    health = r_health.json()
    assert health["schema_version"] == LATEST_SCHEMA_VERSION
    assert health["archive_issue_count"] == 1
    assert health["probe_llm"]["ok"] is True
    assert health["probe_llm"]["model_count"] == 2

    # 一键无损修复归档
    r_repair = client.post("/api/monitor/health/repair")
    assert r_repair.status_code == 200
    rep = r_repair.json()
    assert rep["ok"] is True
    assert rep["repaired_count"] == 1
    assert rep["remaining_count"] == 0

    r_health2 = client.get("/api/monitor/health")
    assert r_health2.json()["archive_issue_count"] == 0

    # 4) 分段缓存列表、安全单删与过期/全量清理
    cache = ChunkCache(container.paths.cache_dir)
    k_new = cache.build_key(
        model="deepseek-chat", map_prompt="p", summary_style="auto",
        whitelist_active=False, custom_focus="", chunk="新片段",
    )
    k_old = cache.build_key(
        model="deepseek-chat", map_prompt="p", summary_style="auto",
        whitelist_active=False, custom_focus="", chunk="旧片段",
    )
    cache.set(k_new, "这是最新的分段提炼预览")
    old_path = cache.set(k_old, "这是 5 天前的旧分段提炼")
    five_days_ago = time.time() - 5 * 86400
    os.utime(old_path, (five_days_ago, five_days_ago))

    r_cache = client.get("/api/monitor/cache")
    assert r_cache.status_code == 200
    c_data = r_cache.json()
    assert c_data["total_files"] == 2
    assert c_data["expired_files"] == 1
    assert len(c_data["items"]) == 2

    # 防路径穿越：非法键名返回 404
    r_bad = client.delete("/api/monitor/cache/not-a-sha1-key")
    assert r_bad.status_code == 404

    # 仅清理过期缓存 -> 删 1 留 1
    r_clean_exp = client.post("/api/monitor/cache/cleanup", json={"mode": "expired", "days": 3})
    assert r_clean_exp.status_code == 200
    assert r_clean_exp.json()["removed"] == 1
    assert r_clean_exp.json()["cache"]["total_files"] == 1

    # 单条删除剩余有效缓存
    r_del = client.delete(f"/api/monitor/cache/{k_new}")
    assert r_del.status_code == 200
    assert client.get("/api/monitor/cache").json()["total_files"] == 0
