from __future__ import annotations

import asyncio
import time
from pathlib import Path

import httpx

from app.config import ConfigManager, LLMConfig, WhitelistGroup
from app.database import Database
from app.llm import LLMClient, LLMResult, _format_request_error
from app.sample_data import generate_demo_messages
from app.service import DigestService
from app.services.task_manager import TaskManager
from app.tz import dt_from_ts


def test_end_to_end_summary_with_mock_llm(tmp_path: Path, monkeypatch):
    cfg_mgr = ConfigManager(tmp_path / "cfg.json")
    db = Database(tmp_path / "e2e.db")
    llm = LLMClient(db, cache_dir=tmp_path / "cache")

    async def fake_chat_completion(cfg, messages, task_type="summary", group_id="", max_tokens_override=None):
        return LLMResult(
            content="## 📊 今日概览\n测试通过。\n\n## 💡 核心干货与深度讨论\n### 1. SQLite WAL\n> 「开启 WAL 模式丝滑得一批」 —— 架构师老陈 (09:16)\n",
            model="mock-deepseek",
            prompt_tokens=320,
            completion_tokens=180,
            total_tokens=500,
            duration_ms=120,
        )

    monkeypatch.setattr(llm, "chat_completion", fake_chat_completion)

    gid, gname, msgs = generate_demo_messages("demo_e2e")
    cfg = cfg_mgr.config
    cfg.whitelist_groups.append(WhitelistGroup(group_id=gid, name=gname, enabled=True))
    cfg.llm.chunk_max_chars = 600
    cfg_mgr.save(cfg)
    db.save_messages_bulk(msgs)

    svc = DigestService(cfg_mgr, db, llm, archives_dir=tmp_path / "archives")
    res = asyncio.run(svc.run_summary(gid, range_mode="today"))

    assert res["empty"] is False
    assert res["chunks_count"] >= 2
    assert res["total_tokens"] >= 500
    assert Path(res["archive_path"]).exists()
    assert str(tmp_path / "archives") in res["archive_path"]
    md_text = Path(res["archive_path"]).read_text(encoding="utf-8")
    assert 'group_id: "demo_e2e"' in md_text
    assert "架构师老陈" in md_text

    qa_res = asyncio.run(svc.run_qa(gid, "群里推荐的离线 OCR 工具是什么？"))
    assert qa_res["matched_count"] > 0
    assert qa_res["answer"]

    rec = db.get_summary_by_id(res["summary_id"])
    assert rec is not None
    source_msgs = db.get_messages(rec["group_id"], rec["start_ts"], rec["end_ts"])
    assert len(source_msgs) == res["raw_count"]

    res_today2 = asyncio.run(svc.run_summary(gid, range_mode="today"))
    assert res_today2["merged_today"] is True
    assert res_today2["summary_id"] == res["summary_id"]
    assert len(db.list_summaries(group_id=gid, range_mode="today")) == 1

    res_3d = asyncio.run(svc.run_summary(gid, range_mode="3days"))
    assert res_3d["merged_today"] is False
    assert res_3d["summary_id"] != res["summary_id"]
    assert len(db.list_summaries(group_id=gid, range_mode="today")) == 1
    assert len(db.list_summaries(group_id=gid, range_mode="other")) == 1
    assert len(db.list_summaries(group_id=gid)) == 2


def test_style_presets_and_auto_whitelist_prompt_injection():
    extra_auto_wl = LLMClient.build_extra_instructions(
        custom_focus="关注宏观判断",
        summary_style="auto",
        allowed_senders_count=1,
    )
    assert "成员白名单模式自动适配" in extra_auto_wl
    assert "Q（提问摘要）→ A（核心回答）" in extra_auto_wl
    assert "关注宏观判断" in extra_auto_wl

    extra_inv = LLMClient.build_extra_instructions(
        custom_focus="",
        summary_style="investment",
        allowed_senders_count=0,
    )
    assert "投研财经" in extra_inv
    assert "Markdown 表格" in extra_inv
    assert "成员白名单模式" not in extra_inv

    extra_tech_wl = LLMClient.build_extra_instructions(
        custom_focus="",
        summary_style="tech",
        allowed_senders_count=2,
    )
    assert "技术 / AI 实战" in extra_tech_wl
    assert "成员白名单模式说明" in extra_tech_wl


