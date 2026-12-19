from __future__ import annotations

from pathlib import Path
from typing import Annotated, List, Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from app.api.deps import get_container
from app.archive import is_archive_path, matches_profile_archive, render_profile_markdown, sanitize_name
from app.container import AppContainer
from app.services.profile_service import DEFAULT_MIN_CHARS, DEFAULT_MIN_EFFECTIVE_MSGS

router = APIRouter(prefix="/api/profiles", tags=["profiles"])
Container = Annotated[AppContainer, Depends(get_container)]


class ProfilePreflightRequest(BaseModel):
    group_id: str
    sender_ids: List[str] = Field(default_factory=list, max_length=100)
    top_n: int = Field(default=0, ge=0, le=50)
    mode: Literal["incremental", "full"] = "incremental"
    force: bool = False
    min_effective_msgs: int = Field(default=DEFAULT_MIN_EFFECTIVE_MSGS, ge=1, le=5000)
    min_chars: int = Field(default=DEFAULT_MIN_CHARS, ge=1, le=200000)


class ProfileGenerateRequest(ProfilePreflightRequest):
    model: str = Field(default="", max_length=160)


class ProfileUpdateRequest(BaseModel):
    user_note: Optional[str] = Field(default=None, max_length=4000)
    user_tags: Optional[List[str]] = Field(default=None, max_length=30)
    pinned: Optional[bool] = None


@router.get("/groups/{group_id}/members")
async def list_group_profile_members(
    group_id: str,
    container: Container,
    min_effective_msgs: int = Query(default=DEFAULT_MIN_EFFECTIVE_MSGS, ge=1, le=5000),
    min_chars: int = Query(default=DEFAULT_MIN_CHARS, ge=1, le=200000),
    keyword: str = "",
    filter_mode: str = "all",
    sort_by: str = "effective",
):
    try:
        return container.profile_service.list_group_members_status(
            group_id,
            min_effective_msgs=min_effective_msgs,
            min_chars=min_chars,
            keyword=keyword,
            filter_mode=filter_mode,
            sort_by=sort_by,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/groups/{group_id}/members/{sender_id}/stats")
async def get_member_objective_stats(
    group_id: str,
    sender_id: str,
    container: Container,
):
    try:
        return container.profile_service.compute_member_objective_stats(group_id, sender_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/groups/{group_id}/running-task")
async def get_running_profile_task(group_id: str, container: Container):
    running = container.task_manager.find_running("member_profile", group_id)
    return {"running": dict(running) if running else None}


@router.get("/by-member")
async def get_profile_by_member(
    group_id: str,
    sender_id: str,
    container: Container,
):
    try:
        return container.profile_service.get_member_workspace(group_id, sender_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/preflight")
async def preflight_member_profiles(req: ProfilePreflightRequest, container: Container):
    try:
        return container.profile_service.preflight(**req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/generate")
async def generate_member_profiles(
    req: ProfileGenerateRequest,
    background_tasks: BackgroundTasks,
    container: Container,
):
    try:
        started = container.profile_service.start_generate(**req.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if not started["already_running"]:
        task_id = started["task_id"]

        async def _runner():
            await container.profile_service.run_generate_task(task_id)

        background_tasks.add_task(_runner)

    return {"ok": True, **started}


@router.get("")
async def list_member_profiles(
    container: Container,
    group_id: str = "",
    keyword: str = "",
    pinned_only: bool = False,
    limit: int = Query(default=100, ge=1, le=300),
    offset: int = Query(default=0, ge=0),
):
    return container.db.profiles.list_profiles(
        group_id=group_id,
        keyword=keyword,
        pinned_only=pinned_only,
        limit=limit,
        offset=offset,
    )


@router.get("/{profile_id}")
async def get_member_profile_detail(profile_id: int, container: Container):
    item = container.db.profiles.get(profile_id)
    if not item:
        raise HTTPException(status_code=404, detail="群友画像不存在")
    try:
        stats = container.profile_service.compute_member_objective_stats(
            item["group_id"], item["sender_id"], existing_profile=item
        )
    except ValueError:
        stats = item.get("behavior_stats") or {}
    return {**item, "live_stats": stats}


@router.patch("/{profile_id}")
async def update_member_profile_annotations(
    profile_id: int,
    req: ProfileUpdateRequest,
    container: Container,
):
    updated = container.profile_service.update_user_annotations(
        profile_id,
        user_note=req.user_note,
        user_tags=req.user_tags,
        pinned=req.pinned,
    )
    if not updated:
        raise HTTPException(status_code=404, detail="群友画像不存在")
    return updated


@router.get("/{profile_id}/download")
async def download_member_profile_markdown(profile_id: int, container: Container):
    item = container.db.profiles.get(profile_id)
    if not item:
        raise HTTPException(status_code=404, detail="群友画像不存在")
    apath = item.get("archive_path") or ""
    p = Path(apath) if apath else Path()
    if (
        not apath
        or not is_archive_path(p, container.paths.archives_dir)
        or not p.is_file()
        or not matches_profile_archive(p, item)
    ):
        md = render_profile_markdown(
            profile_id=item["id"],
            group_id=item["group_id"],
            group_name=item["group_name"],
            sender_id=item["sender_id"],
            display_name=item["display_name"],
            version=item.get("version", 1),
            one_liner=item.get("one_liner", ""),
            tags=item.get("tags") or [],
            user_tags=item.get("user_tags") or [],
            aliases=item.get("aliases") or [],
            card=item.get("card") or {},
            biography_md=item.get("biography_md", ""),
            evidences=item.get("evidences") or [],
            change_log=item.get("change_log") or [],
            behavior_stats=item.get("behavior_stats") or {},
            user_note=item.get("user_note", ""),
            model=item.get("model", ""),
            total_tokens=item.get("total_tokens", 0),
            updated_at=item.get("updated_at", 0),
            tz_name=container.config_manager.config.timezone,
        )
        cn_name = f"{sanitize_name(item['display_name'])}_画像.md"
        ascii_name = f"profile-{profile_id}.md"
        return Response(
            md,
            headers={
                "Content-Disposition": f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(cn_name)}'
            },
            media_type="text/markdown; charset=utf-8",
        )
    return FileResponse(path=str(p), filename=p.name, media_type="text/markdown; charset=utf-8")


@router.delete("/{profile_id}")
async def delete_member_profile(profile_id: int, container: Container):
    ok = container.profile_service.delete_profile(profile_id)
    if not ok:
        raise HTTPException(status_code=404, detail="群友画像不存在")
    return {"ok": True}
