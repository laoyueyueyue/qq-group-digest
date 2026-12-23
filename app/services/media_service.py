from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import logging
import os
import shutil
import struct
import subprocess
import tempfile
import threading
import wave
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import unquote, urlparse

import httpx

from app.config import ConfigManager
from app.database import Database
from app.parsers.onebot_parser import (
    extract_onebot_image_candidates,
    extract_onebot_media_candidates,
)
from app.storage.media_repo import is_browser_playable_media, resolve_media_path

logger = logging.getLogger("qq_digest.media")

try:
    from PIL import Image, ImageOps  # type: ignore

    HAS_PILLOW = True
except Exception:  # pragma: no cover - optional dependency fallback
    Image = None  # type: ignore
    ImageOps = None  # type: ignore
    HAS_PILLOW = False

try:
    import pilk  # type: ignore

    HAS_PILK = True
except Exception:  # pragma: no cover - optional dependency fallback
    pilk = None  # type: ignore
    HAS_PILK = False

MAX_IMAGE_DOWNLOAD_BYTES = 15 * 1024 * 1024  # 单张图片上限 15MB 防恶意大图
MAX_AUDIO_DOWNLOAD_BYTES = 20 * 1024 * 1024  # 单条语音上限 20MB
NORMAL_MAX_EDGE = 1600
LONG_SCREENSHOT_RATIO = 2.2
LONG_SCREENSHOT_MAX_WIDTH = 1200
LONG_SCREENSHOT_MAX_HEIGHT = 12000
WEBP_QUALITY = 78
ANIMATED_STICKER_MAX_EDGE = 320
DEFAULT_MAX_CONCURRENCY = 3
DEFAULT_QUEUE_MAXSIZE = 2000

_AUDIO_EXT_MIME_MAP = {
    ".mp3": ("audio/mpeg", ".mp3"),
    ".wav": ("audio/wav", ".wav"),
    ".ogg": ("audio/ogg", ".ogg"),
    ".opus": ("audio/ogg", ".ogg"),
    ".m4a": ("audio/mp4", ".m4a"),
    ".aac": ("audio/aac", ".aac"),
    ".flac": ("audio/flac", ".flac"),
    ".silk": ("audio/silk", ".silk"),
    ".slk": ("audio/silk", ".silk"),
    ".amr": ("audio/amr", ".amr"),
}

_MP3_BITRATES_V1_L3 = [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0]
_MP3_BITRATES_V2_L3 = [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0]
_MP3_SAMPLE_RATES = {
    3: [44100, 48000, 32000],  # MPEG 1
    2: [22050, 24000, 16000],  # MPEG 2
    0: [11025, 12000, 8000],   # MPEG 2.5
}


def detect_image_magic(raw: bytes) -> Optional[Tuple[str, str]]:
    """通过文件魔数校验是否为合法图片，返回 (mime_type, ext)。"""
    if not raw or len(raw) < 12:
        return None
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", ".gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp", ".webp"
    if raw.startswith(b"BM"):
        return "image/bmp", ".bmp"
    return None


def detect_audio_magic(raw: bytes, original_name: str = "") -> Optional[Tuple[str, str]]:
    """通过音频文件魔数（辅以文件名后缀兜底）识别语音格式，返回 (mime_type, ext)。"""
    if not raw or len(raw) < 4:
        return None
    if raw.startswith(b"ID3"):
        return "audio/mpeg", ".mp3"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        return "audio/wav", ".wav"
    if raw.startswith(b"OggS"):
        return "audio/ogg", ".ogg"
    if raw.startswith(b"fLaC"):
        return "audio/flac", ".flac"
    if len(raw) >= 12 and raw[4:8] == b"ftyp":
        return "audio/mp4", ".m4a"
    if raw.startswith(b"\x02#!SILK_V3") or raw.startswith(b"#!SILK_V3"):
        return "audio/silk", ".silk"
    if raw.startswith(b"#!AMR-WB\n") or raw.startswith(b"#!AMR\n"):
        return "audio/amr", ".amr"
    if raw[0] == 0xFF and (raw[1] & 0xE0) == 0xE0 and (raw[1] & 0x06) != 0:
        return "audio/mpeg", ".mp3"

    suffix = Path(str(original_name or "")).suffix.lower()
    if suffix in _AUDIO_EXT_MIME_MAP:
        return _AUDIO_EXT_MIME_MAP[suffix]
    return None


