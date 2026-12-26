from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections import OrderedDict
from dataclasses import dataclass, field
from itertools import count
from pathlib import Path
from typing import Callable

from app.config import ConfigManager
from app.services.ocr_engine import INSTALL, MAX_TEXT, LocalEngine, OCRError, check_image, model_paths
from app.storage.media_repo import MediaRepository, resolve_media_path, serialize_media_dto
from app.storage.ocr_queue import OCRQueue

logger = logging.getLogger(__name__)
MODEL = "rapidocr-3.10.1-cpu"
FAILURE = "图片识别失败，请重试"
PUBLIC_ERRORS = {"图片路径无效或本地文件缺失", "图片损坏或格式不支持", "图片文件过大", "图片尺寸过大"}


def _matches(row, digest):
    return bool(row and row["media_type"] == "image" and row["status"] == "ready" and row["sha256"] == digest)


def _complete(row):
    # 忽略序列化时叠加的队列状态。
    return serialize_media_dto(row)["ocr_status"] in ("done", "empty")


def _result(status, cached=False, error=""):
    return {"status": status, "cached": cached, "error": error}


@dataclass
class Job:
    digest: str
    kind: str
    force: bool = False
    can_start: Callable[[], bool] | None = None
    batch_started: bool = False
    finishing: bool = False
    status: str = "queued"
    finished: asyncio.Future = field(default_factory=lambda: asyncio.get_running_loop().create_future())


