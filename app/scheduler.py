from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Optional
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import CACHE_DIR, ConfigManager
from app.database import Database
from app.service import DigestService
from app.tz import resolve_tz

logger = logging.getLogger("qq_digest.scheduler")


class DigestScheduler:
    """定时任务管理：每日自动清理过期原始聊天记录 + 可选每日自动生成总结存档。"""

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        db: Database,
        service: DigestService,
        cache_dir: Optional[Path] = None,
        profile_service=None,
    ):
        self.cfg_mgr = cfg_mgr
        self.db = db
        self.service = service
        self.profile_service = profile_service
        self.cache_dir = cache_dir
        self.scheduler = AsyncIOScheduler()
        self._started = False

    def start(self) -> None:
        if not self._started:
            self.scheduler.start()
            self._started = True
        self.reload_jobs()

    def shutdown(self) -> None:
        if self._started:
            self.scheduler.shutdown(wait=False)
            self._started = False

    def reload_jobs(self) -> None:
        if not self._started:
            return
        self.scheduler.remove_all_jobs()
        sched = self.cfg_mgr.config.schedule
        tz = resolve_tz(self.cfg_mgr.config.timezone)

        # 1) 每日清理过期原始聊天记录 + 过期分段缓存
        self.scheduler.add_job(
            self.run_cleanup,
            CronTrigger(hour=sched.cleanup_hour, minute=10, timezone=tz),
            id="daily_cleanup",
            replace_existing=True,
        )

        if sched.auto_profile_enabled and self.profile_service:
            weekday = sched.auto_profile_weekday if sched.auto_profile_frequency == "weekly" else "*"
            self.scheduler.add_job(
                self.run_auto_profile_refresh,
                CronTrigger(day_of_week=weekday, hour=sched.auto_profile_hour,
                            minute=sched.auto_profile_minute, timezone=tz),
                id="auto_profile_refresh", replace_existing=True, max_instances=1, coalesce=True,
            )

        # 2) 可选每日定时自动总结
        if sched.auto_summary_enabled:
            self.scheduler.add_job(
                self.run_auto_summaries,
                CronTrigger(hour=sched.auto_summary_hour, minute=sched.auto_summary_minute, timezone=tz),
                id="daily_auto_summary",
                replace_existing=True,
            )
            logger.info(
                "已开启每日定时自动总结：%02d:%02d (%s)",
                sched.auto_summary_hour,
                sched.auto_summary_minute,
                self.cfg_mgr.config.timezone,
            )

    async def run_auto_profile_refresh(self):
        if self.profile_service:
            result = await self.profile_service.run_scheduled_auto_refresh()
            logger.info("群友画像自动刷新完成 %s", result)
            return result

    def run_cleanup(self) -> int:
        days = self.cfg_mgr.config.schedule.retention_days
        deleted = self.db.cleanup_old_messages(retention_days=days)
        # 同时清理超过 3 天的分段临时缓存文件
        cutoff = time.time() - 3 * 86400
        effective_cache_dir = self.cache_dir if self.cache_dir is not None else CACHE_DIR
        if effective_cache_dir.exists():
            for f in effective_cache_dir.glob("*.txt"):
                try:
                    if f.stat().st_mtime < cutoff:
                        f.unlink()
                except Exception:
                    pass
        logger.info("定时清理完成：删除超过 %d 天的原始聊天记录 %d 条", days, deleted)
        return deleted

    async def run_auto_summaries(self) -> None:
        cfg = self.cfg_mgr.config
        for grp in cfg.whitelist_groups:
            if not (grp.enabled and grp.auto_summary):
                continue
            try:
                res = await self.service.run_summary(grp.group_id, range_mode="incremental")
                if res.get("empty"):
                    logger.info("定时总结跳过「%s」：暂无新消息", grp.name)
                else:
                    logger.info(
                        "定时总结完成「%s」：%d 条消息 -> %s",
                        grp.name,
                        res["raw_count"],
                        res["archive_path"],
                    )
            except Exception as exc:
                logger.error("定时总结「%s」失败: %s", grp.name, exc)
