from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import os
import struct
import tempfile
import threading
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx

from app.config import ConfigManager
from app.database import Database
from app.parsers.onebot_parser import extract_onebot_image_candidates
from app.storage.media_repo import resolve_media_path

logger = logging.getLogger("qq_digest.media")

try:
    from PIL import Image, ImageOps  # type: ignore

    HAS_PILLOW = True
except Exception:  # pragma: no cover - optional dependency fallback
    Image = None  # type: ignore
    ImageOps = None  # type: ignore
    HAS_PILLOW = False

MAX_IMAGE_DOWNLOAD_BYTES = 15 * 1024 * 1024  # 单张上限 15MB 防恶意大图
NORMAL_MAX_EDGE = 1600
LONG_SCREENSHOT_RATIO = 2.2
LONG_SCREENSHOT_MAX_WIDTH = 1200
LONG_SCREENSHOT_MAX_HEIGHT = 12000
WEBP_QUALITY = 78
ANIMATED_STICKER_MAX_EDGE = 320
DEFAULT_MAX_CONCURRENCY = 3
DEFAULT_QUEUE_MAXSIZE = 2000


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
    Phase 1 · 0 Token 聊天图片本地收纳服务：
    - 轻量后台异步队列（并发上限控制），绝不阻塞消息入库
    - 按群 save_images 开关控制，自动跳过表情包/贴纸与小尺寸动图
    - 自动 WebP 压缩（无 Pillow 时安全降级原格式保存）+ SHA-256 跨消息去重落盘
    """

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        db: Database,
        media_dir: Path,
        *,
        resolve_onebot_image: Optional[Callable[[str], Awaitable[Optional[Dict[str, Any]]]]] = None,
        download_fn: Optional[Callable[[str], Awaitable[Optional[bytes]]]] = None,
        max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
        queue_maxsize: int = DEFAULT_QUEUE_MAXSIZE,
    ):
        self.cfg_mgr = cfg_mgr
        self.db = db
        self.media_dir = Path(media_dir)
        self._resolve_onebot_image = resolve_onebot_image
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

    def set_onebot_image_resolver(
        self, resolver: Optional[Callable[[str], Awaitable[Optional[Dict[str, Any]]]]]
    ) -> None:
        self._resolve_onebot_image = resolver

    def is_group_image_saving_enabled(self, group_id: str) -> bool:
        grp = self.cfg_mgr.config.get_group(str(group_id))
        return bool(grp and grp.enabled and getattr(grp, "save_images", True))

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
        """从 OneBot 事件提取正经图片候选并异步入队，返回本次实际入队数。"""
        gid = str(group_id or "").strip()
        mid = str(message_id or "").strip()
        if not gid or not mid or not self.is_group_image_saving_enabled(gid):
            return 0
        candidates = extract_onebot_image_candidates(event)
        if not candidates:
            return 0
        return self.enqueue_candidates(gid, mid, candidates)

    def enqueue_candidates(
        self, group_id: str, message_id: str, candidates: List[Dict[str, Any]]
    ) -> int:
        gid = str(group_id or "").strip()
        mid = str(message_id or "").strip()
        if not gid or not mid or not candidates or not self.is_group_image_saving_enabled(gid):
            return 0

        enqueued = 0
        for cand in candidates:
            media_index = int(cand.get("media_index") or 0)
            source_url = str(cand.get("source_url") or "").strip()
            file_key = str(cand.get("file_key") or "").strip()
            original_name = str(cand.get("original_name") or "").strip()
            file_size_hint = int(cand.get("file_size_hint") or 0)

            media_id, status = self.db.media.upsert_pending(
                gid,
                mid,
                media_index,
                media_type=str(cand.get("media_type") or "image"),
                original_name=original_name,
                source_url=source_url,
            )
            if status == "ready":
                continue

            job = {
                "media_id": media_id,
                "group_id": gid,
                "message_id": mid,
                "media_index": media_index,
                "source_url": source_url,
                "file_key": file_key,
                "original_name": original_name,
                "file_size_hint": file_size_hint,
            }

            if self._queue is not None and self._running:
                try:
                    self._queue.put_nowait(job)
                    enqueued += 1
                except asyncio.QueueFull:
                    logger.warning("图片下载队列已满 (%d)，跳过入队 %s/%s#%d", self.queue_maxsize, gid, mid, media_index)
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

    async def _download_http_bytes(self, url: str) -> Optional[bytes]:
        if self._download_fn is not None:
            data = await self._download_fn(url)
            if data is None or len(data) > MAX_IMAGE_DOWNLOAD_BYTES:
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
                    if cl and cl.isdigit() and int(cl) > MAX_IMAGE_DOWNLOAD_BYTES:
                        logger.info("跳过超大图片 (Content-Length=%s > %d)", cl, MAX_IMAGE_DOWNLOAD_BYTES)
                        return None
                    buf = bytearray()
                    async for chunk in resp.aiter_bytes(chunk_size=65536):
                        buf.extend(chunk)
                        if len(buf) > MAX_IMAGE_DOWNLOAD_BYTES:
                            logger.info("跳过超大图片 (流式大小超过 %d 字节)", MAX_IMAGE_DOWNLOAD_BYTES)
                            return None
                    return bytes(buf)
        except Exception as exc:
            logger.debug("下载图片失败 (%s): %s", url[:120], exc)
            return None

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

    async def process_job(self, job: Dict[str, Any]) -> Dict[str, Any]:
        """执行单个媒体下载、过滤、压缩与去重落盘任务。"""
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
