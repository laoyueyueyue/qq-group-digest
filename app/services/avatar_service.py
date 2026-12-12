from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Optional, Tuple

import httpx

logger = logging.getLogger("qq_digest.avatar")

VALID_QQ_RE = re.compile(r"^\d{5,13}$")
AVATAR_CACHE_TTL_SEC = 14 * 86400


class AvatarService:
    """群友 QQ 头像本地缓存代理（走公开接口，不经协议端，0 风控）。"""

    def __init__(self, avatars_dir: Path, ttl_seconds: int = AVATAR_CACHE_TTL_SEC):
        self.avatars_dir = avatars_dir
        self.ttl_seconds = ttl_seconds

    @staticmethod
    def is_valid_qq(qq: str) -> bool:
        return bool(VALID_QQ_RE.match(qq))

    async def get_avatar_file(self, qq: str) -> Optional[Tuple[Path, str]]:
        """返回 (本地缓存路径, media_type)；若获取失败且无旧缓存则返回 None。"""
        self.avatars_dir.mkdir(parents=True, exist_ok=True)
        cache_file = self.avatars_dir / f"{qq}.jpg"

        if cache_file.exists():
            age = time.time() - cache_file.stat().st_mtime
            if age < self.ttl_seconds and cache_file.stat().st_size > 200:
                return cache_file, "image/jpeg"

        url = f"https://q1.qlogo.cn/g?b=qq&nk={qq}&s=100"
        try:
            async with httpx.AsyncClient(timeout=6.0, follow_redirects=True, trust_env=False) as client:
                resp = await client.get(url)
            ctype = resp.headers.get("content-type", "")
            if resp.status_code == 200 and ctype.startswith("image/") and len(resp.content) > 200:
                cache_file.write_bytes(resp.content)
                return cache_file, ctype.split(";")[0]
        except Exception as exc:
            logger.debug("拉取 QQ 头像 %s 失败: %s", qq, exc)

        if cache_file.exists() and cache_file.stat().st_size > 200:
            return cache_file, "image/jpeg"
        return None
