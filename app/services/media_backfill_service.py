from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from app.config import ConfigManager, WhitelistGroup
from app.database import Database
from app.onebot.hub import OneBotHub
from app.parsers.onebot_parser import normalize_onebot_group_event
from app.services.media_service import MediaService
from app.services.task_manager import TaskManager
from app.tz import fmt_ts

logger = logging.getLogger("qq_digest.media.backfill")

DEFAULT_BACKFILL_HOURS = 72
MAX_BACKFILL_HOURS = 720
DEFAULT_MAX_HISTORY_PAGES = 80
DEFAULT_MAX_GET_MSG_FALLBACK = 200
DEFAULT_GET_MSG_DELAY_SEC = 0.35


def format_hours_label(hours: int) -> str:
    h = max(1, int(hours))
    if h == 24:
        return "24 小时"
    if h % 24 == 0:
        return f"{h // 24} 天"
    return f"{h} 小时"


class MediaBackfillService:
    """
    近期老消息缺失图片/语音一键补拉服务（0 Token · 严格只读 · 温和节流）：
    1. 用 SQLite 精准定位时间窗内缺少 ready 媒体记录的老消息及 pending/failed 项；
    2. 优先用 get_group_msg_history 按断窗分页批量匹配 message_id 获取新鲜 url/file；
    3. 仅对少数未命中的老消息按节流调用只读 get_msg 兜底；
    4. 接入 TaskManager 实时进度、安全取消，补回语音后自动衔接后台 ASR 转文字。
    """

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        db: Database,
        onebot_hub: OneBotHub,
        media_service: MediaService,
        task_manager: TaskManager,
        *,
        page_delay_sec: Optional[float] = None,
        get_msg_delay_sec: float = DEFAULT_GET_MSG_DELAY_SEC,
        max_history_pages: int = DEFAULT_MAX_HISTORY_PAGES,
        max_get_msg_fallback: int = DEFAULT_MAX_GET_MSG_FALLBACK,
    ):
        self.cfg_mgr = cfg_mgr
        self.db = db
        self.onebot_hub = onebot_hub
        self.media_service = media_service
        self.task_manager = task_manager
        self._page_delay_sec = page_delay_sec
        self.get_msg_delay_sec = max(0.0, float(get_msg_delay_sec))
        self.max_history_pages = max(1, int(max_history_pages))
        self.max_get_msg_fallback = max(0, int(max_get_msg_fallback))

    def _fmt_short_ts(self, ts: int) -> str:
        if not ts:
            return "--"
        return fmt_ts(int(ts), "%m-%d %H:%M", self.cfg_mgr.config.timezone)

    def create_backfill_task(
        self,
        group_id: str,
        group_name: str,
        *,
        hours: int = DEFAULT_BACKFILL_HOURS,
        retry_failed: bool = True,
    ) -> str:
        hours_clean = max(1, min(MAX_BACKFILL_HOURS, int(hours)))
        return self.task_manager.create_task(
            kind="media_backfill",
            group_id=str(group_id or "all"),
            group_name=group_name,
            id_prefix="mbf_",
            initial_fields={
                "hours": hours_clean,
                "retry_failed": bool(retry_failed),
                "groups_total": 1,
                "groups_done": 0,
                "scanned_pages": 0,
                "target_messages": 0,
                "matched_messages": 0,
                "recovered_images": 0,
                "recovered_audio": 0,
                "expired_or_failed": 0,
                "skipped_stickers": 0,
                "already_ready": 0,
                "get_msg_calls": 0,
                "message": f"正在扫描「{group_name}」近 {format_hours_label(hours_clean)} 缺失图片与语音的老消息...",
            },
        )

    def get_backfill_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        return self.task_manager.get_task(task_id, kind="media_backfill")

    def cancel_backfill_task(self, task_id: str) -> bool:
        return self.task_manager.request_cancel(
            task_id,
            cancel_message="正在安全停止媒体补拉（已补回的图片与语音均已保存）...",
        )

    def resolve_target_groups(
        self, group_id: Optional[str] = None
    ) -> Tuple[List[WhitelistGroup], Optional[str]]:
        cfg = self.cfg_mgr.config
        gid = str(group_id or "").strip()
        if not gid or gid.lower() == "all":
            targets = [
                g
                for g in cfg.whitelist_groups
                if g.enabled
                and str(g.group_id).isdigit()
                and (getattr(g, "save_images", True) or getattr(g, "save_audio", True))
            ]
            if not targets:
                return [], "没有已开启图片或语音收纳的白名单 QQ 群"
            return targets, None

        if not gid.isdigit():
            return [], "该群号不是纯数字 QQ 群号（如手动导入群），不支持从 QQ 补拉图片与语音"

        grp = cfg.get_group(gid)
        if grp is None:
            return [], f"群 {gid} 不在白名单配置中，请先在设置页添加"
        if not grp.enabled:
            return [], f"群「{grp.name}」当前已暂停监听，请先启用后再补拉"
        if not getattr(grp, "save_images", True) and not getattr(grp, "save_audio", True):
            return [], f"群「{grp.name}」已同时关闭图片和语音收纳，请先在设置页开启"
        return [grp], None

    async def run_backfill(
        self,
        *,
        group_id: Optional[str] = None,
        hours: int = DEFAULT_BACKFILL_HOURS,
        retry_failed: bool = True,
        task_id: Optional[str] = None,
        max_targets_per_group: int = 2000,
    ) -> Dict[str, Any]:
        hours_clean = max(1, min(MAX_BACKFILL_HOURS, int(hours)))
        lock_key = str(group_id or "all").strip() or "all"

        if not self.onebot_hub.is_connected:
            err = "OneBot 尚未连接，无法补拉缺失图片与语音"
            res = {"ok": False, "message": err, "recovered_images": 0, "recovered_audio": 0}
            self.task_manager.update_task(task_id, status="failed", error=err, message=err, result=res)
            self.task_manager.clear_cancel(task_id)
            return res

        targets, err = self.resolve_target_groups(group_id)
        if err:
            res = {"ok": False, "message": err, "recovered_images": 0, "recovered_audio": 0}
            self.task_manager.update_task(task_id, status="failed", error=err, message=err, result=res)
            self.task_manager.clear_cancel(task_id)
            return res

        async with self.task_manager.group_lock("media_backfill", lock_key):
            return await self._run_backfill_locked(
                targets=targets,
                hours=hours_clean,
                retry_failed=bool(retry_failed),
                task_id=task_id,
                max_targets_per_group=max_targets_per_group,
            )

    async def _run_backfill_locked(
        self,
        *,
        targets: List[WhitelistGroup],
        hours: int,
        retry_failed: bool,
        task_id: Optional[str],
        max_targets_per_group: int,
    ) -> Dict[str, Any]:
        now_ts = int(time.time())
        since_ts = max(0, now_ts - hours * 3600)
        hours_label = format_hours_label(hours)
        ob_cfg = self.cfg_mgr.config.onebot
        page_size = min(200, max(40, int(ob_cfg.pull_history_count or 80)))
        delay_sec = (
            max(0.0, float(self._page_delay_sec))
            if self._page_delay_sec is not None
            else max(0.5, float(ob_cfg.pull_page_delay_sec or 1.2))
        )

        totals = {
            "groups_total": len(targets),
            "groups_done": 0,
            "scanned_pages": 0,
            "target_messages": 0,
            "matched_messages": 0,
            "recovered_images": 0,
            "recovered_audio": 0,
            "expired_or_failed": 0,
            "skipped_stickers": 0,
            "already_ready": 0,
            "get_msg_calls": 0,
        }
        group_summaries: List[Dict[str, Any]] = []
        cancelled = False
        t0 = time.perf_counter()

        def _sync_progress(msg: str) -> None:
            self.task_manager.update_task(
                task_id,
                **totals,
                current=totals["matched_messages"] + totals["expired_or_failed"],
                total=max(1, totals["target_messages"]),
                message=msg,
            )

        try:
            # 预先统计全部目标群待补拉老消息总数，让进度条分母一步到位
            plan: List[Tuple[WhitelistGroup, bool, bool, List[Dict[str, Any]]]] = []
            for grp in targets:
                gid = str(grp.group_id)
                save_img = self.media_service.is_group_image_saving_enabled(gid)
                save_aud = self.media_service.is_group_audio_saving_enabled(gid)
                if not save_img and not save_aud:
                    continue
                rows = self.db.media.find_backfill_targets(
                    gid,
                    since_ts=since_ts,
                    until_ts=now_ts,
                    include_images=save_img,
                    include_audio=save_aud,
                    include_failed=retry_failed,
                    limit=max_targets_per_group,
                )
                totals["target_messages"] += len(rows)
                plan.append((grp, save_img, save_aud, rows))

            if totals["target_messages"] == 0:
                done_msg = f"近 {hours_label} 未发现缺失图片或语音的老消息，所有媒体均已完整收纳"
                res = {
                    "ok": True,
                    "hours": hours,
                    "retry_failed": retry_failed,
                    "cancelled": False,
                    **totals,
                    "groups_done": len(targets),
                    "groups": [],
                    "message": done_msg,
                }
                self.task_manager.update_task(
                    task_id,
                    status="done",
                    **{**totals, "groups_done": len(targets)},
                    current=1,
                    total=1,
                    message=done_msg,
                    result=res,
                )
                return res

            _sync_progress(
                f"近 {hours_label} 共发现 {totals['target_messages']} 条待补拉媒体的老消息，准备分页扫描匹配..."
            )

            for g_idx, (grp, save_img, save_aud, target_rows) in enumerate(plan, start=1):
                if self.task_manager.is_cancelled(task_id):
                    cancelled = True
                    break
                if not self.onebot_hub.is_connected:
                    break

                gid = str(grp.group_id)
                g_prefix = f"[{g_idx}/{len(plan)}] 「{grp.name}」" if len(plan) > 1 else f"「{grp.name}」"
                g_stat = {
                    "group_id": gid,
                    "group_name": grp.name,
                    "target_messages": len(target_rows),
                    "scanned_pages": 0,
                    "matched_messages": 0,
                    "recovered_images": 0,
                    "recovered_audio": 0,
                    "expired_or_failed": 0,
                    "skipped_stickers": 0,
                    "get_msg_calls": 0,
                }
                if not target_rows:
                    totals["groups_done"] += 1
                    group_summaries.append(g_stat)
                    continue

                unmatched: Dict[str, Dict[str, Any]] = {str(r["message_id"]): r for r in target_rows}
                min_target_ts = min(int(r.get("timestamp") or 0) for r in target_rows)
                enabled_types = [t for t, on in (("image", save_img), ("audio", save_aud)) if on]

                # 阶段 1：优先用 get_group_msg_history 按断窗分页批量匹配 message_id
                puller = self.onebot_hub.puller
                gid_val: Any = int(gid) if gid.isdigit() else gid
                next_cursor: Any = None
                alt_cursor: Any = None
                used_cursors: set[str] = set()
                seen_page_mids: set[str] = set()
                pages = 0

                while unmatched and pages < self.max_history_pages:
                    if self.task_manager.is_cancelled(task_id):
                        cancelled = True
                        break
                    if not self.onebot_hub.is_connected:
                        break
                    if next_cursor is not None:
                        used_cursors.add(str(next_cursor))

                    fetch_res = await puller._fetch_history_page(
                        group_id=gid,
                        gid_val=gid_val,
                        primary_cursor=next_cursor,
                        alt_cursor=alt_cursor,
                        req_count=page_size,
                        page_num=pages + 1,
                        max_retries=2,
                        task_id=None,
                        cancel_task_id=task_id,
                    )
                    if fetch_res.get("cancelled"):
                        cancelled = True
                        break
                    if not fetch_res.get("ok"):
                        logger.warning("媒体补拉分页扫描中止 (group=%s, page=%d): %s", gid, pages + 1, fetch_res.get("error_detail"))
                        break

                    if fetch_res.get("used_cursor") is not None:
                        used_cursors.add(str(fetch_res["used_cursor"]))

                    raw_msgs = ((fetch_res.get("resp") or {}).get("data") or {}).get("messages") or []
                    if not raw_msgs:
                        break

                    pages += 1
                    totals["scanned_pages"] += 1
                    g_stat["scanned_pages"] += 1

                    raw_sorted = sorted(
                        raw_msgs,
                        key=lambda m: (
                            int(m.get("time") or 0),
                            int(m.get("message_seq") or 0)
                            if str(m.get("message_seq") or "").lstrip("-").isdigit()
                            else 0,
                        ),
                    )
                    unseen_raw: List[Dict[str, Any]] = []
                    page_min_ts = 0
                    for m in raw_sorted:
                        mid_str = str(m.get("message_id") or "").strip()
                        ts_val = int(m.get("time") or 0)
                        if ts_val > 0:
                            page_min_ts = ts_val if page_min_ts == 0 else min(page_min_ts, ts_val)
                        if mid_str and mid_str not in seen_page_mids:
                            seen_page_mids.add(mid_str)
                            unseen_raw.append(m)

                    if not unseen_raw:
                        break

                    # 匹配命中的老消息并直接下载落盘
                    for m in unseen_raw:
                        if self.task_manager.is_cancelled(task_id):
                            cancelled = True
                            break
                        mid_str = str(m.get("message_id") or "").strip()
                        if not mid_str or mid_str not in unmatched:
                            continue
                        unmatched.pop(mid_str, None)
                        totals["matched_messages"] += 1
                        g_stat["matched_messages"] += 1

                        event_like = normalize_onebot_group_event(m, gid)
                        rec = await self.media_service.recover_event_media(
                            gid,
                            mid_str,
                            event_like,
                            reset_failed=retry_failed,
                        )
                        totals["recovered_images"] += rec["recovered_images"]
                        totals["recovered_audio"] += rec["recovered_audio"]
                        totals["expired_or_failed"] += rec["failed"]
                        totals["skipped_stickers"] += rec["skipped_stickers"]
                        totals["already_ready"] += rec["already_ready"]
                        g_stat["recovered_images"] += rec["recovered_images"]
                        g_stat["recovered_audio"] += rec["recovered_audio"]
                        g_stat["expired_or_failed"] += rec["failed"]
                        g_stat["skipped_stickers"] += rec["skipped_stickers"]

                    _sync_progress(
                        f"{g_prefix}已扫描 {g_stat['scanned_pages']} 页（回溯至 {self._fmt_short_ts(page_min_ts)}）· "
                        f"命中 {totals['matched_messages']}/{totals['target_messages']} 条 · "
                        f"已补回 {totals['recovered_images']} 图 / {totals['recovered_audio']} 语音"
                    )

                    if cancelled or not unmatched:
                        break
                    if min_target_ts > 0 and page_min_ts > 0 and page_min_ts < min_target_ts:
                        break

                    next_cursor, alt_cursor = puller._extract_next_cursors(
                        raw_sorted[0], used_cursors, raw_sorted=raw_sorted
                    )
                    if next_cursor is None:
                        break
                    if delay_sec > 0:
                        await asyncio.sleep(delay_sec)

                # 阶段 2：对历史分页未命中的少数老消息，温和节流调用只读 get_msg 兜底
                if unmatched and not cancelled and self.onebot_hub.is_connected and self.max_get_msg_fallback > 0:
                    fallback_list = list(unmatched.values())[: self.max_get_msg_fallback]
                    logger.info(
                        "群 %s 历史分页扫描完毕，剩余 %d 条未命中老消息进入只读 get_msg 兜底 (上限 %d)",
                        gid,
                        len(unmatched),
                        len(fallback_list),
                    )
                    for idx_fb, row in enumerate(fallback_list, start=1):
                        if self.task_manager.is_cancelled(task_id):
                            cancelled = True
                            break
                        if not self.onebot_hub.is_connected:
                            break
                        mid_str = str(row["message_id"])
                        totals["get_msg_calls"] += 1
                        g_stat["get_msg_calls"] += 1

                        raw_msg = await self.onebot_hub.resolve_msg_readonly(mid_str)
                        if isinstance(raw_msg, dict) and (raw_msg.get("message") or raw_msg.get("raw_message")):
                            totals["matched_messages"] += 1
                            g_stat["matched_messages"] += 1
                            event_like = normalize_onebot_group_event(raw_msg, gid)
                            rec = await self.media_service.recover_event_media(
                                gid,
                                mid_str,
                                event_like,
                                reset_failed=retry_failed,
                            )
                            totals["recovered_images"] += rec["recovered_images"]
                            totals["recovered_audio"] += rec["recovered_audio"]
                            totals["expired_or_failed"] += rec["failed"]
                            totals["skipped_stickers"] += rec["skipped_stickers"]
                            totals["already_ready"] += rec["already_ready"]
                            g_stat["recovered_images"] += rec["recovered_images"]
                            g_stat["recovered_audio"] += rec["recovered_audio"]
                            g_stat["expired_or_failed"] += rec["failed"]
                            g_stat["skipped_stickers"] += rec["skipped_stickers"]
                            if rec["candidates"] == 0:
                                self.db.media.mark_failed_for_message(gid, mid_str, media_types=enabled_types)
                        else:
                            self.db.media.mark_failed_for_message(gid, mid_str, media_types=enabled_types)
                            totals["expired_or_failed"] += 1
                            g_stat["expired_or_failed"] += 1

                        _sync_progress(
                            f"{g_prefix}单条兜底 {idx_fb}/{len(fallback_list)} · "
                            f"已补回 {totals['recovered_images']} 图 / {totals['recovered_audio']} 语音 · "
                            f"已过期/不可拉回 {totals['expired_or_failed']} 项"
                        )
                        if idx_fb < len(fallback_list) and self.get_msg_delay_sec > 0:
                            await asyncio.sleep(self.get_msg_delay_sec)

                totals["groups_done"] += 1
                group_summaries.append(g_stat)

            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            status = "cancelled" if cancelled else "done"
            exp_note = (
                f"，{totals['expired_or_failed']} 项链接已过期或无法拉回"
                if totals["expired_or_failed"] > 0
                else ""
            )
            if cancelled:
                summary_msg = (
                    f"⏹️ 媒体补拉已停止（已保存已补回部分）· 近 {hours_label}："
                    f"命中 {totals['matched_messages']}/{totals['target_messages']} 条老消息，"
                    f"成功补回 {totals['recovered_images']} 张图片 / {totals['recovered_audio']} 条语音{exp_note}"
                )
            else:
                summary_msg = (
                    f"媒体补拉完成（近 {hours_label} · 扫描 {totals['scanned_pages']} 页）："
                    f"命中 {totals['matched_messages']}/{totals['target_messages']} 条老消息，"
                    f"成功补回 {totals['recovered_images']} 张图片 / {totals['recovered_audio']} 条语音{exp_note}"
                )

            logger.info(
                "近期缺失媒体补拉结束: status=%s, hours=%d, targets=%d, matched=%d, img=%d, aud=%d, expired=%d, pages=%d, get_msg=%d, elapsed=%dms",
                status,
                hours,
                totals["target_messages"],
                totals["matched_messages"],
                totals["recovered_images"],
                totals["recovered_audio"],
                totals["expired_or_failed"],
                totals["scanned_pages"],
                totals["get_msg_calls"],
                elapsed_ms,
            )

            result = {
                "ok": True,
                "hours": hours,
                "retry_failed": retry_failed,
                "cancelled": cancelled,
                **totals,
                "groups": group_summaries,
                "message": summary_msg,
            }
            self.task_manager.update_task(
                task_id,
                status=status,
                **totals,
                current=totals["target_messages"] if not cancelled else totals["matched_messages"],
                total=max(1, totals["target_messages"]),
                message=summary_msg,
                result=result,
            )
            return result
        except Exception as exc:
            logger.exception("近期缺失媒体补拉任务异常: %s", exc)
            err_msg = f"媒体补拉异常: {exc}"
            res = {"ok": False, "hours": hours, **totals, "message": err_msg, "error": str(exc)}
            self.task_manager.update_task(
                task_id,
                status="failed",
                **totals,
                error=err_msg,
                message=err_msg,
                result=res,
            )
            return res
        finally:
            self.task_manager.clear_cancel(task_id)
