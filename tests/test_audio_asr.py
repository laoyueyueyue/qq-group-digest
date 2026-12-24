from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import time
import wave
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

from app import maintenance
from app.cleaner import clean_messages, expand_voice_content, is_pure_noise
from app.config import ASRConfig, WhitelistGroup
from app.container import AppContainer
from app.factory import create_app
from app.parsers.onebot_parser import (
    extract_onebot_audio_candidates,
    extract_onebot_media_candidates,
    parse_onebot_group_event,
)
from app.services import asr_service as asr_mod
from app.services import media_service as media_mod
from app.services.asr_service import ASRService, ASRUnavailableError
from app.services.media_service import (
    MediaService,
    detect_audio_magic,
    probe_audio_duration,
    process_audio_bytes,
)
from app.storage.migrations import LATEST_SCHEMA_VERSION


def _make_wav(duration_sec: float = 1.5, sample_rate: int = 16000, fill: bytes = b"\x01\x00") -> bytes:
    n_frames = int(duration_sec * sample_rate)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(fill * n_frames)
    return buf.getvalue()


def _make_fake_mp3(frame_count: int = 100) -> bytes:
    # 合法 MPEG1 Layer3 128kbps 44100Hz 帧头 (0xFF 0xFB 0x90 0x00)，每帧 417 字节
    frame = b"\xff\xfb\x90\x00" + (b"\x00" * 413)
    return frame * frame_count


def _make_silk_bytes() -> bytes:
    return b"\x02#!SILK_V3" + (b"\x11\x22\x33\x44" * 40)


def _record_event(
    group_id: str,
    message_id: str,
    *,
    file_key: str = "voice_001.amr",
    url: str = "",
    sender_id: str = "1001",
    sender_name: str = "老王",
    timestamp: Optional[int] = None,
    duration: Optional[float] = None,
) -> Dict[str, Any]:
    data: Dict[str, Any] = {"file": file_key}
    if url:
        data["url"] = url
    if duration is not None:
        data["duration"] = duration
    return {
        "post_type": "message",
        "message_type": "group",
        "group_id": int(group_id) if group_id.isdigit() else group_id,
        "message_id": message_id,
        "user_id": int(sender_id) if sender_id.isdigit() else sender_id,
        "time": int(timestamp or time.time()),
        "sender": {"user_id": sender_id, "nickname": sender_name},
        "message": [{"type": "record", "data": data}],
    }


def test_schema_stays_v10_and_record_parser_extracts_audio(tmp_path: Path):
    c = AppContainer.from_root(tmp_path)
    try:
        assert c.db.get_schema_version() == LATEST_SCHEMA_VERSION == 10
        assert c.config_manager.config.asr.mode == "disabled"
        assert c.paths.models_dir == (tmp_path / "data" / "models").resolve()

        ev = _record_event("10001", "rec_1", file_key="abc.silk", url="https://example.test/v.mp3", duration=12)
        parsed = parse_onebot_group_event(ev)
        assert parsed is not None
        assert parsed["content"] == "[语音]"
        assert parsed["msg_type"] == "audio"

        auds = extract_onebot_audio_candidates(ev)
        assert len(auds) == 1
        assert auds[0]["media_type"] == "audio"
        assert auds[0]["file_key"] == "abc.silk"
        assert auds[0]["source_url"] == "https://example.test/v.mp3"
        assert auds[0]["duration_hint"] == 12.0

        # 混合图片+语音时 media_index 严格递增不冲突
        mixed = {
            "post_type": "message",
            "message_type": "group",
            "group_id": 10001,
            "message_id": "mix_1",
            "user_id": 1001,
            "time": int(time.time()),
            "sender": {"nickname": "老王"},
            "message": [
                {"type": "image", "data": {"url": "https://img.test/1.png", "file": "1.png"}},
                {"type": "record", "data": {"file": "2.amr"}},
            ],
        }
        all_cands = extract_onebot_media_candidates(mixed)
        assert [x["media_type"] for x in all_cands] == ["image", "audio"]
        assert [x["media_index"] for x in all_cands] == [0, 1]
    finally:
        c.db.close()


