"""历史图片识字。快照冻结工作集，单图 OCR 仍由共享的本地引擎串行执行。"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Literal
from uuid import uuid4

from app.config import ConfigManager
from app.services.ocr_service import OCRService
from app.services.task_manager import TaskManager
from app.storage.ocr_batch_repo import BatchMissingError, OCRBatchRepository
from app.tz import parse_date_bounds_ts

logger = logging.getLogger("qq_digest.ocr_batch")

ACTIVE = {"running", "pausing", "paused", "cancelling"}
STORAGE_ERROR = "无法读写识字进度，请检查本地数据目录和磁盘空间后重试。"


class BatchError(Exception):
    def __init__(self, message: str, code: int = 409):
        super().__init__(message)
        self.code = code


class OCRBatchService:
    def __init__(self, repo: OCRBatchRepository, ocr: OCRService, config: ConfigManager, tasks: TaskManager):
        self.repo = repo
        self.ocr = ocr
        self.config = config
        self.tasks = tasks
        self._lock = asyncio.Lock()
        self._job: dict | None = None
        self._runner: asyncio.Task | None = None
        self._item: asyncio.Task | None = None
        self._closing = False
        self._interrupting = False

    def _filters(self, options: dict) -> tuple[dict, str]:
        cfg = self.config.config
        gid = options["group_id"]
        name = "全部可用群"
        if gid is not None:
            group = cfg.get_group(gid)
            if not group or not group.enabled or not group.save_images:
                raise BatchError("该群未启用采集或图片收纳。", 400)
            name = group.name
        start, end = options["start_date"], options["end_date"]
        hours = options["hours"]
        if start or end:
            if hours or not start or not end or start > end:
                raise BatchError("请指定完整且顺序正确的自定义日期范围。", 400)
            try:
                lower, upper, *_ = parse_date_bounds_ts(start, end, cfg.timezone)
            except (ValueError, OverflowError, OSError):
                raise BatchError("日期无效，请使用年-月-日格式。", 400) from None
        elif hours:
            upper = int(time.time())
            lower = upper - hours * 3600
        else:
            lower = upper = None
        return dict(group_id=gid, start_ts=lower, end_ts=upper, mode=options["mode"]), name

    async def preview(self, options: dict) -> dict:
        filters, _ = self._filters(options)
        counts = await asyncio.to_thread(self.repo.preview, filters)
        env = self.ocr.get_environment_status()
        return {**counts, "available": env["available"], "error": env["error"]}

    def current(self) -> dict | None:
        if self._job is None:
            return None
        return {key: value for key, value in self._job.items() if key != "last_id"}

    def _publish(self, job: dict) -> None:
        self._job = job
        self.tasks.publish_snapshot({**self.current(), "kind": "ocr_batch"})

    async def _save(self, **fields) -> None:
        # 只在锁内更新。持久化成功后才让前端看到新的游标和计数。
        job = {**self._job, **fields, "updated_at": int(time.time())}
        if job["status"] != "running":
            job["eta_seconds"] = None
        # 共享消费者不会等这把锁。保存暂停或取消期间也不能开始下一张。
        self._interrupting = job["status"] in ("pausing", "cancelling")
        try:
            await asyncio.to_thread(self.repo.save, job)
        except BatchMissingError:
            message = "批次进度已丢失或被替换，请重新预检。"
            self._publish({**self._job, "status": "failed", "message": message, "error": message,
                           "updated_at": job["updated_at"], "eta_seconds": None})
            raise BatchError(message) from None
        finally:
            self._interrupting = False
        self._publish(job)

    def _check_engine(self) -> None:
        env = self.ocr.get_environment_status()
        if not env["available"]:
            raise BatchError(env["error"] or "本地识别引擎不可用。", 503)

    def _launch(self) -> None:
        self._runner = asyncio.create_task(self._run(self._job["task_id"]), name="ocr-history")

    async def start(self, options: dict) -> dict:
        async with self._lock:
            if self._closing or (self._job and self._job["status"] in ACTIVE):
                raise BatchError("已有未结束的历史识字任务，请先继续或结束该任务。")
            filters, name = self._filters(options)
            self._check_engine()
            now = int(time.time())
            job = dict(
                **options, task_id=f"ocr_{uuid4().hex[:12]}", group_name=name,
                status="running", total=0, current=0, done=0, empty=0, failed=0, skipped=0,
                cached=0, errors=[], message="正在准备历史图片", error="", last_id=0,
                created_at=now, updated_at=now, eta_seconds=None,
            )
            try:
                created = await asyncio.to_thread(self.repo.create, filters, job)
            except ValueError:
                raise BatchError("没有符合条件的图片，或已有未结束的批次。请刷新后重试。") from None
            self._publish(created)
            self._launch()
            return self.current()

    async def restore(self) -> None:
        """应用启动时从落盘的处理意图恢复。用户的暂停和取消优先于自动续跑。"""
        async with self._lock:
            try:
                job = await asyncio.to_thread(self.repo.load)
                if not job:
                    return
                self._publish(job)
                if job["status"] == "pausing":
                    await self._save(status="paused", message="已暂停，可继续上次进度")
                elif job["status"] == "cancelling":
                    await self._save(status="cancelled", message="已取消，已完成的结果仍可搜索")
                elif job["status"] == "running":
                    try:
                        self._check_engine()
                    except BatchError as exc:
                        await self._save(status="paused", message="识别引擎不可用，已暂停", error=str(exc))
                    else:
                        await self._save(message="正在从上次进度继续识别", eta_seconds=None)
                        self._launch()
            except BatchError:
                return
            except Exception:
                # OCR 的可选任务文件不可用时，不影响 QQ 消息采集及查阅。
                logger.exception("历史图片识字进度恢复失败")
                self._storage_failure()

    def _storage_failure(self) -> None:
        if self._job and self._job["status"] in ACTIVE:
            self._publish({**self._job, "status": "paused", "error": STORAGE_ERROR,
                           "message": "进度保存异常，已暂停", "eta_seconds": None})

    async def control(self, task_id: str, action: Literal["pause", "resume", "cancel"]) -> dict:
        async with self._lock:
            job = self._job
            if not job or job["task_id"] != task_id:
                raise BatchError("该历史识字任务已不存在。", 404)
            status = job["status"]
            if self._closing or status not in ACTIVE:
                raise BatchError("当前任务已结束。")
            if action == "cancel":
                if status == "paused":
                    await self._save(status="cancelled", message="已取消，已完成的结果仍可搜索", error="")
                else:
                    await self._save(status="cancelling", message="正在取消，等待当前图片处理完毕")
            elif action == "pause" and status == "running":
                await self._save(status="pausing", message="正在暂停，等待当前图片处理完毕")
            elif action == "resume" and status == "paused":
                self._check_engine()
                await self._save(status="running", message="正在继续识别", error="")
                self._launch()
            else:
                raise BatchError("任务状态已更新，请刷新后重试。")
            return self.current()

    async def _settle(self) -> bool:
        """每张图片之间处理控制命令，绝不取消其它来源的识别请求。"""
        job = self._job
        if job["status"] == "cancelling":
            await self._save(status="cancelled", message="已取消，已完成的结果仍可搜索")
        elif job["current"] == job["total"]:
            failed = job["failed"]
            state = "failed" if failed == job["total"] else "partial" if failed else "done"
            msg = f"已处理 {job['current']} 张，识别出文字 {job['done']} 张"
            if failed:
                msg += f"，失败 {failed} 张，可单独重试"
            await self._save(status=state, message=msg)
        elif job["status"] == "pausing":
            await self._save(status="paused", message="已暂停，可从当前进度继续")
        else:
            return False
        return True

    def _owns(self, task_id: str) -> bool:
        job = self._job
        return bool(not self._closing and job and job["task_id"] == task_id
                    and job["status"] in ("running", "pausing", "cancelling"))

    def _sender_rules(self, group_id: str) -> tuple | None:
        group = self.config.config.get_group(group_id)
        if not group or not group.enabled or not group.save_images:
            return None
        return tuple(group.allowed_senders), tuple(group.blocked_senders)

    async def _recognize(self, task_id: str, item: dict) -> dict:
        mid = item["media_id"]
        digest = item["sha256"]
        rules = self._sender_rules(item["group_id"])

        def can_start():
            return (rules is not None and self._owns(task_id) and not self._interrupting
                    and self._job["status"] == "running" and self._sender_rules(item["group_id"]) == rules)

        if not can_start():
            return {"status": "deferred"}
        # 写入识别文字后、保存进度前断电，下次按主库中的实际结果补计，避免重复推理。
        state = await asyncio.to_thread(self.repo.inspect_item, mid, digest, item["group_id"])
        if not can_start():
            return {"status": "deferred"}
        if state != "pending":
            return {"status": state}
        task = asyncio.create_task(self.ocr.process_batch_item(mid, digest, can_start))
        self._item = task
        try:
            return await task
        finally:
            if self._item is task:
                self._item = None

    async def _run(self, task_id: str) -> None:
        """仅把当前图片交给共享队列，后台分批读取快照，不一次性塞满内存。"""
        started, count = time.monotonic(), 0
        try:
            while not self._closing:
                async with self._lock:
                    if not self._owns(task_id) or await self._settle():
                        return
                    cursor = self._job["last_id"]
                page = await asyncio.to_thread(self.repo.page, task_id, cursor)
                if not page:
                    async with self._lock:
                        if self._owns(task_id):
                            await self._save(status="failed", message="批次快照不完整，请重新预检", error="快照缺失")
                    return
                for item in page:
                    if not self._owns(task_id):
                        return
                    result = await self._recognize(task_id, item)
                    async with self._lock:
                        if not self._owns(task_id):
                            return
                        job = self._job
                        status = result["status"]
                        if status == "deferred":
                            if await self._settle():
                                return
                            if self._sender_rules(item["group_id"]) is not None:
                                # 排队期间成员规则变化或控制指令未能落盘，重新复查当前图片。
                                break
                            status = "skipped"
                        count += 1
                        current = job["current"] + 1
                        updates = {
                            status: job[status] + 1,
                            "current": current, "last_id": item["media_id"],
                            "cached": job["cached"] + int(bool(result.get("cached"))),
                        }
                        if status == "failed":
                            detail = {"media_id": item["media_id"], "reason": result["error"]}
                            updates["errors"] = [*job["errors"][-4:], detail]
                        if job["status"] == "running":
                            updates["message"] = f"已处理 {current} / {job['total']} 张"
                            if count >= 3:
                                avg = (time.monotonic() - started) / count
                                updates["eta_seconds"] = round(avg * (job["total"] - current))
                        await self._save(**updates)
                        if await self._settle():
                            return
                        if status == "failed" and not self.ocr.get_environment_status()["available"]:
                            await self._save(status="paused", message="引擎不可用，修复后可继续", error=result["error"])
                            return
        except BatchError:
            return
        except Exception:
            logger.exception("历史图片识字批次异常，停止继续派发")
            async with self._lock:
                if self._owns(task_id):
                    self._storage_failure()

    async def stop(self) -> None:
        # 退出不等同于用户取消。已提交的单图由共享 OCR 服务关闭，未推进的游标可重放。
        self._closing = True
        async with self._lock:
            if self._item:
                self._item.cancel()
        if self._runner:
            await asyncio.gather(self._runner, return_exceptions=True)
