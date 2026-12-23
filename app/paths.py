from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.config import (
    ARCHIVES_DIR,
    AVATARS_DIR,
    BASE_DIR,
    CACHE_DIR,
    CONFIG_PATH,
    DATA_DIR,
    DB_PATH,
    MEDIA_DIR,
    MODELS_DIR,
)


@dataclass(frozen=True)
class AppPaths:
    """集中管理所有读写路径，支持默认生产目录与测试/多实例完全隔离目录。"""

    base_dir: Path
    data_dir: Path
    archives_dir: Path
    cache_dir: Path
    avatars_dir: Path
    media_dir: Path
    models_dir: Path
    config_path: Path
    db_path: Path
    static_dir: Path

    @classmethod
    def default(cls) -> "AppPaths":
        return cls(
            base_dir=BASE_DIR,
            data_dir=DATA_DIR,
            archives_dir=ARCHIVES_DIR,
            cache_dir=CACHE_DIR,
            avatars_dir=AVATARS_DIR,
            media_dir=MEDIA_DIR,
            models_dir=MODELS_DIR,
            config_path=CONFIG_PATH,
            db_path=DB_PATH,
            static_dir=BASE_DIR / "static",
        )

    @classmethod
    def from_root(cls, root_dir: Path, static_dir: Path | None = None) -> "AppPaths":
        root = Path(root_dir).resolve()
        data = root / "data"
        return cls(
            base_dir=root,
            data_dir=data,
            archives_dir=root / "archives",
            cache_dir=data / "chunk_cache",
            avatars_dir=data / "avatars",
            media_dir=data / "media",
            models_dir=data / "models",
            config_path=data / "config.json",
            db_path=data / "qq_digest.db",
            static_dir=static_dir if static_dir is not None else (BASE_DIR / "static"),
        )

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.archives_dir.mkdir(parents=True, exist_ok=True)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.avatars_dir.mkdir(parents=True, exist_ok=True)
        self.media_dir.mkdir(parents=True, exist_ok=True)
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self.static_dir.mkdir(parents=True, exist_ok=True)