def test_llm_sse_streaming_and_timeout_error_formatting(tmp_path: Path, monkeypatch):
    msg = _format_request_error(httpx.ReadTimeout(""), 300, "http://127.0.0.1:3425/v1")
    assert "300 秒" in msg
    assert "499" in msg

    db = Database(tmp_path / "sse.db")
    llm = LLMClient(db, cache_dir=tmp_path / "cache")

    class _FakeStreamResp:
        status_code = 200
        headers = {"content-type": "text/event-stream; charset=utf-8"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            yield 'data: {"model":"codex/gpt-6.3-astra","choices":[{"delta":{"content":"## 📊 今日概览\\n"}}]}'
            yield 'data: {"model":"codex/gpt-6.3-astra","choices":[{"delta":{"content":"流式总结成功。"}}]}'
            yield 'data: {"model":"codex/gpt-6.3-astra","choices":[],"usage":{"prompt_tokens":120,"completion_tokens":30,"total_tokens":150}}'
            yield "data: [DONE]"

    class _FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers=None, json=None):
            assert json["stream"] is True
            return _FakeStreamResp()

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    res = asyncio.run(
        llm.chat_completion(
            cfg=LLMConfig(model="codex/gpt-6.3-astra", timeout_seconds=300),
            messages=[{"role": "user", "content": "hi"}],
            task_type="summary_direct",
            group_id="g1",
        )
    )
    assert res.content == "## 📊 今日概览\n流式总结成功。"
    assert res.total_tokens == 150
    assert res.model == "codex/gpt-6.3-astra"


def test_dual_model_map_reduce_routing_and_per_model_token_stats(tmp_path: Path, monkeypatch):
    db = Database(tmp_path / "dual.db")
    llm = LLMClient(db, cache_dir=tmp_path / "dual_cache")

    recorded_calls = []

    async def fake_chat_completion(cfg, messages, task_type="summary", group_id="", max_tokens_override=None):
        recorded_calls.append((task_type, cfg.model))
        tok = 500 if task_type == "summary_map" else 1200
        db.record_token_usage(task_type, group_id, cfg.model, tok - 100, 100, tok, 50)
        return LLMResult(
            content=f"output from {cfg.model} ({task_type})",
            model=cfg.model,
            prompt_tokens=tok - 100,
            completion_tokens=100,
            total_tokens=tok,
            duration_ms=50,
        )

    monkeypatch.setattr(llm, "chat_completion", fake_chat_completion)

    cfg = LLMConfig(model="codex/gpt-6.3-astra", map_model="deepseek-chat")
    res = asyncio.run(
        llm.summarize_chunks(
            cfg=cfg,
            group_id="g_dual",
            group_name="双模型测试群",
            time_range_label="今天",
            chunks=["第一段聊天记录", "第二段聊天记录"],
            summary_prompt="最终总结",
            map_prompt="分段提炼",
        )
    )

    assert recorded_calls == [
        ("summary_map", "deepseek-chat"),
        ("summary_map", "deepseek-chat"),
        ("summary_reduce", "codex/gpt-6.3-astra"),
    ]
    assert "codex/gpt-6.3-astra" in res.model
    assert "deepseek-chat" in res.model

    stats = db.get_token_stats()
    assert stats["today_tokens"] == 2200
    by_model = {item["model"]: item for item in stats["today_by_model"]}
    assert by_model["deepseek-chat"]["tokens"] == 1000
    assert by_model["deepseek-chat"]["calls"] == 2
    assert by_model["codex/gpt-6.3-astra"]["tokens"] == 1200
    assert by_model["codex/gpt-6.3-astra"]["calls"] == 1