def test_audio_format_detection_duration_and_silk_graceful_fallback(monkeypatch):
    wav = _make_wav(duration_sec=2.0)
    assert detect_audio_magic(wav) == ("audio/wav", ".wav")
    assert 1.9 <= probe_audio_duration(wav, "audio/wav", ".wav") <= 2.1

    mp3 = _make_fake_mp3(frame_count=100)
    assert detect_audio_magic(mp3) == ("audio/mpeg", ".mp3")
    assert probe_audio_duration(mp3, "audio/mpeg", ".mp3") > 2.0

    # 无 pilk 且无 ffmpeg 时，SILK 优雅保留原文件而不报错崩溃
    monkeypatch.setattr(media_mod, "HAS_PILK", False)
    monkeypatch.setattr(media_mod, "pilk", None)
    monkeypatch.setattr(media_mod.shutil, "which", lambda _name: None)
    silk = _make_silk_bytes()
    res = process_audio_bytes(silk, original_name="qq.silk", duration_hint=9.0)
    assert res is not None
    assert res["action"] == "store"
    assert res["mime_type"] == "audio/silk"
    assert res["ext"] == ".silk"
    assert res["playable"] is False
    assert res["transcoded"] is False
    assert res["duration_sec"] == 9.0
    assert res["data"] == silk


def test_audio_enqueue_group_switch_dedup_cleanup_and_favorite_immunity(tmp_path: Path):
    c = AppContainer.from_root(tmp_path)
    try:
        c.config_manager.update_partial(
            {
                "whitelist_groups": [
                    WhitelistGroup(group_id="10001", name="语音群", enabled=True, save_audio=True).model_dump(),
                    WhitelistGroup(group_id="10002", name="静音群", enabled=True, save_audio=False).model_dump(),
                ]
            }
        )

        wav_bytes = _make_wav(duration_sec=3.0)
        wav_b64 = base64.b64encode(wav_bytes).decode("ascii")
        calls: List[Tuple[str, str]] = []

        async def fake_resolve_record(file_key: str, out_format: str) -> Optional[Dict[str, Any]]:
            calls.append((file_key, out_format))
            if out_format == "mp3":
                return None  # 模拟协议端不支持 mp3，自动回退 wav
            if out_format == "wav":
                return {"base64": wav_b64, "file_name": f"{file_key}.wav"}
            return None

        ready_hooks: List[int] = []
        ms = MediaService(
            c.config_manager,
            c.db,
            c.paths.media_dir,
            resolve_onebot_record=fake_resolve_record,
            on_audio_ready=lambda mid: ready_hooks.append(mid),
        )

        async def _run():
            await ms.start()
            try:
                now = int(time.time())
                ev_skip = _record_event("10002", "aud_skip", file_key="v0.amr", timestamp=now)
                assert ms.enqueue_event_media("10002", "aud_skip", ev_skip) == 0

                ev1 = _record_event("10001", "aud_1", file_key="v1.amr", timestamp=now)
                ev2 = _record_event("10001", "aud_2", file_key="v2.amr", timestamp=now + 1)
                c.db.save_message(**parse_onebot_group_event(ev1))
                c.db.save_message(**parse_onebot_group_event(ev2))

                assert ms.enqueue_event_media("10001", "aud_1", ev1) == 1
                await ms.drain()
                assert calls == [("v1.amr", "mp3"), ("v1.amr", "wav")]

                rows1 = c.db.media.list_by_message("10001", "aud_1")
                assert len(rows1) == 1
                assert rows1[0]["media_type"] == "audio"
                assert rows1[0]["mime_type"] == "audio/wav"
                assert 2.9 <= rows1[0]["duration_sec"] <= 3.1

                # 写入转写，验证 SHA-256 去重落盘时第 2 条相同语音直接复用物理文件与转写
                c.db.media.update_transcript(
                    rows1[0]["id"],
                    transcript_text="明天下午三点开评审会",
                    analysis_model="api:whisper-1",
                )
                assert ms.enqueue_event_media("10001", "aud_2", ev2) == 1
                await ms.drain()

                rows2 = c.db.media.list_by_message("10001", "aud_2")
                assert len(rows2) == 1
                assert rows2[0]["sha256"] == rows1[0]["sha256"]
                assert rows2[0]["rel_path"] == rows1[0]["rel_path"]
                assert rows2[0]["transcript_text"] == "明天下午三点开评审会"
                assert ready_hooks == [rows1[0]["id"]]  # 第二条复用了转写，不重复触发 ASR

                # 收藏 aud_1 对应消息，使其永久免疫过期清理
                msg1 = c.db.get_message_by_id("10001", "aud_1")
                fav = c.knowledge_service.save(
                    kind="message",
                    source_id=msg1["id"],
                    title="会议语音",
                    category="纪要",
                    tags=["语音"],
                    note="",
                )
                assert fav is not None
                assert "明天下午三点开评审会" in fav["content"]
                assert len(fav["media"]) == 1
                assert fav["media"][0]["keep_forever"] is True

                # 删除两条原始消息并执行过期清理：aud_2 被清理，aud_1 与共享磁盘文件永久保留
                with c.db.conn_mgr.write() as conn:
                    conn.execute("DELETE FROM messages")
                cleanup = c.db.media.cleanup_orphaned_media(c.paths.media_dir)
                assert cleanup["deleted_records"] == 1
                assert cleanup["deleted_files"] == 0
                assert cleanup["kept_shared_files"] == 1
                assert c.db.media.get_by_id(rows1[0]["id"]) is not None
                assert c.db.media.get_by_id(rows2[0]["id"]) is None
            finally:
                await ms.stop()

        asyncio.run(_run())
    finally:
        c.db.close()


