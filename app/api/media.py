from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response

from app.api.deps import get_container
from app.container import AppContainer
from app.storage.media_repo import is_safe_rel_path, resolve_media_path

router = APIRouter(prefix="/api", tags=["media"])

_SAFE_FILENAME_RE = re.compile(r"[^0-9A-Za-z._\-\u4e00-\u9fff]+")
_MIME_EXT_MAP = {
    "image/webp": ".webp",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
}


def _etag_matches(if_none_match: Optional[str], etag: str) -> bool:
    if not if_none_match:
        return False
    target = etag.strip()
    for raw in if_none_match.split(","):
        token = raw.strip()
        if token == "*":
            return True
        if token.startswith("W/"):
            token = token[2:].strip()
        if token == target:
            return True
    return False


def _build_download_name(media_id: int, original_name: str, mime_type: str, file_path: Path) -> str:
    ext = _MIME_EXT_MAP.get(mime_type) or file_path.suffix or ".bin"
    raw_base = Path(str(original_name or "")).stem
    safe_base = _SAFE_FILENAME_RE.sub("_", raw_base).strip("._")[:60]
    if not safe_base:
        safe_base = f"chat-image-{media_id}"
    return f"{safe_base}{ext}"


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


@router.get("/media/files/{media_id}")
async def get_media_file(
    media_id: int,
    request: Request,
    download: bool = False,
    container: AppContainer = Depends(get_container),
):
    """安全只读本地媒体接口：严格路径穿越校验 + 基于 SHA-256 的 ETag/304 强缓存 + 可选原图下载。"""
    row = container.db.media.get_by_id(media_id)
    if not row or row.get("status") != "ready":
        raise HTTPException(status_code=404, detail="媒体文件不存在或尚未就绪")

    rel_path = str(row.get("rel_path") or "").strip()
    if not is_safe_rel_path(rel_path):
        raise HTTPException(status_code=403, detail="非法的媒体文件路径")

    resolved = resolve_media_path(container.paths.media_dir, rel_path)
    if resolved is None:
        raise HTTPException(status_code=403, detail="非法的媒体文件路径")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="本地媒体文件缺失")

    sha256 = str(row.get("sha256") or "").strip()
    if not sha256:
        stat = resolved.stat()
        sha256 = f"{stat.st_size}-{int(stat.st_mtime)}"
    etag = f'"{sha256}"'
    cache_headers = {
        "ETag": etag,
        "Cache-Control": "public, max-age=31536000, immutable",
        "X-Content-Type-Options": "nosniff",
    }

    if not download and _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=cache_headers)

    mime_type = str(row.get("mime_type") or "application/octet-stream")
    if download:
        filename = _build_download_name(
            media_id=media_id,
            original_name=str(row.get("original_name") or ""),
            mime_type=mime_type,
            file_path=resolved,
        )
        return FileResponse(
            path=str(resolved),
            media_type=mime_type,
            filename=filename,
            headers=cache_headers,
        )

    return FileResponse(
        path=str(resolved),
        media_type=mime_type,
        headers=cache_headers,
    )
