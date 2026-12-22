from __future__ import annotations

from datetime import date
from typing import List, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.api.deps import get_container
from app.container import AppContainer
from app.services.member_reports import generate_report, list_reports, report_directory

router = APIRouter(prefix="/api", tags=["groups"])


class ImportTextRequest(BaseModel):
    group_id: str
    group_name: str = ""
    raw_text: str
    default_date: Optional[str] = None


class AllowedSendersUpdateRequest(BaseModel):
    allowed_senders: List[str] = []
    blocked_senders: Optional[List[str]] = None


class FeaturedSendersUpdateRequest(BaseModel):
    featured_senders: List[str]


class MemberReportRequest(BaseModel):
    sender: str
    start_date: date
    end_date: date
    discussion: bool = True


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
    """同时保存白名单和黑名单。旧客户端省略黑名单时保留原设置。"""
    res = container.group_service.update_allowed_senders(group_id, req.allowed_senders, req.blocked_senders)
    if res is None:
        raise HTTPException(status_code=404, detail="未在白名单群聊中找到该群")
    return res


@router.put("/groups/{group_id}/featured-senders")
async def update_group_featured_senders(
    group_id: str,
    req: FeaturedSendersUpdateRequest,
    container: AppContainer = Depends(get_container),
):
    res = container.group_service.update_featured_senders(group_id, req.featured_senders)
    if res is None:
        raise HTTPException(status_code=404, detail="未在白名单群聊中找到该群")
    return res


@router.get("/groups/{group_id}/featured-history")
async def get_featured_history(
    group_id: str,
    sender: str,
    summary_id: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    keyword: str = "",
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    container: AppContainer = Depends(get_container),
):
    try:
        res = container.group_service.featured_history(
            group_id, sender, summary_id=summary_id, start_date=start_date, end_date=end_date,
            keyword=keyword, limit=limit, offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="请检查日期格式及起止顺序") from exc
    if res is None:
        raise HTTPException(status_code=404, detail="该群中找不到对应的精选群友或日报")
    return res


@router.get("/groups/{group_id}/member-history")
async def get_member_history(
    group_id: str,
    sender: str,
    summary_id: Optional[int] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    keyword: str = "",
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    container: AppContainer = Depends(get_container),
):
    """查询本群任意未屏蔽群友的历史发言（0 Token 本地只读，供悬浮画像卡直达复用）。"""
    try:
        res = container.group_service.member_history(
            group_id, sender, summary_id=summary_id, start_date=start_date, end_date=end_date,
            keyword=keyword, limit=limit, offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="请检查日期格式及起止顺序") from exc
    if res is None:
        raise HTTPException(status_code=404, detail="该群未启用或找不到对应日报")
    return res


def _require_featured(container, group_id: str, sender: str):
    group = container.config_manager.config.get_group(group_id)
    if not group or group.group_id != group_id or sender not in group.featured_senders:
        raise HTTPException(status_code=404, detail="请先将该成员添加为本群的精选群友")
    return group


@router.post("/groups/{group_id}/member-reports")
async def start_member_report(
    group_id: str, req: MemberReportRequest, background_tasks: BackgroundTasks,
    container: AppContainer = Depends(get_container),
):
    group = _require_featured(container, group_id, req.sender)
    if req.sender in group.blocked_senders:
        raise HTTPException(status_code=400, detail="该成员已在本群黑名单中，请先解除屏蔽")
    if req.start_date > req.end_date:
        raise HTTPException(status_code=400, detail="结束日期不能早于开始日期")
    fields = req.model_dump(mode="json")
    tasks = container.task_manager
    running = tasks.find_running("member_report", group_id)
    if running:
        if all(running[k] == v for k, v in fields.items()):
            return {"task_id": running["task_id"]}
        raise HTTPException(status_code=409, detail="本群正在生成另一份个人报告，请等完成后再试")
    task_id = tasks.create_task(kind="member_report", group_id=group_id, group_name=group.name,
                                initial_fields=fields)
    background_tasks.add_task(generate_report, container, task_id)
    return {"task_id": task_id}


@router.get("/groups/{group_id}/member-reports")
def member_report_list(group_id: str, sender: str, container: AppContainer = Depends(get_container)):
    _require_featured(container, group_id, sender)
    items = list_reports(report_directory(container, group_id, sender))
    running = container.task_manager.find_running("member_report", group_id)
    return {"items": items, "running": running if running and running["sender"] == sender else None}


@router.get("/groups/{group_id}/member-reports/{report_id}")
def member_report_detail(
    group_id: str, sender: str, report_id: UUID, download: bool = False,
    container: AppContainer = Depends(get_container),
):
    _require_featured(container, group_id, sender)
    path = report_directory(container, group_id, sender) / f"{report_id.hex}.md"
    if not path.is_file() or path.is_symlink():
        raise HTTPException(status_code=404, detail="未找到这份个人报告")
    if download:
        return FileResponse(path, media_type="text/markdown", filename=f"深度报告-{report_id.hex[:8]}.md")
    text = path.read_text(encoding="utf-8")
    return {"content": text.partition("\n---\n")[2].strip()}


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