def test_qa_prompt_uses_configured_retention_days(tmp_path: Path, monkeypatch):
    cfg_mgr = ConfigManager(tmp_path / "qa_cfg.json")
    cfg = cfg_mgr.config
    cfg.schedule.retention_days = 30
    cfg.whitelist_groups.append(WhitelistGroup(group_id="g_qa", name="投研群", enabled=True))
    cfg_mgr.save(cfg)

    db = Database(tmp_path / "qa.db")
    now = int(time.time())
    db.save_message("g_qa", "m1", "u1", "大佬", "猪周期核心看能繁母猪存栏变化。", now - 60)

    llm = LLMClient(db, cache_dir=tmp_path / "cache")
    captured_sys_prompts = []

    async def fake_chat_completion(cfg, messages, task_type="summary", group_id="", max_tokens_override=None):
        captured_sys_prompts.append(messages[0]["content"])
        return LLMResult(content="答案", model="mock", prompt_tokens=10, completion_tokens=5, total_tokens=15, duration_ms=10)

    monkeypatch.setattr(llm, "chat_completion", fake_chat_completion)
    svc = DigestService(cfg_mgr, db, llm, archives_dir=tmp_path / "archives")
    res = asyncio.run(svc.run_qa("g_qa", "能繁母猪怎么看？"))
    assert res["answer"] == "答案"
    assert "近 30 天" in captured_sys_prompts[0]
    assert "最近 30 天" in captured_sys_prompts[0]
    assert "7 天" not in captured_sys_prompts[0]


def test_natural_week_boundaries(tmp_path: Path):
    cfg_mgr = ConfigManager(tmp_path / "week_cfg.json")
    db = Database(tmp_path / "week.db")
    llm = LLMClient(db, cache_dir=tmp_path / "cache")
    svc = DigestService(cfg_mgr, db, llm, archives_dir=tmp_path / "archives")

    s_tw, e_tw, _, lbl_tw = svc.resolve_time_range("g1", "this_week")
    assert dt_from_ts(s_tw, "Asia/Shanghai").weekday() == 0
    assert dt_from_ts(s_tw, "Asia/Shanghai").hour == 0
    assert "本周" in lbl_tw and e_tw >= s_tw

    s_lw, e_lw, _, lbl_lw = svc.resolve_time_range("g1", "last_week")
    assert dt_from_ts(s_lw, "Asia/Shanghai").weekday() == 0
    assert dt_from_ts(e_lw, "Asia/Shanghai").weekday() == 6
    assert "上周" in lbl_lw and e_lw > s_lw and e_lw < s_tw


def test_task_manager_eviction_and_cancellation_in_map_reduce(tmp_path: Path, monkeypatch):
    # 1) 任务淘汰策略：已完成任务超过上限自动清理，运行中任务永不被淘汰
    tm = TaskManager(max_finished_tasks=5, finished_ttl_seconds=3600)
    running_id = tm.create_task(kind="summary", group_id="g_run", group_name="运行中群")
    finished_ids = []
    for i in range(8):
        tid = tm.create_task(kind="summary", group_id=f"g_{i}", group_name=f"群{i}")
        tm.update_task(tid, status="done", stage="done", message="完成")
        finished_ids.append(tid)

    assert tm.get_task(running_id) is not None
    all_tasks = tm.list_tasks("summary")
    finished_remaining = [t for t in all_tasks.values() if t["status"] == "done"]
    assert len(finished_remaining) <= 5

    # 2) Map-Reduce 中途取消：第 1 段完成后取消，第 1 段保留磁盘缓存，不再继续调用第 2 段与 Reduce
    cfg_mgr = ConfigManager(tmp_path / "cancel_cfg.json")
    gid, gname, msgs = generate_demo_messages("demo_cancel")
    cfg = cfg_mgr.config
    cfg.whitelist_groups.append(WhitelistGroup(group_id=gid, name=gname, enabled=True))
    cfg.llm.chunk_max_chars = 600
    cfg_mgr.save(cfg)

    db = Database(tmp_path / "cancel.db")
    db.save_messages_bulk(msgs)
    cache_dir = tmp_path / "cancel_cache"
    llm = LLMClient(db, cache_dir=cache_dir)
    svc = DigestService(cfg_mgr, db, llm, task_manager=tm, archives_dir=tmp_path / "archives")
    task_id = svc.create_task(gid, gname, "today")

    calls = []

    async def fake_chat(cfg, messages, task_type="summary", group_id="", max_tokens_override=None):
        calls.append(task_type)
        if len(calls) == 1:
            # 第 1 段刚跑完立即触发手动取消
            svc.cancel_task(task_id)
        return LLMResult(content="第一段提炼笔记", model="mock", prompt_tokens=10, completion_tokens=5, total_tokens=15)

    monkeypatch.setattr(llm, "chat_completion", fake_chat)

    res = asyncio.run(svc.run_summary(gid, range_mode="today", task_id=task_id))
    assert res.get("cancelled") is True
    assert len(calls) == 1  # 第 2 段和 Reduce 均被及时中断，不再烧 Token
    assert len(list(cache_dir.glob("*.txt"))) == 1  # 第 1 段缓存已落盘保留
    assert svc.get_task(task_id)["status"] == "cancelled"


