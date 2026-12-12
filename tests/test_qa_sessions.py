from __future__ import annotations

import json
import time
from pathlib import Path

from app.config import AppConfig, WhitelistGroup
from app.llm import LLMResult, LLMStreamEvent


def _parse_sse_events(raw_text: str):
    events = []
    for line in raw_text.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        events.append(json.loads(payload))
    return events


def test_summary_quote_multiturn_sse_streaming_and_model_switch(api_env, tmp_path: Path, monkeypatch):
    client, container = api_env
    container.config_manager.save(
        AppConfig(
            whitelist_groups=[
                WhitelistGroup(
                    group_id="g_pig",
                    name="养猪认知提升群",
                    enabled=True,
                    summary_style="investment",
                )
            ]
        )
    )
    now = int(time.time())
    container.db.save_message("g_pig", "m1", "u1", "投研大佬", "东瑞股份目前 20 元附近，要注意两融比例控制回撤。", now - 100)
    sid = container.db.save_summary_record(
        group_id="g_pig",
        group_name="养猪认知提升群",
        summary_date="2026-12-12",
        start_ts=now - 3600,
        end_ts=now,
        message_count=1,
        cleaned_count=1,
        model="deepseek-chat",
        prompt_tokens=100,
        completion_tokens=50,
        total_tokens=150,
        archive_path=str(tmp_path / "pig.md"),
        content="## ❓ 待跟进的好问题\n- **东瑞风控**：若东瑞从20元回调10%甚至30%，不同融资比例的实际回撤和强平风险分别有多大？",
        range_mode="today",
    )

    recorded_calls = []

    async def fake_stream(cfg, messages, task_type="qa_stream", group_id="", max_tokens_override=None):
        recorded_calls.append({"model": cfg.model, "messages": messages})
        if cfg.model == "deepseek-reasoner":
            yield LLMStreamEvent(kind="reasoning", delta="计算融资 1:1 维持担保比例...")
        yield LLMStreamEvent(kind="content", delta="回答第一段：")
        yield LLMStreamEvent(kind="content", delta=f"由 {cfg.model} 完成测算。")
        yield LLMStreamEvent(
            kind="done",
            result=LLMResult(
                content=f"回答第一段：由 {cfg.model} 完成测算。",
                reasoning="计算融资 1:1 维持担保比例..." if cfg.model == "deepseek-reasoner" else "",
                model=cfg.model,
                prompt_tokens=120,
                completion_tokens=60,
                total_tokens=180,
                duration_ms=45,
            ),
        )

    monkeypatch.setattr(container.llm_client, "stream_chat_completion", fake_stream)

    # 1) 从日报引用创建会话：自动继承群号、投研财经默认分类与 hybrid 模式
    r_create = client.post(
        "/api/qa/sessions",
        json={
            "source_type": "summary_quote",
            "summary_id": sid,
            "quoted_text": "若东瑞从20元回调10%甚至30%，不同融资比例的实际回撤和强平风险分别有多大？",
            "quote_section": "❓ 待跟进的好问题",
            "tags": ["东瑞", "强平测算"],
        },
    )
    assert r_create.status_code == 200
    sess = r_create.json()
    assert sess["summary_id"] == sid
    assert sess["category"] == "投研财经"
    assert sess["context_mode"] == "hybrid"
    assert sess["group_ids"] == ["g_pig"]

    # 2) 第一轮追问：选用 deepseek-reasoner 流式回答（带 reasoning）
    r_turn1 = client.post(
        f"/api/qa/sessions/{sess['id']}/ask",
        json={"question": "请按 1:1 和 1:0.5 融资比例列表测算。", "model": "deepseek-reasoner"},
    )
    assert r_turn1.status_code == 200
    assert "text/event-stream" in r_turn1.headers["content-type"]
    evs1 = _parse_sse_events(r_turn1.text)
    assert [e["type"] for e in evs1] == ["meta", "reasoning", "content", "content", "done"]
    assert evs1[-1]["assistant_message"]["model"] == "deepseek-reasoner"
    assert "维持担保比例" in evs1[-1]["assistant_message"]["reasoning"]
    # 验证上下文里带入了引用片段与群聊原文
    ctx_joined = "\n".join(m["content"] for m in recorded_calls[0]["messages"])
    assert "东瑞从20元回调10%甚至30%" in ctx_joined
    assert "两融比例控制回撤" in ctx_joined

    # 3) 第二轮追问：中途切换到 deepseek-chat，验证自动携带第 1 轮历史记忆
    r_turn2 = client.post(
        f"/api/qa/sessions/{sess['id']}/ask",
        json={"question": "那如果只持仓 30% 仓位呢？", "model": "deepseek-chat"},
    )
    assert r_turn2.status_code == 200
    evs2 = _parse_sse_events(r_turn2.text)
    assert evs2[-1]["type"] == "done"
    assert evs2[-1]["assistant_message"]["model"] == "deepseek-chat"
    turn2_history = "\n".join(m["content"] for m in recorded_calls[1]["messages"])
    assert "请按 1:1 和 1:0.5 融资比例列表测算" in turn2_history
    assert "由 deepseek-reasoner 完成测算" in turn2_history

    # 4) 验证会话列表筛选、facets 与归档 qa_count 徽章
    r_list = client.get("/api/qa/sessions", params={"summary_id": sid})
    assert r_list.status_code == 200
    ldata = r_list.json()
    assert len(ldata["items"]) == 1
    assert ldata["items"][0]["turn_count"] == 2
    assert ldata["items"][0]["summary_title"] == "养猪认知提升群 · 2026-12-12"
    assert "投研财经" in ldata["facets"]["categories"]
    assert "强平测算" in ldata["facets"]["tags"]

    # 5) 编辑元数据（置顶收藏 + 改标题）与 Markdown 导出
    r_patch = client.patch(
        f"/api/qa/sessions/{sess['id']}",
        json={"title": "东瑞风控终极测算", "pinned": True, "tags": ["东瑞", "风控"]},
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["pinned"] is True
    assert r_patch.json()["title"] == "东瑞风控终极测算"

    r_exp = client.get(f"/api/qa/sessions/{sess['id']}/export")
    assert r_exp.status_code == 200
    assert "# 东瑞风控终极测算" in r_exp.text
    assert "deepseek-reasoner" in r_exp.text
    assert "deepseek-chat" in r_exp.text

    # 6) 删除会话
    r_del = client.delete(f"/api/qa/sessions/{sess['id']}")
    assert r_del.status_code == 200
    assert client.get(f"/api/qa/sessions/{sess['id']}").status_code == 404


def test_cross_group_qa_session_injects_multi_group_context(api_env, monkeypatch):
    client, container = api_env
    container.config_manager.save(
        AppConfig(
            whitelist_groups=[
                WhitelistGroup(group_id="g1", name="投研群", enabled=True),
                WhitelistGroup(group_id="g2", name="AI技术群", enabled=True),
            ]
        )
    )
    now = int(time.time())
    container.db.save_message("g1", "m1", "u1", "老王", "腾讯资本开支增长主要投向算力基础设施", now - 60)
    container.db.save_message("g2", "m2", "u2", "极客", "腾讯混元推理成本今年下降了 60%", now - 30)

    captured_msgs = []

    async def fake_stream(cfg, messages, task_type="qa_stream", group_id="", max_tokens_override=None):
        captured_msgs.extend(messages)
        yield LLMStreamEvent(kind="content", delta="综合两个群的信息：腾讯算力投入与成本下降并存。")
        yield LLMStreamEvent(
            kind="done",
            result=LLMResult(content="综合两个群的信息：腾讯算力投入与成本下降并存。", model=cfg.model, total_tokens=100),
        )

    monkeypatch.setattr(container.llm_client, "stream_chat_completion", fake_stream)

    r_s = client.post(
        "/api/qa/sessions",
        json={"source_type": "cross_group_qa", "group_ids": ["g1", "g2"], "context_mode": "cross_group"},
    )
    assert r_s.status_code == 200
    sid = r_s.json()["id"]

    r_ask = client.post(f"/api/qa/sessions/{sid}/ask", json={"question": "各群对腾讯的讨论有哪些？"})
    assert r_ask.status_code == 200
    joined = "\n".join(m["content"] for m in captured_msgs)
    assert "[投研群]" in joined
    assert "[AI技术群]" in joined
    assert "算力基础设施" in joined
    assert "推理成本" in joined