def test_asr_dual_mode_mock_openai_local_graceful_fallback_and_retranscribe(tmp_path: Path, monkeypatch):
    c = AppContainer.from_root(tmp_path)
    try:
        c.config_manager.update_partial(
            {
                "whitelist_groups": [
                    WhitelistGroup(group_id="10001", name="技术群", enabled=True, save_audio=True).model_dump()
                ],
                "asr": {
                    "mode": "openai_api",
                    "api_base_url": "https://asr.mock/v1",
                    "api_key": "sk-test",
                    "api_model": "FunAudioLLM/SenseVoiceSmall",
                },
            }
        )
        wav = _make_wav(duration_sec=2.0)
        rel = "aa/bb/test_asr.wav"
        target = c.paths.media_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(wav)
        mid = c.db.media.create_ready(
            group_id="10001",
            message_id="m_asr_1",
            media_type="audio",
            sha256="a" * 64,
            rel_path=rel,
            mime_type="audio/wav",
            file_size=len(wav),
            duration_sec=2.0,
        )

        # 1) Mock OpenAI 兼容 API 模式 + 遥测记账
        api_calls: List[str] = []

        async def fake_api_asr(audio_bytes: bytes, filename: str, mime_type: str, cfg: ASRConfig) -> str:
            api_calls.append(cfg.api_model)
            return "英伟达三季度数据中心营收大超预期"

        asr = ASRService(
            c.config_manager,
            c.db,
            c.paths.media_dir,
            c.paths.models_dir,
            api_transcribe_fn=fake_api_asr,
        )

        async def _run_api():
            await asr.start()
            try:
                assert asr.enqueue_if_enabled(mid) is True
                await asr.drain()
            finally:
                await asr.stop()

        asyncio.run(_run_api())
        assert api_calls == ["FunAudioLLM/SenseVoiceSmall"]
        row = c.db.media.get_by_id(mid)
        assert row["transcript_text"] == "英伟达三季度数据中心营收大超预期"
        assert row["analysis_model"] == "api:FunAudioLLM/SenseVoiceSmall"
        assert row["analyzed_at"] > 0
        total_logs, logs = c.db.tokens.query_call_logs(task_type="asr_openai_api")
        assert total_logs == 1
        assert logs[0]["status"] == "ok"

        # 2) Mock 本地引擎手动重新转写（force=True）
        c.config_manager.update_partial(
            {"asr": {"mode": "local", "local_engine": "faster_whisper", "local_model": "small"}}
        )
        local_asr = ASRService(
            c.config_manager,
            c.db,
            c.paths.media_dir,
            c.paths.models_dir,
            local_transcribe_fn=lambda p, cfg: ("本地模型重转：英伟达新架构发布", f"local:{cfg.local_engine}/{cfg.local_model}"),
        )
        res = asyncio.run(local_asr.transcribe_media(mid, force=True))
        assert res["ok"] is True
        assert res["transcript_text"] == "本地模型重转：英伟达新架构发布"
        assert res["analysis_model"] == "local:faster_whisper/small"
        assert res["media"]["asr_status"] == "done"

        # 3) 缺少本地可选依赖时优雅降级报错，不崩溃、不影响启动与状态查询
        monkeypatch.setattr(asr_mod, "_module_installed", lambda _name: False)
        bare_asr = ASRService(c.config_manager, c.db, c.paths.media_dir, c.paths.models_dir)
        env = bare_asr.get_environment_status()
        assert env["engines"]["faster_whisper"]["installed"] is False
        assert env["engines"]["sherpa_onnx"]["installed"] is False
        with pytest.raises(ASRUnavailableError, match="faster-whisper"):
            asyncio.run(bare_asr.transcribe_media(mid, force=True))
    finally:
        c.db.close()


