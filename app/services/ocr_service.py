from __future__ import annotations

import asyncio
from collections import OrderedDict
from pathlib import Path

from app.config import ConfigManager
from app.services.ocr_engine import INSTALL, MAX_TEXT, LocalEngine, OCRError, check_image, model_paths
from app.storage.media_repo import MediaRepository, resolve_media_path

MODEL = "rapidocr-3.10.1-cpu"


class OCRService:
    """单消费者队列。只排媒体 ID，执行时重新检查自动开关和本地路径。"""

    def __init__(self, config: ConfigManager, media: MediaRepository, media_dir: Path, *, engine=None):
        self.config = config
        self.media = media
        self.media_dir = media_dir
        self.engine = engine or LocalEngine()
        self.timeout = 90
        self._queue = asyncio.Queue()
        self._pending = {}
        self._errors = OrderedDict()
        self._worker = None
        self._closed = False
        self._engine_error = ""

    def _check_dependencies(self):
        if isinstance(self.engine, LocalEngine):
            try:
                model_paths()
            except Exception:
                raise OCRError(INSTALL) from None

    def get_environment_status(self):
        error = self._engine_error
        try:
            self._check_dependencies()
        except OCRError:
            error = INSTALL
        return {"available": not error, "engine": MODEL, "error": error, "queue_size": len(self._pending)}

    def get_status_for_media(self, mid):
        if mid in self._pending:
            return {"status": self._pending[mid]["status"]}
        if mid in self._errors:
            return {"status": "failed", "error": self._errors[mid]}
        return None

    def get_batch_media_status(self, ids):
        items = []
        rows = self.media.get_by_ids(ids)
        for mid in dict.fromkeys(ids):
            row = rows.get(mid)
            if row and row["media_type"] == "image":
                dto = self.media.serialize_row(row)
                items.append({k: dto[k] for k in ("id", "ocr_status", "ocr_text", "ocr_error")})
        return {"items": items, "ocr_queue_size": len(self._pending)}

    def _enabled(self, row):
        cfg = self.config.config
        group = cfg.get_group(row["group_id"])
        return bool(cfg.ocr.enabled and group and group.enabled and group.save_images)

    def _path(self, row):
        if not row or row["media_type"] != "image" or row["status"] != "ready":
            raise OCRError("仅支持识别已就绪的本地图片")
        path = resolve_media_path(self.media_dir, row["rel_path"])
        if not path or not path.is_file():
            raise OCRError("图片路径无效或本地文件缺失")
        return path

    def enqueue_if_enabled(self, mid: int):
        if self.config.config.ocr.enabled:
            row = self.media.get_by_id(mid)
            if row and self._enabled(row):
                self._enqueue(row, manual=False, force=False)

    async def submit(self, mid: int, force: bool):
        row = self.media.get_by_id(mid)
        path = self._path(row)
        await asyncio.to_thread(check_image, path)
        row = self.media.get_by_id(mid)
        self._path(row)
        self._enqueue(row, manual=True, force=force)
        return self.media.serialize_row(row)

    def _enqueue(self, row, *, manual, force):
        mid = row["id"]
        if self._closed:
            raise OCRError("OCR 服务已停止")
        if mid in self._pending:
            if manual:
                self._pending[mid]["manual"] = True
                self._pending[mid]["force"] |= force
            return
        if not force and self.media.serialize_row(row)["ocr_status"] in ("done", "empty"):
            return
        if manual:
            self._check_dependencies()
        self._errors.pop(mid, None)
        self._pending[mid] = {"status": "queued", "manual": manual, "force": force}
        self._queue.put_nowait(mid)
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run())

    async def _process(self, mid, job):
        row = self.media.get_by_id(mid)
        if not row or (not job["manual"] and not self._enabled(row)):
            return
        path = self._path(row)
        digest = row["sha256"]
        text = None
        if digest and not job["force"]:
            text = self.media.find_cached_ocr(digest, MODEL)
        if text is None:
            self._check_dependencies()
            await asyncio.to_thread(check_image, path)
            try:
                text = await asyncio.wait_for(self.engine.recognize(path), timeout=self.timeout)
                self._engine_error = ""
            except Exception:
                await self.engine.close()
                raise
        if job["manual"] or self._enabled(row):
            self.media.update_ocr(mid, digest, text.replace("\x00", "").strip()[:MAX_TEXT], MODEL)

    async def _run(self):
        while not self._queue.empty():
            mid = self._queue.get_nowait()
            job = self._pending[mid]
            job["status"] = "processing"
            try:
                await self._process(mid, job)
            except asyncio.TimeoutError:
                self._errors[mid] = "图片识别超时，请重试"
            except OCRError as exc:
                self._errors[mid] = str(exc)
                if str(exc) == INSTALL:
                    self._engine_error = INSTALL
            except Exception:
                self._errors[mid] = "图片识别失败，请重试"
            finally:
                if len(self._errors) > 1024:
                    self._errors.popitem(last=False)
                self._pending.pop(mid, None)
                self._queue.task_done()
            await asyncio.sleep(0)

    async def drain(self):
        await self._queue.join()

    async def stop(self):
        if self._closed:
            return
        self._closed = True
        if self._worker:
            self._worker.cancel()
            await asyncio.gather(self._worker, return_exceptions=True)
        while not self._queue.empty():
            self._queue.get_nowait()
            self._queue.task_done()
        self._pending.clear()
        await self.engine.close()
