from __future__ import annotations

from pathlib import Path
from typing import Annotated, List, Literal, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from app.api.deps import get_container
from app.archive import is_archive_path, matches_synthesis_archive, render_synthesis_markdown
from app.container import AppContainer
from app.services.knowledge_service import revision
from app.services.synthesis_service import PERIOD_PRESETS

router = APIRouter(prefix="/api/syntheses", tags=["syntheses"])
Container = Annotated[AppContainer, Depends(get_container)]


class CandidatesRequest(BaseModel):
    mode: Literal["period", "topic"] = "period"
    period_preset: str = "7days"
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    group_ids: List[str] = Field(default_factory=list)
    topic_query: str = Field(default="", max_length=200)
    include_favorites: bool = True
    include_qa: bool = True
    limit: int = Field(default=80, ge=1, le=150)


class GenerateSynthesisRequest(BaseModel):
    mode: Literal["period", "topic"] = "period"
    title: str = Field(default="", max_length=160)
    topic_query: str = Field(default="", max_length=200)
    period_label: str = Field(default="", max_length=120)
    start_date: str = Field(default="", max_length=32)
    end_date: str = Field(default="", max_length=32)
    summary_ids: List[int] = Field(default_factory=list, max_length=200)
    favorite_ids: List[int] = Field(default_factory=list, max_length=100)
    qa_session_ids: List[int] = Field(default_factory=list, max_length=100)
    style: str = Field(default="auto", max_length=32)
    custom_focus: str = Field(default="", max_length=1000)
    model: str = Field(default="", max_length=160)


class UpdateSynthesisRequest(BaseModel):
    title: Optional[str] = Field(default=None, max_length=160)
    pinned: Optional[bool] = None


@router.get("/presets")
async def get_synthesis_presets():
    return {
        "period_presets": [
            {"key": k, "label": v} for k, v in PERIOD_PRESETS.items()
        ]
    }


@router.post("/candidates")
async def list_synthesis_candidates(req: CandidatesRequest, container: Container):
    try:
        return container.synthesis_service.find_candidates(**req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/generate")
async def generate_synthesis(
    req: GenerateSynthesisRequest,
    background_tasks: BackgroundTasks,
    container: Container,
):
    try:
        started = container.synthesis_service.start_generate(**req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not started["already_running"]:
        task_id = started["task_id"]

        async def _runner():
            await container.synthesis_service.run_generate_task(task_id)

        background_tasks.add_task(_runner)

    return {"ok": True, **started}


@router.get("")
async def list_syntheses(
    container: Container,
    mode: str = "",
    group_id: str = "",
    keyword: str = "",
    pinned_only: bool = False,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
):
    return container.db.syntheses.list_syntheses(
        mode=mode,
        group_id=group_id,
        keyword=keyword,
        pinned_only=pinned_only,
        limit=limit,
        offset=offset,
    )


@router.get("/{synthesis_id}")
async def get_synthesis_detail(synthesis_id: int, container: Container):
    item = container.db.syntheses.get(synthesis_id, include_sources=True)
    if not item:
        raise HTTPException(status_code=404, detail="知识整合记录不存在")
    return {**item, "revision": revision(item.get("content") or "")}


@router.patch("/{synthesis_id}")
async def update_synthesis_meta(
    synthesis_id: int,
    req: UpdateSynthesisRequest,
    container: Container,
):
    try:
        updated = container.db.syntheses.update_meta(
            synthesis_id, title=req.title, pinned=req.pinned
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not updated:
        raise HTTPException(status_code=404, detail="知识整合记录不存在")
    return {**updated, "revision": revision(updated.get("content") or "")}


@router.get("/{synthesis_id}/download")
async def download_synthesis_markdown(synthesis_id: int, container: Container):
    item = container.db.syntheses.get(synthesis_id, include_sources=True)
    if not item:
        raise HTTPException(status_code=404, detail="知识整合记录不存在")
    apath = item.get("archive_path") or ""
    p = Path(apath) if apath else Path()
    if (
        not apath
        or not is_archive_path(p, container.paths.archives_dir)
        or not p.is_file()
        or not matches_synthesis_archive(p, item)
    ):
        md = render_synthesis_markdown(
            synthesis_id=item["id"],
            mode=item["mode"],
            title=item["title"],
            topic_query=item.get("topic_query", ""),
            period_label=item.get("period_label", ""),
            start_date=item.get("start_date", ""),
            end_date=item.get("end_date", ""),
            group_names=item.get("group_names", []),
            model=item.get("model", ""),
            total_tokens=item.get("total_tokens", 0),
            content=item.get("content", ""),
            sources=item.get("sources", []),
            created_at=item.get("created_at", 0),
            tz_name=container.config_manager.config.timezone,
        )
        return Response(
            md,
            headers={"Content-Disposition": f'attachment; filename="synthesis-{synthesis_id}.md"'},
            media_type="text/markdown; charset=utf-8",
        )
    return FileResponse(path=str(p), filename=p.name, media_type="text/markdown; charset=utf-8")


@router.delete("/{synthesis_id}")
async def delete_synthesis(synthesis_id: int, container: Container):
    ok = container.synthesis_service.delete_synthesis(synthesis_id)
    if not ok:
        raise HTTPException(status_code=404, detail="知识整合记录不存在")
    return {"ok": True}
