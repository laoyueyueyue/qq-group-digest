from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from app.config import ConfigManager
from app.database import Database
from app.parsers.onebot_parser import parse_onebot_group_event
from app.services.task_manager import TaskManager
from app.tz import fmt_ts

logger = logging.getLogger("qq_digest.onebot.puller")

STOP_REASON_LABELS = {
    "overlapped_existing": "已与本地已有记录无缝衔接",
    "reached_target_start": "已完整覆盖断层起始时间",
    "reached_history_end": "已到达协议端可提供的最早记录",
    "no_more_history": "协议端无更多历史记录",
    "cancelled": "已手动停止（此前抓取的消息已保存）",
    "api_error": "后续翻页接口返回异常，已保留前序结果",
}


class HistoryPuller:
    """
    离线消息智能分页补抓与断层回填引擎：
    - 按 message_seq 自动向前翻页，每页温和节流保护大号
    - 通过 TaskManager 实现按群互斥锁、进度更新与随时安全取消
    """

    def __init__(
        self,
        *,
        cfg_mgr: ConfigManager,
        get_db: Callable[[], Database],
        is_connected: Callable[[], bool],
        call_action: Callable[[str, Dict[str, Any], float], Awaitable[Optional[Dict[str, Any]]]],
        task_manager: TaskManager,
    ):
        self.cfg_mgr = cfg_mgr
        self._get_db = get_db
        self._is_connected = is_connected
        self._call_action = call_action
        self.task_manager = task_manager

    @staticmethod
    def _to_int_or_str(val: Any) -> Any:
        s = str(val).strip()
        if s and (s.isdigit() or (s.startswith("-") and s[1:].isdigit())):
            return int(s)
        return s

    def _fmt_short_ts(self, ts: int) -> str:
        if not ts:
            return "--"
        return fmt_ts(int(ts), "%m-%d %H:%M", self.cfg_mgr.config.timezone)

    def create_pull_task(self, group_id: str, group_name: str, mode: str = "catchup") -> str:
        return self.task_manager.create_task(
            kind="pull",
            group_id=str(group_id),
            group_name=group_name,
            id_prefix="pull_",
            initial_fields={
                "mode": mode,
                "pages": 0,
                "fetched": 0,
                "inserted": 0,
                "skipped_duplicate": 0,
                "max_count": int(self.cfg_mgr.config.onebot.pull_max_count or 5000),
                "earliest_ts": 0,
                "message": f"正在准备补抓「{group_name}」离线消息...",
            },
        )

    def get_pull_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        return self.task_manager.get_task(task_id, kind="pull")

    def cancel_pull_task(self, task_id: str) -> bool:
        return self.task_manager.request_cancel(
            task_id,
            cancel_message="正在安全停止补抓（已抓取到的消息均已保存）...",
        )

    def _update_task(self, task_id: Optional[str], **kwargs: Any) -> None:
        self.task_manager.update_task(task_id, **kwargs)

    async def _resolve_anchor_cursors(self, anchor_message_id: Optional[str]) -> Tuple[Any, Any]:
        if not anchor_message_id:
            return None, None
        raw_val = self._to_int_or_str(anchor_message_id)
        resp = await self._call_action("get_msg", {"message_id": raw_val}, 8.0)
        if resp and resp.get("status") == "ok":
            data = resp.get("data") or {}
            seq = data.get("message_seq")
            if seq is not None and str(seq).strip() not in ("", "0"):
                seq_val = self._to_int_or_str(seq)
                alt = raw_val if str(raw_val) != str(seq_val) else None
                return seq_val, alt
        return raw_val, None

    def _extract_next_cursors(self, oldest_raw: Dict[str, Any], used_cursors: set[str]) -> Tuple[Any, Any]:
        cand_seq = oldest_raw.get("message_seq")
        cand_mid = oldest_raw.get("message_id")
        primary_next = None
        backup_next = None

        if cand_seq is not None and str(cand_seq).strip() not in ("", "0"):
            primary_next = self._to_int_or_str(cand_seq)
        if cand_mid is not None and str(cand_mid).strip() not in ("", "0"):
            mid_norm = self._to_int_or_str(cand_mid)
            if primary_next is None:
                primary_next = mid_norm
            elif str(mid_norm) != str(primary_next):
                backup_next = mid_norm

        if primary_next is None or (
            str(primary_next) in used_cursors and (backup_next is None or str(backup_next) in used_cursors)
        ):
            return None, None

        if str(primary_next) in used_cursors and backup_next is not None:
            return backup_next, None
        return primary_next, backup_next

    async def pull_group_history(
        self,
        group_id: str,
        count: Optional[int] = None,
        max_count: Optional[int] = None,
        anchor_message_id: Optional[str] = None,
        target_start_ts: Optional[int] = None,
        target_end_ts: Optional[int] = None,
        stop_on_overlap: bool = True,
        task_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        async with self.task_manager.group_lock("pull", str(group_id)):
            return await self._pull_group_history_locked(
                group_id=group_id,
                count=count,
                max_count=max_count,
                anchor_message_id=anchor_message_id,
                target_start_ts=target_start_ts,
                target_end_ts=target_end_ts,
                stop_on_overlap=stop_on_overlap,
                task_id=task_id,
            )

    async def _pull_group_history_locked(
        self,
        *,
        group_id: str,
        count: Optional[int],
        max_count: Optional[int],
        anchor_message_id: Optional[str],
        target_start_ts: Optional[int],
        target_end_ts: Optional[int],
        stop_on_overlap: bool,
        task_id: Optional[str],
    ) -> Dict[str, Any]:
        if not self._is_connected():
            res = {"ok": False, "message": "OneBot 尚未连接，无法补抓离线消息", "inserted": 0}
            self._update_task(task_id, status="failed", error=res["message"], message=res["message"], result=res)
            return res

        db = self._get_db()
        ob_cfg = self.cfg_mgr.config.onebot
        page_size = min(200, max(20, int(count or ob_cfg.pull_history_count or 80)))
        cap = min(5000, max(page_size, int(max_count or ob_cfg.pull_max_count or 5000)))
        delay_sec = max(0.5, float(ob_cfg.pull_page_delay_sec or 1.2))
        gid_val: Any = int(group_id) if str(group_id).isdigit() else str(group_id)

        self._update_task(task_id, max_count=cap)

        next_cursor: Any = None
        alt_cursor: Any = None
        if anchor_message_id:
            self._update_task(task_id, message="正在定位断层锚点消息，准备向前翻页回填...")
            next_cursor, alt_cursor = await self._resolve_anchor_cursors(anchor_message_id)

        seen_ids: set[str] = set()
        batch_by_id: Dict[str, Dict[str, Any]] = {}
        used_cursors: set[str] = set()

        def _lookup(gid: str, mid: str) -> Optional[Dict[str, Any]]:
            return batch_by_id.get(str(mid)) or db.get_message_by_id(gid, mid)

        pages = 0
        total_fetched = 0
        total_inserted = 0
        total_skipped = 0
        earliest_ts = 0
        latest_ts = 0
        stop_reason = "reached_cap"

        try:
            while total_fetched < cap:
                if self.task_manager.is_cancelled(task_id):
                    stop_reason = "cancelled"
                    break

                req_count = min(page_size, cap - total_fetched)
                params: Dict[str, Any] = {"group_id": gid_val, "count": int(req_count)}
                if next_cursor is not None:
                    params["message_seq"] = next_cursor
                    used_cursors.add(str(next_cursor))

                resp = await self._call_action("get_group_msg_history", params, 25.0)
                if not resp or resp.get("status") != "ok":
                    if pages == 0 and alt_cursor is not None:
                        next_cursor, alt_cursor = alt_cursor, None
                        continue
                    if pages == 0 and next_cursor is not None:
                        next_cursor = None
                        continue
                    if pages == 0:
                        err_msg = f"协议端返回失败: {resp}"
                        res = {"ok": False, "message": err_msg, "inserted": 0}
                        self._update_task(task_id, status="failed", error=err_msg, message=err_msg, result=res)
                        return res
                    stop_reason = "api_error"
                    break

                raw_msgs = (resp.get("data") or {}).get("messages") or []
                if not raw_msgs:
                    stop_reason = "no_more_history"
                    break

                raw_sorted = sorted(
                    raw_msgs,
                    key=lambda m: (
                        int(m.get("time") or 0),
                        int(m.get("message_seq") or 0) if str(m.get("message_seq") or "").lstrip("-").isdigit() else 0,
                    ),
                )

                unseen_raw: List[Dict[str, Any]] = []
                for m in raw_sorted:
                    mid_str = str(m.get("message_id") or "").strip() or f"raw_{m.get('time')}_{m.get('user_id')}_{len(seen_ids)}"
                    if mid_str not in seen_ids:
                        seen_ids.add(mid_str)
                        unseen_raw.append(m)

                if not unseen_raw:
                    if alt_cursor is not None and str(alt_cursor) not in used_cursors:
                        next_cursor, alt_cursor = alt_cursor, None
                        continue
                    stop_reason = "reached_history_end"
                    break

                parsed_page: List[Dict[str, Any]] = []
                page_min_ts = 0
                page_max_ts = 0
                for m in unseen_raw:
                    event_like = dict(m)
                    event_like.setdefault("post_type", "message")
                    event_like.setdefault("message_type", "group")
                    event_like.setdefault("group_id", group_id)
                    parsed = parse_onebot_group_event(event_like, lookup_message=_lookup)
                    if parsed:
                        parsed["source"] = "onebot_history"
                        parsed_page.append(parsed)
                        batch_by_id[str(parsed["message_id"])] = parsed
                        ts_val = int(parsed["timestamp"] or 0)
                        if ts_val > 0:
                            page_min_ts = ts_val if page_min_ts == 0 else min(page_min_ts, ts_val)
                            page_max_ts = max(page_max_ts, ts_val)

                inserted, skipped = db.save_messages_bulk(parsed_page)
                pages += 1
                total_fetched += len(unseen_raw)
                total_inserted += inserted
                total_skipped += skipped
                if page_min_ts > 0:
                    earliest_ts = page_min_ts if earliest_ts == 0 else min(earliest_ts, page_min_ts)
                if page_max_ts > 0:
                    latest_ts = max(latest_ts, page_max_ts)

                self._update_task(
                    task_id,
                    pages=pages,
                    fetched=total_fetched,
                    inserted=total_inserted,
                    skipped_duplicate=total_skipped,
                    earliest_ts=earliest_ts,
                    message=(
                        f"第 {pages} 页 · 已拉取 {total_fetched}/{cap} 条 · 新增入库 {total_inserted} 条 · "
                        f"已回溯至 {self._fmt_short_ts(earliest_ts)}"
                    ),
                )

                if target_start_ts and page_min_ts > 0 and page_min_ts <= int(target_start_ts):
                    stop_reason = "reached_target_start"
                    break
                if stop_on_overlap and not target_start_ts and len(parsed_page) > 0 and inserted == 0:
                    stop_reason = "overlapped_existing"
                    break

                next_cursor, alt_cursor = self._extract_next_cursors(raw_sorted[0], used_cursors)
                if next_cursor is None:
                    stop_reason = "reached_history_end"
                    break

                if total_fetched < cap:
                    await asyncio.sleep(delay_sec)

            reason_text = (
                f"已达到单次上限 {cap} 条"
                if stop_reason == "reached_cap"
                else STOP_REASON_LABELS.get(stop_reason, stop_reason)
            )
            summary_msg = (
                f"补抓完成（共 {pages} 页）：拉取 {total_fetched} 条，新增入库 {total_inserted} 条"
                f"（跳过重复 {total_skipped} 条）· {reason_text}"
            )
            result = {
                "ok": True,
                "group_id": str(group_id),
                "pages": pages,
                "fetched": total_fetched,
                "inserted": total_inserted,
                "skipped_duplicate": total_skipped,
                "earliest_ts": earliest_ts,
                "latest_ts": latest_ts,
                "stop_reason": stop_reason,
                "message": summary_msg,
            }
            self._update_task(
                task_id,
                status="done",
                pages=pages,
                fetched=total_fetched,
                inserted=total_inserted,
                skipped_duplicate=total_skipped,
                earliest_ts=earliest_ts,
                message=summary_msg,
                result=result,
            )
            return result
        except Exception as exc:
            logger.exception("分页补抓离线消息失败: %s", exc)
            err_msg = f"补抓异常: {exc}"
            res = {"ok": False, "message": err_msg, "inserted": total_inserted, "fetched": total_fetched}
            self._update_task(task_id, status="failed", error=err_msg, message=err_msg, result=res)
            return res
        finally:
            self.task_manager.clear_cancel(task_id)

    async def pull_all_whitelisted_history(self, task_id: Optional[str] = None) -> List[Dict[str, Any]]:
        targets = [g for g in self.cfg_mgr.config.whitelist_groups if g.enabled and g.group_id.isdigit()]
        results: List[Dict[str, Any]] = []
        total_inserted = 0
        total_fetched = 0
        for idx, g in enumerate(targets, start=1):
            if self.task_manager.is_cancelled(task_id):
                break
            self._update_task(
                task_id,
                message=f"[{idx}/{len(targets)}] 正在补抓「{g.name}」离线消息...",
            )
            res = await self.pull_group_history(g.group_id, stop_on_overlap=True)
            results.append(res)
            total_inserted += int(res.get("inserted") or 0)
            total_fetched += int(res.get("fetched") or 0)
            if idx < len(targets):
                await asyncio.sleep(2.0)

        done_msg = f"全部群补抓完成（共 {len(results)} 个群）：累计拉取 {total_fetched} 条，新增入库 {total_inserted} 条"
        self._update_task(
            task_id,
            status="done",
            fetched=total_fetched,
            inserted=total_inserted,
            message=done_msg,
            result={"ok": True, "groups": results, "fetched": total_fetched, "inserted": total_inserted, "message": done_msg},
        )
        self.task_manager.clear_cancel(task_id)
        return results
