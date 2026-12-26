from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel

from app.api.deps import get_container
from app.api.ocr_batch import checked_batch
from app.container import AppContainer

router = APIRouter(prefix="/api", tags=["summaries"])


class SummarizeRequest(BaseModel):
    group_id: str
    range_mode: str = "incremental"
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    async_mode: bool = True


class QARequest(BaseModel):
    group_id: str
    question: str


@router.post("/summarize/check")
async def check_summarize_overlap(
    req: SummarizeRequest,
    container: AppContainer = Depends(get_container),
):
    try:
        return container.digest_service.check_summary_overlap(
            group_id=req.group_id,
            range_mode=req.range_mode,
            start_date=req.start_date,
            end_date=req.end_date,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"日期格式错误（请使用 YYYY-MM-DD）：{exc}")


@router.post("/summarize")
async def trigger_summarize(
    req: SummarizeRequest,
    background_tasks: BackgroundTasks,
    container: AppContainer = Depends(get_container),
):
    grp = container.config_manager.config.get_group(req.group_id)
    group_name = grp.name if grp else f"群{req.group_id}"

    if not req.async_mode:
        try:
            return await container.digest_service.run_summary(
                group_id=req.group_id,
                range_mode=req.range_mode,
                start_date=req.start_date,
                end_date=req.end_date,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    # 防重复触发：同群已有总结任务正在运行时直接复用其 task_id，避免重复烧 Token
    running = container.task_manager.find_running("summary", req.group_id)
    if running:
        return {"ok": True, "task_id": running["task_id"], "already_running": True}

    task_id = container.digest_service.create_task(req.group_id, group_name, req.range_mode)

    async def _runner():
        try:
            await container.digest_service.run_summary(
                group_id=req.group_id,
                range_mode=req.range_mode,
                start_date=req.start_date,
                end_date=req.end_date,
                task_id=task_id,
            )
        except Exception:
            pass

    background_tasks.add_task(_runner)
    return {"ok": True, "task_id": task_id, "already_running": False}


@router.get("/tasks/{task_id}")
async def get_task_status(task_id: str, container: AppContainer = Depends(get_container)):
    task = container.task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str, container: AppContainer = Depends(get_container)):
    task = container.task_manager.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.get("kind") == "pull":
        ok = container.onebot_hub.cancel_pull_task(task_id)
    elif task.get("kind") == "media_backfill":
        ok = container.media_backfill_service.cancel_backfill_task(task_id)
    elif task.get("kind") == "ocr_batch":
        await checked_batch(container.ocr_batch.control(task_id, "cancel"))
        ok = True
    elif task.get("kind") == "synthesis":
        ok = container.task_manager.request_cancel(task_id, "已请求停止知识整合，正在安全中断...")
    elif task.get("kind") in ("member_profile", "member_profile_cross", "member_profile_refresh"):
        ok = container.task_manager.request_cancel(task_id, "已请求停止群友画像生成，已完成成员的结果将保留...")
    else:
        ok = container.digest_service.cancel_task(task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"ok": True}


@router.post("/qa")
async def ask_group_question(req: QARequest, container: AppContainer = Depends(get_container)):
    if not req.question.strip():
        raise HTTPException(status_code=400, detail="问题不能为空")
    try:
        return await container.digest_service.run_qa(req.group_id, req.question.strip())
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"问答失败：{exc}")
