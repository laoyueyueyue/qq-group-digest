from __future__ import annotations

import asyncio
import json
import logging
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from app.config import ConfigManager
from app.database import Database
from app.parsers.onebot_parser import normalize_onebot_group_event, parse_onebot_group_event
from app.services.task_manager import TaskManager
from app.tz import fmt_ts

logger = logging.getLogger("qq_digest.onebot.puller")

STOP_REASON_LABELS = {
    "overlapped_existing": "已与本地已有记录无缝衔接",
    "reached_target_start": "已完整覆盖断层起始时间",
    "gap_backfilled": "已完成离线追赶并回填历史断层",
    "reached_history_end": "已到达协议端可提供的最早记录",
    "no_more_history": "协议端无更多历史记录",
    "cancelled": "已手动停止（已保存已拉取部分）",
    "api_error": "后续翻页接口返回异常",
    "reached_cap": "已达到单次拉取上限，可能仍有断层未覆盖",
}

INCOMPLETE_STOP_REASONS = frozenset({"api_error", "reached_cap", "cancelled"})

DEFAULT_GAP_SCAN_HOURS = 72
DEFAULT_GAP_THRESHOLD_SEC = 1800
MAX_GAPS_PER_GROUP = 12
PAGE_MAX_RETRIES = 3
RETRY_BACKOFF_BASE_SEC = 1.0
EMPTY_GAP_TTL_PROVEN_SEC = 72 * 3600
EMPTY_GAP_TTL_HISTORY_END_SEC = 6 * 3600
MAX_EMPTY_GAP_CACHE_ENTRIES = 500