def test_voice_transcript_integrates_into_cleaner_profiles_and_search(tmp_path: Path):
    c = AppContainer.from_root(tmp_path)
    try:
        c.config_manager.update_partial(
            {
                "whitelist_groups": [
                    WhitelistGroup(group_id="10001", name="投研群", enabled=True, save_audio=True).model_dump()
                ]
            }
        )
        now = int(time.time())
        c.db.save_message(
            group_id="10001",
            message_id="v_tx_1",
            sender_id="8888",
            sender_name="陈总",
            content="[语音]",
            msg_type="audio",
            timestamp=now - 120,
        )
        c.db.save_message(
            group_id="10001",
            message_id="v_empty_2",
            sender_id="8888",
            sender_name="陈总",
            content="[语音]",
            msg_type="audio",
            timestamp=now - 60,
        )
        mid1 = c.db.media.create_ready(
            group_id="10001",
            message_id="v_tx_1",
            media_type="audio",
            sha256="b" * 64,
            rel_path="bb/cc/v1.mp3",
            mime_type="audio/mpeg",
            file_size=1024,
            duration_sec=28.4,
        )
        c.db.media.update_transcript(
            mid1,
            transcript_text="关于算力租赁我补充一点，明年上半年毛利率会企稳",
            analysis_model="local:faster-whisper/small",
        )

        # 1) cleaner 过滤与展开验证
        msgs = c.db.messages.get_messages("10001", now - 300, now)
        c.db.media.enrich_messages_with_transcripts(msgs, group_id="10001")
        assert is_pure_noise(msgs[0]) is False
        assert is_pure_noise(msgs[1]) is True  # 无转写的纯 [语音] 依然作为噪音过滤
        assert expand_voice_content(msgs[0]) == "[语音(28s): 关于算力租赁我补充一点，明年上半年毛利率会企稳]"

        cleaned, stats = clean_messages(msgs, featured_senders=["8888"])
        assert len(cleaned) == 1
        assert stats["dropped_noise"] == 1
        assert "[语音(28s): 关于算力租赁我补充一点，明年上半年毛利率会企稳]" in cleaned[0].text
        assert "【精选1】" in cleaned[0].text

        # 2) 群友画像语料装配能吸收语音转写内容
        grp = c.config_manager.config.get_group("10001")
        prepared = c.profile_service._prepare_member_chunks(
            grp,
            "8888",
            mode="full",
            force=False,
            existing_profile=None,
            tz_name="Asia/Shanghai",
        )
        assert prepared["effective_count"] == 1
        assert any("毛利率会企稳" in ch for ch in prepared["chunks"])

        # 3) 跨群搜索（长词 & 2 字短词）均可命中语音 transcript_text，并附带 media DTO 与转写片段
        hit_long = c.search_service.search("算力租赁", scope="messages")
        assert len(hit_long["messages"]) == 1
        assert hit_long["messages"][0]["message_id"] == "v_tx_1"
        assert "算力租赁" in hit_long["messages"][0]["snippet"]
        assert len(hit_long["messages"][0]["media"]) == 1
        assert hit_long["messages"][0]["media"][0]["media_type"] == "audio"

        hit_short = c.search_service.search("企稳", scope="messages")
        assert len(hit_short["messages"]) == 1
        assert hit_short["messages"][0]["message_id"] == "v_tx_1"

        # 4) 成员历史搜索同样可命中语音转写
        hist_items, hist_total = c.db.messages.get_member_history(
            "10001", "8888", start_ts=None, end_ts=None, keyword="毛利率", limit=20, offset=0
        )
        assert hist_total == 1
        assert hist_items[0]["message_id"] == "v_tx_1"
    finally:
        c.db.close()


