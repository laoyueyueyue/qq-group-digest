from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.api import register_routers
from app.container import AppContainer
from app.paths import AppPaths

logger = logging.getLogger("qq_digest.factory")


def create_app(
    *,
    paths: Optional[AppPaths] = None,
    root_dir: Optional[Path] = None,
    container: Optional[AppContainer] = None,
) -> FastAPI:
    """
    FastAPI 应用工厂：
    - 生产入口使用默认 AppPaths.default()
    - 测试或独立实例传入 root_dir=tmp_path，实现配置、SQLite、归档、缓存与头像 100% 物理隔离
    """
    if container is None:
        if paths is not None:
            container = AppContainer(paths=paths)
        elif root_dir is not None:
            container = AppContainer.from_root(root_dir)
        else:
            container = AppContainer()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        container.backup_service.init_backup_anchor_if_needed()
        await container.asr_service.start()
        await container.ocr_service.restore_pending()
        await container.ocr_batch.restore()
        await container.media_service.start()
        container.digest_scheduler.start()
        await container.onebot_hub.start_background_if_needed()
        cfg = container.config_manager.config
        logger.info("QQ 群聊智能总结助手已启动 -> http://%s:%d", cfg.host, cfg.port)
        try:
            yield
        finally:
            container.digest_scheduler.shutdown()
            await container.onebot_hub.stop_forward_client()
            await container.media_service.stop()
            await container.ocr_batch.stop()
            await container.ocr_service.stop()
            await container.asr_service.stop()
            container.db.close()

    app = FastAPI(title="QQ 群聊智能总结助手", version=__version__, lifespan=lifespan)
    app.state.container = container

    container.paths.static_dir.mkdir(parents=True, exist_ok=True)
    app.mount("/static", StaticFiles(directory=str(container.paths.static_dir)), name="static")
    register_routers(app)
    return app
