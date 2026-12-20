from __future__ import annotations

import asyncio
import logging
import re
import time
import weakref
from pathlib import Path
from typing import Dict, Optional, Tuple

import httpx

logger = logging.getLogger("qq_digest.avatar")

VALID_QQ_RE = re.compile(r"^\d{5,13}$")
AVATAR_CACHE_TTL_SEC = 14 * 86400
AVATAR_FAIL_TTL_SEC = 300
AVATAR_MAX_CONCURRENCY = 4


class AvatarService:
    """群友 QQ 头像本地缓存代理（走公开接口，不经协议端，0 风控）。"""

    def __init__(self, avatars_dir: Path, ttl_seconds: int = AVATAR_CACHE_TTL_SEC):
        self.avatars_dir = avatars_dir
        self.ttl_seconds = ttl_seconds
        self._failed_until: Dict[str, float] = {}
        self._loop_semaphores: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = (
            weakref.WeakKeyDictionary()
        )
        self._inflight: Dict[Tuple[int, str], asyncio.Task[Optional[Tuple[Path, str]]]] = {}

    @staticmethod
    def is_valid_qq(qq: str) -> bool:
        return bool(VALID_QQ_RE.match(qq))

    def _get_semaphore(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        sem = self._loop_semaphores.get(loop)
        if sem is None:
            sem = asyncio.Semaphore(AVATAR_MAX_CONCURRENCY)
            self._loop_semaphores[loop] = sem
        return sem

    async def _fetch_remote(self, qq: str, cache_file: Path) -> Optional[Tuple[Path, str]]:
        url = f"https://q1.qlogo.cn/g?b=qq&nk={qq}&s=100"
        sem = self._get_semaphore()
        timeout = httpx.Timeout(connect=2.0, read=3.0, write=2.0, pool=2.0)
        try:
            async with sem:
                async with httpx.AsyncClient(timeout=timeout, follow_redirects=True, trust_env=False) as client:
                    resp = await client.get(url)
            ctype = resp.headers.get("content-type", "")
            if resp.status_code == 200 and ctype.startswith("image/") and len(resp.content) > 200:
                cache_file.write_bytes(resp.content)
                self._failed_until.pop(qq, None)
                return cache_file, ctype.split(";")[0]
        except Exception as exc:
            logger.debug("拉取 QQ 头像 %s 失败: %s", qq, exc)

        self._failed_until[qq] = time.monotonic() + AVATAR_FAIL_TTL_SEC
        if cache_file.exists() and cache_file.stat().st_size > 200:
            return cache_file, "image/jpeg"
        return None

    async def get_avatar_file(self, qq: str) -> Optional[Tuple[Path, str]]:
        """返回 (本地缓存路径, media_type)；若获取失败且无旧缓存则返回 None。"""
        self.avatars_dir.mkdir(parents=True, exist_ok=True)
        cache_file = self.avatars_dir / f"{qq}.jpg"

        if cache_file.exists():
            stat = cache_file.stat()
            age = time.time() - stat.st_mtime
            if age < self.ttl_seconds and stat.st_size > 200:
                return cache_file, "image/jpeg"

        # 失败负缓存：短时间内避免重复阻塞回源
        if time.monotonic() < self._failed_until.get(qq, 0.0):
            if cache_file.exists() and cache_file.stat().st_size > 200:
                return cache_file, "image/jpeg"
            return None

        loop_key = (id(asyncio.get_running_loop()), qq)
        task = self._inflight.get(loop_key)
        if task is None or task.done():
            task = asyncio.create_task(self._fetch_remote(qq, cache_file))
            self._inflight[loop_key] = task
        try:
            return await asyncio.shield(task)
        finally:
            if task.done() and self._inflight.get(loop_key) is task:
                self._inflight.pop(loop_key, None)