def test_audio_file_endpoint_supports_http_range_and_health_backup(tmp_path: Path):
    app = create_app(root_dir=tmp_path)
    with TestClient(app) as client:
        c: AppContainer = app.state.container
        c.config_manager.update_partial(
            {
                "whitelist_groups": [
                    WhitelistGroup(group_id="10001", name="测试群", enabled=True, save_audio=True).model_dump()
                ],
                "asr": {
                    "mode": "openai_api",
                    "api_base_url": "https://mock.asr/v1",
                    "api_key": "k",
                    "api_model": "whisper-1",
                },
            }
        )
        wav = _make_wav(duration_sec=1.0)
        rel = "12/34/range_test.wav"
        fp = c.paths.media_dir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_bytes(wav)
        mid = c.db.media.create_ready(
            group_id="10001",
            message_id="m_range_1",
            media_type="audio",
            sha256=hashlib.sha256(wav).hexdigest(),
            rel_path=rel,
            mime_type="audio/wav",
            file_size=len(wav),
            duration_sec=1.0,
        )

        # 完整 GET
        full_resp = client.get(f"/api/media/files/{mid}")
        assert full_resp.status_code == 200
        assert full_resp.headers.get("accept-ranges") == "bytes"
        assert full_resp.content == wav

        # HTTP Range 分段请求（支持浏览器 <audio> 拖动进度条）
        range_resp = client.get(f"/api/media/files/{mid}", headers={"Range": "bytes=0-15"})
        assert range_resp.status_code == 206
        assert range_resp.headers.get("content-range") == f"bytes 0-15/{len(wav)}"
        assert range_resp.content == wav[:16]

        # ASR 状态与测试端点
        status_resp = client.get("/api/asr/status")
        assert status_resp.status_code == 200
        st_data = status_resp.json()
        assert st_data["mode"] == "openai_api"
        assert "faster_whisper" in st_data["engines"]

        async def fake_test_api(audio_bytes, filename, mime_type, cfg):
            assert audio_bytes.startswith(b"RIFF")
            return "测试通过"

        c.asr_service._api_transcribe_fn = fake_test_api
        test_resp = client.post("/api/asr/test", json={"mode": "openai_api", "api_base_url": "https://mock.asr/v1", "api_model": "whisper-1"})
        assert test_resp.status_code == 200
        assert test_resp.json()["ok"] is True

        # 手动单条转写端点
        tx_resp = client.post(f"/api/media/{mid}/transcribe", json={"force": True})
        assert tx_resp.status_code == 200
        tx_data = tx_resp.json()
        assert tx_data["ok"] is True
        assert tx_data["transcript_text"] == "测试通过"
        assert tx_data["media"]["asr_status"] == "done"

        # 系统体检区分图片与语音数量与大小
        health_resp = client.get("/api/monitor/health")
        assert health_resp.status_code == 200
        hdata = health_resp.json()
        assert hdata["storage"]["audio_files"] == 1
        assert hdata["storage"]["audio_bytes"] == len(wav)
        assert hdata["storage"]["image_files"] == 0

    # 私密快照备份与恢复完整保留语音文件与转写记录
    snap_dir = tmp_path.parent / f"{tmp_path.name}_snap"
    restored_dir = tmp_path.parent / f"{tmp_path.name}_restored"
    maintenance.backup(tmp_path, snap_dir)
    maintenance.restore(snap_dir, restored_dir)
    assert (restored_dir / "data" / "media" / rel).read_bytes() == wav


