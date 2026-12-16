from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.api.deps import get_container
from app.container import AppContainer

router = APIRouter(prefix="/api/monitor", tags=["monitor"])


class CacheCleanupRequest(BaseModel):
    mode: str = Field(default="expired", pattern="^(expired|all)$")
    days: int = Field(default=3, ge=1, le=90)


@router.get("/overview")
async def get_monitor_overview(
    days: int = Query(default=7, ge=1, le=90),
    container: AppContainer = Depends(get_container),
):
    return container.monitor_service.get_overview(days=days)


@router.get("/logs")
async def list_monitor_logs(
    status: Optional[str] = Query(default=None),
    model: Optional[str] = Query(default=None),
    task_type: Optional[str] = Query(default=None),
    group_id: Optional[str] = Query(default=None),
    error_type: Optional[str] = Query(default=None),
    date: Optional[str] = Query(default=None),
    days: int = Query(default=30, ge=0, le=365),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    container: AppContainer = Depends(get_container),
):
    return container.monitor_service.list_call_logs(
        status=status,
        model=model,
        task_type=task_type,
        group_id=group_id,
        error_type=error_type,
        date=date,
        days=days,
        limit=limit,
        offset=offset,
    )


@router.get("/health")
async def get_system_health(
    probe_llm: bool = Query(default=False),
    container: AppContainer = Depends(get_container),
):
    return await container.monitor_service.run_health_check(probe_llm=probe_llm)


@router.post("/health/repair")
async def repair_system_archives(
    container: AppContainer = Depends(get_container),
):
    return container.monitor_service.repair_archives()


@router.get("/cache")
async def list_chunk_cache(
    limit: int = Query(default=100, ge=1, le=500),
    expired_days: int = Query(default=3, ge=1, le=90),
    container: AppContainer = Depends(get_container),
):
    return container.monitor_service.get_cache_overview(limit=limit, expired_days=expired_days)


@router.delete("/cache/{key}")
async def delete_chunk_cache_entry(
    key: str,
    container: AppContainer = Depends(get_container),
):
    deleted = container.monitor_service.delete_cache_entry(key)
    if not deleted:
        raise HTTPException(status_code=404, detail="缓存条目不存在或键名无效")
    return {"ok": True, "key": key}


@router.post("/cache/cleanup")
async def cleanup_chunk_cache(
    req: CacheCleanupRequest,
    container: AppContainer = Depends(get_container),
):
    return container.monitor_service.cleanup_cache(mode=req.mode, days=req.days)