class HistoryPuller:
    """
    离线消息智能分页补抓与断层回填引擎：
    - 重连前水位快照防实时消息竞态提前刹车
    - 自动扫描近 72 小时本地大断层并锚点回填（配合空时段缓存避免重复无效拉取）
    - 任意页指数退避重试 + 自动降页大小 + alt_cursor / seq-1 边界容错探测
    - 通过 TaskManager 实现按群互斥锁、进度更新、未完全补齐告警与安全取消
    """

    def __init__(
        self,
        *,
        cfg_mgr: ConfigManager,
        get_db: Callable[[], Database],
        is_connected: Callable[[], bool],
        call_action: Callable[[str, Dict[str, Any], float], Awaitable[Optional[Dict[str, Any]]]],
        task_manager: TaskManager,
        media_service: Any = None,
    ):
        self.cfg_mgr = cfg_mgr
        self._get_db = get_db
        self._is_connected = is_connected
        self._call_action = call_action
        self.task_manager = task_manager
        self.media_service = media_service

        self._pre_connect_latest_ts: Dict[str, int] = {}
        self._last_connected_at: int = 0
        self._empty_gap_cache_path: Path = self.cfg_mgr.path.parent / "pull_empty_gaps.json"
        self._empty_gap_cache: Dict[str, Dict[str, Any]] = self._load_empty_gap_cache()

    @staticmethod
    def _to_int_or_str(val: Any) -> Any:
        s = str(val).strip()
        if s and (s.isdigit() or (s.startswith("-") and s[1:].isdigit())):
            return int(s)
        return s

    @staticmethod
    def _shrink_count(current_count: int, initial_count: int) -> int:
        min_floor = 20 if initial_count > 20 else max(5, initial_count // 2)
        return max(min_floor, current_count // 2)

    def _fmt_short_ts(self, ts: int) -> str:
        if not ts:
            return "--"
        return fmt_ts(int(ts), "%m-%d %H:%M", self.cfg_mgr.config.timezone)

    def _is_cancelled(self, task_id: Optional[str], cancel_task_id: Optional[str] = None) -> bool:
        if task_id and self.task_manager.is_cancelled(task_id):
            return True
        if cancel_task_id and cancel_task_id != task_id and self.task_manager.is_cancelled(cancel_task_id):
            return True
        return False

    # ---------- 重连水位快照 ----------

    def record_pre_connect_snapshot(self, group_ids: Optional[List[str]] = None) -> Dict[str, int]:
        """在建立 OneBot 连接、开始接收新实时消息前，记录各白名单群本地最新消息时间戳。"""
        if group_ids is None:
            target_ids = [
                g.group_id
                for g in self.cfg_mgr.config.whitelist_groups
                if g.enabled and g.group_id.isdigit()
            ]
        else:
            target_ids = [str(gid).strip() for gid in group_ids if str(gid).strip()]

        now_ts = int(time.time())
        self._last_connected_at = now_ts
        if not target_ids:
            self._pre_connect_latest_ts = {}
            return {}

        try:
            snapshot = self._get_db().get_latest_timestamps(target_ids)
        except Exception as exc:
            logger.warning("记录重连前各群最新消息水位失败: %s", exc)
            snapshot = {}

        self._pre_connect_latest_ts = {gid: int(snapshot.get(gid, 0)) for gid in target_ids}
        logger.info(
            "已记录重连前各白名单群最新消息水位 (groups=%d, connected_at=%s): %s",
            len(self._pre_connect_latest_ts),
            self._fmt_short_ts(now_ts),
            {gid: self._fmt_short_ts(ts) for gid, ts in self._pre_connect_latest_ts.items()},
        )
        return dict(self._pre_connect_latest_ts)

    def get_pre_connect_latest_ts(self, group_id: str) -> Optional[int]:
        return self._pre_connect_latest_ts.get(str(group_id))

    # ---------- 已确认空断层缓存（不改 SQLite Schema，随配置目录原子落盘） ----------

    @staticmethod
    def _gap_cache_key(group_id: str, gap_start_ts: int, gap_end_ts: int) -> str:
        return f"{group_id}:{int(gap_start_ts)}:{int(gap_end_ts)}"

    def _load_empty_gap_cache(self) -> Dict[str, Dict[str, Any]]:
        try:
            if not self._empty_gap_cache_path.is_file():
                return {}
            raw = json.loads(self._empty_gap_cache_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return {}
            now_ts = int(time.time())
            cleaned: Dict[str, Dict[str, Any]] = {}
            for k, v in raw.items():
                if not isinstance(v, dict):
                    continue
                verified_at = int(v.get("verified_at") or 0)
                ttl = int(v.get("ttl") or EMPTY_GAP_TTL_PROVEN_SEC)
                if verified_at > 0 and now_ts - verified_at < ttl:
                    cleaned[str(k)] = {
                        "verified_at": verified_at,
                        "ttl": ttl,
                        "reason": str(v.get("reason") or ""),
                    }
            return cleaned
        except Exception as exc:
            logger.debug("加载空断层缓存失败，将使用空缓存: %s", exc)
            return {}

    def _save_empty_gap_cache(self) -> None:
        now_ts = int(time.time())
        pruned: Dict[str, Dict[str, Any]] = {}
        for k, v in self._empty_gap_cache.items():
            verified_at = int(v.get("verified_at") or 0)
            ttl = int(v.get("ttl") or EMPTY_GAP_TTL_PROVEN_SEC)
            if verified_at > 0 and now_ts - verified_at < ttl:
                pruned[k] = v

        if len(pruned) > MAX_EMPTY_GAP_CACHE_ENTRIES:
            sorted_items = sorted(
                pruned.items(),
                key=lambda item: int(item[1].get("verified_at") or 0),
                reverse=True,
            )[:MAX_EMPTY_GAP_CACHE_ENTRIES]
            pruned = dict(sorted_items)

        self._empty_gap_cache = pruned
        tmp_path: Optional[Path] = None
        try:
            self._empty_gap_cache_path.parent.mkdir(parents=True, exist_ok=True)
            serialized = json.dumps(pruned, ensure_ascii=False, indent=2)
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(self._empty_gap_cache_path.parent),
                prefix=f".{self._empty_gap_cache_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(serialized)
                tmp.flush()
            os.replace(tmp_path, self._empty_gap_cache_path)
        except Exception as exc:
            logger.debug("保存空断层缓存失败（不影响补抓）: %s", exc)
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass

    def _is_gap_cached_empty(
        self,
        group_id: str,
        gap_start_ts: int,
        gap_end_ts: int,
        *,
        now_ts: Optional[int] = None,
    ) -> bool:
        key = self._gap_cache_key(group_id, gap_start_ts, gap_end_ts)
        entry = self._empty_gap_cache.get(key)
        if not entry:
            return False
        now = int(now_ts if now_ts is not None else time.time())
        verified_at = int(entry.get("verified_at") or 0)
        ttl = int(entry.get("ttl") or EMPTY_GAP_TTL_PROVEN_SEC)
        if verified_at > 0 and now - verified_at < ttl:
            return True
        self._empty_gap_cache.pop(key, None)
        return False

    def _mark_gap_cached_empty(
        self,
        group_id: str,
        gap_start_ts: int,
        gap_end_ts: int,
        *,
        reason: str,
        now_ts: Optional[int] = None,
    ) -> None:
        if reason not in ("reached_target_start", "swept", "reached_history_end", "no_more_history"):
            return
        if gap_end_ts <= gap_start_ts:
            return
        ttl = EMPTY_GAP_TTL_PROVEN_SEC if reason in ("reached_target_start", "swept") else EMPTY_GAP_TTL_HISTORY_END_SEC
        key = self._gap_cache_key(group_id, gap_start_ts, gap_end_ts)
        self._empty_gap_cache[key] = {
            "verified_at": int(now_ts if now_ts is not None else time.time()),
            "ttl": ttl,
            "reason": reason,
        }
        self._save_empty_gap_cache()

    # ---------- 任务管理 ----------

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
                "media_enqueued": 0,
                "media_images": 0,
                "media_audio": 0,
                "max_count": int(self.cfg_mgr.config.onebot.pull_max_count or 10000),
                "earliest_ts": 0,
                "incomplete": False,
                "warning": "",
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

    # ---------- 游标解析与单页重试拉取 ----------

    async def _resolve_anchor_cursors(self, anchor_message_id: Optional[str]) -> Tuple[Any, Any]:
        if not anchor_message_id:
            return None, None
        raw_val = self._to_int_or_str(anchor_message_id)
        try:
            resp = await self._call_action("get_msg", {"message_id": raw_val}, 8.0)
        except Exception as exc:
            logger.warning("定位断层锚点 get_msg(%s) 异常: %s", raw_val, exc)
            resp = None
        if resp and resp.get("status") == "ok":
            data = resp.get("data") or {}
            seq = data.get("message_seq")
            if seq is not None and str(seq).strip() not in ("", "0"):
                seq_val = self._to_int_or_str(seq)
                alt = raw_val if str(raw_val) != str(seq_val) else None
                return seq_val, alt
        return raw_val, None

    def _extract_oldest_seq(self, raw_sorted: List[Dict[str, Any]]) -> Optional[int]:
        seq_vals: List[int] = []
        for m in raw_sorted:
            raw_seq = m.get("message_seq")
            if raw_seq is not None and str(raw_seq).strip() not in ("", "0"):
                norm = self._to_int_or_str(raw_seq)
                if isinstance(norm, int) and norm > 0:
                    seq_vals.append(norm)
        return min(seq_vals) if seq_vals else None

    def _extract_next_cursors(
        self,
        oldest_raw: Dict[str, Any],
        used_cursors: set[str],
        raw_sorted: Optional[List[Dict[str, Any]]] = None,
    ) -> Tuple[Any, Any]:
        cand_seq = oldest_raw.get("message_seq")
        cand_mid = oldest_raw.get("message_id")
        primary_next: Any = None
        backup_next: Any = None

        if cand_seq is not None and str(cand_seq).strip() not in ("", "0"):
            primary_next = self._to_int_or_str(cand_seq)
        if cand_mid is not None and str(cand_mid).strip() not in ("", "0"):
            mid_norm = self._to_int_or_str(cand_mid)
            if primary_next is None:
                primary_next = mid_norm
            elif str(mid_norm) != str(primary_next):
                backup_next = mid_norm

        seq_minus_one: Optional[int] = None
        if isinstance(primary_next, int) and primary_next > 1:
            seq_minus_one = primary_next - 1
        elif raw_sorted:
            oldest_seq = self._extract_oldest_seq(raw_sorted)
            if oldest_seq is not None and oldest_seq > 1:
                seq_minus_one = oldest_seq - 1

        ordered_raw = (
            (primary_next, backup_next, seq_minus_one)
            if primary_next is not None and str(primary_next) not in used_cursors
            else (seq_minus_one, backup_next)
        )
        candidates: List[Any] = []
        seen_cand: set[str] = set()
        for cand in ordered_raw:
            if cand is None:
                continue
            key = str(cand)
            if key in used_cursors or key in seen_cand:
                continue
            seen_cand.add(key)
            candidates.append(cand)

        if not candidates:
            return None, None
        if len(candidates) == 1:
            return candidates[0], None
        return candidates[0], candidates[1]

    def _build_empty_page_probes(
        self,
        *,
        raw_sorted: List[Dict[str, Any]],
        current_cursor: Any,
        alt_cursor: Any,
        used_cursors: set[str],
    ) -> List[Any]:
        probes: List[Any] = []
        seen: set[str] = set()

        def _add(cand: Any) -> None:
            if cand is None:
                return
            key = str(cand)
            if key in used_cursors or key in seen:
                return
            seen.add(key)
            probes.append(cand)

        _add(alt_cursor)
        oldest_seq = self._extract_oldest_seq(raw_sorted)
        if oldest_seq is None and isinstance(current_cursor, int) and current_cursor > 1:
            oldest_seq = current_cursor
        if oldest_seq is not None and oldest_seq > 1:
            _add(oldest_seq - 1)
        return probes

    async def _fetch_history_page(
        self,
        *,
        group_id: str,
        gid_val: Any,
        primary_cursor: Any,
        alt_cursor: Any,
        req_count: int,
        page_num: int,
        max_retries: int,
        task_id: Optional[str],
        cancel_task_id: Optional[str],
        progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """
        带指数退避重试、自动缩小单页 count（如 80 -> 40 -> 20）和 alt_cursor 兜底的单页历史拉取。
        """
        cur_cursor = primary_cursor
        cur_count = max(1, int(req_count))
        last_error = ""
        total_elapsed_ms = 0

        for attempt in range(max_retries + 1):
            if self._is_cancelled(task_id, cancel_task_id):
                return {
                    "ok": False,
                    "resp": None,
                    "used_cursor": cur_cursor,
                    "used_count": cur_count,
                    "retries": attempt,
                    "elapsed_ms": total_elapsed_ms,
                    "error_detail": "任务已手动取消",
                    "cancelled": True,
                }

            if not self._is_connected():
                last_error = "OneBot 连接已断开"
                logger.warning(
                    "群 %s 第 %d 页拉取中止: %s (attempt=%d/%d, cursor=%s)",
                    group_id,
                    page_num,
                    last_error,
                    attempt + 1,
                    max_retries + 1,
                    cur_cursor,
                )
                break

            params: Dict[str, Any] = {"group_id": gid_val, "count": int(cur_count)}
            if cur_cursor is not None:
                params["message_seq"] = cur_cursor

            t0 = time.perf_counter()
            resp: Optional[Dict[str, Any]] = None
            exc_detail = ""
            try:
                resp = await self._call_action("get_group_msg_history", params, 25.0)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                exc_detail = f"{type(exc).__name__}: {exc}"
                resp = None
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            total_elapsed_ms += elapsed_ms

            if resp and resp.get("status") == "ok":
                raw_cnt = len((resp.get("data") or {}).get("messages") or [])
                logger.info(
                    "群 %s 第 %d 页拉取成功 (attempt=%d, cursor=%s, count=%d, returned=%d, elapsed=%dms)",
                    group_id,
                    page_num,
                    attempt + 1,
                    cur_cursor,
                    cur_count,
                    raw_cnt,
                    elapsed_ms,
                )
                return {
                    "ok": True,
                    "resp": resp,
                    "used_cursor": cur_cursor,
                    "used_count": cur_count,
                    "retries": attempt,
                    "elapsed_ms": total_elapsed_ms,
                    "error_detail": "",
                    "cancelled": False,
                }

            if exc_detail:
                last_error = f"调用异常 ({exc_detail})"
            elif resp is None:
                last_error = "请求超时或协议端无响应 (25s)"
            else:
                detail = str(resp.get("wording") or resp.get("message") or resp.get("retcode") or resp)
                last_error = f"协议端返回非 ok ({detail[:160]})"

            if attempt >= max_retries:
                logger.warning(
                    "群 %s 第 %d 页拉取彻底失败 (attempt=%d/%d, cursor=%s, count=%d, elapsed=%dms, err=%s)",
                    group_id,
                    page_num,
                    attempt + 1,
                    max_retries + 1,
                    cur_cursor,
                    cur_count,
                    elapsed_ms,
                    last_error,
                )
                break

            next_count = self._shrink_count(cur_count, req_count)
            next_cursor = cur_cursor
            # 最后一次重试时，若有备用游标（如 message_id）则尝试切换备用游标兜底
            if (
                attempt + 1 == max_retries
                and alt_cursor is not None
                and str(alt_cursor) != str(primary_cursor)
            ):
                next_cursor = alt_cursor

            backoff_sec = RETRY_BACKOFF_BASE_SEC * (2**attempt)
            logger.warning(
                "群 %s 第 %d 页拉取失败 (attempt=%d/%d, cursor=%s, count=%d, elapsed=%dms, err=%s)，"
                "%.1fs 后退避重试 (next_cursor=%s, next_count=%d)",
                group_id,
                page_num,
                attempt + 1,
                max_retries + 1,
                cur_cursor,
                cur_count,
                elapsed_ms,
                last_error,
                backoff_sec,
                next_cursor,
                next_count,
            )

            retry_msg = (
                f"第 {page_num} 页接口异常，{backoff_sec:.0f}s 后降为 {next_count} 条进行第 "
                f"{attempt + 1}/{max_retries} 次重试..."
            )
            self._update_task(task_id, message=retry_msg)
            if progress_cb:
                progress_cb({"message": retry_msg})

            await asyncio.sleep(backoff_sec)
            if self._is_cancelled(task_id, cancel_task_id):
                return {
                    "ok": False,
                    "resp": None,
                    "used_cursor": cur_cursor,
                    "used_count": cur_count,
                    "retries": attempt + 1,
                    "elapsed_ms": total_elapsed_ms,
                    "error_detail": "任务已手动取消",
                    "cancelled": True,
                }

            cur_count = next_count
            cur_cursor = next_cursor

        return {
            "ok": False,
            "resp": None,
            "used_cursor": cur_cursor,
            "used_count": cur_count,
            "retries": max_retries,
            "elapsed_ms": total_elapsed_ms,
            "error_detail": last_error or "翻页接口异常",
            "cancelled": False,
        }

    # ---------- 单次连续分页扫描（供最新追赶与单断层回填共用） ----------

    async def _run_single_pull_pass(
        self,
        *,
        group_id: str,
        gid_val: Any,
        db: Database,
        page_size: int,
        cap: int,
        delay_sec: float,
        anchor_message_id: Optional[str],
        target_start_ts: Optional[int],
        stop_on_overlap: bool,
        overlap_floor_ts: Optional[int],
        task_id: Optional[str],
        cancel_task_id: Optional[str],
        phase_label: str = "",
        base_pages: int = 0,
        base_fetched: int = 0,
        base_inserted: int = 0,
        base_skipped: int = 0,
        base_media_images: int = 0,
        base_media_audio: int = 0,
        base_earliest_ts: int = 0,
        total_cap_display: Optional[int] = None,
        progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        next_cursor: Any = None
        alt_cursor: Any = None
        if anchor_message_id:
            loc_msg = f"{phase_label}正在定位断层锚点消息，准备向前翻页回填..." if phase_label else "正在定位断层锚点消息，准备向前翻页回填..."
            self._update_task(task_id, message=loc_msg)
            if progress_cb:
                progress_cb({"message": loc_msg})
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
        total_media_images = 0
        total_media_audio = 0
        earliest_ts = 0
        latest_ts = 0
        stop_reason = "reached_cap"
        last_error = ""

        effective_page_size = page_size
        clean_streak = 0
        tried_page0_latest_fallback = False
        probe_queue: List[Any] = []
        in_empty_probe = False
        probe_saw_ok_empty = False
        cap_display = total_cap_display or cap

        while total_fetched < cap:
            if self._is_cancelled(task_id, cancel_task_id):
                stop_reason = "cancelled"
                break

            req_count = min(effective_page_size, cap - total_fetched)
            if next_cursor is not None:
                used_cursors.add(str(next_cursor))

            fetch_res = await self._fetch_history_page(
                group_id=group_id,
                gid_val=gid_val,
                primary_cursor=next_cursor,
                alt_cursor=None if in_empty_probe else alt_cursor,
                req_count=req_count,
                page_num=base_pages + pages + 1,
                max_retries=1 if in_empty_probe else PAGE_MAX_RETRIES,
                task_id=task_id,
                cancel_task_id=cancel_task_id,
                progress_cb=progress_cb,
            )

            if fetch_res["used_cursor"] is not None:
                used_cursors.add(str(fetch_res["used_cursor"]))

            if not fetch_res["ok"]:
                if fetch_res["cancelled"]:
                    stop_reason = "cancelled"
                    break

                if in_empty_probe:
                    if probe_queue:
                        next_cursor = probe_queue.pop(0)
                        alt_cursor = None
                        logger.info("群 %s 探针游标调用失败，继续尝试下一个探针游标 %s", group_id, next_cursor)
                        await asyncio.sleep(delay_sec)
                        continue
                    if probe_saw_ok_empty:
                        stop_reason = "reached_history_end"
                        break
                    stop_reason = "api_error"
                    last_error = fetch_res["error_detail"]
                    break

                # 仅第 1 页且指定了锚点游标但主备游标全失败时，回退从最新消息开始翻页
                if pages == 0 and next_cursor is not None and not tried_page0_latest_fallback:
                    tried_page0_latest_fallback = True
                    logger.warning(
                        "群 %s 第 1 页锚点游标 (%s / %s) 均失败，回退为从最新消息开始拉取",
                        group_id,
                        next_cursor,
                        alt_cursor,
                    )
                    next_cursor = None
                    alt_cursor = None
                    continue

                if pages == 0:
                    return {
                        "ok": False,
                        "pages": 0,
                        "fetched": 0,
                        "inserted": 0,
                        "skipped_duplicate": 0,
                        "earliest_ts": 0,
                        "latest_ts": 0,
                        "stop_reason": "api_error",
                        "error_detail": fetch_res["error_detail"],
                        "message": f"协议端返回失败: {fetch_res['error_detail']}",
                    }

                stop_reason = "api_error"
                last_error = fetch_res["error_detail"]
                break

            # 动态调节页大小：重试缩小成功后先保持稳妥页大小，连续 2 页无重试成功再温和回升
            if fetch_res["retries"] > 0 and fetch_res["used_count"] < effective_page_size:
                effective_page_size = fetch_res["used_count"]
                clean_streak = 0
            elif effective_page_size < page_size:
                clean_streak += 1
                if clean_streak >= 2:
                    effective_page_size = min(page_size, effective_page_size * 2)
                    clean_streak = 0

            resp = fetch_res["resp"] or {}
            raw_msgs = (resp.get("data") or {}).get("messages") or []
            if not raw_msgs:
                if in_empty_probe:
                    probe_saw_ok_empty = True
                    if probe_queue:
                        next_cursor = probe_queue.pop(0)
                        alt_cursor = None
                        logger.info("群 %s 探针游标返回空页，继续尝试下一个探针游标 %s", group_id, next_cursor)
                        await asyncio.sleep(delay_sec)
                        continue
                    stop_reason = "reached_history_end"
                    break

                if pages == 0 and alt_cursor is not None and str(alt_cursor) not in used_cursors:
                    logger.info("群 %s 首页主游标返回空页，切换备用游标 %s", group_id, alt_cursor)
                    next_cursor, alt_cursor = alt_cursor, None
                    continue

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
                if not in_empty_probe:
                    probe_queue = self._build_empty_page_probes(
                        raw_sorted=raw_sorted,
                        current_cursor=fetch_res["used_cursor"],
                        alt_cursor=alt_cursor,
                        used_cursors=used_cursors,
                    )
                    in_empty_probe = True
                probe_saw_ok_empty = True

                if probe_queue:
                    probe_cand = probe_queue.pop(0)
                    logger.info(
                        "群 %s 返回 %d 条全重复边界页 (cursor=%s)，尝试向前探测游标 %s",
                        group_id,
                        len(raw_msgs),
                        fetch_res["used_cursor"],
                        probe_cand,
                    )
                    next_cursor = probe_cand
                    alt_cursor = None
                    await asyncio.sleep(delay_sec)
                    continue

                logger.info(
                    "群 %s 连续探测均无新增消息，确认已到达协议端最早历史 (last_cursor=%s)",
                    group_id,
                    fetch_res["used_cursor"],
                )
                stop_reason = "reached_history_end"
                break

            # 拿到新消息后重置空页探测状态
            if in_empty_probe:
                logger.info(
                    "群 %s 边界探测游标 %s 成功命中 %d 条未见消息，继续翻页",
                    group_id,
                    fetch_res["used_cursor"],
                    len(unseen_raw),
                )
                in_empty_probe = False
                probe_saw_ok_empty = False
                probe_queue.clear()

            parsed_page: List[Dict[str, Any]] = []
            media_events: List[Tuple[str, Dict[str, Any]]] = []
            page_min_ts = 0
            page_max_ts = 0
            for m in unseen_raw:
                event_like = normalize_onebot_group_event(m, group_id)
                parsed = parse_onebot_group_event(event_like, lookup_message=_lookup)
                if parsed:
                    parsed["source"] = "onebot_history"
                    parsed_page.append(parsed)
                    media_events.append((str(parsed["message_id"]), event_like))
                    batch_by_id[str(parsed["message_id"])] = parsed
                    ts_val = int(parsed["timestamp"] or 0)
                    if ts_val > 0:
                        page_min_ts = ts_val if page_min_ts == 0 else min(page_min_ts, ts_val)
                        page_max_ts = max(page_max_ts, ts_val)

            inserted, skipped = db.save_messages_bulk(parsed_page)
            page_media_images = 0
            page_media_audio = 0
            if self.media_service is not None and media_events:
                detailed_fn = getattr(self.media_service, "enqueue_event_media_detailed", None)
                for mid_str, ev_like in media_events:
                    if callable(detailed_fn):
                        cnt = detailed_fn(group_id, mid_str, ev_like)
                        page_media_images += int(cnt.get("images") or 0)
                        page_media_audio += int(cnt.get("audio") or 0)
                    else:
                        page_media_images += int(self.media_service.enqueue_event_media(group_id, mid_str, ev_like) or 0)
            pages += 1
            total_fetched += len(unseen_raw)
            total_inserted += inserted
            total_skipped += skipped
            total_media_images += page_media_images
            total_media_audio += page_media_audio
            if page_min_ts > 0:
                earliest_ts = page_min_ts if earliest_ts == 0 else min(earliest_ts, page_min_ts)
            if page_max_ts > 0:
                latest_ts = max(latest_ts, page_max_ts)

            agg_pages = base_pages + pages
            agg_fetched = base_fetched + total_fetched
            agg_inserted = base_inserted + total_inserted
            agg_skipped = base_skipped + total_skipped
            agg_media_images = base_media_images + total_media_images
            agg_media_audio = base_media_audio + total_media_audio
            agg_media_enqueued = agg_media_images + agg_media_audio
            agg_earliest = (
                earliest_ts
                if base_earliest_ts == 0
                else (min(base_earliest_ts, earliest_ts) if earliest_ts > 0 else base_earliest_ts)
            )
            prefix = f"{phase_label}" if phase_label else ""
            media_suffix = f" · 媒体入队 {agg_media_enqueued} 项" if agg_media_enqueued > 0 else ""
            prog_msg = (
                f"{prefix}第 {agg_pages} 页 · 已拉取 {agg_fetched}/{cap_display} 条 · 新增入库 {agg_inserted} 条"
                f"{media_suffix} · 已回溯至 {self._fmt_short_ts(agg_earliest)}"
            )
            self._update_task(
                task_id,
                pages=agg_pages,
                fetched=agg_fetched,
                inserted=agg_inserted,
                skipped_duplicate=agg_skipped,
                media_enqueued=agg_media_enqueued,
                media_images=agg_media_images,
                media_audio=agg_media_audio,
                earliest_ts=agg_earliest,
                message=prog_msg,
            )
            if progress_cb:
                progress_cb(
                    {
                        "pages": agg_pages,
                        "fetched": agg_fetched,
                        "inserted": agg_inserted,
                        "skipped_duplicate": agg_skipped,
                        "media_enqueued": agg_media_enqueued,
                        "media_images": agg_media_images,
                        "media_audio": agg_media_audio,
                        "earliest_ts": agg_earliest,
                        "message": prog_msg,
                    }
                )

            logger.info(
                "群 %s 第 %d 页入库完成: unseen=%d, inserted=%d, skipped=%d, range=%s~%s",
                group_id,
                agg_pages,
                len(unseen_raw),
                inserted,
                skipped,
                self._fmt_short_ts(page_min_ts),
                self._fmt_short_ts(page_max_ts),
            )

            if target_start_ts and page_min_ts > 0 and page_min_ts <= int(target_start_ts):
                stop_reason = "reached_target_start"
                break

            if stop_on_overlap and not target_start_ts and len(parsed_page) > 0 and inserted == 0:
                if overlap_floor_ts is None or (page_min_ts > 0 and page_min_ts <= overlap_floor_ts):
                    stop_reason = "overlapped_existing"
                    break
                logger.info(
                    "群 %s 第 %d 页新增 0 条，但页最早时间 %s 仍晚于重连前水位 %s，继续向前穿透新实时消息",
                    group_id,
                    agg_pages,
                    self._fmt_short_ts(page_min_ts),
                    self._fmt_short_ts(overlap_floor_ts),
                )

            next_cursor, alt_cursor = self._extract_next_cursors(raw_sorted[0], used_cursors, raw_sorted=raw_sorted)
            if next_cursor is None:
                stop_reason = "reached_history_end"
                break

            if total_fetched < cap:
                await asyncio.sleep(delay_sec)

        return {
            "ok": True,
            "pages": pages,
            "fetched": total_fetched,
            "inserted": total_inserted,
            "skipped_duplicate": total_skipped,
            "media_enqueued": total_media_images + total_media_audio,
            "media_images": total_media_images,
            "media_audio": total_media_audio,
            "earliest_ts": earliest_ts,
            "latest_ts": latest_ts,
            "stop_reason": stop_reason,
            "error_detail": last_error,
        }

    # ---------- 对外主入口：单群分页补抓（含近 72 小时断层自动回填） ----------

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
        *,
        min_backfill_ts: Optional[int] = None,
        scan_gaps: bool = True,
        gap_scan_hours: int = DEFAULT_GAP_SCAN_HOURS,
        gap_threshold_sec: int = DEFAULT_GAP_THRESHOLD_SEC,
        cancel_task_id: Optional[str] = None,
        progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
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
                min_backfill_ts=min_backfill_ts,
                scan_gaps=scan_gaps,
                gap_scan_hours=gap_scan_hours,
                gap_threshold_sec=gap_threshold_sec,
                cancel_task_id=cancel_task_id,
                progress_cb=progress_cb,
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
        min_backfill_ts: Optional[int],
        scan_gaps: bool,
        gap_scan_hours: int,
        gap_threshold_sec: int,
        cancel_task_id: Optional[str],
        progress_cb: Optional[Callable[[Dict[str, Any]], None]],
    ) -> Dict[str, Any]:
        if not self._is_connected():
            res = {"ok": False, "message": "OneBot 尚未连接，无法补抓离线消息", "inserted": 0}
            self._update_task(task_id, status="failed", error=res["message"], message=res["message"], result=res)
            return res

        gid = str(group_id).strip()
        db = self._get_db()
        ob_cfg = self.cfg_mgr.config.onebot
        page_size = min(200, max(20, int(count or ob_cfg.pull_history_count or 80)))
        cap = min(10000, max(page_size, int(max_count or ob_cfg.pull_max_count or 10000)))
        delay_sec = max(0.5, float(ob_cfg.pull_page_delay_sec or 1.2))
        gid_val: Any = int(gid) if gid.isdigit() else gid

        self._update_task(task_id, max_count=cap)
        t_start = time.perf_counter()

        is_explicit_gap = bool(anchor_message_id or target_start_ts)
        used_pre_connect_guard = False
        overlap_floor_ts: Optional[int] = None
        if not is_explicit_gap:
            pre_ts = min_backfill_ts if min_backfill_ts is not None else self._pre_connect_latest_ts.get(gid)
            if pre_ts is not None:
                used_pre_connect_guard = True
                if int(pre_ts) > 0:
                    overlap_floor_ts = int(pre_ts)
                elif self._last_connected_at > 0:
                    overlap_floor_ts = max(0, int(self._last_connected_at) - 1)

        logger.info(
            "开始补抓群 %s 历史消息 (explicit_gap=%s, anchor=%s, target_start=%s, overlap_floor=%s, page_size=%d, cap=%d, scan_gaps=%s)",
            gid,
            is_explicit_gap,
            anchor_message_id,
            self._fmt_short_ts(int(target_start_ts or 0)),
            self._fmt_short_ts(int(overlap_floor_ts or 0)),
            page_size,
            cap,
            scan_gaps and not is_explicit_gap,
        )

        total_pages = 0
        total_fetched = 0
        total_inserted = 0
        total_skipped = 0
        total_media_images = 0
        total_media_audio = 0
        earliest_ts = 0
        latest_ts = 0
        stop_reason = "reached_cap"
        last_error = ""
        gaps_detected = 0
        gaps_backfilled = 0
        gaps_inserted = 0
        gaps_skipped_cached = 0
        gaps_incomplete = 0

        try:
            # 阶段 1：常规追赶（或用户指定的单断层回填）
            pass1 = await self._run_single_pull_pass(
                group_id=gid,
                gid_val=gid_val,
                db=db,
                page_size=page_size,
                cap=cap,
                delay_sec=delay_sec,
                anchor_message_id=anchor_message_id,
                target_start_ts=target_start_ts,
                stop_on_overlap=stop_on_overlap,
                overlap_floor_ts=overlap_floor_ts,
                task_id=task_id,
                cancel_task_id=cancel_task_id,
                total_cap_display=cap,
                progress_cb=progress_cb,
            )

            if not pass1["ok"]:
                err_msg = pass1.get("message") or f"协议端返回失败: {pass1.get('error_detail', '')}"
                res = {
                    "ok": False,
                    "group_id": gid,
                    "message": err_msg,
                    "inserted": 0,
                    "fetched": 0,
                    "stop_reason": "api_error",
                    "incomplete": True,
                    "error_detail": pass1.get("error_detail", ""),
                }
                self._update_task(
                    task_id,
                    status="failed",
                    error=err_msg,
                    incomplete=True,
                    warning=err_msg,
                    message=err_msg,
                    result=res,
                )
                return res

            total_pages = int(pass1["pages"])
            total_fetched = int(pass1["fetched"])
            total_inserted = int(pass1["inserted"])
            total_skipped = int(pass1["skipped_duplicate"])
            total_media_images = int(pass1.get("media_images") or 0)
            total_media_audio = int(pass1.get("media_audio") or 0)
            earliest_ts = int(pass1["earliest_ts"])
            latest_ts = int(pass1["latest_ts"])
            stop_reason = str(pass1["stop_reason"])
            last_error = str(pass1.get("error_detail") or "")

            # 若用户手动点击补抓单断层且确认该断层确实无消息，顺手记入空断层缓存
            if (
                is_explicit_gap
                and target_start_ts
                and target_end_ts
                and stop_reason in ("reached_target_start", "reached_history_end", "no_more_history")
                and total_inserted == 0
            ):
                self._mark_gap_cached_empty(gid, int(target_start_ts), int(target_end_ts), reason=stop_reason)

            # 若成功覆盖重连前水位，消耗该群的重连快照，避免后续补抓反复回溯过久
            if used_pre_connect_guard and stop_reason not in INCOMPLETE_STOP_REASONS:
                self._pre_connect_latest_ts.pop(gid, None)

            swept_intervals: List[Tuple[int, int]] = []
            if stop_reason not in ("api_error", "cancelled") and earliest_ts > 0 and latest_ts > 0:
                swept_intervals.append((earliest_ts, latest_ts))

            # 阶段 2：近 48~72 小时本地显著断层自动扫描回填
            if (
                not is_explicit_gap
                and scan_gaps
                and stop_reason not in INCOMPLETE_STOP_REASONS
                and not self._is_cancelled(task_id, cancel_task_id)
                and self._is_connected()
            ):
                now_ts = int(time.time())
                since_ts = max(0, now_ts - max(1, int(gap_scan_hours)) * 3600)
                detected_gaps = db.find_recent_gaps(
                    gid,
                    since_ts=since_ts,
                    min_gap_seconds=gap_threshold_sec,
                    max_gaps=MAX_GAPS_PER_GROUP,
                )
                gaps_detected = len(detected_gaps)

                pending_gaps: List[Dict[str, Any]] = []
                for gap in detected_gaps:
                    gs = int(gap["gap_start_ts"])
                    ge = int(gap["gap_end_ts"])
                    if any(sw_min <= gs and ge <= sw_max for sw_min, sw_max in swept_intervals):
                        self._mark_gap_cached_empty(gid, gs, ge, reason="swept", now_ts=now_ts)
                        gaps_skipped_cached += 1
                        continue
                    if self._is_gap_cached_empty(gid, gs, ge, now_ts=now_ts):
                        gaps_skipped_cached += 1
                        continue
                    pending_gaps.append(gap)

                if detected_gaps:
                    logger.info(
                        "群 %s 近 %dh 扫描发现 %d 处 >=%d 分钟断层（待回填 %d 处，已跳过空时段缓存/已扫描 %d 处）",
                        gid,
                        gap_scan_hours,
                        gaps_detected,
                        gap_threshold_sec // 60,
                        len(pending_gaps),
                        gaps_skipped_cached,
                    )

                gap_stop_override: Optional[str] = None
                for g_idx, gap in enumerate(pending_gaps, start=1):
                    if self._is_cancelled(task_id, cancel_task_id):
                        gap_stop_override = "cancelled"
                        gaps_incomplete += len(pending_gaps) - g_idx + 1
                        break

                    remaining_cap = cap - total_fetched
                    if remaining_cap <= 0:
                        gap_stop_override = "reached_cap"
                        gaps_incomplete += len(pending_gaps) - g_idx + 1
                        break

                    gs = int(gap["gap_start_ts"])
                    ge = int(gap["gap_end_ts"])
                    anchor_mid = gap.get("anchor_message_id")
                    gap_mins = max(1, round((ge - gs) / 60))
                    phase_lbl = f"[断层 {g_idx}/{len(pending_gaps)} · {gap_mins}分钟] "

                    await asyncio.sleep(delay_sec)
                    if self._is_cancelled(task_id, cancel_task_id):
                        gap_stop_override = "cancelled"
                        gaps_incomplete += len(pending_gaps) - g_idx + 1
                        break

                    logger.info(
                        "群 %s 开始自动回填第 %d/%d 处断层: %s ~ %s (%d 分钟, anchor=%s, remaining_cap=%d)",
                        gid,
                        g_idx,
                        len(pending_gaps),
                        self._fmt_short_ts(gs),
                        self._fmt_short_ts(ge),
                        gap_mins,
                        anchor_mid,
                        remaining_cap,
                    )

                    gap_res = await self._run_single_pull_pass(
                        group_id=gid,
                        gid_val=gid_val,
                        db=db,
                        page_size=page_size,
                        cap=remaining_cap,
                        delay_sec=delay_sec,
                        anchor_message_id=anchor_mid,
                        target_start_ts=gs,
                        stop_on_overlap=False,
                        overlap_floor_ts=None,
                        task_id=task_id,
                        cancel_task_id=cancel_task_id,
                        phase_label=phase_lbl,
                        base_pages=total_pages,
                        base_fetched=total_fetched,
                        base_inserted=total_inserted,
                        base_skipped=total_skipped,
                        base_media_images=total_media_images,
                        base_media_audio=total_media_audio,
                        base_earliest_ts=earliest_ts,
                        total_cap_display=cap,
                        progress_cb=progress_cb,
                    )

                    total_pages += int(gap_res.get("pages") or 0)
                    total_fetched += int(gap_res.get("fetched") or 0)
                    total_inserted += int(gap_res.get("inserted") or 0)
                    total_skipped += int(gap_res.get("skipped_duplicate") or 0)
                    total_media_images += int(gap_res.get("media_images") or 0)
                    total_media_audio += int(gap_res.get("media_audio") or 0)
                    g_earliest = int(gap_res.get("earliest_ts") or 0)
                    g_latest = int(gap_res.get("latest_ts") or 0)
                    if g_earliest > 0:
                        earliest_ts = g_earliest if earliest_ts == 0 else min(earliest_ts, g_earliest)
                    if g_latest > 0:
                        latest_ts = max(latest_ts, g_latest)

                    g_reason = str(gap_res.get("stop_reason") or "api_error")
                    if not gap_res.get("ok") or g_reason == "api_error":
                        gaps_incomplete += len(pending_gaps) - g_idx + 1
                        gap_stop_override = "api_error"
                        last_error = str(gap_res.get("error_detail") or gap_res.get("message") or "")
                        break
                    if g_reason == "cancelled":
                        gaps_incomplete += len(pending_gaps) - g_idx + 1
                        gap_stop_override = "cancelled"
                        break
                    if g_reason == "reached_cap":
                        gaps_incomplete += len(pending_gaps) - g_idx + 1
                        gap_stop_override = "reached_cap"
                        break

                    gaps_backfilled += 1
                    g_ins = int(gap_res.get("inserted") or 0)
                    gaps_inserted += g_ins

                    if g_ins == 0:
                        self._mark_gap_cached_empty(gid, gs, ge, reason=g_reason, now_ts=now_ts)
                    elif g_reason == "reached_target_start" and g_earliest > 0 and g_earliest <= gs:
                        # 断层区间已完整扫过：若回填后内部仍残留真正无人发言的子断层，直接记入空缓存
                        sub_gaps = db.find_recent_gaps(
                            gid,
                            since_ts=gs,
                            until_ts=ge,
                            min_gap_seconds=gap_threshold_sec,
                            max_gaps=MAX_GAPS_PER_GROUP,
                        )
                        for sub in sub_gaps:
                            self._mark_gap_cached_empty(
                                gid,
                                int(sub["gap_start_ts"]),
                                int(sub["gap_end_ts"]),
                                reason="reached_target_start",
                                now_ts=now_ts,
                            )

                if gap_stop_override is not None:
                    stop_reason = gap_stop_override
                elif gaps_backfilled > 0 and gaps_inserted > 0:
                    stop_reason = "gap_backfilled"

            incomplete = stop_reason in INCOMPLETE_STOP_REASONS
            if stop_reason == "cancelled":
                task_status = "cancelled"
            elif incomplete:
                task_status = "partial"
            else:
                task_status = "done"

            reason_text = (
                f"已达到单次上限 {cap} 条，可能仍有断层未完全补齐"
                if stop_reason == "reached_cap"
                else STOP_REASON_LABELS.get(stop_reason, stop_reason)
            )

            warning = ""
            if stop_reason in ("api_error", "reached_cap"):
                warning = f"未完全补齐（已保存已拉取部分）：{reason_text}"
                if last_error:
                    warning += f"（{last_error}）"
            elif stop_reason == "cancelled":
                warning = "已手动停止（已保存已拉取部分）"

            total_media_enqueued = total_media_images + total_media_audio
            media_note = ""
            if total_media_enqueued > 0:
                if total_media_images > 0 and total_media_audio > 0:
                    media_note = f" · 后台正在下载 {total_media_enqueued} 项媒体（{total_media_images} 张图片 / {total_media_audio} 条语音）"
                elif total_media_images > 0:
                    media_note = f" · 后台正在下载 {total_media_images} 张图片"
                else:
                    media_note = f" · 后台正在下载 {total_media_audio} 条语音"

            if stop_reason == "cancelled":
                summary_msg = (
                    f"⏹️ 补抓已停止（已保存已拉取部分）· 共 {total_pages} 页："
                    f"拉取 {total_fetched} 条，新增入库 {total_inserted} 条（跳过重复 {total_skipped} 条）{media_note}"
                )
            elif incomplete:
                err_suffix = f"（{last_error}）" if last_error else ""
                summary_msg = (
                    f"⚠️ 补抓未完全补齐（已保存已拉取部分）· 共 {total_pages} 页："
                    f"拉取 {total_fetched} 条，新增入库 {total_inserted} 条（跳过重复 {total_skipped} 条）· {reason_text}{err_suffix}{media_note}"
                )
            else:
                gap_note = f"，自动回填 {gaps_backfilled} 处断层" if (gaps_backfilled > 0 and gaps_inserted > 0) else ""
                summary_msg = (
                    f"补抓完成（共 {total_pages} 页{gap_note}）：拉取 {total_fetched} 条，新增入库 {total_inserted} 条"
                    f"（跳过重复 {total_skipped} 条）· {reason_text}{media_note}"
                )

            elapsed_total_ms = int((time.perf_counter() - t_start) * 1000)
            logger.info(
                "群 %s 补抓结束: status=%s, stop_reason=%s, incomplete=%s, pages=%d, fetched=%d, inserted=%d, "
                "skipped=%d, media_enqueued=%d (img=%d, aud=%d), gaps_detected=%d, gaps_backfilled=%d, gaps_incomplete=%d, elapsed=%dms, err=%s",
                gid,
                task_status,
                stop_reason,
                incomplete,
                total_pages,
                total_fetched,
                total_inserted,
                total_skipped,
                total_media_enqueued,
                total_media_images,
                total_media_audio,
                gaps_detected,
                gaps_backfilled,
                gaps_incomplete,
                elapsed_total_ms,
                last_error or "-",
            )

            result = {
                "ok": True,
                "group_id": gid,
                "pages": total_pages,
                "fetched": total_fetched,
                "inserted": total_inserted,
                "skipped_duplicate": total_skipped,
                "media_enqueued": total_media_enqueued,
                "media_images": total_media_images,
                "media_audio": total_media_audio,
                "earliest_ts": earliest_ts,
                "latest_ts": latest_ts,
                "stop_reason": stop_reason,
                "incomplete": incomplete,
                "warning": warning,
                "error_detail": last_error,
                "gaps_detected": gaps_detected,
                "gaps_backfilled": gaps_backfilled,
                "gaps_inserted": gaps_inserted,
                "gaps_skipped_cached": gaps_skipped_cached,
                "gaps_incomplete": gaps_incomplete,
                "message": summary_msg,
            }
            self._update_task(
                task_id,
                status=task_status,
                pages=total_pages,
                fetched=total_fetched,
                inserted=total_inserted,
                skipped_duplicate=total_skipped,
                media_enqueued=total_media_enqueued,
                media_images=total_media_images,
                media_audio=total_media_audio,
                earliest_ts=earliest_ts,
                incomplete=incomplete,
                warning=warning,
                stop_reason=stop_reason,
                message=summary_msg,
                result=result,
            )
            return result
        except Exception as exc:
            logger.exception("分页补抓离线消息失败 (group=%s): %s", gid, exc)
            err_msg = f"补抓异常: {exc}"
            res = {
                "ok": False,
                "group_id": gid,
                "message": err_msg,
                "inserted": total_inserted,
                "fetched": total_fetched,
                "incomplete": True,
                "warning": err_msg,
                "error_detail": str(exc),
            }
            self._update_task(
                task_id,
                status="failed",
                error=err_msg,
                incomplete=True,
                warning=err_msg,
                message=err_msg,
                result=res,
            )
            return res
        finally:
            self.task_manager.clear_cancel(task_id)

    # ---------- 全部白名单群批量补抓 ----------

    async def pull_all_whitelisted_history(
        self,
        task_id: Optional[str] = None,
        *,
        pre_connect_latest_ts: Optional[Dict[str, int]] = None,
        scan_gaps: bool = True,
        gap_scan_hours: int = DEFAULT_GAP_SCAN_HOURS,
        gap_threshold_sec: int = DEFAULT_GAP_THRESHOLD_SEC,
    ) -> List[Dict[str, Any]]:
        if not self._is_connected():
            err_msg = "OneBot 尚未连接，无法补抓离线消息"
            self._update_task(
                task_id,
                status="failed",
                error=err_msg,
                incomplete=True,
                warning=err_msg,
                message=err_msg,
                result={"ok": False, "groups": [], "fetched": 0, "inserted": 0, "incomplete": True, "message": err_msg},
            )
            self.task_manager.clear_cancel(task_id)
            return []

        targets = [g for g in self.cfg_mgr.config.whitelist_groups if g.enabled and g.group_id.isdigit()]
        results: List[Dict[str, Any]] = []
        total_pages = 0
        total_inserted = 0
        total_fetched = 0
        total_skipped = 0
        total_media_images = 0
        total_media_audio = 0
        total_gaps_backfilled = 0
        incomplete_notes: List[str] = []
        any_cancelled = False

        try:
            for idx, g in enumerate(targets, start=1):
                if self.task_manager.is_cancelled(task_id):
                    any_cancelled = True
                    break

                self._update_task(
                    task_id,
                    pages=total_pages,
                    fetched=total_fetched,
                    inserted=total_inserted,
                    skipped_duplicate=total_skipped,
                    message=f"[{idx}/{len(targets)}] 正在补抓「{g.name}」离线消息...",
                )

                def _on_group_progress(
                    info: Dict[str, Any],
                    _idx: int = idx,
                    _name: str = g.name,
                    _base_pages: int = total_pages,
                    _base_fetched: int = total_fetched,
                    _base_inserted: int = total_inserted,
                    _base_skipped: int = total_skipped,
                ) -> None:
                    update_fields: Dict[str, Any] = {
                        "message": f"[{_idx}/{len(targets)}] 「{_name}」{info.get('message', '')}",
                    }
                    if "pages" in info:
                        update_fields["pages"] = _base_pages + int(info["pages"] or 0)
                    if "fetched" in info:
                        update_fields["fetched"] = _base_fetched + int(info["fetched"] or 0)
                    if "inserted" in info:
                        update_fields["inserted"] = _base_inserted + int(info["inserted"] or 0)
                    if "skipped_duplicate" in info:
                        update_fields["skipped_duplicate"] = _base_skipped + int(info["skipped_duplicate"] or 0)
                    self._update_task(task_id, **update_fields)

                min_ts = (
                    pre_connect_latest_ts.get(g.group_id)
                    if pre_connect_latest_ts is not None
                    else self._pre_connect_latest_ts.get(g.group_id)
                )
                res = await self.pull_group_history(
                    g.group_id,
                    stop_on_overlap=True,
                    min_backfill_ts=min_ts,
                    scan_gaps=scan_gaps,
                    gap_scan_hours=gap_scan_hours,
                    gap_threshold_sec=gap_threshold_sec,
                    cancel_task_id=task_id,
                    progress_cb=_on_group_progress,
                )
                results.append(res)
                total_pages += int(res.get("pages") or 0)
                total_inserted += int(res.get("inserted") or 0)
                total_fetched += int(res.get("fetched") or 0)
                total_skipped += int(res.get("skipped_duplicate") or 0)
                total_media_images += int(res.get("media_images") or 0)
                total_media_audio += int(res.get("media_audio") or 0)
                total_gaps_backfilled += int(res.get("gaps_backfilled") or 0)

                g_reason = str(res.get("stop_reason") or "")
                if g_reason == "cancelled":
                    any_cancelled = True
                    break
                if not res.get("ok") or res.get("incomplete") or g_reason in ("api_error", "reached_cap"):
                    short_reason = "达到单次上限" if g_reason == "reached_cap" else "接口异常"
                    incomplete_notes.append(f"{g.name}({short_reason})")

                if idx < len(targets):
                    await asyncio.sleep(2.0)

            total_media_enqueued = total_media_images + total_media_audio
            media_note = ""
            if total_media_enqueued > 0:
                if total_media_images > 0 and total_media_audio > 0:
                    media_note = f" · 后台正在下载 {total_media_enqueued} 项媒体（{total_media_images} 张图片 / {total_media_audio} 条语音）"
                elif total_media_images > 0:
                    media_note = f" · 后台正在下载 {total_media_images} 张图片"
                else:
                    media_note = f" · 后台正在下载 {total_media_audio} 条语音"

            has_incomplete = bool(incomplete_notes) or any_cancelled
            if any_cancelled and not incomplete_notes:
                status = "cancelled"
                warning = "全部群补抓已手动停止（已保存已拉取部分）"
                done_msg = (
                    f"⏹️ 全部群补抓已手动停止（已保存已拉取部分）· 已完成 {len(results)}/{len(targets)} 个群："
                    f"累计拉取 {total_fetched} 条，新增入库 {total_inserted} 条{media_note}"
                )
            elif incomplete_notes:
                status = "partial"
                warning = f"未完全补齐（已保存已拉取部分）：{'、'.join(incomplete_notes)}"
                done_msg = (
                    f"⚠️ 全部群补抓未完全补齐（已保存已拉取部分）· 共 {len(results)} 个群："
                    f"累计拉取 {total_fetched} 条，新增入库 {total_inserted} 条 · 未补齐：{'、'.join(incomplete_notes)}{media_note}"
                )
            else:
                status = "done"
                warning = ""
                gap_note = f"，自动回填 {total_gaps_backfilled} 处断层" if total_gaps_backfilled > 0 else ""
                done_msg = (
                    f"全部群补抓完成（共 {len(results)} 个群{gap_note}）："
                    f"累计拉取 {total_fetched} 条，新增入库 {total_inserted} 条{media_note}"
                )

            self._update_task(
                task_id,
                status=status,
                pages=total_pages,
                fetched=total_fetched,
                inserted=total_inserted,
                skipped_duplicate=total_skipped,
                media_enqueued=total_media_enqueued,
                media_images=total_media_images,
                media_audio=total_media_audio,
                incomplete=has_incomplete,
                warning=warning,
                message=done_msg,
                result={
                    "ok": True,
                    "groups": results,
                    "pages": total_pages,
                    "fetched": total_fetched,
                    "inserted": total_inserted,
                    "skipped_duplicate": total_skipped,
                    "media_enqueued": total_media_enqueued,
                    "media_images": total_media_images,
                    "media_audio": total_media_audio,
                    "gaps_backfilled": total_gaps_backfilled,
                    "incomplete": has_incomplete,
                    "incomplete_groups": incomplete_notes,
                    "warning": warning,
                    "message": done_msg,
                },
            )
            return results
        finally:
            self.task_manager.clear_cancel(task_id)