def test_whisper_audio_decoder_returns_16k_float32_bypassing_pyav_metadata_errors(tmp_path: Path):
    wav_path = tmp_path / "sample.wav"
    wav_path.write_bytes(_make_wav(duration_sec=0.5, sample_rate=16000))
    arr = asr_mod._decode_audio_for_whisper(wav_path)
    assert hasattr(arr, "dtype")
    assert str(arr.dtype) == "float32"
    assert len(arr) == 8000


def test_faster_whisper_auto_falls_back_to_cpu_when_cublas_missing_or_fails_at_runtime(
    tmp_path: Path, monkeypatch
):
    c = AppContainer.from_root(tmp_path)
    try:
        wav_path = tmp_path / "voice.wav"
        wav_path.write_bytes(_make_wav(duration_sec=0.5, sample_rate=16000))
        cfg = ASRConfig(
            mode="local",
            local_engine="faster_whisper",
            local_model="small",
            local_device="auto",
            local_compute_type="float16",
            language="zh",
        )

        # 场景 1：缺少 cublas64_12.dll 时，device="auto" 启动前即直切 CPU int8
        loaded_devices: List[Tuple[str, str]] = []

        class _FakeSeg:
            def __init__(self, text: str):
                self.text = text

        class _FakeModel:
            def __init__(self, model_name, *, device, compute_type, download_root):
                self.device = device
                self.compute_type = compute_type
                loaded_devices.append((device, compute_type))

            def transcribe(self, audio_input, **kwargs):
                if self.device == "cuda":
                    raise RuntimeError("Library cublas64_12.dll is not found or cannot be loaded")
                return [_FakeSeg("CPU 降级转写成功")], None

        import sys as _sys
        import types as _types

        fake_fw = _types.ModuleType("faster_whisper")
        fake_fw.WhisperModel = _FakeModel
        monkeypatch.setitem(_sys.modules, "faster_whisper", fake_fw)
        monkeypatch.setattr(asr_mod, "_module_installed", lambda name: name == "faster_whisper")
        monkeypatch.setattr(asr_mod, "_is_cuda_runtime_available", lambda: False)

        asr1 = ASRService(c.config_manager, c.db, c.paths.media_dir, c.paths.models_dir)
        text1, _ = asr1._transcribe_local_sync(wav_path, cfg)
        assert text1 == "CPU 降级转写成功"
        assert loaded_devices == [("cpu", "int8")]

        # 场景 2：即使初始误判 CUDA 可用、推理期才抛出 cublas 缺库异常，也能自动驱逐损坏实例并切 CPU 重试成功
        loaded_devices.clear()
        monkeypatch.setattr(asr_mod, "_is_cuda_runtime_available", lambda: True)
        asr2 = ASRService(c.config_manager, c.db, c.paths.media_dir, c.paths.models_dir)
        text2, _ = asr2._transcribe_local_sync(wav_path, cfg)
        assert text2 == "CPU 降级转写成功"
        assert loaded_devices == [("cuda", "float16"), ("cpu", "int8")]
        assert asr2._forced_cpu_fallback is True
        # 后续请求直接命中 CPU 缓存，不再重试 CUDA
        text3, _ = asr2._transcribe_local_sync(wav_path, cfg)
        assert text3 == "CPU 降级转写成功"
        assert loaded_devices == [("cuda", "float16"), ("cpu", "int8")]
    finally:
        c.db.close()


