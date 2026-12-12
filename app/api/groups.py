from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from app.api.deps import get_container
from app.container import AppContainer

router = APIRouter(prefix="/api", tags=["groups"])


class ImportTextRequest(BaseModel):
    group_id: str
    group_name: str = ""
    raw_text: str
    default_date: Optional[str] = None


class AllowedSendersUpdateRequest(BaseModel):
    allowed_senders: List[str] = []


class GroupReorderRequest(BaseModel):
    group_ids: List[str] = []


@router.put("/groups/reorder")
async def reorder_whitelist_groups(
    req: GroupReorderRequest,
    container: AppContainer = Depends(get_container),
):
    """保存控制台群卡片自定义拖动排序。"""
    order = container.group_service.reorder_groups(req.group_ids)
    return {"ok": True, "order": order}


@router.get("/groups/{group_id}/messages")
async def preview_group_messages(
    group_id: str,
    limit: int = 200,
    include_all: bool = False,
    container: AppContainer = Depends(get_container),
):
    return container.group_service.preview_messages(group_id, limit=limit, include_all=include_all)


@router.get("/groups/{group_id}/members")
async def list_group_members(
    group_id: str,
    limit: int = 300,
    container: AppContainer = Depends(get_container),
):
    """列出该群历史发过言的所有成员（若已同步 QQ 完整群成员名册则自动合并），供配置成员白名单时勾选。"""
    return container.group_service.list_members(group_id, limit=limit)


@router.post("/groups/{group_id}/members/sync")
async def sync_group_members(
    group_id: str,
    no_cache: bool = False,
    container: AppContainer = Depends(get_container),
):
    """按需通过 OneBot 只读接口同步 QQ 完整群成员名册（用于搜索未发过言的群友）。"""
    res = await container.group_service.sync_members_from_onebot(
        group_id,
        container.onebot_hub,
        no_cache=no_cache,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("error") or "同步 QQ 群成员失败")
    return res


@router.put("/groups/{group_id}/allowed-senders")
async def update_group_allowed_senders(
    group_id: str,
    req: AllowedSendersUpdateRequest,
    container: AppContainer = Depends(get_container),
):
    """快捷更新单个群聊的成员白名单并立即生效。"""
    res = container.group_service.update_allowed_senders(group_id, req.allowed_senders)
    if res is None:
        raise HTTPException(status_code=404, detail="未在白名单群聊中找到该群")
    return res


@router.post("/import/text")
async def import_chat_text(
    req: ImportTextRequest,
    container: AppContainer = Depends(get_container),
):
    if not req.raw_text.strip():
        raise HTTPException(status_code=400, detail="导入文本不能为空")
    return container.digest_service.import_chat_text(
        group_id=req.group_id,
        group_name=req.group_name,
        raw_text=req.raw_text,
        default_date=req.default_date,
    )


@router.post("/import/file")
async def import_chat_file(
    group_id: str = Form(...),
    group_name: str = Form(""),
    default_date: Optional[str] = Form(None),
    file: UploadFile = File(...),
    container: AppContainer = Depends(get_container),
):
    raw_bytes = await file.read()
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise HTTPException(status_code=400, detail="无法识别文件编码，请另存为 UTF-8 或 GBK 格式的 TXT 文件")
    return container.digest_service.import_chat_text(
        group_id=group_id,
        group_name=group_name,
        raw_text=text,
        default_date=default_date or None,
    )


@router.post("/demo/seed")
async def seed_demo_data(container: AppContainer = Depends(get_container)):
    return container.group_service.seed_demo_data()
