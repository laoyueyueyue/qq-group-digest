from __future__ import annotations

import logging
from contextlib import ExitStack
from datetime import timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.archive import atomic_replace, delete_archive_file, is_archive_path, matches_archive, write_archive_markdown
from app.citations import index_quotes
from app.cleaner import clean_messages, split_into_chunks, with_summary_images
from app.config import ARCHIVES_DIR, ConfigManager, WhitelistGroup
from app.database import Database
from app.llm import LLMClient
from app.parser import parse_imported_text
from app.prompts.defaults import FEATURED_MAP_PROMPT, FEATURED_SUMMARY_PROMPT
from app.services.qa_service import extract_qa_keywords
from app.services.task_manager import TaskCancelledError, TaskManager
from app.tz import day_bounds_ts, fmt_ts, now_in_tz, parse_date_bounds_ts

logger = logging.getLogger("qq_digest.service")

RANGE_MODE_OPTIONS: List[Dict[str, str]] = [
    {"key": "incremental", "label": "增量（未读新消息）", "short": "增量"},
    {"key": "today", "label": "今天全天", "short": "今天全天"},
    {"key": "yesterday", "label": "昨天全天", "short": "昨天全天"},
    {"key": "this_week", "label": "本周汇总（周一至今）", "short": "本周汇总"},
    {"key": "last_week", "label": "上周周报（上周一~周日）", "short": "上周周报"},
    {"key": "3days", "label": "近3天", "short": "近3天"},
    {"key": "7days", "label": "近7天", "short": "近7天"},
    {"key": "custom", "label": "自定义日期范围", "short": "自定义"},
]


class DigestService:
    """核心业务编排层：统一服务于 Web 界面、QQ 私聊指令和定时任务。"""

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        db: Database,
        llm: LLMClient,
        task_manager: Optional[TaskManager] = None,
        archives_dir: Optional[Path] = None,
    ):
        self.cfg_mgr = cfg_mgr
        self.db = db
        self.llm = llm
        self.task_manager = task_manager or TaskManager()
        self.archives_dir = archives_dir or ARCHIVES_DIR

    @property
    def tasks(self) -> Dict[str, Dict[str, Any]]:
        return self.task_manager.list_tasks("summary")

    @staticmethod
    def normalize_range_mode(range_mode: str = "incremental") -> str:
        mode = (range_mode or "incremental").strip().lower()
        if mode in ("incremental", "增量", "新消息", "未读"):
            return "incremental"
        if mode in ("today", "今天", "今日", "今天全天"):
            return "today"
        if mode in ("yesterday", "昨天", "昨日", "昨天全天"):
            return "yesterday"
        if mode in ("this_week", "本周", "本周汇总", "这周"):
            return "this_week"
        if mode in ("last_week", "上周", "上周周报"):
            return "last_week"
        if mode in ("3days", "近3天", "最近3天", "三天"):
            return "3days"
        if mode in ("7days", "近7天", "最近7天", "一周"):
            return "7days"
        if mode in ("custom", "自定义"):
            return "custom"
        return "today"

    def resolve_time_range(
        self,
        group_id: str,
        range_mode: str = "incremental",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Tuple[int, int, str, str]:
        """
        返回 (start_ts, end_ts, summary_date_str, human_label)，严格按配置的独立时区切分自然日/自然周。
        """
        tz_name = self.cfg_mgr.config.timezone
        now = now_in_tz(tz_name)
        now_ts = int(now.timestamp())
        today_start, _ = day_bounds_ts(now)

        mode = self.normalize_range_mode(range_mode)
        if mode == "incremental":
            # 补抓和白名单切换会使待总结消息分布在多个日期，不能按游标裁切。
            return 0, now_ts, now.strftime("%Y-%m-%d"), "保留期内未总结的消息"

        if mode == "today":
            return (
                today_start,
                now_ts,
                now.strftime("%Y-%m-%d"),
                f"{now.strftime('%Y-%m-%d')} 全天至今",
            )

        if mode == "yesterday":
            yday = now - timedelta(days=1)
            s, e = day_bounds_ts(yday)
            return s, e, yday.strftime("%Y-%m-%d"), f"{yday.strftime('%Y-%m-%d')} (昨天)"

        if mode == "this_week":
            monday = now - timedelta(days=now.weekday())
            s, _ = day_bounds_ts(monday)
            return (
                s,
                now_ts,
                now.strftime("%Y-%m-%d"),
                f"{monday.strftime('%Y-%m-%d')} ~ {now.strftime('%Y-%m-%d')} (本周)",
            )

        if mode == "last_week":
            this_monday = now - timedelta(days=now.weekday())
            last_monday = this_monday - timedelta(days=7)
            last_sunday = this_monday - timedelta(days=1)
            s, _ = day_bounds_ts(last_monday)
            _, e = day_bounds_ts(last_sunday)
            return (
                s,
                e,
                last_sunday.strftime("%Y-%m-%d"),
                f"{last_monday.strftime('%Y-%m-%d')} ~ {last_sunday.strftime('%Y-%m-%d')} (上周)",
            )

        if mode == "3days":
            s = now_ts - 3 * 86400
            return s, now_ts, now.strftime("%Y-%m-%d"), "最近 3 天"

        if mode == "7days":
            s = now_ts - 7 * 86400
            return s, now_ts, now.strftime("%Y-%m-%d"), "最近 7 天"

        if mode == "custom" and start_date:
            s, e, s_str, e_str = parse_date_bounds_ts(start_date, end_date, tz_name=tz_name)
            return s, e, e_str, f"{s_str} ~ {e_str}"

        # 默认今天
        return today_start, now_ts, now.strftime("%Y-%m-%d"), f"{now.strftime('%Y-%m-%d')} 全天至今"

    def _summary_input(
        self, group_id: str, mode: str, start_date: Optional[str], end_date: Optional[str],
        allowed_senders: List[str], *, preflight: bool = False,
    ) -> Tuple[int, int, str, str, List[Dict[str, Any]]]:
        start, end, date, label = self.resolve_time_range(group_id, mode, start_date, end_date)
        incremental = self.normalize_range_mode(mode) == "incremental"
        messages = self.db.messages.get_messages(
            group_id, start, end, allowed_senders=allowed_senders, pending_only=incremental,
            include_progress=preflight and not incremental,
        )
        if not preflight and messages:
            self.db.media.enrich_messages_with_transcripts(messages, group_id=group_id)
        if incremental and messages:
            start, end = messages[0]["timestamp"], messages[-1]["timestamp"]
            tz = self.cfg_mgr.config.timezone
            label = f"{fmt_ts(start, '%m-%d %H:%M', tz)} ~ {fmt_ts(end, '%m-%d %H:%M', tz)} (仅未总结消息)"
        return start, end, date, label, messages

    def check_summary_overlap(
        self,
        group_id: str,
        range_mode: str = "incremental",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """总结前预检：统计目标区间消息数、未读增量数以及与已有归档的重叠情况，避免重复烧 Token。"""
        cfg = self.cfg_mgr.config
        grp = cfg.get_group(group_id)
        group_name = grp.name if grp else f"群{group_id}"
        allowed_senders = cfg.get_allowed_senders(group_id)
        norm_mode = self.normalize_range_mode(range_mode)

        start_ts, end_ts, summary_date, label, messages = self._summary_input(
            group_id, norm_mode, start_date, end_date, allowed_senders, preflight=True
        )
        if norm_mode == "incremental":
            pending_messages = pending_in_range = len(messages)
            overlaps = []
        else:
            stats = self.db.get_group_stats(
                group_id, allowed_senders=allowed_senders, tz_name=cfg.timezone
            )
            pending_messages = int(stats["pending_messages"])
            pending_in_range = sum(m["is_pending"] for m in messages)
            overlaps = self.db.find_overlapping_summaries(group_id, start_ts, end_ts)
        # 过滤掉极微小的边界碰擦，仅保留真正覆盖该区间的归档
        significant = []
        for ov in overlaps:
            ov_s = max(start_ts, int(ov["start_ts"]))
            ov_e = min(end_ts, int(ov["end_ts"]))
            if ov_e >= ov_s:
                significant.append(ov)

        # 判断是否需要弹出防呆提醒：
        # 1) 增量模式绝不重叠，不打扰；
        # 2) 今天全天且有新消息时，会智能覆盖更新今日日报，仅当没有新消息时才提醒避免空耗；
        # 3) 昨天 / 本周 / 上周 / 自定义 / 近3天 / 近7天：只要区间内已有归档即提醒。
        should_warn = False
        warning_reason = ""
        if norm_mode == "incremental":
            should_warn = False
        elif norm_mode == "today":
            has_today_arc = any(o.get("range_mode") == "today" and o.get("summary_date") == summary_date for o in significant)
            if has_today_arc and pending_in_range == 0 and messages:
                should_warn = True
                warning_reason = "今天已生成过全天日报，且今天没有待总结的消息，重新生成会重复消耗 Token。"
        elif significant and len(messages) > 0:
            should_warn = True
            dates = list(dict.fromkeys(str(o["summary_date"]) for o in significant))
            dates_preview = "、".join(dates[:4]) + (" 等" if len(dates) > 4 else "")
            if pending_messages > 0:
                warning_reason = (
                    f"所选范围【{label}】内已有 {len(significant)} 份历史归档（涉及 {dates_preview}）。"
                    f"所选范围内有 {pending_in_range} 条待总结消息。改用增量将处理全群当前筛选下的 {pending_messages} 条待总结消息，可能包含范围外的消息。"
                )
            else:
                warning_reason = (
                    f"所选范围【{label}】内已有 {len(significant)} 份历史归档（涉及 {dates_preview}），"
                    f"且当前暂无新的未读消息。重新总结将再次消耗 Token。"
                )

        return {
            "group_id": str(group_id),
            "group_name": group_name,
            "range_mode": norm_mode,
            "time_range": label,
            "message_count": len(messages),
            "pending_messages": pending_messages,
            "pending_in_range": pending_in_range,
            "has_overlap": bool(significant),
            "should_warn": should_warn,
            "warning_reason": warning_reason,
            "overlap_items": [
                {
                    "id": o["id"],
                    "summary_date": o["summary_date"],
                    "range_mode": o.get("range_mode") or "incremental",
                    "message_count": o["message_count"],
                    "start_ts": o["start_ts"],
                    "end_ts": o["end_ts"],
                }
                for o in significant[:8]
            ],
        }

    def create_task(self, group_id: str, group_name: str, range_mode: str) -> str:
        return self.task_manager.create_task(
            kind="summary",
            group_id=group_id,
            group_name=group_name,
            initial_fields={
                "range_mode": range_mode,
                "message": "正在准备读取群聊消息...",
            },
        )

    def get_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        return self.task_manager.get_task(task_id, kind="summary")

    def cancel_task(self, task_id: str) -> bool:
        return self.task_manager.request_cancel(
            task_id,
            cancel_message="正在安全停止总结（已完成的分段结果将保留缓存）...",
        )

    def _update_task(
        self,
        task_id: Optional[str],
        *,
        stage: str,
        current: int,
        total: int,
        message: str,
        status: str = "running",
        result: Optional[Dict[str, Any]] = None,
        error: Optional[str] = None,
    ) -> None:
        self.task_manager.update_task(
            task_id,
            stage=stage,
            current=current,
            total=total,
            message=message,
            status=status,
            result=result,
            error=error,
        )

    async def run_summary(
        self,
        group_id: str,
        range_mode: str = "incremental",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        task_id: Optional[str] = None,
        update_cursor: bool = True,
    ) -> Dict[str, Any]:
        async with self.task_manager.group_lock("summary", str(group_id)):
            return await self._run_summary_locked(
                group_id=group_id,
                range_mode=range_mode,
                start_date=start_date,
                end_date=end_date,
                task_id=task_id,
                update_cursor=update_cursor,
            )

    async def _run_summary_locked(
        self,
        *,
        group_id: str,
        range_mode: str,
        start_date: Optional[str],
        end_date: Optional[str],
        task_id: Optional[str],
        update_cursor: bool,
    ) -> Dict[str, Any]:
        cfg = self.cfg_mgr.config
        grp = cfg.get_group(group_id)
        group_name = grp.name if grp else f"群{group_id}"
        custom_focus = grp.custom_focus if grp else ""
        summary_style = grp.summary_style if grp else "auto"
        allowed_senders = cfg.get_allowed_senders(group_id)

        try:
            if self.task_manager.is_cancelled(task_id):
                raise TaskCancelledError("已手动停止总结任务")

            _, _, summary_date, label, messages = self._summary_input(
                group_id, range_mode, start_date, end_date, allowed_senders
            )
            if not messages:
                if allowed_senders:
                    msg = f"「{group_name}」在【{label}】范围内暂无白名单成员（{len(allowed_senders)} 人）的新消息可总结。"
                else:
                    msg = f"「{group_name}」在【{label}】范围内暂无新消息可总结。"
                self._update_task(task_id, stage="empty", current=1, total=1, message=msg, status="done", result={"empty": True, "message": msg})
                return {"empty": True, "message": msg}

            self._update_task(
                task_id,
                stage="cleaning",
                current=0,
                total=1,
                message=f"已读取 {len(messages)} 条消息，正在去噪与折叠复读...",
            )
            inputs = messages
            if getattr(getattr(cfg, "ocr", None), "include_in_summary", False):
                images = self.db.messages.image_texts(messages)
                inputs = [
                    with_summary_images(m, images.get((str(m["group_id"]), str(m["message_id"])), []))
                    for m in messages
                ]
            cleaned_lines, clean_stats = clean_messages(
                inputs, tz_name=cfg.timezone, featured_senders=grp.featured_senders if grp else None
            )
            if not cleaned_lines:
                msg = f"「{group_name}」的 {len(messages)} 条消息全部为纯表情或噪音，无实质内容可总结。"
                self._update_task(task_id, stage="empty", current=1, total=1, message=msg, status="done", result={"empty": True, "message": msg})
                return {"empty": True, "message": msg}

            chunks = split_into_chunks(
                cleaned_lines,
                max_chars=cfg.llm.chunk_max_chars,
                silence_minutes=cfg.llm.silence_split_minutes,
            )

            def on_progress(stage: str, cur: int, tot: int, text: str) -> None:
                self._update_task(task_id, stage=stage, current=cur, total=tot, message=text)

            # 在分段前标记身份，分段指令也会参与缓存键，避免复用未提炼个人观点的旧笔记。
            has_featured = clean_stats["featured_messages"] > 0
            llm_res = await self.llm.summarize_chunks(
                cfg=cfg.llm,
                group_id=group_id,
                group_name=group_name,
                time_range_label=label,
                chunks=chunks,
                summary_prompt=cfg.summary_prompt + (FEATURED_SUMMARY_PROMPT if has_featured else ""),
                map_prompt=cfg.map_prompt + (FEATURED_MAP_PROMPT if has_featured else ""),
                custom_focus=custom_focus,
                summary_style=summary_style,
                allowed_senders_count=len(allowed_senders),
                on_progress=on_progress,
                should_cancel=lambda: self.task_manager.is_cancelled(task_id),
            )

            if not llm_res.content or not llm_res.content.strip():
                raise ValueError("模型返回空总结，已保留原归档和待总结进度")
            actual_start = int(messages[0]["timestamp"])
            actual_end = int(messages[-1]["timestamp"])
            norm_mode = self.normalize_range_mode(range_mode)
            merge_today = norm_mode == "today"

            if self.task_manager.is_cancelled(task_id):
                raise TaskCancelledError("已手动停止总结任务")
            fields = dict(
                group_name=group_name, start_ts=actual_start, end_ts=actual_end,
                message_count=len(messages), cleaned_count=len(cleaned_lines),
                model=llm_res.model, total_tokens=llm_res.total_tokens, content=llm_res.content,
            )
            # 失败时先回滚数据库，再撤销新文件或恢复原日报。模型调用在事务外完成。
            with ExitStack() as rollback:
                with self.db.conn_mgr.write() as conn:
                    daily = self.db.find_summaries_by_mode(group_id, summary_date, "today") if merge_today else []
                    merged_existing = bool(daily)
                    owned = self._owned_archive(daily[0]) if daily else None
                    previous = owned.read_bytes() if owned else None
                    archive_file = write_archive_markdown(
                        **fields, group_id=group_id, summary_date=summary_date, range_mode=norm_mode,
                        overwrite_daily=merge_today, tz_name=cfg.timezone, archives_dir=self.archives_dir,
                        replace_owned=owned,
                    )
                    if owned:
                        rollback.callback(atomic_replace, owned, previous)
                    else:
                        rollback.callback(archive_file.unlink, missing_ok=True)
                    fields.update(
                        prompt_tokens=llm_res.prompt_tokens, completion_tokens=llm_res.completion_tokens,
                        archive_path=str(archive_file),
                    )
                    if daily:
                        # 旧库若有多份日报，保留较早记录及关联问答。
                        summary_id = self.db.update_summary_record(daily[0]["id"], **fields)
                    else:
                        summary_id = self.db.save_summary_record(
                            **fields, group_id=group_id, summary_date=summary_date, range_mode=norm_mode
                        )
                    self.db.record_coverage(summary_id, group_id, messages, update_cursor)
                    index_quotes(conn, summary_id, llm_res.content, messages, cfg.timezone)
                rollback.pop_all()

            result = {
                "empty": False,
                "summary_id": summary_id,
                "group_id": group_id,
                "group_name": group_name,
                "summary_date": summary_date,
                "range_mode": norm_mode,
                "merged_today": merged_existing,
                "time_range": label,
                "raw_count": len(messages),
                "cleaned_count": len(cleaned_lines),
                "clean_stats": clean_stats,
                "chunks_count": len(chunks),
                "model": llm_res.model,
                "total_tokens": llm_res.total_tokens,
                "duration_ms": llm_res.duration_ms,
                "archive_path": str(archive_file),
                "content": llm_res.content,
                "sender_whitelist_active": bool(allowed_senders),
                "allowed_senders_count": len(allowed_senders),
            }
            done_msg = "已合并更新今天全天总结归档！" if merged_existing else "总结完成并已永久归档！"
            self._update_task(
                task_id,
                stage="done",
                current=1,
                total=1,
                message=done_msg,
                status="done",
                result=result,
            )
            return result
        except TaskCancelledError as exc:
            cancel_msg = str(exc) or "已手动停止总结任务"
            logger.info("总结任务已取消 (%s): %s", group_id, cancel_msg)
            res_cancel = {"empty": True, "cancelled": True, "message": cancel_msg}
            self._update_task(
                task_id,
                stage="cancelled",
                current=1,
                total=1,
                message=cancel_msg,
                status="cancelled",
                result=res_cancel,
            )
            return res_cancel
        except Exception as exc:
            logger.exception("生成总结失败: %s", exc)
            self._update_task(
                task_id,
                stage="error",
                current=1,
                total=1,
                message=f"总结失败：{exc}",
                status="failed",
                error=str(exc),
            )
            raise

    async def run_qa(self, group_id: str, question: str) -> Dict[str, Any]:
        cfg = self.cfg_mgr.config
        grp = cfg.get_group(group_id)
        group_name = grp.name if grp else f"群{group_id}"
        allowed_senders = cfg.get_allowed_senders(group_id)

        keywords = extract_qa_keywords(question)

        retention = cfg.schedule.retention_days
        matched = self.db.search_messages(
            group_id,
            keywords,
            days=retention,
            limit=260,
            allowed_senders=allowed_senders,
        )
        if len(matched) < 15:
            # 关键词太宽泛或没精准命中时，回退取最近 250 条作为上下文
            recent = self.db.get_recent_messages(
                group_id, limit=250, allowed_senders=allowed_senders
            )
            seen_ids = {m["message_id"] for m in matched}
            for m in recent:
                if m["message_id"] not in seen_ids:
                    matched.append(m)
            matched.sort(key=lambda x: (x["timestamp"], x["id"]))

        if not matched:
            if allowed_senders:
                empty_ans = f"「{group_name}」近 {retention} 天内暂无白名单成员（{len(allowed_senders)} 人）的聊天记录，无法回答该问题。"
            else:
                empty_ans = f"「{group_name}」近 {retention} 天内暂无已保存的聊天记录，无法回答该问题。"
            return {
                "answer": empty_ans,
                "matched_count": 0,
                "total_tokens": 0,
                "model": cfg.llm.model,
            }

        self.db.media.enrich_messages_with_transcripts(matched, group_id=group_id)
        cleaned_lines, _ = clean_messages(matched, tz_name=cfg.timezone)
        # 限制问答上下文长度，优先保留最新
        context_lines: List[str] = []
        acc_len = 0
        max_ctx = min(18000, cfg.llm.chunk_max_chars + 4000)
        for ln in reversed(cleaned_lines):
            if acc_len + len(ln.text) + 1 > max_ctx:
                break
            context_lines.append(ln.text)
            acc_len += len(ln.text) + 1
        context_text = "\n".join(reversed(context_lines))

        res = await self.llm.answer_question(
            cfg=cfg.llm,
            group_id=group_id,
            group_name=group_name,
            question=question,
            context_text=context_text,
            retention_days=retention,
        )
        return {
            "answer": res.content,
            "matched_count": len(matched),
            "used_lines": len(context_lines),
            "total_tokens": res.total_tokens,
            "model": res.model,
            "duration_ms": res.duration_ms,
        }

    def import_chat_text(
        self,
        group_id: str,
        group_name: str,
        raw_text: str,
        default_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        gid = str(group_id).strip()
        gname = (group_name or "").strip() or f"群{gid}"
        # 若该群尚未在白名单中，原子增量加入配置方便统一管理与阅读
        cfg = self.cfg_mgr.config
        if not cfg.get_group(gid):
            new_groups = [g.model_dump() for g in cfg.whitelist_groups] + [
                WhitelistGroup(group_id=gid, name=gname, enabled=True, auto_summary=False).model_dump()
            ]
            cfg = self.cfg_mgr.update_partial({"whitelist_groups": new_groups})

        parsed = parse_imported_text(
            raw_text, group_id=gid, default_date=default_date, tz_name=cfg.timezone
        )
        inserted, skipped = self.db.save_messages_bulk(parsed)
        return {
            "group_id": gid,
            "group_name": gname,
            "parsed_count": len(parsed),
            "inserted_count": inserted,
            "skipped_duplicate": skipped,
        }

    def _owned_archive(self, rec: Dict[str, Any]) -> Optional[Path]:
        path = Path(rec["archive_path"])
        if not is_archive_path(path, self.archives_dir) or not path.is_file():
            return None
        if self.db.summaries.shares_file(rec["id"], path):
            return None
        # 外部笔记或已被另一份总结覆盖的文件均保留。
        if not matches_archive(path, rec):
            return None
        return path

    def remove_summary(self, summary_id: int) -> bool:
        with self.db.conn_mgr.write():
            rec = self.db.get_summary_by_id(summary_id)
            if not rec:
                return False
            owned = self._owned_archive(rec)
            self.db.delete_summary(summary_id)
        if owned:
            delete_archive_file(str(owned))
        return True
