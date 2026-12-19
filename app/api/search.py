from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends

from app.api.deps import get_container
from app.container import AppContainer

router = APIRouter(prefix="/api", tags=["search"])


@router.get("/search")
async def cross_group_search(
    q: str = "",
    scope: str = "all",
    group_ids: Optional[str] = None,
    days: Optional[int] = None,
    limit: int = 40,
    include_all_senders: bool = False,
    container: AppContainer = Depends(get_container),
):
    """
    全局跨群全文检索（基于 SQLite FTS5 trigram）：
    - scope: all | messages | summaries | qa | syntheses | profiles
    - group_ids: 逗号分隔的群号列表，留空表示全群检索
    """
    gid_list = [g.strip() for g in (group_ids or "").split(",") if g.strip()] or None
    return container.search_service.search(
        q,
        scope=scope,
        group_ids=gid_list,
        days=days,
        limit=limit,
        respect_sender_whitelist=not include_all_senders,
    )
