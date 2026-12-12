from __future__ import annotations

import hashlib
import time
from pathlib import Path
from typing import Optional


class ChunkCache:
    """Map-Reduce 分段提炼结果的本地磁盘断点缓存（防长任务中途失败重复消耗额度）。"""

    def __init__(self, cache_dir: Path):
        self.cache_dir = Path(cache_dir)

    @staticmethod
    def build_key(
        *,
        model: str,
        map_prompt: str,
        summary_style: str,
        whitelist_active: bool,
        custom_focus: str,
        chunk: str,
    ) -> str:
        raw = f"{model}|{map_prompt}|{summary_style}|{int(whitelist_active)}|{custom_focus}|{chunk}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()

    def get(self, key: str) -> Optional[str]:
        path = self.cache_dir / f"{key}.txt"
        if path.exists():
            return path.read_text(encoding="utf-8")
        return None

    def set(self, key: str, content: str) -> Path:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        path = self.cache_dir / f"{key}.txt"
        path.write_text(content, encoding="utf-8")
        return path

    def cleanup_older_than(self, days: int = 3) -> int:
        if not self.cache_dir.exists():
            return 0
        cutoff = time.time() - max(1, int(days)) * 86400
        removed = 0
        for f in self.cache_dir.glob("*.txt"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
                    removed += 1
            except Exception:
                pass
        return removed
