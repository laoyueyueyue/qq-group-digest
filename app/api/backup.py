from __future__ import annotations

import asyncio
import io
from typing import Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.api.deps import get_container
from app.container import AppContainer

router = APIRouter(prefix="/api", tags=["backup"])


class BackupMarkDoneRequest(BaseModel):
    cleanup_after: bool = False


@router.post("/maintenance/cleanup")
async def manual_cleanup(container: AppContainer = Depends(get_container)):
    deleted = await asyncio.to_thread(container.digest_scheduler.run_cleanup)
    return {
        "ok": True,
        "deleted_messages": deleted,
        "retention_days": container.config_manager.config.schedule.retention_days,
    }


@router.get("/backup/status")
async def get_backup_status(container: AppContainer = Depends(get_container)):
    return container.backup_service.get_status()


@router.get("/backup/export")
async def export_backup_zip(
    include_raw: bool = True,
    container: AppContainer = Depends(get_container),
):
    """在工作线程中打包 Markdown 归档与原始聊天记录为 .zip，避免阻塞 WebSocket 心跳。"""
    zip_bytes, cn_filename, ascii_filename = await asyncio.to_thread(
        container.backup_service.build_backup_zip, include_raw
    )
    encoded_name = quote(cn_filename)
    headers = {
        "Content-Disposition": (
            f'attachment; filename="{ascii_filename}"; filename*=UTF-8\'\'{encoded_name}'
        )
    }
    return StreamingResponse(io.BytesIO(zip_bytes), media_type="application/zip", headers=headers)


@router.post("/backup/mark-done")
async def mark_backup_done(
    req: Optional[BackupMarkDoneRequest] = None,
    container: AppContainer = Depends(get_container),
):
    cleanup_after = bool(req and req.cleanup_after)
    return await asyncio.to_thread(container.backup_service.mark_done, cleanup_after)


@router.post("/backup/snooze")
async def snooze_backup_reminder(container: AppContainer = Depends(get_container)):
    return container.backup_service.snooze()
