"""本机历史图片的批量文字识别。"""
from __future__ import annotations

import logging
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import get_container
from app.container import AppContainer
from app.services.ocr_batch_service import BatchError, STORAGE_ERROR

router = APIRouter(prefix="/api/ocr/batch", tags=["media"])
logger = logging.getLogger("qq_digest.ocr_batch")


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    group_id: str | None = Field(default=None, min_length=1, max_length=256)
    hours: Literal[0, 24, 72, 168, 720] = 168
    mode: Literal["missing", "failed", "all"] = "missing"
    start_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")


async def checked_batch(operation):
    try:
        return await operation
    except BatchError as exc:
        raise HTTPException(exc.code, str(exc)) from None
    except (sqlite3.Error, OSError, ValueError):
        logger.exception("历史图片识字存储不可用")
        raise HTTPException(503, STORAGE_ERROR) from None


@router.post("/preview")
async def preview(req: BatchRequest, container: AppContainer = Depends(get_container)):
    return await checked_batch(container.ocr_batch.preview(req.model_dump()))


@router.get("")
async def latest(container: AppContainer = Depends(get_container)):
    return {"job": container.ocr_batch.current()}


@router.post("")
async def start(req: BatchRequest, container: AppContainer = Depends(get_container)):
    job = await checked_batch(container.ocr_batch.start(req.model_dump()))
    return {"job": job}


@router.post("/{task_id}/{action}")
async def control(task_id: str, action: Literal["pause", "resume", "cancel"],
                  container: AppContainer = Depends(get_container)):
    return {"job": await checked_batch(container.ocr_batch.control(task_id, action))}