def test_per_group_summary_lock_serializes_concurrent_runs(tmp_path: Path, monkeypatch):
    cfg_mgr = ConfigManager(tmp_path / "lock_cfg.json")
    gid = "g_lock"
    cfg = cfg_mgr.config
    cfg.whitelist_groups.append(WhitelistGroup(group_id=gid, name="并发锁群", enabled=True))
    cfg_mgr.save(cfg)

    db = Database(tmp_path / "lock.db")
    now = int(time.time())
    db.save_message(gid, "m1", "u1", "老陈", "测试同群并发互斥锁", now - 10)

    llm = LLMClient(db, cache_dir=tmp_path / "cache")
    svc = DigestService(cfg_mgr, db, llm, archives_dir=tmp_path / "archives")

    active_overlap = 0
    max_concurrent = 0

    async def slow_chat(cfg, messages, task_type="summary", group_id="", max_tokens_override=None):
        nonlocal active_overlap, max_concurrent
        active_overlap += 1
        max_concurrent = max(max_concurrent, active_overlap)
        await asyncio.sleep(0.05)
        active_overlap -= 1
        return LLMResult(content="## 📊 今日概览\nok", model="mock", prompt_tokens=10, completion_tokens=5, total_tokens=15)

    monkeypatch.setattr(llm, "chat_completion", slow_chat)

    async def _run_both():
        return await asyncio.gather(
            svc.run_summary(gid, range_mode="today"),
            svc.run_summary(gid, range_mode="today"),
        )

    r1, r2 = asyncio.run(_run_both())
    assert max_concurrent == 1  # 同一群绝不并发执行两次 LLM 总结
    assert r1["summary_id"] == r2["summary_id"]  # 第二次稳妥合并更新同一条 today 归档


def test_llm_transport_live_stream_reasoning_and_decoupled_usage_callback(monkeypatch):
    from app.llm import LLMTransport

    usage_events = []
    transport = LLMTransport(on_usage=lambda *args: usage_events.append(args))

    class _FakeReasoningStreamResp:
        status_code = 200
        headers = {"content-type": "text/event-stream; charset=utf-8"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            yield 'data: {"model":"deepseek-reasoner","choices":[{"delta":{"reasoning_content":"先算强平线..."}}]}'
            yield 'data: {"model":"deepseek-reasoner","choices":[{"delta":{"reasoning_content":"再算回撤。"}}]}'
            yield 'data: {"model":"deepseek-reasoner","choices":[{"delta":{"content":"结论："}}]}'
            yield 'data: {"model":"deepseek-reasoner","choices":[{"delta":{"content":"安全边际充足。"}}]}'
            yield 'data: {"model":"deepseek-reasoner","choices":[],"usage":{"prompt_tokens":80,"completion_tokens":40,"total_tokens":120}}'
            yield "data: [DONE]"

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers=None, json=None):
            return _FakeReasoningStreamResp()

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    async def _collect():
        events = []
        async for ev in transport.stream_chat_completion(
            cfg=LLMConfig(model="deepseek-reasoner"),
            messages=[{"role": "user", "content": "测算风险"}],
            task_type="qa_stream",
            group_id="g_pig",
        ):
            events.append(ev)
        return events

    events = asyncio.run(_collect())
    assert [e.kind for e in events] == ["reasoning", "reasoning", "content", "content", "done"]
    done_res = events[-1].result
    assert done_res is not None
    assert done_res.reasoning == "先算强平线...再算回撤。"
    assert done_res.content == "结论：安全边际充足。"
    assert done_res.total_tokens == 120
    # 验证纯传输层通过回调记账，完全不依赖 SQLite
    assert len(usage_events) == 1
    assert usage_events[0][0] == "qa_stream"
    assert usage_events[0][5] == 120


