from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from app.api.deps import get_container
from app.config import ASRConfig
from app.container import AppContainer
from app.services.asr_service import ASRUnavailableError
from app.services.ocr_engine import OCRError
from app.storage.media_repo import is_safe_rel_path, resolve_media_path

router = APIRouter(prefix="/api", tags=["media"])

_SAFE_FILENAME_RE = re.compile(r"[^0-9A-Za-z._\-\u4e00-\u9fff]+")
_MIME_EXT_MAP = {
    "image/webp": ".webp",
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/ogg": ".ogg",
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/flac": ".flac",
    "audio/silk": ".silk",
    "audio/amr": ".amr",
}


class OCRRequest(BaseModel):
    force: bool = False


class TranscribeMediaRequest(BaseModel):
    force: bool = True


class ASRTestRequest(BaseModel):
    mode: Optional[str] = None
    local_engine: Optional[str] = None
    local_model: Optional[str] = None
    local_device: Optional[str] = None
    local_compute_type: Optional[str] = None
    language: Optional[str] = None
    api_base_url: Optional[str] = None
    api_key: Optional[str] = None
    api_model: Optional[str] = None
    timeout_seconds: Optional[int] = None


class MediaBackfillRequest(BaseModel):
    group_id: Optional[str] = None
    hours: int = Field(default=72, ge=1, le=720)
    retry_failed: bool = True
    async_mode: bool = True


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


def _build_download_name(
    media_id: int, original_name: str, mime_type: str, file_path: Path, media_type: str = "image"
) -> str:
    ext = _MIME_EXT_MAP.get(mime_type) or file_path.suffix or ".bin"
    raw_base = Path(str(original_name or "")).stem
    safe_base = _SAFE_FILENAME_RE.sub("_", raw_base).strip("._")[:60]
    if not safe_base:
        prefix = "chat-audio" if media_type == "audio" else "chat-image"
        safe_base = f"{prefix}-{media_id}"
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
            media_type=str(row.get("media_type") or "image"),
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


@router.get("/ocr/status")
async def get_ocr_status(container: AppContainer = Depends(get_container)):
    return container.ocr_service.get_environment_status()


@router.get("/media/ocr-status")
async def get_media_ocr_status(ids: str = "", container: AppContainer = Depends(get_container)):
    tokens = [t.strip() for t in ids.split(",") if t.strip()]
    if len(tokens) > 500 or any(not re.fullmatch(r"[0-9]{1,19}", t) for t in tokens):
        raise HTTPException(400, "请提供最多 500 个有效媒体编号")
    mids = [int(t) for t in tokens]
    if any(not 0 < mid < 2**63 for mid in mids):
        raise HTTPException(400, "无效的媒体编号")
    return container.ocr_service.get_batch_media_status(mids)


@router.post("/media/{media_id}/ocr")
async def recognize_image(
    media_id: int,
    req: Optional[OCRRequest] = None,
    container: AppContainer = Depends(get_container),
):
    if not 0 < media_id < 2**63:
        raise HTTPException(400, "无效的媒体编号")
    try:
        media = await container.ocr_service.submit(media_id, force=bool(req and req.force))
    except OCRError as exc:
        raise HTTPException(400, str(exc)) from None
    except Exception:
        raise HTTPException(500, "提交图片识别失败") from None
    return {"ok": True, "media": media}


@router.get("/media/asr-status")
async def get_media_asr_status(
    ids: str = "",
    container: AppContainer = Depends(get_container),
):
    """轻量只读批量查询接口：返回指定音频媒体的最新转写状态/文本及全局 ASR 队列余量。"""
    parsed_ids = [tok.strip() for tok in str(ids or "").split(",") if tok.strip()]
    return container.asr_service.get_batch_media_status(parsed_ids)


