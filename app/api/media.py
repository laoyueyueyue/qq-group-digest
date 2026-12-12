from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse

from app.api.deps import get_container
from app.container import AppContainer

router = APIRouter(prefix="/api", tags=["media"])


@router.get("/avatar/{qq}")
async def get_qq_avatar(qq: str, container: AppContainer = Depends(get_container)):
    if not container.avatar_service.is_valid_qq(qq):
        raise HTTPException(status_code=400, detail="无效的 QQ 号")

    res = await container.avatar_service.get_avatar_file(qq)
    if res is None:
        raise HTTPException(status_code=404, detail="头像暂不可用")

    cache_file, media_type = res
    return FileResponse(
        path=str(cache_file),
        media_type=media_type,
        headers={"Cache-Control": "public, max-age=86400"},
    )
