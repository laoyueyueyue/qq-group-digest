from __future__ import annotations

from fastapi import APIRouter, Depends

from app import __version__
from app.api.deps import get_container
from app.config import SUMMARY_STYLE_PRESETS
from app.container import AppContainer
from app.service import RANGE_MODE_OPTIONS
from app.tz import TIMEZONE_PRESETS

router = APIRouter(prefix="/api", tags=["meta"])


@router.get("/meta")
async def get_app_metadata(container: AppContainer = Depends(get_container)):
    """单一元数据真相源：统一向前端下发风格预设、时区预设、总结范围模式与保留策略。"""
    cfg = container.config_manager.config
    return {
        "app_version": __version__,
        "style_presets": [
            {"key": key, "label": val["label"]} for key, val in SUMMARY_STYLE_PRESETS.items()
        ],
        "timezone_presets": TIMEZONE_PRESETS,
        "range_modes": RANGE_MODE_OPTIONS,
        "retention_days": cfg.schedule.retention_days,
        "timezone": cfg.timezone,
        "llm_model": cfg.llm.model,
        "llm_map_model": cfg.llm.map_model,
    }