@router.get("/media/{media_id}/status")
async def get_single_media_asr_status(
    media_id: int,
    container: AppContainer = Depends(get_container),
):
    """轻量只读单条语音转写状态查询。"""
    res = container.asr_service.get_batch_media_status([media_id])
    if not res["items"]:
        raise HTTPException(status_code=404, detail="媒体记录不存在")
    entry = dict(res["items"][0])
    entry["asr_queue_size"] = res["asr_queue_size"]
    entry["asr_queued_count"] = res["asr_queued_count"]
    entry["asr_active_count"] = res["asr_active_count"]
    return entry


@router.post("/media/{media_id}/transcribe")
async def transcribe_audio_media(
    media_id: int,
    req: Optional[TranscribeMediaRequest] = None,
    container: AppContainer = Depends(get_container),
):
    """手动触发单条语音转文字或重新转写，完成后直接返回更新后的安全媒体 DTO。"""
    force = req.force if req is not None else True
    try:
        return await container.asr_service.transcribe_media(media_id, force=force)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ASRUnavailableError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"语音转文字失败：{exc}") from exc


@router.get("/media/status")
async def get_media_status(container: AppContainer = Depends(get_container)):
    """查询后台媒体下载队列实时剩余任务数与本地图片/语音健康度统计。"""
    return container.media_service.get_queue_status()


@router.post("/media/backfill")
async def backfill_missing_media(
    req: MediaBackfillRequest,
    background_tasks: BackgroundTasks,
    container: AppContainer = Depends(get_container),
):
    """0 Token · 严格只读：补拉近期老消息缺失的图片与语音，并可选重试此前下载失败的媒体。"""
    svc = container.media_backfill_service
    if not req.async_mode:
        return await svc.run_backfill(
            group_id=req.group_id,
            hours=req.hours,
            retry_failed=req.retry_failed,
        )

    if not container.onebot_hub.is_connected:
        return {"ok": False, "message": "OneBot 尚未连接，无法补拉缺失图片与语音"}

    targets, err = svc.resolve_target_groups(req.group_id)
    if err:
        return {"ok": False, "message": err}

    gid_key = str(req.group_id or "").strip()
    if not gid_key or gid_key.lower() == "all":
        gid_key = "all"
        group_name = f"全部开启媒体收纳群 ({len(targets)} 个)"
    else:
        group_name = targets[0].name

    running = container.task_manager.find_running("media_backfill", gid_key)
    if running:
        return {"ok": True, "task_id": running["task_id"], "already_running": True}

    task_id = svc.create_backfill_task(
        gid_key,
        group_name,
        hours=req.hours,
        retry_failed=req.retry_failed,
    )

    async def _runner():
        await svc.run_backfill(
            group_id=req.group_id,
            hours=req.hours,
            retry_failed=req.retry_failed,
            task_id=task_id,
        )

    background_tasks.add_task(_runner)
    return {"ok": True, "task_id": task_id, "already_running": False}


@router.get("/media/backfill-tasks/{task_id}")
async def get_media_backfill_task(task_id: str, container: AppContainer = Depends(get_container)):
    task = container.media_backfill_service.get_backfill_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="媒体补拉任务不存在")
    return task


@router.post("/media/backfill-tasks/{task_id}/cancel")
async def cancel_media_backfill_task(task_id: str, container: AppContainer = Depends(get_container)):
    ok = container.media_backfill_service.cancel_backfill_task(task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="媒体补拉任务不存在")
    return {"ok": True}


@router.get("/asr/status")
async def get_asr_status(container: AppContainer = Depends(get_container)):
    """查询语音转文字引擎状态、本地可选依赖安装情况与后台队列负载。"""
    return container.asr_service.get_environment_status()


@router.post("/asr/test")
async def test_asr_connection(
    req: Optional[ASRTestRequest] = None,
    container: AppContainer = Depends(get_container),
):
    """测试 OpenAI 兼容语音转写 API 或本地离线引擎可用性（不修改已保存配置）。"""
    base = container.config_manager.config.asr.model_dump()
    if req is not None:
        patch = req.model_dump(exclude_none=True)
        base.update(patch)
    try:
        draft_cfg = ASRConfig.model_validate(base)
        return await container.asr_service.test_connection(draft_cfg)
    except ASRUnavailableError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"语音转写测试失败：{exc}") from exc
