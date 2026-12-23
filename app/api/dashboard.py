from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import get_container
from app.container import AppContainer

router = APIRouter(prefix="/api", tags=["dashboard"])


@router.get("/dashboard")
async def get_dashboard(container: AppContainer = Depends(get_container)):
    cfg = container.config_manager.config
    return {
        "onebot": container.onebot_hub.get_status(),
        "tokens": container.db.get_token_stats(tz_name=cfg.timezone),
        "groups": container.group_service.list_dashboard_groups(),
        "recent_archives": container.group_service.list_recent_archive_cards(limit=4),
        "archives_dir": str(container.paths.archives_dir),
        "retention_days": cfg.schedule.retention_days,
        "timezone": cfg.timezone,
        "llm_model": cfg.llm.model,
        "llm_map_model": cfg.llm.map_model,
        "llm_base_url": cfg.llm.base_url,
        "backup": container.backup_service.get_status(),
        "media_queue": container.media_service.get_queue_status(),
    }
