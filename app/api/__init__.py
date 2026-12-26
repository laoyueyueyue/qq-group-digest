from __future__ import annotations

from fastapi import FastAPI

from app.api import (
    archives,
    backup,
    dashboard,
    groups,
    knowledge,
    media,
    meta,
    monitor,
    ocr_batch,
    onebot,
    pages,
    profiles,
    qa,
    search,
    settings,
    summaries,
    syntheses,
)


def register_routers(app: FastAPI) -> None:
    """按领域挂载所有 HTTP / WebSocket 路由。"""
    app.include_router(pages.router)
    app.include_router(meta.router)
    app.include_router(dashboard.router)
    app.include_router(settings.router)
    app.include_router(summaries.router)
    app.include_router(syntheses.router)
    app.include_router(profiles.router)
    app.include_router(archives.router)
    app.include_router(groups.router)
    app.include_router(knowledge.router)
    app.include_router(onebot.router)
    app.include_router(backup.router)
    app.include_router(media.router)
    app.include_router(ocr_batch.router)
    app.include_router(search.router)
    app.include_router(qa.router)
    app.include_router(monitor.router)
