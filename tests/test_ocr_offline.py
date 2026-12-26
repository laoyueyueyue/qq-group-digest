"""Windows 可选实测。需要 requirements-ocr.txt 和微软雅黑，使用临时数据库。"""
from __future__ import annotations

import os
import socket
import time
from importlib.util import find_spec
from pathlib import Path

import pytest
from PIL import Image, ImageDraw, ImageFont

from app.llm import LLMResult

FONT = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "msyh.ttc"


@pytest.mark.skipif(
    not (FONT.is_file() and find_spec("rapidocr") and find_spec("onnxruntime")),
    reason="需要安装本地 OCR 依赖和中文字体",
)
def test_local_image_to_search_and_optional_digest(api_env, tmp_path, monkeypatch):
    client, container = api_env
    connections = []

    def refuse_connection(sock, address):
        connections.append(address)
        raise AssertionError("离线 OCR 不应连接网络")

    monkeypatch.setattr(socket.socket, "connect", refuse_connection)
    cfg = {
        "whitelist_groups": [{"group_id": "12345", "name": "测试群"}],
        "ocr": {"enabled": True, "include_in_summary": False},
    }
    assert client.patch("/api/config", json=cfg).is_success
    assert client.get("/api/ocr/status").json()["available"]

    image = Image.new("RGB", (960, 320), "white")
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(str(FONT), 48)
    draw.text((45, 48), "下周项目进度安排", font=font, fill="black")
    draw.text((45, 154), "Monday 2026", font=font, fill="black")
    path = tmp_path / "测试截图.png"
    image.save(path)

    event = {
        "post_type": "message", "message_type": "group", "group_id": 12345,
        "message_id": 100, "user_id": 51, "time": int(time.time()),
        "sender": {"nickname": "小林"},
        "message": [{"type": "image", "data": {"path": str(path), "file": path.name}}],
    }
    assert client.portal.call(container.onebot_hub.handle_event, event)["inserted"]
    client.portal.call(container.media_service.drain)
    preview = client.get("/api/groups/12345/messages").json()["items"][0]
    mid = preview["media"][0]["id"]
    deadline = time.monotonic() + 60
    while True:
        status = client.get("/api/media/ocr-status", params={"ids": mid}).json()["items"][0]
        if status["ocr_status"] not in {"queued", "processing"} or time.monotonic() > deadline:
            break
        time.sleep(0.1)

    assert status["ocr_status"] == "done", status
    assert "项目进度" in status["ocr_text"]
    assert "2026" in status["ocr_text"]
    hits = client.get("/api/search", params={"scope": "messages", "q": "项目进度"}).json()["messages"]
    assert len(hits) == 1 and "项目进度" in hits[0]["snippet"]
    assert hits[0]["content"] == preview["content"] == "[图片]"

    prompts = []

    async def capture(messages, **kwargs):
        prompts.append(messages[1]["content"])
        return LLMResult(content="## 测试日报\n安排已确认。", model="offline-test")

    monkeypatch.setattr(container.llm_client, "chat_completion", capture)
    assert client.portal.call(container.digest_service.run_summary, "12345", "3days")["empty"]
    assert not prompts
    assert client.patch("/api/config", json={"ocr": {"include_in_summary": True}}).is_success
    client.portal.call(container.digest_service.run_summary, "12345", "3days")
    assert len(prompts) == 1 and "项目进度" in prompts[0]
    assert not connections
