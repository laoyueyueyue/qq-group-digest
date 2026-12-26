from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ValidationError

from app.api.deps import get_container
from app.config import (
    DEFAULT_MAP_PROMPT,
    DEFAULT_SUMMARY_PROMPT,
    SUMMARY_STYLE_PRESETS,
    AppConfig,
)
from app.container import AppContainer

router = APIRouter(prefix="/api", tags=["settings"])


class LLMProbeRequest(BaseModel):
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model: Optional[str] = None


class ConfigPatchRequest(BaseModel):
    timezone: Optional[str] = None
    llm: Optional[Dict[str, Any]] = None
    onebot: Optional[Dict[str, Any]] = None
    schedule: Optional[Dict[str, Any]] = None
    asr: Optional[Dict[str, Any]] = None
    ocr: Optional[Dict[str, Any]] = None
    whitelist_groups: Optional[List[Dict[str, Any]]] = None
    summary_prompt: Optional[str] = None
    map_prompt: Optional[str] = None


@router.get("/config")
async def get_config(container: AppContainer = Depends(get_container)):
    return container.config_manager.config.model_dump()


@router.get("/config/default-prompt")
async def get_default_prompt():
    return {
        "summary_prompt": DEFAULT_SUMMARY_PROMPT,
        "map_prompt": DEFAULT_MAP_PROMPT,
        "style_presets": [
            {"key": k, "label": v["label"]} for k, v in SUMMARY_STYLE_PRESETS.items()
        ],
    }


@router.put("/config")
async def update_config(new_cfg: AppConfig, container: AppContainer = Depends(get_container)):
    old_ob = container.config_manager.config.onebot
    old_sig = (old_ob.mode, old_ob.forward_ws_url, old_ob.access_token)
    saved = container.config_manager.save(new_cfg)
    container.digest_scheduler.reload_jobs()
    new_sig = (saved.onebot.mode, saved.onebot.forward_ws_url, saved.onebot.access_token)
    if new_sig != old_sig:
        await container.onebot_hub.start_background_if_needed()
    return {"ok": True, "config": saved.model_dump()}


@router.patch("/config")
async def patch_config(patch_req: ConfigPatchRequest, container: AppContainer = Depends(get_container)):
    """按区块局部更新系统配置，保护未被本次表单修改的运行时字段（如 last_backup_ts 等）。"""
    old_ob = container.config_manager.config.onebot
    old_sig = (old_ob.mode, old_ob.forward_ws_url, old_ob.access_token)
    patch_data = patch_req.model_dump(exclude_none=True)
    try:
        saved = container.config_manager.update_partial(patch_data)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors())
    container.digest_scheduler.reload_jobs()
    new_sig = (saved.onebot.mode, saved.onebot.forward_ws_url, saved.onebot.access_token)
    if new_sig != old_sig:
        await container.onebot_hub.start_background_if_needed()
    return {"ok": True, "config": saved.model_dump()}


@router.post("/llm/models")
async def probe_llm_models(
    req: Optional[LLMProbeRequest] = None,
    container: AppContainer = Depends(get_container),
):
    cfg = container.config_manager.config.llm.model_copy()
    if req:
        if req.base_url:
            cfg.base_url = req.base_url
        if req.api_key is not None:
            cfg.api_key = req.api_key
    try:
        models = await container.llm_client.list_models(cfg)
        return {"ok": True, "models": models, "base_url": cfg.base_url}
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"拉取模型列表失败，请确认 Magpie 已启动且地址正确 ({cfg.base_url})：{exc}",
        )


@router.post("/llm/test")
async def test_llm_connection(
    req: Optional[LLMProbeRequest] = None,
    container: AppContainer = Depends(get_container),
):
    cfg = container.config_manager.config.llm.model_copy()
    if req:
        if req.base_url:
            cfg.base_url = req.base_url
        if req.api_key is not None:
            cfg.api_key = req.api_key
        if req.model:
            cfg.model = req.model
    try:
        return await container.llm_client.test_connection(cfg)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"模型连接测试失败：{exc}")
