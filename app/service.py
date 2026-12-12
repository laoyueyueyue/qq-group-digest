from __future__ import annotations

import logging
import re
import time
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from app.archive import delete_archive_file, write_archive_markdown
from app.cleaner import clean_messages, split_into_chunks
from app.config import ConfigManager, WhitelistGroup
from app.database import Database
from app.llm import LLMClient
from app.parser import parse_imported_text

logger = logging.getLogger("qq_digest.service")


class DigestService:
    """核心业务编排层：统一服务于 Web 界面、QQ 私聊指令和定时任务。"""

    def __init__(self, cfg_mgr: ConfigManager, db: Database, llm: LLMClient):
        self.cfg_mgr = cfg_mgr
        self.db = db
        self.llm = llm
        self.tasks: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def normalize_range_mode(range_mode: str = "incremental") -> str:
        mode = (range_mode or "incremental").strip().lower()
        if mode in ("incremental", "增量", "新消息"):
            return "incremental"
        if mode in ("today", "今天", "今日", "今天全天"):
            return "today"
        if mode in ("yesterday", "昨天", "昨日", "昨天全天"):
            return "yesterday"
        if mode in ("3days", "近3天", "最近3天", "三天"):
            return "3days"
        if mode in ("7days", "近7天", "最近7天", "一周", "本周"):
            return "7days"
        if mode == "custom":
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
        返回 (start_ts, end_ts, summary_date_str, human_label)
        """
        now = datetime.now()
        now_ts = int(now.timestamp())
        today_start = int(datetime(now.year, now.month, now.day).timestamp())

        mode = self.normalize_range_mode(range_mode)
        if mode == "incremental":
            last_ts = self.db.get_last_summary_ts(group_id)
            if last_ts > 0 and last_ts < now_ts:
                start_ts = last_ts + 1
                label = f"{datetime.fromtimestamp(start_ts).strftime('%m-%d %H:%M')} ~ {now.strftime('%m-%d %H:%M')} (增量)"
            else:
                start_ts = today_start
                label = f"{now.strftime('%Y-%m-%d')} 00:00 ~ {now.strftime('%H:%M')} (今日)"
            return start_ts, now_ts, now.strftime("%Y-%m-%d"), label

        if mode == "today":
            return (
                today_start,
                now_ts,
                now.strftime("%Y-%m-%d"),
                f"{now.strftime('%Y-%m-%d')} 全天至今",
            )

        if mode == "yesterday":
            yday = now - timedelta(days=1)
            s = int(datetime(yday.year, yday.month, yday.day, 0, 0, 0).timestamp())
            e = int(datetime(yday.year, yday.month, yday.day, 23, 59, 59).timestamp())
            return s, e, yday.strftime("%Y-%m-%d"), f"{yday.strftime('%Y-%m-%d')} (昨天)"

        if mode == "3days":
            s = now_ts - 3 * 86400
            return s, now_ts, now.strftime("%Y-%m-%d"), "最近 3 天"

        if mode == "7days":
            s = now_ts - 7 * 86400
            return s, now_ts, now.strftime("%Y-%m-%d"), "最近 7 天"

        if mode == "custom" and start_date:
            s_dt = datetime.strptime(start_date, "%Y-%m-%d")
            e_dt = datetime.strptime(end_date or start_date, "%Y-%m-%d")
            s = int(datetime(s_dt.year, s_dt.month, s_dt.day, 0, 0, 0).timestamp())
            e = int(datetime(e_dt.year, e_dt.month, e_dt.day, 23, 59, 59).timestamp())
            return s, e, e_dt.strftime("%Y-%m-%d"), f"{start_date} ~ {end_date or start_date}"

        # 默认今天
        return today_start, now_ts, now.strftime("%Y-%m-%d"), f"{now.strftime('%Y-%m-%d')} 全天至今"

    def create_task(self, group_id: str, group_name: str, range_mode: str) -> str:
        task_id = uuid.uuid4().hex[:12]
        self.tasks[task_id] = {
            "task_id": task_id,
            "group_id": group_id,
            "group_name": group_name,
            "range_mode": range_mode,
            "status": "running",
            "stage": "init",
            "current": 0,
            "total": 1,
            "message": "正在准备读取群聊消息...",
            "result": None,
            "error": None,
            "created_at": int(time.time()),
        }
        return task_id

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
        if not task_id or task_id not in self.tasks:
            return
        t = self.tasks[task_id]
        t["stage"] = stage
        t["current"] = current
        t["total"] = total
        t["message"] = message
        t["status"] = status
        if result is not None:
            t["result"] = result
        if error is not None:
            t["error"] = error

    async def run_summary(
        self,
        group_id: str,
        range_mode: str = "incremental",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        task_id: Optional[str] = None,
        update_cursor: bool = True,
    ) -> Dict[str, Any]:
        cfg = self.cfg_mgr.config
        grp = cfg.get_group(group_id)
        group_name = grp.name if grp else f"群{group_id}"
        custom_focus = grp.custom_focus if grp else ""
        summary_style = grp.summary_style if grp else "auto"
        allowed_senders = cfg.get_allowed_senders(group_id)

        try:
            start_ts, end_ts, summary_date, label = self.resolve_time_range(
                group_id, range_mode, start_date, end_date
            )
            messages = self.db.get_messages(
                group_id, start_ts, end_ts, allowed_senders=allowed_senders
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
            cleaned_lines, clean_stats = clean_messages(messages)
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

            llm_res = await self.llm.summarize_chunks(
                cfg=cfg.llm,
                group_id=group_id,
                group_name=group_name,
                time_range_label=label,
                chunks=chunks,
                summary_prompt=cfg.summary_prompt,
                map_prompt=cfg.map_prompt,
                custom_focus=custom_focus,
                summary_style=summary_style,
                allowed_senders_count=len(allowed_senders),
                on_progress=on_progress,
            )

            actual_start = int(messages[0]["timestamp"])
            actual_end = int(messages[-1]["timestamp"])
            norm_mode = self.normalize_range_mode(range_mode)
            merge_today = norm_mode == "today"

            archive_file = write_archive_markdown(
                group_id=group_id,
                group_name=group_name,
                summary_date=summary_date,
                start_ts=actual_start,
                end_ts=actual_end,
                message_count=len(messages),
                cleaned_count=len(cleaned_lines),
                model=llm_res.model,
                total_tokens=llm_res.total_tokens,
                content=llm_res.content,
                range_mode=norm_mode,
                overwrite_daily=merge_today,
            )

            merged_existing = False
            if merge_today:
                existing_today = self.db.find_summaries_by_mode(group_id, summary_date, "today")
                if existing_today:
                    primary = existing_today[0]
                    old_path = primary["archive_path"]
                    summary_id = self.db.update_summary_record(
                        primary["id"],
                        group_name=group_name,
                        start_ts=actual_start,
                        end_ts=actual_end,
                        message_count=len(messages),
                        cleaned_count=len(cleaned_lines),
                        model=llm_res.model,
                        prompt_tokens=llm_res.prompt_tokens,
                        completion_tokens=llm_res.completion_tokens,
                        total_tokens=llm_res.total_tokens,
                        archive_path=str(archive_file),
                        content=llm_res.content,
                    )
                    if old_path and old_path != str(archive_file):
                        delete_archive_file(old_path)
                    # 若历史上同一天存在多条重复 today 记录，一并合并清理
                    for dup in existing_today[1:]:
                        self.db.delete_summary(dup["id"])
                        if dup["archive_path"] != str(archive_file):
                            delete_archive_file(dup["archive_path"])
                    merged_existing = True

            if not merged_existing:
                summary_id = self.db.save_summary_record(
                    group_id=group_id,
                    group_name=group_name,
                    summary_date=summary_date,
                    start_ts=actual_start,
                    end_ts=actual_end,
                    message_count=len(messages),
                    cleaned_count=len(cleaned_lines),
                    model=llm_res.model,
                    prompt_tokens=llm_res.prompt_tokens,
                    completion_tokens=llm_res.completion_tokens,
                    total_tokens=llm_res.total_tokens,
                    archive_path=str(archive_file),
                    content=llm_res.content,
                    range_mode=norm_mode,
                )

            if update_cursor:
                self.db.update_last_summary_ts(group_id, actual_end)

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

        # 简单分词提取关键词（中英文词块）
        raw_tokens = re.findall(r"[A-Za-z0-9_.-]{2,}|[\u4e00-\u9fff]{2,}", question)
        stop_words = {"什么", "怎么", "哪个", "哪些", "一下", "前几天", "昨天", "今天", "群里", "有人", "提到", "那个", "关于", "请问", "可以", "有没有"}
        keywords = [w for w in raw_tokens if w.lower() not in stop_words]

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

        cleaned_lines, _ = clean_messages(matched)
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
        # 若该群尚未在白名单中，自动加入配置方便统一管理与阅读
        cfg = self.cfg_mgr.config
        if not cfg.get_group(gid):
            cfg.whitelist_groups.append(
                WhitelistGroup(group_id=gid, name=gname, enabled=True, auto_summary=False)
            )
            self.cfg_mgr.save(cfg)

        parsed = parse_imported_text(raw_text, group_id=gid, default_date=default_date)
        inserted, skipped = self.db.save_messages_bulk(parsed)
        return {
            "group_id": gid,
            "group_name": gname,
            "parsed_count": len(parsed),
            "inserted_count": inserted,
            "skipped_duplicate": skipped,
        }

    def remove_summary(self, summary_id: int) -> bool:
        rec = self.db.delete_summary(summary_id)
        if not rec:
            return False
        delete_archive_file(rec["archive_path"])
        return True