class OCRService:
    """单消费者队列。只排媒体 ID，执行时重新检查自动开关和本地路径。"""

    def __init__(self, config: ConfigManager, media: MediaRepository, media_dir: Path, *, engine=None):
        self.config = config
        self.media = media
        self.media_dir = media_dir
        self.engine = engine or LocalEngine()
        self.timeout = 90
        self._store = OCRQueue(media.conn_mgr.db_path.with_name("ocr_jobs.sqlite3"))
        self._queue = asyncio.PriorityQueue()
        self._seq = count()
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
            return {"status": self._pending[mid].status}
        if mid in self._errors:
            digest, error = self._errors[mid]
            if _matches(self.media.get_by_id(mid), digest):
                return {"status": "failed", "error": error}
            self._errors.pop(mid, None)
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
        # 上一次推理已经结束，等它写完结果再提交重试，避免旧结果覆盖新请求。
        previous = self._pending.get(mid)
        if previous and previous.finishing:
            await asyncio.shield(previous.finished)
        row = self.media.get_by_id(mid)
        self._path(row)
        self._enqueue(row, manual=True, force=force)
        return self.media.serialize_row(row)

    def _enqueue(self, row, *, manual, force, restoring=False):
        mid, digest = row["id"], row["sha256"]
        if self._closed:
            raise OCRError("OCR 服务已停止")
        job = self._pending.get(mid)
        if job and job.digest == digest:
            if job.finishing:
                return
            if job.kind == "manual" and (not force or job.force):
                return
            if not manual and job.kind == "auto":
                return
            force |= job.force
        else:
            job = None
            if not force and _complete(row):
                return
            if manual and not restoring:
                self._check_dependencies()
        kind = "manual" if manual else "auto"
        if not restoring:
            try:
                self._store.save(mid, digest, kind, force, submitting=True)
            except sqlite3.Error:
                logger.warning("OCR 队列写入失败，无法持久化单图任务")
                if manual:
                    raise OCRError("无法保存识别任务，请重试") from None
                # 已下载的图片仍可在本次运行中自动识别。
        if job:
            job.kind, job.force = kind, force
        else:
            self._schedule(mid, Job(digest, kind, force))

    def _schedule(self, mid, job):
        self._pending[mid] = job
        priority = {"manual": 0, "auto": 1, "batch": 2}[job.kind]
        self._queue.put_nowait((priority, next(self._seq), mid, job))
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run())

    async def restore_pending(self) -> None:
        after = 0
        try:
            while not self._closed:
                page = await asyncio.to_thread(self._store.page, after)
                if not page or self._closed:
                    break
                after = page[-1][0]
                rows = self.media.get_by_ids(item[0] for item in page)
                stale = []
                for mid, digest, kind, force in page:
                    row = rows.get(mid)
                    if mid in self._pending:
                        continue
                    if not _matches(row, digest) or _complete(row):
                        stale.append((mid, digest))
                    elif kind == "failed":
                        self._remember_error(mid, digest, FAILURE)
                    elif kind == "manual" or (kind == "auto" and self._enabled(row)):
                        self._enqueue(row, manual=kind == "manual", force=bool(force), restoring=True)
                    else:
                        stale.append((mid, digest))
                if stale:
                    await asyncio.to_thread(self._store.remove, stale)
                await asyncio.sleep(0)
        except sqlite3.Error:
            logger.warning("OCR 队列读取失败，未能完成单图任务恢复")

    @staticmethod
    def _allowed(can_start):
        try:
            return can_start()
        except Exception:
            logger.warning("无法确认历史 OCR 任务状态，延后执行")
            return False

    async def process_batch_item(self, media_id: int, sha256: str, can_start: Callable[[], bool]) -> dict:
        if self._closed or not self._allowed(can_start):
            return _result("deferred")
        job = self._pending.get(media_id)
        owner = job is None
        if owner:
            job = Job(sha256, "batch", can_start=can_start)
            self._schedule(media_id, job)
        elif job.digest != sha256:
            return _result("skipped")
        try:
            # can_start 没有变更通知。仅排队时定时检查，推理开始后直接等结果。
            while not job.finished.done() and not (owner and (job.batch_started or job.finishing)):
                if not self._allowed(can_start):
                    return _result("deferred")
                await asyncio.wait([job.finished], timeout=0.2)
            result = await asyncio.shield(job.finished)
            if (not owner or job.kind != "batch") and not (owner and job.batch_started):
                if not self._allowed(can_start):
                    return _result("deferred")
            if not owner and result["status"] in ("done", "empty"):
                return _result("skipped")
            return result
        finally:
            # 只撤掉尚未开始且没有被单图提交接管的任务。旧队列项按对象身份失效。
            if (owner and job.kind == "batch" and not job.batch_started and not job.finishing
                    and self._pending.get(media_id) is job):
                self._pending.pop(media_id)
                job.can_start = lambda: False
                job.finished.set_result(_result("deferred"))

    async def _process(self, mid, job):
        if job.kind == "batch" and not self._allowed(job.can_start):
            return _result("deferred")
        row = self.media.get_by_id(mid)
        if not _matches(row, job.digest) or (not job.force and _complete(row)):
            return _result("skipped")
        if job.kind == "auto" and not self._enabled(row):
            return _result("skipped")
        path = self._path(row)
        await asyncio.to_thread(check_image, path)
        if job.kind == "batch" and not self._allowed(job.can_start):
            return _result("deferred")
        row = self.media.get_by_id(mid)
        if not _matches(row, job.digest) or (not job.force and _complete(row)):
            return _result("skipped")
        if job.kind == "auto" and not self._enabled(row):
            return _result("skipped")
        text = None
        if job.digest and not job.force:
            text = self.media.find_cached_ocr(job.digest, MODEL)
        cached = text is not None
        if not cached:
            self._check_dependencies()
            job.batch_started = job.kind == "batch"
            try:
                text = await asyncio.wait_for(self.engine.recognize(path), timeout=self.timeout)
                self._engine_error = ""
            except Exception:
                await self.engine.close()
                raise
        row = self.media.get_by_id(mid)
        if not _matches(row, job.digest) or (not job.force and _complete(row)):
            return _result("skipped")
        if job.kind == "auto" and not self._enabled(row):
            return _result("skipped")
        text = text.replace("\x00", "").strip()[:MAX_TEXT]
        if not self.media.update_ocr(mid, job.digest, text, MODEL):
            return _result("skipped")
        return _result("done" if text else "empty", cached)

    def _remember_error(self, mid, digest, error):
        self._errors[mid] = (digest, error)
        if len(self._errors) > 1024:
            self._errors.popitem(last=False)

    async def _finish(self, mid, job, result):
        if self._pending.get(mid) is not job:
            return _result("skipped")
        if job.kind == "batch" and not job.batch_started and result["status"] == "failed":
            if not self._allowed(job.can_start):
                return _result("deferred")
        if result["status"] == "deferred":
            return result
        job.finishing = True
        if result["status"] == "failed":
            try:
                if not _matches(self.media.get_by_id(mid), job.digest):
                    result = _result("skipped")
            except sqlite3.Error:
                # 主库故障时仍保留失败标记，预检按媒体 ID 和哈希匹配。
                logger.warning("无法复核 OCR 图片状态")
        if result["status"] == "failed":
            self._remember_error(mid, job.digest, result["error"])
            write = asyncio.to_thread(self._store.save, mid, job.digest, "failed", error=result["error"])
        else:
            self._errors.pop(mid, None)
            write = asyncio.to_thread(self._store.remove, [(mid, job.digest)], failed_only=job.kind == "batch")
        # 关闭时不能遗留未收尾的线程，否则重启后的新提交可能被覆盖。
        task = asyncio.create_task(write)
        try:
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
        except Exception:
            logger.warning("OCR 队列状态更新失败，未持久化识别结果状态")
        return result

    async def _run(self):
        while not self._closed and not self._queue.empty():
            _, _, mid, job = self._queue.get_nowait()
            if job.finished.done():
                self._queue.task_done()
                continue
            job.status = "processing"
            result = _result("deferred")
            try:
                try:
                    result = await self._process(mid, job)
                except asyncio.TimeoutError:
                    result = _result("failed", error="图片识别超时，请重试")
                except OCRError as exc:
                    if str(exc) == INSTALL:
                        self._engine_error = INSTALL
                    result = _result("failed", error=str(exc) if str(exc) in PUBLIC_ERRORS else FAILURE)
                except Exception:
                    result = _result("failed", error=FAILURE)
                result = await self._finish(mid, job, result)
            finally:
                if self._pending.get(mid) is job:
                    self._pending.pop(mid)
                if not job.finished.done():
                    job.finished.set_result(result)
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
            _, _, _, job = self._queue.get_nowait()
            if not job.finished.done():
                job.finished.set_result(_result("deferred"))
            self._queue.task_done()
        self._pending.clear()
        await self.engine.close()