def _probe_wav_duration(raw: bytes) -> float:
    try:
        with wave.open(io.BytesIO(raw), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            if frames > 0 and rate > 0:
                return round(frames / float(rate), 2)
    except Exception:
        pass
    return 0.0


def _probe_mp3_duration(raw: bytes) -> float:
    """纯 Python 轻量解析 MP3 时长（支持跳过 ID3v2 与 Xing/Info VBR / CBR 估算）。"""
    try:
        n = len(raw)
        offset = 0
        if n >= 10 and raw[:3] == b"ID3":
            tag_size = (
                ((raw[6] & 0x7F) << 21)
                | ((raw[7] & 0x7F) << 14)
                | ((raw[8] & 0x7F) << 7)
                | (raw[9] & 0x7F)
            )
            offset = 10 + tag_size
        # 寻找首个合法 MPEG 音频帧头
        scan_end = min(n - 4, offset + 16384)
        while offset < scan_end:
            if raw[offset] == 0xFF and (raw[offset + 1] & 0xE0) == 0xE0:
                version_id = (raw[offset + 1] >> 3) & 0x03
                layer_id = (raw[offset + 1] >> 1) & 0x03
                br_idx = (raw[offset + 2] >> 4) & 0x0F
                sr_idx = (raw[offset + 2] >> 2) & 0x03
                channel_mode = (raw[offset + 3] >> 6) & 0x03
                if version_id in _MP3_SAMPLE_RATES and layer_id == 1 and 0 < br_idx < 15 and sr_idx < 3:
                    sample_rate = _MP3_SAMPLE_RATES[version_id][sr_idx]
                    samples_per_frame = 1152 if version_id == 3 else 576
                    # 检查 Xing / Info VBR 帧数头
                    if version_id == 3:
                        side_info = 17 if channel_mode == 3 else 32
                    else:
                        side_info = 9 if channel_mode == 3 else 17
                    xing_pos = offset + 4 + side_info
                    if xing_pos + 12 <= n and raw[xing_pos : xing_pos + 4] in (b"Xing", b"Info"):
                        flags = struct.unpack(">I", raw[xing_pos + 4 : xing_pos + 8])[0]
                        if flags & 0x01:
                            frame_count = struct.unpack(">I", raw[xing_pos + 8 : xing_pos + 12])[0]
                            if frame_count > 0:
                                return round((frame_count * samples_per_frame) / float(sample_rate), 2)
                    bitrates = _MP3_BITRATES_V1_L3 if version_id == 3 else _MP3_BITRATES_V2_L3
                    bitrate_kbps = bitrates[br_idx]
                    if bitrate_kbps > 0:
                        audio_bytes = max(0, n - offset)
                        return round((audio_bytes * 8.0) / (bitrate_kbps * 1000.0), 2)
            offset += 1
    except Exception:
        pass
    return 0.0


def _probe_duration_ffprobe(raw: bytes, ext: str) -> float:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return 0.0
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(suffix=ext or ".audio", delete=False) as tf:
            tmp_path = Path(tf.name)
            tf.write(raw)
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(tmp_path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            val = float(proc.stdout.strip())
            if val > 0:
                return round(val, 2)
    except Exception:
        pass
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return 0.0


def probe_audio_duration(
    raw: bytes,
    mime_type: str,
    ext: str = "",
    *,
    duration_hint: float = 0.0,
) -> float:
    """探测音频时长（秒）：优先纯 Python 解析 WAV/MP3，回退 ffprobe 与协议端提示时长。"""
    dur = 0.0
    if mime_type in ("audio/wav", "audio/x-wav", "audio/wave"):
        dur = _probe_wav_duration(raw)
    elif mime_type in ("audio/mpeg", "audio/mp3"):
        dur = _probe_mp3_duration(raw)
    if dur <= 0.0:
        dur = _probe_duration_ffprobe(raw, ext)
    if dur <= 0.0 and duration_hint > 0.0:
        dur = round(float(duration_hint), 2)
    return max(0.0, dur)


def _pcm_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 24000, channels: int = 1, sampwidth: int = 2) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _transcode_via_ffmpeg(
    raw: bytes,
    in_ext: str,
    *,
    target_format: str = "mp3",
    input_args: Optional[List[str]] = None,
) -> Optional[Tuple[bytes, str, str]]:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    in_path: Optional[Path] = None
    out_path: Optional[Path] = None
    out_ext = ".mp3" if target_format == "mp3" else ".wav"
    out_mime = "audio/mpeg" if target_format == "mp3" else "audio/wav"
    try:
        with tempfile.NamedTemporaryFile(suffix=in_ext or ".bin", delete=False) as tf:
            in_path = Path(tf.name)
            tf.write(raw)
        with tempfile.NamedTemporaryFile(suffix=out_ext, delete=False) as of:
            out_path = Path(of.name)
        cmd = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error"]
        if input_args:
            cmd.extend(input_args)
        cmd.extend(["-i", str(in_path)])
        if target_format == "mp3":
            cmd.extend(["-vn", "-ar", "24000", "-ac", "1", "-b:a", "48k", str(out_path)])
        else:
            cmd.extend(["-vn", "-ar", "16000", "-ac", "1", "-f", "wav", str(out_path)])
        proc = subprocess.run(cmd, capture_output=True, timeout=30, check=False)
        if proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0:
            return out_path.read_bytes(), out_mime, out_ext
    except Exception as exc:
        logger.debug("ffmpeg 语音转码失败 (%s -> %s): %s", in_ext, target_format, exc)
    finally:
        if in_path is not None:
            in_path.unlink(missing_ok=True)
        if out_path is not None:
            out_path.unlink(missing_ok=True)
    return None


def process_audio_bytes(
    raw: bytes,
    *,
    original_name: str = "",
    duration_hint: float = 0.0,
) -> Optional[Dict[str, Any]]:
    """
    校验音频、尝试将 .silk/.amr 等不可直接播放格式转为 mp3/wav（无转码工具时优雅保留原文件），并探测时长。
    """
    magic = detect_audio_magic(raw, original_name=original_name)
    if magic is None:
        return None
    orig_mime, orig_ext = magic
    final_bytes = raw
    final_mime = orig_mime
    final_ext = orig_ext
    transcoded = False

    if not is_browser_playable_media("audio", orig_mime):
        # 1) SILK 格式优先尝试 pilk -> PCM -> mp3/wav
        if orig_mime == "audio/silk" and HAS_PILK and pilk is not None:
            in_silk: Optional[Path] = None
            out_pcm: Optional[Path] = None
            try:
                with tempfile.NamedTemporaryFile(suffix=".silk", delete=False) as sf:
                    in_silk = Path(sf.name)
                    sf.write(raw)
                with tempfile.NamedTemporaryFile(suffix=".pcm", delete=False) as pf:
                    out_pcm = Path(pf.name)
                pilk.decode(str(in_silk), str(out_pcm))
                pcm_data = out_pcm.read_bytes()
                if pcm_data:
                    ff_res = _transcode_via_ffmpeg(
                        pcm_data,
                        ".pcm",
                        target_format="mp3",
                        input_args=["-f", "s16le", "-ar", "24000", "-ac", "1"],
                    )
                    if ff_res is not None:
                        final_bytes, final_mime, final_ext = ff_res
                    else:
                        final_bytes = _pcm_to_wav_bytes(pcm_data, sample_rate=24000)
                        final_mime = "audio/wav"
                        final_ext = ".wav"
                    transcoded = True
            except Exception as exc:
                logger.debug("pilk 解码 SILK 失败，继续降级处理: %s", exc)
            finally:
                if in_silk is not None:
                    in_silk.unlink(missing_ok=True)
                if out_pcm is not None:
                    out_pcm.unlink(missing_ok=True)

        # 2) 其他不可播格式（如 AMR）或未装 pilk 时尝试 ffmpeg 直接转码
        if not transcoded:
            ff_res = _transcode_via_ffmpeg(raw, orig_ext, target_format="mp3")
            if ff_res is None:
                ff_res = _transcode_via_ffmpeg(raw, orig_ext, target_format="wav")
            if ff_res is not None:
                final_bytes, final_mime, final_ext = ff_res
                transcoded = True

    duration_sec = probe_audio_duration(
        final_bytes,
        final_mime,
        final_ext,
        duration_hint=duration_hint,
    )
    return {
        "action": "store",
        "data": final_bytes,
        "mime_type": final_mime,
        "ext": final_ext,
        "duration_sec": duration_sec,
        "transcoded": transcoded,
        "playable": is_browser_playable_media("audio", final_mime),
    }


def probe_image_dimensions_fallback(raw: bytes, mime_type: str) -> Tuple[int, int]:
    """缺少 Pillow 时尽量从图片头部解析基础宽高，失败安全返回 (0, 0)。"""
    try:
        if mime_type == "image/png" and len(raw) >= 24:
            w, h = struct.unpack(">II", raw[16:24])
            return int(w), int(h)
        if mime_type == "image/gif" and len(raw) >= 10:
            w, h = struct.unpack("<HH", raw[6:10])
            return int(w), int(h)
        if mime_type == "image/bmp" and len(raw) >= 26:
            w, h = struct.unpack("<ii", raw[18:26])
            return abs(int(w)), abs(int(h))
        if mime_type == "image/webp" and len(raw) >= 30:
            chunk = raw[12:16]
            if chunk == b"VP8X" and len(raw) >= 30:
                w = 1 + int.from_bytes(raw[24:27], "little")
                h = 1 + int.from_bytes(raw[27:30], "little")
                return w, h
            if chunk == b"VP8 " and len(raw) >= 30:
                w = struct.unpack("<H", raw[26:28])[0] & 0x3FFF
                h = struct.unpack("<H", raw[28:30])[0] & 0x3FFF
                return int(w), int(h)
            if chunk == b"VP8L" and len(raw) >= 25:
                bits = struct.unpack("<I", raw[21:25])[0]
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
        if mime_type == "image/jpeg":
            i = 2
            n = len(raw)
            while i + 4 < n:
                if raw[i] != 0xFF:
                    i += 1
                    continue
                while i < n and raw[i] == 0xFF:
                    i += 1
                if i >= n:
                    break
                marker = raw[i]
                i += 1
                if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                    continue
                if i + 2 > n:
                    break
                seg_len = struct.unpack(">H", raw[i : i + 2])[0]
                if seg_len < 2 or i + seg_len > n:
                    break
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    if i + 7 <= n:
                        h, w = struct.unpack(">HH", raw[i + 3 : i + 7])
                        return int(w), int(h)
                    break
                i += seg_len
    except Exception:
        pass
    return 0, 0


def _is_animated_gif_fallback(raw: bytes) -> bool:
    """无 Pillow 时简单检测 GIF 是否包含多个图像描述块。"""
    if not raw.startswith((b"GIF87a", b"GIF89a")):
        return False
    # 统计图形控制扩展块 (0x21 0xF9 0x04) 数量，>1 视为动图
    return raw.count(b"\x21\xf9\x04") > 1


def process_image_bytes(
    raw: bytes,
    *,
    use_pillow: Optional[bool] = None,
    normal_max_edge: int = NORMAL_MAX_EDGE,
    long_max_width: int = LONG_SCREENSHOT_MAX_WIDTH,
    webp_quality: int = WEBP_QUALITY,
) -> Optional[Dict[str, Any]]:
    """
    校验、过滤小动图表情并压缩图片为 WebP（缺少 Pillow 或遇到动图/特殊格式时优雅降级原格式保存）。
    返回:
      - None: 非法或损坏图片
      - {"action": "skip_sticker"}: 小尺寸动图表情包，跳过落盘
      - {"action": "store", "data": bytes, "mime_type": str, "ext": str, "width": int, "height": int, "compressed": bool}
    """
    magic = detect_image_magic(raw)
    if magic is None:
        return None
    orig_mime, orig_ext = magic

    pillow_enabled = HAS_PILLOW if use_pillow is None else bool(use_pillow and Image is not None)
    if not pillow_enabled:
        w, h = probe_image_dimensions_fallback(raw, orig_mime)
        if orig_mime == "image/gif" and _is_animated_gif_fallback(raw) and max(w, h) > 0 and max(w, h) <= ANIMATED_STICKER_MAX_EDGE:
            return {"action": "skip_sticker"}
        return {
            "action": "store",
            "data": raw,
            "mime_type": orig_mime,
            "ext": orig_ext,
            "width": w,
            "height": h,
            "compressed": False,
        }

    try:
        with Image.open(io.BytesIO(raw)) as img:
            is_animated = bool(getattr(img, "is_animated", False)) and int(getattr(img, "n_frames", 1)) > 1
            orig_w, orig_h = img.size
            if is_animated:
                if max(orig_w, orig_h) <= ANIMATED_STICKER_MAX_EDGE:
                    return {"action": "skip_sticker"}
                # 保留大尺寸动图原格式（如录屏 GIF），不破坏帧动画
                return {
                    "action": "store",
                    "data": raw,
                    "mime_type": orig_mime,
                    "ext": orig_ext,
                    "width": int(orig_w),
                    "height": int(orig_h),
                    "compressed": False,
                }

            work = ImageOps.exif_transpose(img)
            w, h = work.size
            resized = False

            # 长截图保宽 <= 1200 确保文字清晰；普通图长边 <= 1600
            if w > 0 and h > 0:
                if h > w * LONG_SCREENSHOT_RATIO:
                    if w > long_max_width:
                        new_w = long_max_width
                        new_h = max(1, round(h * (long_max_width / w)))
                        if new_h > LONG_SCREENSHOT_MAX_HEIGHT:
                            scale = LONG_SCREENSHOT_MAX_HEIGHT / new_h
                            new_w = max(1, round(new_w * scale))
                            new_h = LONG_SCREENSHOT_MAX_HEIGHT
                        work = work.resize((new_w, new_h), Image.Resampling.LANCZOS)
                        resized = True
                    elif h > LONG_SCREENSHOT_MAX_HEIGHT:
                        scale = LONG_SCREENSHOT_MAX_HEIGHT / h
                        work = work.resize((max(1, round(w * scale)), LONG_SCREENSHOT_MAX_HEIGHT), Image.Resampling.LANCZOS)
                        resized = True
                elif max(w, h) > normal_max_edge:
                    scale = normal_max_edge / max(w, h)
                    new_w = max(1, round(w * scale))
                    new_h = max(1, round(h * scale))
                    work = work.resize((new_w, new_h), Image.Resampling.LANCZOS)
                    resized = True

            final_w, final_h = work.size
            has_alpha = work.mode in ("RGBA", "LA") or (work.mode == "P" and "transparency" in work.info)
            target_mode = "RGBA" if has_alpha else "RGB"
            if work.mode != target_mode:
                work = work.convert(target_mode)

            out = io.BytesIO()
            work.save(out, format="WEBP", quality=int(webp_quality), method=4)
            webp_bytes = out.getvalue()

            # 若原本未缩放且原文件已是 WebP 且更小，则直接复用原字节
            if not resized and orig_mime == "image/webp" and len(raw) <= len(webp_bytes):
                return {
                    "action": "store",
                    "data": raw,
                    "mime_type": orig_mime,
                    "ext": orig_ext,
                    "width": int(final_w),
                    "height": int(final_h),
                    "compressed": False,
                }

            return {
                "action": "store",
                "data": webp_bytes,
                "mime_type": "image/webp",
                "ext": ".webp",
                "width": int(final_w),
                "height": int(final_h),
                "compressed": True,
            }
    except Exception as exc:
        logger.warning("Pillow 处理图片失败，降级原格式保存: %s", exc)
        w, h = probe_image_dimensions_fallback(raw, orig_mime)
        return {
            "action": "store",
            "data": raw,
            "mime_type": orig_mime,
            "ext": orig_ext,
            "width": w,
            "height": h,
            "compressed": False,
        }


class MediaService:
    """
    统一多媒体本地收纳服务（Phase 1 图片 + Phase 2 语音）：
    - 轻量后台异步队列（并发上限控制），绝不阻塞消息入库
    - 按群 save_images / save_audio 开关独立控制
    - 图片自动跳过表情包/贴纸并 WebP 压缩；语音优先 get_record(mp3→wav) 并可选 pilk/ffmpeg 转码降级
    - SHA-256 跨消息去重落盘（重复语音自动复用已有转写文本）
    """

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        db: Database,
        media_dir: Path,
        *,
        resolve_onebot_image: Optional[Callable[[str], Awaitable[Optional[Dict[str, Any]]]]] = None,
        resolve_onebot_record: Optional[Callable[[str, str], Awaitable[Optional[Dict[str, Any]]]]] = None,
        on_audio_ready: Optional[Callable[[int], Any]] = None,
        download_fn: Optional[Callable[[str], Awaitable[Optional[bytes]]]] = None,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        queue_maxsize: int = DEFAULT_QUEUE_MAXSIZE,
    ):
        self.cfg_mgr = cfg_mgr
        self.db = db
        self.media_dir = Path(media_dir)
        self._resolve_onebot_image = resolve_onebot_image
        self._resolve_onebot_record = resolve_onebot_record
        self._on_audio_ready = on_audio_ready
        self._download_fn = download_fn
        self.max_concurrency = max(1, int(max_concurrency))
        self.queue_maxsize = max(16, int(queue_maxsize))

        self._queue: Optional[asyncio.Queue[Dict[str, Any]]] = None
        self._workers: List[asyncio.Task[Any]] = []
        self._running = False
        self._blob_lock = threading.Lock()

        self.completed_count: int = 0
        self.failed_count: int = 0
        self.skipped_sticker_count: int = 0

    @staticmethod
    def pillow_available() -> bool:
        return bool(HAS_PILLOW and Image is not None)

    @staticmethod
    def ffmpeg_available() -> bool:
        return bool(shutil.which("ffmpeg"))

    @staticmethod
    def pilk_available() -> bool:
        return bool(HAS_PILK and pilk is not None)

    def set_onebot_image_resolver(
        self, resolver: Optional[Callable[[str], Awaitable[Optional[Dict[str, Any]]]]]
    ) -> None:
        self._resolve_onebot_image = resolver

    def set_onebot_record_resolver(
        self, resolver: Optional[Callable[[str, str], Awaitable[Optional[Dict[str, Any]]]]]
    ) -> None:
        self._resolve_onebot_record = resolver

    def set_audio_ready_callback(self, callback: Optional[Callable[[int], Any]]) -> None:
        self._on_audio_ready = callback

    def is_group_image_saving_enabled(self, group_id: str) -> bool:
        grp = self.cfg_mgr.config.get_group(str(group_id))
        return bool(grp and grp.enabled and getattr(grp, "save_images", True))

    def is_group_audio_saving_enabled(self, group_id: str) -> bool:
        grp = self.cfg_mgr.config.get_group(str(group_id))
        return bool(grp and grp.enabled and getattr(grp, "save_audio", True))

    def is_group_media_type_enabled(self, group_id: str, media_type: str) -> bool:
        if str(media_type or "image") == "audio":
            return self.is_group_audio_saving_enabled(group_id)
        return self.is_group_image_saving_enabled(group_id)

    async def start(self) -> None:
        if self._running:
            return
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self._queue = asyncio.Queue(maxsize=self.queue_maxsize)
        self._running = True
        self._workers = [
            asyncio.create_task(self._worker_loop(i), name=f"media-worker-{i}")
            for i in range(self.max_concurrency)
        ]

    async def stop(self) -> None:
        self._running = False
        for task in self._workers:
            if not task.done():
                task.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers = []
        self._queue = None

    async def drain(self, timeout: float = 10.0) -> None:
        """等待当前队列中的任务全部处理完毕（便于测试与优雅关闭）。"""
        if self._queue is None:
            return
        await asyncio.wait_for(self._queue.join(), timeout=timeout)

    def queue_size(self) -> int:
        return self._queue.qsize() if self._queue is not None else 0

    def enqueue_event_media(
        self, group_id: str, message_id: str, event: Dict[str, Any]
    ) -> int:
        """从 OneBot 事件提取图片与语音候选并按群开关异步入队，返回本次实际入队数。"""
        gid = str(group_id or "").strip()
        mid = str(message_id or "").strip()
        if not gid or not mid:
            return 0
        save_img = self.is_group_image_saving_enabled(gid)
        save_aud = self.is_group_audio_saving_enabled(gid)
        if not save_img and not save_aud:
            return 0
        candidates = extract_onebot_media_candidates(
            event,
            include_images=save_img,
            include_audio=save_aud,
        )
        if not candidates:
            return 0
        return self.enqueue_candidates(gid, mid, candidates)

    def enqueue_candidates(
        self, group_id: str, message_id: str, candidates: List[Dict[str, Any]]
    ) -> int:
        gid = str(group_id or "").strip()
        mid = str(message_id or "").strip()
        if not gid or not mid or not candidates:
            return 0

        enqueued = 0
        for cand in candidates:
            media_type = str(cand.get("media_type") or "image").strip().lower()
            if not self.is_group_media_type_enabled(gid, media_type):
                continue
            media_index = int(cand.get("media_index") or 0)
            source_url = str(cand.get("source_url") or "").strip()
            file_key = str(cand.get("file_key") or "").strip()
            original_name = str(cand.get("original_name") or "").strip()
            file_size_hint = int(cand.get("file_size_hint") or 0)
            try:
                duration_hint = float(cand.get("duration_hint") or 0.0)
            except (TypeError, ValueError):
                duration_hint = 0.0

            media_id, status = self.db.media.upsert_pending(
                gid,
                mid,
                media_index,
                media_type=media_type,
                original_name=original_name,
                source_url=source_url,
            )
            if status == "ready":
                continue

            job = {
                "media_id": media_id,
                "media_type": media_type,
                "group_id": gid,
                "message_id": mid,
                "media_index": media_index,
                "source_url": source_url,
                "file_key": file_key,
                "original_name": original_name,
                "file_size_hint": file_size_hint,
                "duration_hint": duration_hint,
            }

            if self._queue is not None and self._running:
                try:
                    self._queue.put_nowait(job)
                    enqueued += 1
                except asyncio.QueueFull:
                    logger.warning("媒体下载队列已满 (%d)，跳过入队 %s/%s#%d", self.queue_maxsize, gid, mid, media_index)
                    self.db.media.mark_failed(media_id)
            else:
                # 若在未显式 start() 的事件循环中调用，按轻量后台任务执行
                try:
                    loop = asyncio.get_running_loop()
                    loop.create_task(self.process_job(job))
                    enqueued += 1
                except RuntimeError:
                    pass
        return enqueued

    async def _worker_loop(self, worker_idx: int) -> None:
        assert self._queue is not None
        while self._running:
            try:
                job = await self._queue.get()
            except asyncio.CancelledError:
                break
            try:
                await self.process_job(job)
            except asyncio.CancelledError:
                self._queue.task_done()
                raise
            except Exception as exc:
                logger.warning("媒体下载 Worker #%d 异常: %r", worker_idx, exc)
                if job.get("media_id"):
                    self.db.media.mark_failed(int(job["media_id"]))
                self.failed_count += 1
            finally:
                self._queue.task_done()

    async def _download_http_bytes(
        self, url: str, *, max_bytes: int = MAX_IMAGE_DOWNLOAD_BYTES
    ) -> Optional[bytes]:
        if self._download_fn is not None:
            data = await self._download_fn(url)
            if data is None or len(data) > max_bytes:
                return None
            return data

        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return None

        timeout = httpx.Timeout(connect=5.0, read=15.0, write=5.0, pool=5.0)
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
                async with client.stream("GET", url) as resp:
                    if resp.status_code != 200:
                        return None
                    cl = resp.headers.get("content-length")
                    if cl and cl.isdigit() and int(cl) > max_bytes:
                        logger.info("跳过超大媒体 (Content-Length=%s > %d)", cl, max_bytes)
                        return None
                    buf = bytearray()
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        buf.extend(chunk)
                        if len(buf) > max_bytes:
                            logger.info("跳过超大媒体 (流式大小超过 %d 字节)", max_bytes)
                            return None
                    return bytes(buf)
        except Exception as exc:
            logger.debug("下载媒体失败 (%s): %s", url[:120], exc)
            return None

    @staticmethod
    def _read_local_file_safe(raw_path: str, *, max_bytes: int) -> Optional[bytes]:
        raw = str(raw_path or "").strip()
        if not raw:
            return None
        if raw.startswith("file://"):
            parsed = urlparse(raw)
            local_str = unquote(parsed.path or "")
            if os.name == "nt" and len(local_str) >= 3 and local_str[0] == "/" and local_str[2] == ":":
                local_str = local_str[1:]
            p = Path(local_str)
        else:
            p = Path(raw)
        try:
            if p.is_file() and not p.is_symlink() and p.stat().st_size <= max_bytes:
                return p.read_bytes()
        except OSError:
            return None
        return None

    async def _extract_bytes_from_record_payload(
        self, resolved: Dict[str, Any], *, max_bytes: int = MAX_AUDIO_DOWNLOAD_BYTES
    ) -> Tuple[Optional[bytes], str]:
        """兼容 OneBot get_record 返回 base64 / url / file 本地路径。"""
        b64_val = str(resolved.get("base64") or "").strip()
        if b64_val:
            try:
                if "," in b64_val and b64_val.startswith("data:"):
                    b64_val = b64_val.split(",", 1)[1]
                raw = base64.b64decode(b64_val, validate=False)
                if raw and len(raw) <= max_bytes:
                    name_hint = str(resolved.get("file_name") or resolved.get("file") or "")
                    return raw, name_hint
            except Exception:
                pass

        alt_url = str(resolved.get("url") or "").strip()
        if alt_url:
            data = await self._download_http_bytes(alt_url, max_bytes=max_bytes)
            if data:
                name_hint = str(resolved.get("file_name") or resolved.get("file") or alt_url)
                return data, name_hint

        local_file = str(resolved.get("file") or "").strip()
        if local_file:
            if local_file.startswith(("http://", "https://")):
                data = await self._download_http_bytes(local_file, max_bytes=max_bytes)
                if data:
                    return data, local_file
            else:
                data = self._read_local_file_safe(local_file, max_bytes=max_bytes)
                if data:
                    return data, local_file
        return None, ""

    async def _fetch_audio_bytes(
        self, source_url: str, file_key: str, original_name: str = ""
    ) -> Tuple[Optional[bytes], str]:
        """优先调用 OneBot get_record(mp3 → wav)，失败则优雅回退事件自带 URL 或本地路径。"""
        if file_key and self._resolve_onebot_record is not None:
            for out_fmt in ("mp3", "wav"):
                try:
                    resolved = await self._resolve_onebot_record(file_key, out_fmt)
                except Exception as exc:
                    logger.debug("调用 get_record(%s, %s) 失败: %s", file_key, out_fmt, exc)
                    resolved = None
                if isinstance(resolved, dict):
                    raw, hint_name = await self._extract_bytes_from_record_payload(resolved)
                    if raw:
                        return raw, hint_name or original_name or f"record.{out_fmt}"

        if source_url:
            if source_url.startswith(("http://", "https://")):
                data = await self._download_http_bytes(source_url, max_bytes=MAX_AUDIO_DOWNLOAD_BYTES)
                if data:
                    return data, original_name or source_url
            else:
                data = self._read_local_file_safe(source_url, max_bytes=MAX_AUDIO_DOWNLOAD_BYTES)
                if data:
                    return data, original_name or source_url

        if file_key:
            if file_key.startswith(("http://", "https://")):
                data = await self._download_http_bytes(file_key, max_bytes=MAX_AUDIO_DOWNLOAD_BYTES)
                if data:
                    return data, original_name or file_key
            data = self._read_local_file_safe(file_key, max_bytes=MAX_AUDIO_DOWNLOAD_BYTES)
            if data:
                return data, original_name or file_key
        return None, original_name

    async def _fetch_candidate_bytes(self, source_url: str, file_key: str) -> Optional[bytes]:
        if source_url:
            data = await self._download_http_bytes(source_url)
            if data is not None:
                return data

        # 必要时只读调用 OneBot get_image 兜底获取最新下载链接
        if file_key and self._resolve_onebot_image is not None:
            try:
                resolved = await self._resolve_onebot_image(file_key)
            except Exception as exc:
                logger.debug("调用 get_image(%s) 失败: %s", file_key, exc)
                resolved = None
            if isinstance(resolved, dict):
                alt_url = str(resolved.get("url") or "").strip()
                if alt_url and alt_url != source_url:
                    data = await self._download_http_bytes(alt_url)
                    if data is not None:
                        return data
                # 部分协议端（如 NapCat）可能直接返回本机已缓存图片路径
                local_file = str(resolved.get("file") or "").strip()
                if local_file:
                    p = Path(local_file)
                    try:
                        if p.is_file() and not p.is_symlink() and p.stat().st_size <= MAX_IMAGE_DOWNLOAD_BYTES:
                            raw = p.read_bytes()
                            if detect_image_magic(raw) is not None:
                                return raw
                    except OSError:
                        pass
        return None

    def _store_dedup_blob(self, final_bytes: bytes, ext: str) -> Tuple[str, str]:
        """按 SHA-256 去重并原子写入 data/media/aa/bb/<sha256><ext>，返回 (sha256, rel_path)。"""
        digest = hashlib.sha256(final_bytes).hexdigest()
        with self._blob_lock:
            existing = self.db.media.find_ready_by_sha256(digest)
            if existing:
                existing_rel = str(existing.get("rel_path") or "").strip()
                existing_path = resolve_media_path(self.media_dir, existing_rel)
                if existing_path is not None and existing_path.is_file():
                    return digest, existing_rel

            rel_path = f"{digest[:2]}/{digest[2:4]}/{digest}{ext}"
            target = resolve_media_path(self.media_dir, rel_path)
            if target is None:
                raise ValueError(f"无法解析媒体落盘路径: {rel_path}")
            if target.is_file():
                return digest, rel_path

            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_path: Optional[Path] = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="wb",
                    dir=str(target.parent),
                    prefix=f".{digest[:12]}.",
                    suffix=".tmp",
                    delete=False,
                ) as tmp:
                    tmp_path = Path(tmp.name)
                    tmp.write(final_bytes)
                    tmp.flush()
                os.replace(tmp_path, target)
            except Exception:
                if tmp_path is not None:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
                    return digest, rel_path
                raise
            return digest, rel_path

    async def _process_audio_job(self, job: Dict[str, Any]) -> Dict[str, Any]:
        media_id = int(job["media_id"])
        group_id = str(job["group_id"])
        source_url = str(job.get("source_url") or "").strip()
        file_key = str(job.get("file_key") or "").strip()
        original_name = str(job.get("original_name") or "").strip()
        file_size_hint = int(job.get("file_size_hint") or 0)
        duration_hint = float(job.get("duration_hint") or 0.0)

        if not self.is_group_audio_saving_enabled(group_id):
            self.db.media.delete_record(media_id)
            return {"status": "disabled", "media_id": media_id}

        if file_size_hint > MAX_AUDIO_DOWNLOAD_BYTES:
            self.db.media.mark_failed(media_id)
            self.failed_count += 1
            return {"status": "failed", "reason": "too_large", "media_id": media_id}

        raw, resolved_name = await self._fetch_audio_bytes(source_url, file_key, original_name)
        if not raw:
            self.db.media.mark_failed(media_id)
            self.failed_count += 1
            return {"status": "failed", "reason": "download_failed", "media_id": media_id}

        processed = await asyncio.to_thread(
            process_audio_bytes,
            raw,
            original_name=resolved_name or original_name,
            duration_hint=duration_hint,
        )
        if processed is None:
            self.db.media.mark_failed(media_id)
            self.failed_count += 1
            return {"status": "failed", "reason": "invalid_audio", "media_id": media_id}

        final_bytes: bytes = processed["data"]
        ext: str = processed["ext"]
        digest, rel_path = await asyncio.to_thread(self._store_dedup_blob, final_bytes, ext)
        existing_same = self.db.media.find_ready_by_sha256(digest)

        self.db.media.mark_ready(
            media_id,
            sha256=digest,
            rel_path=rel_path,
            mime_type=processed["mime_type"],
            file_size=len(final_bytes),
            duration_sec=float(processed["duration_sec"]),
        )

        # 若相同语音内容此前已成功转写，直接复用转写结果省算力/额度
        reused_transcript = False
        if (
            existing_same
            and int(existing_same.get("id") or 0) != media_id
            and str(existing_same.get("transcript_text") or "").strip()
        ):
            self.db.media.update_transcript(
                media_id,
                transcript_text=str(existing_same.get("transcript_text") or ""),
                analysis_model=str(existing_same.get("analysis_model") or ""),
                analyzed_at=int(existing_same.get("analyzed_at") or 0) or None,
            )
            reused_transcript = True

        self.completed_count += 1

        if not reused_transcript and self._on_audio_ready is not None:
            try:
                self._on_audio_ready(media_id)
            except Exception as exc:
                logger.warning("投递语音自动转写队列失败 (media_id=%d): %s", media_id, exc)

        return {
            "status": "ready",
            "media_id": media_id,
            "media_type": "audio",
            "sha256": digest,
            "rel_path": rel_path,
            "mime_type": processed["mime_type"],
            "file_size": len(final_bytes),
            "duration_sec": float(processed["duration_sec"]),
            "transcoded": bool(processed["transcoded"]),
            "playable": bool(processed["playable"]),
            "reused_transcript": reused_transcript,
        }

    async def process_job(self, job: Dict[str, Any]) -> Dict[str, Any]:
        """执行单个媒体（图片/语音）下载、处理与去重落盘任务。"""
        if str(job.get("media_type") or "image").strip().lower() == "audio":
            return await self._process_audio_job(job)

        media_id = int(job["media_id"])
        group_id = str(job["group_id"])
        source_url = str(job.get("source_url") or "").strip()
        file_key = str(job.get("file_key") or "").strip()
        file_size_hint = int(job.get("file_size_hint") or 0)

        if not self.is_group_image_saving_enabled(group_id):
            self.db.media.delete_record(media_id)
            return {"status": "disabled", "media_id": media_id}

        if file_size_hint > MAX_IMAGE_DOWNLOAD_BYTES:
            self.db.media.mark_failed(media_id)
            self.failed_count += 1
            return {"status": "failed", "reason": "too_large", "media_id": media_id}

        raw = await self._fetch_candidate_bytes(source_url, file_key)
        if not raw:
            self.db.media.mark_failed(media_id)
            self.failed_count += 1
            return {"status": "failed", "reason": "download_failed", "media_id": media_id}

        processed = await asyncio.to_thread(process_image_bytes, raw)
        if processed is None:
            self.db.media.mark_failed(media_id)
            self.failed_count += 1
            return {"status": "failed", "reason": "invalid_image", "media_id": media_id}

        if processed["action"] == "skip_sticker":
            self.db.media.delete_record(media_id)
            self.skipped_sticker_count += 1
            return {"status": "skipped_sticker", "media_id": media_id}

        final_bytes: bytes = processed["data"]
        ext: str = processed["ext"]
        digest, rel_path = await asyncio.to_thread(self._store_dedup_blob, final_bytes, ext)
        self.db.media.mark_ready(
            media_id,
            sha256=digest,
            rel_path=rel_path,
            mime_type=processed["mime_type"],
            file_size=len(final_bytes),
            width=int(processed["width"]),
            height=int(processed["height"]),
        )
        self.completed_count += 1
        return {
            "status": "ready",
            "media_id": media_id,
            "sha256": digest,
            "rel_path": rel_path,
            "mime_type": processed["mime_type"],
            "file_size": len(final_bytes),
            "width": int(processed["width"]),
            "height": int(processed["height"]),
            "compressed": bool(processed["compressed"]),
        }
