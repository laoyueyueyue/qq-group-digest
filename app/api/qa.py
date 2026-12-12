from __future__ import annotations

import json
from typing import List, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from app.api.deps import get_container
from app.container import AppContainer

router = APIRouter(prefix="/api/qa", tags=["qa"])


class CreateQASessionRequest(BaseModel):
    title: str = ""
    source_type: str = "group_qa"  # summary_quote | group_qa | cross_group_qa
    category: str = ""
    tags: List[str] = []
    summary_id: Optional[int] = None
    group_ids: List[str] = []
    quoted_text: str = ""
    quote_section: str = ""
    context_mode: Optional[str] = None
    default_model: str = ""
    pinned: bool = False


class UpdateQASessionRequest(BaseModel):
    title: Optional[str] = None
    category: Optional[str] = None
    tags: Optional[List[str]] = None
    pinned: Optional[bool] = None
    default_model: Optional[str] = None
    context_mode: Optional[str] = None


class AskSessionTurnRequest(BaseModel):
    question: str
    model: Optional[str] = None
    quoted_text: str = ""
    context_mode: Optional[str] = None
    group_ids: Optional[List[str]] = None


@router.get("/sessions")
async def list_qa_sessions(
    summary_id: Optional[int] = None,
    group_id: Optional[str] = None,
    source_type: Optional[str] = None,
    category: Optional[str] = None,
    tag: Optional[str] = None,
    model: Optional[str] = None,
    pinned_only: bool = False,
    keyword: Optional[str] = None,
    limit: int = 100,
    container: AppContainer = Depends(get_container),
):
    return container.qa_service.list_sessions(
        summary_id=summary_id,
        group_id=group_id or None,
        source_type=source_type or None,
        category=category or None,
        tag=tag or None,
        model=model or None,
        pinned_only=pinned_only,
        keyword=keyword or None,
        limit=min(300, max(1, limit)),
    )


@router.post("/sessions")
async def create_qa_session(
    req: CreateQASessionRequest,
    container: AppContainer = Depends(get_container),
):
    return container.qa_service.create_session(
        title=req.title,
        source_type=req.source_type,
        category=req.category,
        tags=req.tags,
        summary_id=req.summary_id,
        group_ids=req.group_ids,
        quoted_text=req.quoted_text,
        quote_section=req.quote_section,
        context_mode=req.context_mode,
        default_model=req.default_model,
        pinned=req.pinned,
    )


@router.get("/sessions/{session_id}")
async def get_qa_session_detail(
    session_id: int,
    container: AppContainer = Depends(get_container),
):
    sess = container.qa_service.get_session(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="问答会话不存在")
    return sess


@router.patch("/sessions/{session_id}")
async def update_qa_session(
    session_id: int,
    req: UpdateQASessionRequest,
    container: AppContainer = Depends(get_container),
):
    updated = container.qa_service.update_session(
        session_id, **req.model_dump(exclude_none=True)
    )
    if not updated:
        raise HTTPException(status_code=404, detail="问答会话不存在")
    return updated


@router.delete("/sessions/{session_id}")
async def delete_qa_session(
    session_id: int,
    container: AppContainer = Depends(get_container),
):
    if not container.qa_service.delete_session(session_id):
        raise HTTPException(status_code=404, detail="问答会话不存在")
    return {"ok": True}


@router.get("/sessions/{session_id}/export")
async def export_qa_session_markdown(
    session_id: int,
    container: AppContainer = Depends(get_container),
):
    exported = container.qa_service.export_session_markdown(session_id)
    if not exported:
        raise HTTPException(status_code=404, detail="问答会话不存在")
    md_text, filename = exported
    encoded = quote(filename)
    headers = {
        "Content-Disposition": f'attachment; filename="qa_{session_id}.md"; filename*=UTF-8\'\'{encoded}'
    }
    return Response(content=md_text.encode("utf-8"), media_type="text/markdown; charset=utf-8", headers=headers)


@router.post("/sessions/{session_id}/ask")
async def ask_qa_session_stream(
    session_id: int,
    req: AskSessionTurnRequest,
    container: AppContainer = Depends(get_container),
):
    """SSE 实时流式多轮追问端点：逐字推送思考过程（reasoning）与正文（content），结束后自动入库。"""
    if not req.question.strip():
        raise HTTPException(status_code=400, detail="问题不能为空")
    if not container.db.qa.get_session(session_id, include_messages=False):
        raise HTTPException(status_code=404, detail="问答会话不存在")

    async def event_stream():
        async for payload in container.qa_service.stream_turn(
            session_id=session_id,
            question=req.question.strip(),
            model=req.model,
            quoted_text=req.quoted_text,
            context_mode=req.context_mode,
            group_ids=req.group_ids,
        ):
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )
