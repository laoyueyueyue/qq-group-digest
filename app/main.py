from __future__ import annotations

import asyncio
import io
import logging
import re
import time
import zipfile
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx
from fastapi import BackgroundTasks, FastAPI, File, Form, HTTPException, UploadFile, WebSocket
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app.archive import sanitize_name
from app.cleaner import _is_pure_noise
from app.config import (
    ARCHIVES_DIR,
    AVATARS_DIR,
    BASE_DIR,
    DATA_DIR,
    DB_PATH,
    DEFAULT_MAP_PROMPT,
    DEFAULT_SUMMARY_PROMPT,
    SUMMARY_STYLE_PRESETS,
    AppConfig,
    WhitelistGroup,
    config_manager,
)
from app.database import db
from app.llm import LLMClient
from app.onebot import OneBotHub
from app.sample_data import generate_demo_messages
from app.scheduler import DigestScheduler
from app.service import DigestService
from app.tz import fmt_ts, now_in_tz

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("qq_digest.main")

llm_client = LLMClient(db)
digest_service = DigestService(config_manager, db, llm_client)
onebot_hub = OneBotHub(config_manager, db, digest_service)
digest_scheduler = DigestScheduler(config_manager, db, digest_service)


@asynccontextmanager
async def lifespan(app: FastAPI):
    digest_scheduler.start()
    await onebot_hub.start_background_if_needed()
    logger.info("QQ 群聊智能总结助手已启动 -> http://%s:%d", config_manager.config.host, config_manager.config.port)
    try:
        yield
    finally:
        digest_scheduler.shutdown()
        await onebot_hub.stop_forward_client()


app = FastAPI(title="QQ 群聊智能总结助手", version="1.0.0", lifespan=lifespan)

STATIC_DIR = BASE_DIR / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ---------- 请求模型 ----------

class SummarizeRequest(BaseModel):
    group_id: str
    range_mode: str = "incremental"
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    async_mode: bool = True


class QARequest(BaseModel):
    group_id: str
    question: str


class ImportTextRequest(BaseModel):
    group_id: str
    group_name: str = ""
    raw_text: str
    default_date: Optional[str] = None


class LLMProbeRequest(BaseModel):
    base_url: Optional[str] = None
    api_key: Optional[str] = None
    model: Optional[str] = None


class PullHistoryRequest(BaseModel):
    group_id: str
    count: Optional[int] = None
    max_count: Optional[int] = None
    anchor_message_id: Optional[str] = None
    target_start_ts: Optional[int] = None
    target_end_ts: Optional[int] = None
    stop_on_overlap: bool = True
    async_mode: bool = True


class BackupMarkDoneRequest(BaseModel):
    cleanup_after: bool = False


class AllowedSendersUpdateRequest(BaseModel):
    allowed_senders: List[str] = []


class GroupReorderRequest(BaseModel):
    group_ids: List[str] = []


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for f in path.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except Exception:
                pass
    return total


def _compute_backup_status() -> Dict[str, Any]:
    sched = config_manager.config.schedule
    now = int(time.time())
    interval_days = max(1, int(sched.backup_reminder_days))

    # 基准时间：优先上次确认备份时间；若从未备份过，取最早消息时间或当前时间（首次使用先记起点，不立刻误报）
    anchor = int(sched.last_backup_ts or 0)
    if anchor <= 0:
        earliest = db.get_earliest_message_ts()
        anchor = earliest if earliest > 0 else now
        if sched.last_backup_ts == 0:
            sched.last_backup_ts = anchor
            config_manager.save(config_manager.config)

    elapsed_sec = max(0, now - anchor)
    days_since = round(elapsed_sec / 86400.0, 1)
    days_remaining = max(0, int((anchor + interval_days * 86400 - now + 86399) // 86400))
    snoozed = now < int(sched.backup_snooze_until_ts or 0)
    due = bool(sched.backup_reminder_enabled and not snoozed and elapsed_sec >= interval_days * 86400)

    archives_bytes = _dir_size_bytes(ARCHIVES_DIR)
    db_bytes = DB_PATH.stat().st_size if DB_PATH.exists() else 0
    avatars_bytes = _dir_size_bytes(AVATARS_DIR)
    total_bytes = archives_bytes + db_bytes + avatars_bytes

    return {
        "enabled": sched.backup_reminder_enabled,
        "reminder_days": interval_days,
        "last_backup_ts": anchor,
        "days_since": days_since,
        "days_remaining": days_remaining,
        "due": due,
        "snoozed": snoozed,
        "archive_count": len(db.list_summaries(limit=10000)),
        "raw_message_count": db.get_total_message_count(),
        "storage_mb": round(total_bytes / (1024 * 1024), 2),
        "archives_mb": round(archives_bytes / (1024 * 1024), 2),
        "db_mb": round(db_bytes / (1024 * 1024), 2),
    }


# ---------- 页面入口 ----------

@app.get("/", response_class=HTMLResponse)
async def index_page():
    html_file = STATIC_DIR / "index.html"
    if not html_file.exists():
        return HTMLResponse("<h1>Web 前端文件尚未就绪</h1>", status_code=404)
    html = html_file.read_text(encoding="utf-8")
    # 自动按静态文件修改时间附加版本号，避免浏览器缓存旧版 app.js / style.css
    css_file = STATIC_DIR / "style.css"
    js_file = STATIC_DIR / "app.js"
    css_ver = int(css_file.stat().st_mtime) if css_file.exists() else 1
    js_ver = int(js_file.stat().st_mtime) if js_file.exists() else 1
    html = html.replace('href="/static/style.css"', f'href="/static/style.css?v={css_ver}"')
    html = html.replace('src="/static/app.js"', f'src="/static/app.js?v={js_ver}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


# ---------- OneBot 反向 WebSocket 端点 ----------

@app.websocket("/onebot/v11/ws")
@app.websocket("/ws/onebot")
async def onebot_reverse_ws(websocket: WebSocket):
    await onebot_hub.handle_reverse_ws(websocket)


# ---------- 仪表盘与配置 API ----------

@app.get("/api/dashboard")
async def get_dashboard():
    cfg = config_manager.config
    groups = []
    for g in cfg.whitelist_groups:
        allowed = g.normalized_allowed_senders()
        st = db.get_group_stats(g.group_id, allowed_senders=allowed, tz_name=cfg.timezone)
        groups.append({**g.model_dump(), "allowed_senders": allowed, **st})
    recent_raw = db.list_summaries(limit=4)
    recent_archives = [
        {
            "id": r["id"],
            "group_id": r["group_id"],
            "group_name": r["group_name"],
            "summary_date": r["summary_date"],
            "range_mode": r.get("range_mode") or "incremental",
            "message_count": r["message_count"],
            "total_tokens": r["total_tokens"],
            "model": r["model"],
            "created_at": r["created_at"],
        }
        for r in recent_raw
    ]
    return {
        "onebot": onebot_hub.get_status(),
        "tokens": db.get_token_stats(tz_name=cfg.timezone),
        "groups": groups,
        "recent_archives": recent_archives,
        "archives_dir": str(ARCHIVES_DIR),
        "retention_days": cfg.schedule.retention_days,
        "timezone": cfg.timezone,
        "llm_model": cfg.llm.model,
        "llm_map_model": cfg.llm.map_model,
        "llm_base_url": cfg.llm.base_url,
        "backup": _compute_backup_status(),
    }


@app.get("/api/config")
async def get_config():
    return config_manager.config.model_dump()


@app.get("/api/config/default-prompt")
async def get_default_prompt():
    return {
        "summary_prompt": DEFAULT_SUMMARY_PROMPT,
        "map_prompt": DEFAULT_MAP_PROMPT,
        "style_presets": [
            {"key": k, "label": v["label"]} for k, v in SUMMARY_STYLE_PRESETS.items()
        ],
    }


@app.put("/api/config")
async def update_config(new_cfg: AppConfig):
    old_mode = config_manager.config.onebot.mode
    old_url = config_manager.config.onebot.forward_ws_url
    saved = config_manager.save(new_cfg)
    digest_scheduler.reload_jobs()
    if saved.onebot.mode != old_mode or saved.onebot.forward_ws_url != old_url:
        await onebot_hub.start_background_if_needed()
    return {"ok": True, "config": saved.model_dump()}


# ---------- LLM / Magpie 探测与测试 ----------

@app.post("/api/llm/models")
async def probe_llm_models(req: Optional[LLMProbeRequest] = None):
    cfg = config_manager.config.llm.model_copy()
    if req:
        if req.base_url:
            cfg.base_url = req.base_url
        if req.api_key is not None:
            cfg.api_key = req.api_key
    try:
        models = await llm_client.list_models(cfg)
        return {"ok": True, "models": models, "base_url": cfg.base_url}
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"拉取模型列表失败，请确认 Magpie 已启动且地址正确 ({cfg.base_url})：{exc}",
        )


@app.post("/api/llm/test")
async def test_llm_connection(req: Optional[LLMProbeRequest] = None):
    cfg = config_manager.config.llm.model_copy()
    if req:
        if req.base_url:
            cfg.base_url = req.base_url
        if req.api_key is not None:
            cfg.api_key = req.api_key
        if req.model:
            cfg.model = req.model
    try:
        return await llm_client.test_connection(cfg)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"模型连接测试失败：{exc}")


# ---------- 总结任务 API ----------

@app.post("/api/summarize/check")
async def check_summarize_overlap(req: SummarizeRequest):
    try:
        return digest_service.check_summary_overlap(
            group_id=req.group_id,
            range_mode=req.range_mode,
            start_date=req.start_date,
            end_date=req.end_date,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"日期格式错误（请使用 YYYY-MM-DD）：{exc}")


@app.post("/api/summarize")
async def trigger_summarize(req: SummarizeRequest, background_tasks: BackgroundTasks):
    grp = config_manager.config.get_group(req.group_id)
    group_name = grp.name if grp else f"群{req.group_id}"

    if not req.async_mode:
        try:
            return await digest_service.run_summary(
                group_id=req.group_id,
                range_mode=req.range_mode,
                start_date=req.start_date,
                end_date=req.end_date,
            )
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    task_id = digest_service.create_task(req.group_id, group_name, req.range_mode)

    async def _runner():
        try:
            await digest_service.run_summary(
                group_id=req.group_id,
                range_mode=req.range_mode,
                start_date=req.start_date,
                end_date=req.end_date,
                task_id=task_id,
            )
        except Exception:
            pass

    background_tasks.add_task(_runner)
    return {"ok": True, "task_id": task_id}


@app.get("/api/tasks/{task_id}")
async def get_task_status(task_id: str):
    task = digest_service.tasks.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


# ---------- 问答检索 API ----------

@app.post("/api/qa")
async def ask_group_question(req: QARequest):
    if not req.question.strip():
        raise HTTPException(status_code=400, detail="问题不能为空")
    try:
        return await digest_service.run_qa(req.group_id, req.question.strip())
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"问答失败：{exc}")


# ---------- 归档阅读与管理 API ----------

@app.get("/api/archives")
async def list_archives(
    group_id: Optional[str] = None,
    keyword: Optional[str] = None,
    range_mode: Optional[str] = None,
    limit: int = 100,
):
    items = db.list_summaries(
        group_id=group_id or None,
        keyword=keyword or None,
        range_mode=range_mode or None,
        limit=limit,
    )
    return {"items": items}


@app.get("/api/archives/{summary_id}")
async def get_archive_detail(summary_id: int):
    rec = db.get_summary_by_id(summary_id)
    if not rec:
        raise HTTPException(status_code=404, detail="归档不存在")
    return rec


@app.get("/api/archives/{summary_id}/messages")
async def get_archive_source_messages(summary_id: int, include_all: bool = False):
    """获取某份归档总结所对应时间段内的原始聊天记录（用于“阅读原文”）。"""
    rec = db.get_summary_by_id(summary_id)
    if not rec:
        raise HTTPException(status_code=404, detail="归档不存在")

    configured_allowed = config_manager.config.get_allowed_senders(rec["group_id"])
    effective_allowed = [] if include_all else configured_allowed
    raw_msgs = db.get_messages(
        rec["group_id"], rec["start_ts"], rec["end_ts"], allowed_senders=effective_allowed
    )
    items = []
    sender_counts: Dict[str, int] = {}
    for idx, m in enumerate(raw_msgs, start=1):
        sname = str(m.get("sender_name") or "群友")
        sender_counts[sname] = sender_counts.get(sname, 0) + 1
        item = dict(m)
        item["floor"] = idx
        item["is_noise"] = _is_pure_noise(m)
        items.append(item)

    senders = sorted(
        [{"name": k, "count": v} for k, v in sender_counts.items()],
        key=lambda x: (-x["count"], x["name"]),
    )
    expired = False
    if len(items) == 0 and int(rec.get("message_count") or 0) > 0:
        if not effective_allowed:
            expired = True
        else:
            expired = len(db.get_messages(rec["group_id"], rec["start_ts"], rec["end_ts"], limit=1)) == 0
    return {
        "summary_id": summary_id,
        "group_id": rec["group_id"],
        "group_name": rec["group_name"],
        "start_ts": rec["start_ts"],
        "end_ts": rec["end_ts"],
        "expected_count": rec["message_count"],
        "actual_count": len(items),
        "expired": expired,
        "retention_days": config_manager.config.schedule.retention_days,
        "sender_whitelist_active": bool(configured_allowed),
        "allowed_senders": configured_allowed,
        "include_all": include_all,
        "senders": senders,
        "items": items,
    }


@app.get("/api/archives/{summary_id}/download")
async def download_archive_file(summary_id: int):
    rec = db.get_summary_by_id(summary_id)
    if not rec:
        raise HTTPException(status_code=404, detail="归档不存在")
    p = Path(rec["archive_path"])
    if not p.exists():
        raise HTTPException(status_code=404, detail="归档 Markdown 文件不存在")
    return FileResponse(path=str(p), filename=p.name, media_type="text/markdown; charset=utf-8")


@app.delete("/api/archives/{summary_id}")
async def delete_archive(summary_id: int):
    ok = digest_service.remove_summary(summary_id)
    if not ok:
        raise HTTPException(status_code=404, detail="归档不存在")
    return {"ok": True}


# ---------- 原始消息预览、手动导入、模拟数据与离线补抓 ----------

@app.get("/api/groups/{group_id}/messages")
async def preview_group_messages(group_id: str, limit: int = 200, include_all: bool = False):
    configured_allowed = config_manager.config.get_allowed_senders(group_id)
    effective_allowed = [] if include_all else configured_allowed
    msgs = db.get_recent_messages(
        group_id, limit=min(3000, max(1, limit)), allowed_senders=effective_allowed
    )
    items = []
    for idx, m in enumerate(msgs, start=1):
        item = dict(m)
        item["floor"] = idx
        item["is_noise"] = _is_pure_noise(m)
        items.append(item)
    return {
        "items": items,
        "sender_whitelist_active": bool(configured_allowed),
        "allowed_senders": configured_allowed,
        "include_all": include_all,
    }


@app.get("/api/groups/{group_id}/members")
async def list_group_members(group_id: str, limit: int = 300):
    """列出该群历史发过言的所有成员（不受成员白名单过滤），供配置成员白名单时勾选。"""
    cfg = config_manager.config
    grp = cfg.get_group(group_id)
    allowed = grp.normalized_allowed_senders() if grp else []
    members = db.get_group_members(group_id, limit=min(1000, max(1, limit)))
    return {
        "group_id": str(group_id),
        "group_name": grp.name if grp else f"群{group_id}",
        "allowed_senders": allowed,
        "members": members,
    }


@app.put("/api/groups/reorder")
async def reorder_whitelist_groups(req: GroupReorderRequest):
    """保存控制台群卡片自定义拖动排序。"""
    cfg = config_manager.config
    by_id = {g.group_id: g for g in cfg.whitelist_groups}
    ordered = []
    seen = set()
    for gid in req.group_ids or []:
        key = str(gid).strip()
        if key in by_id and key not in seen:
            ordered.append(by_id[key])
            seen.add(key)
    for g in cfg.whitelist_groups:
        if g.group_id not in seen:
            ordered.append(g)
            seen.add(g.group_id)
    cfg.whitelist_groups = ordered
    config_manager.save(cfg)
    return {"ok": True, "order": [g.group_id for g in ordered]}


@app.put("/api/groups/{group_id}/allowed-senders")
async def update_group_allowed_senders(group_id: str, req: AllowedSendersUpdateRequest):
    """快捷更新单个群聊的成员白名单并立即生效。"""
    cfg = config_manager.config
    grp = cfg.get_group(group_id)
    if not grp:
        raise HTTPException(status_code=404, detail="未在白名单群聊中找到该群")

    seen = set()
    cleaned: List[str] = []
    for item in req.allowed_senders or []:
        val = str(item).strip()
        if val and val not in seen:
            seen.add(val)
            cleaned.append(val)

    grp.allowed_senders = cleaned
    config_manager.save(cfg)
    return {
        "ok": True,
        "group_id": grp.group_id,
        "group_name": grp.name,
        "allowed_senders": cleaned,
        "stats": db.get_group_stats(grp.group_id, allowed_senders=cleaned, tz_name=cfg.timezone),
    }


@app.post("/api/import/text")
async def import_chat_text(req: ImportTextRequest):
    if not req.raw_text.strip():
        raise HTTPException(status_code=400, detail="导入文本不能为空")
    return digest_service.import_chat_text(
        group_id=req.group_id,
        group_name=req.group_name,
        raw_text=req.raw_text,
        default_date=req.default_date,
    )


@app.post("/api/import/file")
async def import_chat_file(
    group_id: str = Form(...),
    group_name: str = Form(""),
    default_date: Optional[str] = Form(None),
    file: UploadFile = File(...),
):
    raw_bytes = await file.read()
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise HTTPException(status_code=400, detail="无法识别文件编码，请另存为 UTF-8 或 GBK 格式的 TXT 文件")
    return digest_service.import_chat_text(
        group_id=group_id,
        group_name=group_name,
        raw_text=text,
        default_date=default_date or None,
    )


@app.post("/api/demo/seed")
async def seed_demo_data():
    gid, gname, msgs = generate_demo_messages()
    cfg = config_manager.config
    if not cfg.get_group(gid):
        cfg.whitelist_groups.append(
            WhitelistGroup(
                group_id=gid,
                name=gname,
                enabled=True,
                auto_summary=False,
                custom_focus="重点关注效率工具、AI 工程实践与踩坑经验",
            )
        )
        config_manager.save(cfg)
    inserted, skipped = db.save_messages_bulk(msgs)
    return {
        "ok": True,
        "group_id": gid,
        "group_name": gname,
        "inserted": inserted,
        "skipped_duplicate": skipped,
        "total_demo": len(msgs),
    }


@app.post("/api/onebot/pull-history")
async def pull_offline_history(req: PullHistoryRequest, background_tasks: BackgroundTasks):
    if not req.async_mode:
        return await onebot_hub.pull_group_history(
            req.group_id,
            count=req.count,
            max_count=req.max_count,
            anchor_message_id=req.anchor_message_id,
            target_start_ts=req.target_start_ts,
            target_end_ts=req.target_end_ts,
            stop_on_overlap=req.stop_on_overlap,
        )

    if not onebot_hub.is_connected:
        return {"ok": False, "message": "OneBot 尚未连接，无法补抓离线消息"}

    grp = config_manager.config.get_group(req.group_id)
    group_name = grp.name if grp else f"群{req.group_id}"
    mode = "gap" if (req.anchor_message_id or req.target_start_ts) else "catchup"
    task_id = onebot_hub.create_pull_task(req.group_id, group_name, mode=mode)

    async def _runner():
        await onebot_hub.pull_group_history(
            req.group_id,
            count=req.count,
            max_count=req.max_count,
            anchor_message_id=req.anchor_message_id,
            target_start_ts=req.target_start_ts,
            target_end_ts=req.target_end_ts,
            stop_on_overlap=req.stop_on_overlap,
            task_id=task_id,
        )

    background_tasks.add_task(_runner)
    return {"ok": True, "task_id": task_id}


@app.post("/api/onebot/pull-all")
async def pull_all_offline_history(background_tasks: BackgroundTasks):
    if not onebot_hub.is_connected:
        return {"ok": False, "message": "OneBot 尚未连接，无法补抓离线消息"}

    task_id = onebot_hub.create_pull_task("all", "全部监听群", mode="all")

    async def _runner():
        await onebot_hub.pull_all_whitelisted_history(task_id=task_id)

    background_tasks.add_task(_runner)
    return {"ok": True, "task_id": task_id}


@app.get("/api/onebot/pull-tasks/{task_id}")
async def get_pull_task_status(task_id: str):
    task = onebot_hub.pull_tasks.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="补抓任务不存在")
    return task


@app.post("/api/onebot/pull-tasks/{task_id}/cancel")
async def cancel_pull_task(task_id: str):
    ok = onebot_hub.cancel_pull_task(task_id)
    if not ok:
        raise HTTPException(status_code=404, detail="补抓任务不存在")
    return {"ok": True}


@app.post("/api/maintenance/cleanup")
async def manual_cleanup():
    deleted = digest_scheduler.run_cleanup()
    return {"ok": True, "deleted_messages": deleted, "retention_days": config_manager.config.schedule.retention_days}


# ---------- 15 天网盘备份提醒与一键打包导出 ----------

@app.get("/api/backup/status")
async def get_backup_status():
    return _compute_backup_status()


@app.get("/api/backup/export")
async def export_backup_zip(include_raw: bool = True):
    """将全部 Markdown 归档与按群导出的原始聊天记录打包为 .zip，方便一键上传网盘。"""
    buf = io.BytesIO()
    cfg = config_manager.config
    today_str = now_in_tz(cfg.timezone).strftime("%Y-%m-%d")

    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # 1) 打包 archives/ 全部 Markdown 日报
        if ARCHIVES_DIR.exists():
            for md_file in ARCHIVES_DIR.rglob("*.md"):
                rel = md_file.relative_to(ARCHIVES_DIR)
                zf.write(md_file, arcname=str(Path("archives") / rel))

        # 2) 按群导出易读的原始聊天记录 .txt
        if include_raw:
            all_msgs = db.get_all_messages_for_export()
            by_group: Dict[str, List[Dict[str, Any]]] = {}
            for m in all_msgs:
                by_group.setdefault(str(m["group_id"]), []).append(m)

            for gid, msgs in by_group.items():
                grp = cfg.get_group(gid)
                gname = grp.name if grp else f"群{gid}"
                allowed = grp.normalized_allowed_senders() if grp else []
                export_msgs = (
                    db.get_messages(gid, 0, int(time.time()) + 86400, allowed_senders=allowed)
                    if allowed
                    else msgs
                )
                wl_note = f"# 成员白名单过滤已启用（仅导出 {len(allowed)} 位成员，保留被引用回复摘要）" if allowed else ""
                lines = [
                    f"# {gname} ({gid}) 原始聊天记录导出 - {today_str}",
                    f"# 共 {len(export_msgs)} 条消息",
                ]
                if wl_note:
                    lines.append(wl_note)
                lines.append("")
                for m in export_msgs:
                    t_str = fmt_ts(int(m["timestamp"]), "%Y-%m-%d %H:%M:%S", cfg.timezone)
                    sname = m.get("sender_name") or "群友"
                    sid = m.get("sender_id") or ""
                    lines.append(f"{t_str} {sname}({sid})")
                    if m.get("reply_preview"):
                        lines.append(f"[回复 {m['reply_preview']}]")
                    lines.append(str(m.get("content") or ""))
                    lines.append("")
                safe_fname = sanitize_name(f"{gname}_{gid}") + ".txt"
                zf.writestr(f"raw_messages/{safe_fname}", "\n".join(lines).encode("utf-8"))

    buf.seek(0)
    filename = f"QQ群聊备份_{today_str}.zip"
    encoded_name = quote(filename)
    headers = {
        "Content-Disposition": f"attachment; filename=\"qq_digest_backup_{today_str}.zip\"; filename*=UTF-8''{encoded_name}"
    }
    return StreamingResponse(buf, media_type="application/zip", headers=headers)


@app.post("/api/backup/mark-done")
async def mark_backup_done(req: Optional[BackupMarkDoneRequest] = None):
    cfg = config_manager.config
    cfg.schedule.last_backup_ts = int(time.time())
    cfg.schedule.backup_snooze_until_ts = 0
    config_manager.save(cfg)
    deleted = 0
    if req and req.cleanup_after:
        deleted = digest_scheduler.run_cleanup()
    return {"ok": True, "deleted_messages": deleted, "backup": _compute_backup_status()}


@app.post("/api/backup/snooze")
async def snooze_backup_reminder():
    cfg = config_manager.config
    cfg.schedule.backup_snooze_until_ts = int(time.time()) + 86400
    config_manager.save(cfg)
    return {"ok": True, "backup": _compute_backup_status()}


# ---------- 群友 QQ 头像本地缓存代理（走公开接口，不经协议端，0 风控） ----------

VALID_QQ_RE = re.compile(r"^\d{5,13}$")
AVATAR_CACHE_TTL_SEC = 14 * 86400


@app.get("/api/avatar/{qq}")
async def get_qq_avatar(qq: str):
    if not VALID_QQ_RE.match(qq):
        raise HTTPException(status_code=400, detail="无效的 QQ 号")

    AVATARS_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = AVATARS_DIR / f"{qq}.jpg"
    headers = {"Cache-Control": "public, max-age=86400"}

    if cache_file.exists():
        age = time.time() - cache_file.stat().st_mtime
        if age < AVATAR_CACHE_TTL_SEC and cache_file.stat().st_size > 200:
            return FileResponse(path=str(cache_file), media_type="image/jpeg", headers=headers)

    url = f"https://q1.qlogo.cn/g?b=qq&nk={qq}&s=100"
    try:
        async with httpx.AsyncClient(timeout=6.0, follow_redirects=True, trust_env=False) as client:
            resp = await client.get(url)
        ctype = resp.headers.get("content-type", "")
        if resp.status_code == 200 and ctype.startswith("image/") and len(resp.content) > 200:
            cache_file.write_bytes(resp.content)
            return FileResponse(path=str(cache_file), media_type=ctype.split(";")[0], headers=headers)
    except Exception as exc:
        logger.debug("拉取 QQ 头像 %s 失败: %s", qq, exc)

    # 若拉取失败但有旧缓存，降级返回旧缓存
    if cache_file.exists() and cache_file.stat().st_size > 200:
        return FileResponse(path=str(cache_file), media_type="image/jpeg", headers=headers)

    raise HTTPException(status_code=404, detail="头像暂不可用")
