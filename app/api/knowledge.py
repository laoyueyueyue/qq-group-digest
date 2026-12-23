from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from app.api.deps import get_container
from app.container import AppContainer
from app.services.knowledge_service import metadata

router = APIRouter(prefix="/api", tags=["knowledge"])
Container = Annotated[AppContainer, Depends(get_container)]


class FavoriteFields(BaseModel):
    title: str = Field(default="", max_length=160)
    category: str = Field(default="", max_length=64)
    tags: list[Annotated[str, Field(max_length=48)]] = Field(default_factory=list, max_length=32)
    note: str = Field(default="", max_length=10000)


class AddFavorite(FavoriteFields):
    kind: Literal["message", "summary", "qa", "citation", "synthesis", "media"]
    source_id: int = Field(gt=0)
    excerpt: str = Field(default="", max_length=50000)
    summary_revision: str = Field(default="", max_length=64)


def filters(keyword: str = "", kind: str = "", category: str = "", tag: str = ""):
    return dict(keyword=keyword, kind=kind, category=category, tag=tag)


@router.get("/messages/{row_id}/context")
def context(row_id: int, group_id: str, container: Container,
            radius: int = Query(15, ge=1, le=30), include_all: bool = False):
    allowed = container.config_manager.config.get_allowed_senders(group_id)
    items = container.db.messages.context(row_id, group_id, [] if include_all else allowed, radius)
    if not items:
        raise HTTPException(404, "原消息已清理或不在当前成员筛选范围内")
    container.db.media.attach_to_messages(items, group_id=group_id)
    return {"items": items, "target": row_id, "filtered": bool(allowed and not include_all)}


@router.get("/favorites")
def favorites(container: Container, query: dict = Depends(filters),
              limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0)):
    return container.db.knowledge.find(**query, limit=limit, offset=offset)


@router.post("/favorites")
def add_favorite(req: AddFavorite, container: Container):
    try:
        saved = container.knowledge_service.save(**req.model_dump())
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if not saved:
        raise HTTPException(404, "来源已更新或删除，请刷新后重试")
    return saved


@router.put("/favorites/{item_id}")
def edit_favorite(item_id: int, req: FavoriteFields, container: Container):
    if not req.title.strip():
        raise HTTPException(422, "请填写收藏标题")
    saved = container.db.knowledge.edit(item_id, metadata(**req.model_dump()))
    if not saved:
        raise HTTPException(404, "收藏不存在")
    return saved


@router.delete("/favorites/{item_id}")
def delete_favorite(item_id: int, container: Container):
    if not container.db.knowledge.delete(item_id):
        raise HTTPException(404, "收藏不存在")
    return {"ok": True}


@router.get("/favorites/export")
def export_favorites(container: Container, query: dict = Depends(filters), item_id: int | None = None):
    if item_id is not None:
        item = container.db.knowledge.get(item_id)
        if not item:
            raise HTTPException(404, "收藏不存在")
        items = [item]
    else:
        items = container.db.knowledge.find(**query, limit=-1)["items"]
    name = f"favorite-{item_id}" if item_id else "favorites"
    return Response(
        container.knowledge_service.export(items), media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="{name}.md"'},
    )
