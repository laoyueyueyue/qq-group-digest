from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

_VALID_CACHE_KEY = re.compile(r"^[0-9a-f]{40}$")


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

    def list_entries(self, *, limit: int = 100, expired_days: int = 3) -> Dict[str, Any]:
        """扫描分段缓存目录，返回汇总统计与按最近修改排序的条目预览。"""
        now_ts = time.time()
        cutoff = now_ts - max(1, int(expired_days)) * 86400
        if not self.cache_dir.exists():
            return {
                "cache_dir": str(self.cache_dir),
                "total_files": 0,
                "expired_files": 0,
                "expired_days": max(1, int(expired_days)),
                "total_bytes": 0,
                "total_mb": 0.0,
                "oldest_mtime": 0,
                "newest_mtime": 0,
                "items": [],
            }

        raw_files: List[tuple[Path, float, int]] = []
        total_bytes = 0
        expired_files = 0
        oldest_mtime = 0.0
        newest_mtime = 0.0

        for f in self.cache_dir.glob("*.txt"):
            try:
                st = f.stat()
            except OSError:
                continue
            mtime = float(st.st_mtime)
            size = int(st.st_size)
            total_bytes += size
            if mtime < cutoff:
                expired_files += 1
            if oldest_mtime == 0.0 or mtime < oldest_mtime:
                oldest_mtime = mtime
            if mtime > newest_mtime:
                newest_mtime = mtime
            raw_files.append((f, mtime, size))

        raw_files.sort(key=lambda item: item[1], reverse=True)
        lim = max(1, min(500, int(limit)))
        items: List[Dict[str, Any]] = []
        for f, mtime, size in raw_files[:lim]:
            preview = ""
            try:
                with f.open("r", encoding="utf-8", errors="ignore") as fp:
                    head = fp.read(280)
                preview = " ".join(head.split())[:160]
            except OSError:
                preview = ""
            age_hours = round(max(0.0, (now_ts - mtime) / 3600.0), 1)
            items.append(
                {
                    "key": f.stem,
                    "filename": f.name,
                    "size_bytes": size,
                    "mtime": int(mtime),
                    "age_hours": age_hours,
                    "expired": mtime < cutoff,
                    "preview": preview,
                }
            )

        return {
            "cache_dir": str(self.cache_dir),
            "total_files": len(raw_files),
            "expired_files": expired_files,
            "expired_days": max(1, int(expired_days)),
            "total_bytes": total_bytes,
            "total_mb": round(total_bytes / (1024 * 1024), 3),
            "oldest_mtime": int(oldest_mtime),
            "newest_mtime": int(newest_mtime),
            "items": items,
        }

    def delete_entry(self, key: str) -> bool:
        """安全删除单条缓存（仅接受合法 sha1 键名，防路径穿越）。"""
        clean_key = str(key or "").strip().lower()
        if not _VALID_CACHE_KEY.match(clean_key):
            return False
        path = self.cache_dir / f"{clean_key}.txt"
        if not path.is_file():
            return False
        try:
            path.unlink()
            return True
        except OSError:
            return False

    def clear_all(self) -> int:
        if not self.cache_dir.exists():
            return 0
        removed = 0
        for f in self.cache_dir.glob("*.txt"):
            try:
                f.unlink()
                removed += 1
            except OSError:
                pass
        return removed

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
