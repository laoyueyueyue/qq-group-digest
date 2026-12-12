from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel

from app.api.deps import get_container
from app.container import AppContainer

router = APIRouter(prefix="/api/onebot", tags=["onebot"])


class PullHistoryRequest(BaseModel):
    group_id: str
    count: Optional[int] = None
    max_count: Optional[int] = None
    anchor_message_id: Optional[str] = None
    target_start_ts: Optional[int] = None
    target_end_ts: Optional[int] = None
    stop_on_overlap: bool = True
    async_mode: bool = True


@router.post("/pull-history")
async def pull_offline_history(
    req: PullHistoryRequest,
    background_tasks: BackgroundTasks,
    container: AppContainer = Depends(get_container),
):
    hub = container.onebot_hub
    if not req.async_mode:
        return await hub.pull_group_history(
            req.group_id,
            count=req.count,
            max_count=req.max_count,
            anchor_message_id=req.anchor_message_id,
            target_start_ts=req.target_start_ts,
            target_end_ts=req.target_end_ts,
            stop_on_overlap=req.stop_on_overlap,
        )

    if not hub.is_connected:
        return {"ok": False, "message": "OneBot 尚未连接，无法补抓离线消息"}

    running = container.task_manager.find_running("pull", req.group_id)
    if running:
        return {"ok": True, "task_id": running["task_id"], "already_running": True}

    grp = container.config_manager.config.get_group(req.group_id)
    group_name = grp.name if grp else f"群{req.group_id}"
    mode = "gap" if (req.anchor_message_id or req.target_start_ts) else "catchup"
    task_id = hub.create_pull_task(req.group_id, group_name, mode=mode)

    async def _runner():
        await hub.pull_group_history(
            req.group_id,
            count=req.count,
            max_count=req.max_count,
            anchor_message_id=req.anchor_message_id,
            target_start_ts=req.target_start_ts,
            target_end_ts=req.target_end_ts,
            stop_on_overlap=req.stop_on_overlap,
            task_id=task_id,
        )

    background_tasks.add_task(_runner)
    return {"ok": True, "task_id": task_id, "already_running": False}


@router.post("/pull-all")
async def pull_all_offline_history(
    background_tasks: BackgroundTasks,
    container: AppContainer = Depends(get_container),
):
    hub = container.onebot_hub
    if not hub.is_connected:
        return {"ok": False, "message": "OneBot 尚未连接，无法补抓离线消息"}

    running = container.task_manager.find_running("pull", "all")
    if running:
        return {"ok": True, "task_id": running["task_id"], "already_running": True}

    task_id = hub.create_pull_task("all", "全部监听群", mode="all")

    async def _runner():
        await hub.pull_all_whitelisted_history(task_id=task_id)

    background_tasks.add_task(_runner)
    return {"ok": True, "task_id": task_id, "already_running": False}


@router.get("/pull-tasks/{task_id}")
async def get_pull_task_status(task_id: str, container: AppContainer = Depends(get_container)):
    task = container.onebot_hub.get_pull_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="补抓任务不存在")
    return task


@router.post("/pull-tasks/{task_id}/cancel")
async def cancel_pull_task(task_id: str, container: AppContainer = Depends(get_container)):
    ok = container.onebot_hub.cancel_pull_task(task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="补抓任务不存在")
    return {"ok": True}