def test_asr_queue_distinguishes_queued_vs_transcribing_and_batch_status_api(tmp_path: Path):
    app = create_app(root_dir=tmp_path)
    with TestClient(app) as client:
        c: AppContainer = app.state.container
        c.config_manager.update_partial(
            {
                "whitelist_groups": [
                    WhitelistGroup(group_id="10001", name="语音测试群", enabled=True, save_audio=True).model_dump()
                ],
                "asr": {
                    "mode": "openai_api",
                    "api_base_url": "https://mock.asr/v1",
                    "api_key": "k",
                    "api_model": "whisper-1",
                    "max_concurrency": 1,
                },
            }
        )

        mids: List[int] = []
        for idx in range(1, 4):
            wav = _make_wav(duration_sec=1.0, fill=bytes([idx, 0]))
            rel = f"aa/q{idx}.wav"
            fp = c.paths.media_dir / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_bytes(wav)
            mid = c.db.media.create_ready(
                group_id="10001",
                message_id=f"m_q_{idx}",
                media_type="audio",
                sha256=hashlib.sha256(wav).hexdigest(),
                rel_path=rel,
                mime_type="audio/wav",
                file_size=len(wav),
                duration_sec=1.0,
            )
            mids.append(mid)

        m1, m2, m3 = mids
        import threading

        first_started = threading.Event()
        release_first = threading.Event()
        all_done = threading.Event()
        finished_files: List[str] = []

        async def fake_api(audio_bytes: bytes, filename: str, mime_type: str, cfg: ASRConfig) -> str:
            if filename.endswith("q1.wav"):
                first_started.set()
                await asyncio.to_thread(release_first.wait, 5.0)
                finished_files.append("q1")
                return "第一条语音"
            if filename.endswith("q2.wav"):
                finished_files.append("q2")
                return ""
            finished_files.append("q3")
            all_done.set()
            return "第三条语音"

        # 复用 TestClient lifespan 已启动的后台 asr_service worker（在真实 HTTP 端点下验证流转）
        c.asr_service._api_transcribe_fn = fake_api
        # 通过 portal 线程安全入队（asyncio.Queue.put_nowait 需在事件循环线程执行）
        assert client.portal is not None
        assert client.portal.call(c.asr_service.enqueue, m1) is True
        assert client.portal.call(c.asr_service.enqueue, m2) is True
        assert client.portal.call(c.asr_service.enqueue, m3) is True
        assert client.portal.call(c.asr_service.enqueue, m2) is False  # 去重不重复入队

        assert first_started.wait(timeout=3.0) is True

        # 实时通过 HTTP 批量状态接口验证：m1 正在转写，m2 / m3 明确处于 queued 排队中
        mid_resp = client.get(f"/api/media/asr-status?ids={m1},{m2},{m3}")
        assert mid_resp.status_code == 200
        mid_batch = mid_resp.json()
        assert mid_batch["by_id"][str(m1)]["asr_status"] == "transcribing"
        assert mid_batch["by_id"][str(m2)]["asr_status"] == "queued"
        assert mid_batch["by_id"][str(m3)]["asr_status"] == "queued"
        assert mid_batch["asr_queue_size"] == 3
        assert mid_batch["asr_active_count"] == 1
        assert mid_batch["asr_queued_count"] == 2

        # /api/media/status 同步暴露 ASR 队列余量
        mq_resp = client.get("/api/media/status")
        assert mq_resp.status_code == 200
        mq = mq_resp.json()
        assert mq["asr_queue_size"] == 3
        assert mq["asr_active_count"] == 1
        assert mq["asr_queued_count"] == 2

        release_first.set()
        assert all_done.wait(timeout=5.0) is True
        client.portal.call(c.asr_service.drain, 5.0)

        # 终态校验：done / empty / done 及全局 asr_queue_size 归零
        resp = client.get(f"/api/media/asr-status?ids={m1},{m2},{m3},bad,999999")
        assert resp.status_code == 200
        data = resp.json()
        assert data["asr_queue_size"] == 0
        assert data["asr_completed_count"] == 3
        assert data["by_id"][str(m1)]["asr_status"] == "done"
        assert data["by_id"][str(m1)]["transcript_text"] == "第一条语音"
        assert data["by_id"][str(m1)]["analysis_model"] == "api:whisper-1"
        assert data["by_id"][str(m2)]["asr_status"] == "empty"
        assert data["by_id"][str(m2)]["transcript_text"] == ""
        assert data["by_id"][str(m3)]["asr_status"] == "done"
        assert data["by_id"][str(m3)]["transcript_text"] == "第三条语音"

        single_resp = client.get(f"/api/media/{m1}/status")
        assert single_resp.status_code == 200
        assert single_resp.json()["asr_status"] == "done"
        assert single_resp.json()["asr_queue_size"] == 0
        assert client.get("/api/media/999999/status").status_code == 404