def test_llm_transport_midstream_retry_and_sse_error_detection(monkeypatch):
    import pytest
    from app.llm import LLMTransport

    async def _fast_sleep(_sec):
        return None

    monkeypatch.setattr("app.llm.transport.asyncio.sleep", _fast_sleep)

    # 1) chat_completion() 遇到 SSE 中途 error 包与 TCP 断流均可丢弃残片并自动重试成功
    attempts = {"count": 0}

    class _FlakyStreamResp:
        status_code = 200
        headers = {"content-type": "text/event-stream; charset=utf-8"}

        def __init__(self, idx: int):
            self.idx = idx

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            if self.idx == 1:
                yield 'data: {"choices":[{"delta":{"content":"前半句残片"}}]}'
                yield 'data: {"error":{"message":"WorkBuddy: connection lost mid-reply (ECONNRESET)","code":502}}'
            elif self.idx == 2:
                yield 'data: {"choices":[{"delta":{"content":"第二次残片"}}]}'
                raise httpx.RemoteProtocolError("peer closed connection without sending complete message body")
            elif self.idx == 3:
                # 无 [DONE] 也无 finish_reason 的静默截断，同样应被识别并重试
                yield 'data: {"choices":[{"delta":{"content":"被静默截断的半截"}}]}'
            else:
                yield 'data: {"model":"workbuddy/deepseek-v4.1-flash","choices":[{"delta":{"content":"完整无截断总结"},"finish_reason":"stop"}]}'

    class _FlakyClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers=None, json=None):
            attempts["count"] += 1
            return _FlakyStreamResp(attempts["count"])

    monkeypatch.setattr(httpx, "AsyncClient", _FlakyClient)
    transport = LLMTransport()
    res = asyncio.run(
        transport.chat_completion(
            cfg=LLMConfig(model="workbuddy/deepseek-v4.1-flash", max_retries=4),
            messages=[{"role": "user", "content": "总结今天"}],
            task_type="summary_direct",
            group_id="g_wb",
        )
    )
    assert attempts["count"] == 4
    assert res.content == "完整无截断总结"

    # 2) 实时流式 stream_chat_completion() 在已吐字后遇到中途 error 包：绝不重复吐字，也不静默返回半成品
    live_attempts = {"count": 0}

    class _LiveDropResp:
        status_code = 200
        headers = {"content-type": "text/event-stream; charset=utf-8"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"已经推给前端的开头"}}]}'
            yield 'data: {"error":{"message":"WorkBuddy: connection lost mid-reply (ECONNRESET)","code":502}}'

    class _LiveDropClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers=None, json=None):
            live_attempts["count"] += 1
            return _LiveDropResp()

    monkeypatch.setattr(httpx, "AsyncClient", _LiveDropClient)

    async def _run_live():
        chunks = []
        async for ev in transport.stream_chat_completion(
            cfg=LLMConfig(model="workbuddy/deepseek-v4.1-flash", max_retries=3),
            messages=[{"role": "user", "content": "追问"}],
            task_type="qa_stream",
            group_id="g_wb",
        ):
            chunks.append(ev)
        return chunks

    with pytest.raises(RuntimeError) as exc_info:
        asyncio.run(_run_live())
    assert live_attempts["count"] == 1
    assert "模型输出中途中断" in str(exc_info.value)
    assert "WorkBuddy: connection lost mid-reply" in str(exc_info.value)

    # 3) 明确的非重试 400 错误应立即失败，不浪费重试次数
    bad_attempts = {"count": 0}

    class _BadReqResp:
        status_code = 200
        headers = {"content-type": "text/event-stream; charset=utf-8"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_lines(self):
            yield 'data: {"error":{"message":"invalid model parameter","code":400,"type":"invalid_request_error"}}'

    class _BadReqClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def stream(self, method, url, headers=None, json=None):
            bad_attempts["count"] += 1
            return _BadReqResp()

    monkeypatch.setattr(httpx, "AsyncClient", _BadReqClient)
    with pytest.raises(RuntimeError) as bad_exc:
        asyncio.run(
            transport.chat_completion(
                cfg=LLMConfig(model="bad-model", max_retries=3),
                messages=[{"role": "user", "content": "hi"}],
            )
        )
    assert bad_attempts["count"] == 1
    assert "invalid model parameter" in str(bad_exc.value)


def test_archive_yaml_escaping_and_unique_filename(tmp_path: Path):
    from app.archive import write_archive_markdown

    p1 = write_archive_markdown(
        group_id="g_esc",
        group_name='AI "实战"\\群',
        summary_date="2026-12-12",
        start_ts=1765500000,
        end_ts=1765503600,
        message_count=5,
        cleaned_count=4,
        model="workbuddy/deepseek-v4.1-flash",
        total_tokens=100,
        content="正文1",
        range_mode="incremental",
        overwrite_daily=False,
        archives_dir=tmp_path,
    )
    p2 = write_archive_markdown(
        group_id="g_esc",
        group_name='AI "实战"\\群',
        summary_date="2026-12-12",
        start_ts=1765503601,
        end_ts=1765507200,
        message_count=6,
        cleaned_count=5,
        model="workbuddy/deepseek-v4.1-flash",
        total_tokens=120,
        content="正文2",
        range_mode="incremental",
        overwrite_daily=False,
        archives_dir=tmp_path,
    )
    p3 = write_archive_markdown(
        group_id="g_esc",
        group_name='AI "实战"\\群',
        summary_date="2026-12-12",
        start_ts=1765507201,
        end_ts=1765509000,
        message_count=7,
        cleaned_count=6,
        model="workbuddy/deepseek-v4.1-flash",
        total_tokens=140,
        content="正文3",
        range_mode="incremental",
        overwrite_daily=False,
        archives_dir=tmp_path,
    )
    assert len({p1, p2, p3}) == 3  # 同秒内多次非全天归档绝不互相覆盖
    text = p1.read_text(encoding="utf-8")
    assert 'group_name: "AI \\"实战\\"\\\\群"' in text


def test_pipeline_concurrent_map_cache_hit_and_cancellation(tmp_path: Path, monkeypatch):
    """验证 pipeline.py Map 阶段可控并发、结果顺序保持、断点缓存命中与中途安全取消。"""
    from app.services.task_manager import TaskCancelledError

    db = Database(tmp_path / "map_conc.db")
    cache_dir = tmp_path / "map_conc_cache"
    llm = LLMClient(db, cache_dir=cache_dir)
    cfg = LLMConfig(model="main-flagship", map_model="fast-map")
    chunks = ["第一段聊天", "第二段聊天", "第三段聊天", "第四段聊天"]

    # 1) 预热第 2 段缓存，其余 3 段以 map_concurrency=3 并发执行并校验 Reduce 严格保序
    cache = llm._effective_cache()
    key2 = cache.build_key(
        model="fast-map",
        map_prompt="分段提炼",
        summary_style="auto",
        whitelist_active=False,
        custom_focus="",
        chunk=chunks[1],
    )
    cache.set(key2, "缓存命中笔记2")

    inflight = 0
    peak_inflight = 0
    reduce_inputs: list[str] = []
    map_called_chunks: list[str] = []

    async def fake_chat(cfg, messages, task_type="summary", group_id="", max_tokens_override=None):
        nonlocal inflight, peak_inflight
        user_text = messages[1]["content"]
        if task_type.endswith("_map"):
            inflight += 1
            peak_inflight = max(peak_inflight, inflight)
            try:
                # 故意让第 1 段最慢、第 4 段最快，验证最终 partials 仍按 1..4 严格排序
                delay = 0.08 if "第一段" in user_text else (0.04 if "第三段" in user_text else 0.01)
                await asyncio.sleep(delay)
                map_called_chunks.append(user_text)
                tag = "笔记1" if "第一段" in user_text else ("笔记3" if "第三段" in user_text else "笔记4")
                return LLMResult(content=tag, model=cfg.model, prompt_tokens=10, completion_tokens=5, total_tokens=15, duration_ms=10)
            finally:
                inflight -= 1
        reduce_inputs.append(user_text)
        return LLMResult(content="终稿总结", model=cfg.model, prompt_tokens=20, completion_tokens=10, total_tokens=30, duration_ms=15)

    monkeypatch.setattr(llm, "chat_completion", fake_chat)

    res = asyncio.run(
        llm.summarize_chunks(
            cfg=cfg,
            group_id="g_conc",
            group_name="并发Map群",
            time_range_label="今天",
            chunks=chunks,
            summary_prompt="终稿",
            map_prompt="分段提炼",
            append_citation_instruction=False,
            task_type_prefix="member_profile",
            map_concurrency=3,
        )
    )
    assert res.content == "终稿总结"
    assert peak_inflight == 3
    assert len(map_called_chunks) == 3  # 第 2 段命中缓存未调模型
    assert len(reduce_inputs) == 1
    r_in = reduce_inputs[0]
    assert r_in.index("笔记1") < r_in.index("缓存命中笔记2") < r_in.index("笔记3") < r_in.index("笔记4")
    # 缓存命中遥测已记录
    with db.conn_mgr.read() as conn:
        cache_hits = conn.execute("SELECT COUNT(*) FROM token_usage WHERE cache_hit = 1").fetchone()[0]
    assert cache_hits == 1

    # 2) 并发 Map 中途取消：已完成分段已写入缓存，未触发 Reduce，抛出 TaskCancelledError
    cache_dir_2 = tmp_path / "map_cancel_cache"
    llm2 = LLMClient(db, cache_dir=cache_dir_2)
    cancelled = {"flag": False}
    reduce_called = {"flag": False}
    finished_first = asyncio.Event()

    async def fake_chat_cancel(cfg, messages, task_type="summary", group_id="", max_tokens_override=None):
        user_text = messages[1]["content"]
        if task_type.endswith("_reduce"):
            reduce_called["flag"] = True
            return LLMResult(content="不应到达", model=cfg.model, total_tokens=1)
        if "片段A" in user_text:
            await asyncio.sleep(0.01)
            finished_first.set()
            return LLMResult(content="已完成A", model=cfg.model, total_tokens=10)
        await finished_first.wait()
        await asyncio.sleep(0.02)
        cancelled["flag"] = True
        await asyncio.sleep(0.3)
        return LLMResult(content="迟到内容", model=cfg.model, total_tokens=10)

    monkeypatch.setattr(llm2, "chat_completion", fake_chat_cancel)
    raised = False
    try:
        asyncio.run(
            llm2.summarize_chunks(
                cfg=cfg,
                group_id="g_conc_cancel",
                group_name="并发取消群",
                time_range_label="今天",
                chunks=["片段A", "片段B", "片段C", "片段D"],
                summary_prompt="终稿",
                map_prompt="分段提炼",
                append_citation_instruction=False,
                map_concurrency=2,
                should_cancel=lambda: cancelled["flag"],
            )
        )
    except TaskCancelledError:
        raised = True
    assert raised is True
    assert reduce_called["flag"] is False
    # 片段A 已成功写入断点缓存，下次重跑可命中
    c2 = llm2._effective_cache()
    key_a = c2.build_key(
        model="fast-map",
        map_prompt="分段提炼",
        summary_style="auto",
        whitelist_active=False,
        custom_focus="",
        chunk="片段A",
    )
    assert c2.get(key_a) == "已完成A"
    db.close()
