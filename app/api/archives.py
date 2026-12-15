from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, Response

from app.api.deps import get_container
from app.archive import is_archive_path, matches_archive, render_markdown
from app.container import AppContainer
from app.services.knowledge_service import revision

router = APIRouter(prefix="/api/archives", tags=["archives"])


@router.get("")
async def list_archives(
    group_id: Optional[str] = None,
    keyword: Optional[str] = None,
    range_mode: Optional[str] = None,
    limit: int = 100,
    container: AppContainer = Depends(get_container),
):
    items = container.db.list_summaries(
        group_id=group_id or None,
        keyword=keyword or None,
        range_mode=range_mode or None,
        limit=limit,
        include_content=False,
    )
    qa_counts = container.db.qa.count_sessions_by_summary([item["id"] for item in items])
    for item in items:
        item["qa_count"] = qa_counts.get(int(item["id"]), 0)
    return {"items": items}


@router.get("/{summary_id}")
async def get_archive_detail(summary_id: int, container: AppContainer = Depends(get_container)):
    rec = container.db.get_summary_by_id(summary_id)
    if not rec:
        raise HTTPException(status_code=404, detail="归档不存在")
    return {**rec, "citations": container.db.knowledge.citations(summary_id),
            "revision": revision(rec["content"])}


@router.get("/{summary_id}/messages")
async def get_archive_source_messages(
    summary_id: int,
    include_all: bool = False,
    container: AppContainer = Depends(get_container),
):
    """获取某份归档总结所对应时间段内的原始聊天记录（用于“阅读原文”）。"""
    result = container.group_service.get_archive_source_messages(summary_id, include_all=include_all)
    if result is None:
        raise HTTPException(status_code=404, detail="归档不存在")
    return result


@router.get("/{summary_id}/download")
async def download_archive_file(summary_id: int, container: AppContainer = Depends(get_container)):
    rec = container.db.get_summary_by_id(summary_id)
    if not rec:
        raise HTTPException(status_code=404, detail="归档不存在")
    p = Path(rec["archive_path"])
    if not is_archive_path(p, container.paths.archives_dir) or not p.is_file() or not matches_archive(p, rec):
        # 旧索引冲突或文件缺失时仍能下载正确正文，GET 不修复磁盘。
        return Response(
            render_markdown(**rec, tz_name=container.config_manager.config.timezone),
            headers={"Content-Disposition": f'attachment; filename="summary-{summary_id}.md"'},
            media_type="text/markdown",
        )
    return FileResponse(path=str(p), filename=p.name, media_type="text/markdown; charset=utf-8")


@router.delete("/{summary_id}")
async def delete_archive(summary_id: int, container: AppContainer = Depends(get_container)):
    ok = container.digest_service.remove_summary(summary_id)
    if not ok:
        raise HTTPException(status_code=404, detail="归档不存在")
    return {"ok": True}