def test_asr_single_item_timeout_and_error_release_queue_for_next_items(tmp_path: Path):
    c = AppContainer.from_root(tmp_path)
    try:
        c.config_manager.update_partial(
            {
                "whitelist_groups": [
                    WhitelistGroup(group_id="10001", name="超时测试群", enabled=True, save_audio=True).model_dump()
                ],
                "asr": {
                    "mode": "local",
                    "local_engine": "faster_whisper",
                    "local_model": "small",
                    "max_concurrency": 1,
                },
            }
        )

        mids: List[int] = []
        for idx, tag in enumerate(["timeout", "error", "ok"], start=1):
            wav = _make_wav(duration_sec=1.0, fill=bytes([idx + 10, 0]))
            rel = f"tt/{tag}.wav"
            fp = c.paths.media_dir / rel
            fp.parent.mkdir(parents=True, exist_ok=True)
            fp.write_bytes(wav)
            mid = c.db.media.create_ready(
                group_id="10001",
                message_id=f"m_t_{tag}",
                media_type="audio",
                sha256=hashlib.sha256(wav).hexdigest(),
                rel_path=rel,
                mime_type="audio/wav",
                file_size=len(wav),
                duration_sec=1.0,
            )
            mids.append(mid)

        m_timeout, m_error, m_ok = mids

        def fake_local(path: Path, cfg: ASRConfig) -> Tuple[str, str]:
            if path.name == "timeout.wav":
                time.sleep(0.5)
                return "不应落库", "local:faster-whisper/small"
            if path.name == "error.wav":
                raise RuntimeError("模拟音频解码损坏")
            return "后续语音正常转写", "local:faster-whisper/small"

        asr = ASRService(
            c.config_manager,
            c.db,
            c.paths.media_dir,
            c.paths.models_dir,
            local_transcribe_fn=fake_local,
            item_timeout_sec=0.12,
        )
        c.db.media.set_asr_status_provider(asr.get_status_for_media)

        async def _run():
            await asr.start()
            try:
                assert asr.enqueue(m_timeout) is True
                assert asr.enqueue(m_error) is True
                assert asr.enqueue(m_ok) is True
                await asr.drain(timeout=5.0)
            finally:
                await asr.stop()

        asyncio.run(_run())

        batch = asr.get_batch_media_status([m_timeout, m_error, m_ok])
        assert batch["asr_queue_size"] == 0
        assert batch["asr_completed_count"] == 1
        assert batch["asr_failed_count"] == 2
        assert batch["by_id"][str(m_timeout)]["asr_status"] == "failed"
        assert "超时" in batch["by_id"][str(m_timeout)]["asr_error"]
        assert batch["by_id"][str(m_error)]["asr_status"] == "failed"
        assert "解码损坏" in batch["by_id"][str(m_error)]["asr_error"]
        assert batch["by_id"][str(m_ok)]["asr_status"] == "done"
        assert batch["by_id"][str(m_ok)]["transcript_text"] == "后续语音正常转写"

        total_logs, logs = c.db.tokens.query_call_logs(task_type="asr_local")
        assert total_logs >= 2
        assert any(log["error_type"] == "timeout" for log in logs)
    finally:
        c.db.close()
