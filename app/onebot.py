from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

import websockets
from fastapi import WebSocket

from app.config import ConfigManager
from app.database import Database
from app.parser import parse_forward_nodes_to_text, parse_onebot_group_event
from app.service import DigestService
from app.tz import fmt_ts

logger = logging.getLogger("qq_digest.onebot")


class OneBotHub:
    """
    OneBot v11 通信中心：
    - 同时支持反向 WebSocket (NapCat 连本程序) 与正向 WebSocket (本程序连 NapCat)
    - 严格白名单群静默监听入库（代码层面不提供任何向群发送消息的方法，彻底防止误发大群）
    - 内置【大号安全只读模式】硬开关：开启时禁止自动发出任何私聊消息
    - 支持管理员私聊指令触发总结/问答/状态查询/离线补抓
    """

    def __init__(self, cfg_mgr: ConfigManager, db: Database, service: DigestService):
        self.cfg_mgr = cfg_mgr
        self.db = db
        self.service = service

        self._reverse_ws: Optional[WebSocket] = None
        self._forward_ws: Optional[Any] = None
        self._forward_task: Optional[asyncio.Task] = None
        self._pending_actions: Dict[str, asyncio.Future] = {}
        self.pull_tasks: Dict[str, Dict[str, Any]] = {}
        self._pull_cancel_flags: Dict[str, bool] = {}

        self.bot_self_id: str = ""
        self.connected_mode: str = ""
        self.connected_at: int = 0
        self.last_event_at: int = 0
        self.received_group_events: int = 0

    @property
    def is_connected(self) -> bool:
        return self._reverse_ws is not None or self._forward_ws is not None

    def get_status(self) -> Dict[str, Any]:
        cfg = self.cfg_mgr.config.onebot
        return {
            "connected": self.is_connected,
            "mode": self.connected_mode or cfg.mode,
            "configured_mode": cfg.mode,
            "bot_self_id": self.bot_self_id,
            "connected_at": self.connected_at,
            "last_event_at": self.last_event_at,
            "received_group_events": self.received_group_events,
            "safe_readonly_mode": cfg.safe_readonly_mode,
        }

    # ---------- 连接管理 ----------

    async def start_background_if_needed(self) -> None:
        await self.stop_forward_client()
        if self.cfg_mgr.config.onebot.mode == "forward_ws":
            self._forward_task = asyncio.create_task(self._forward_ws_loop())

    async def stop_forward_client(self) -> None:
        if self._forward_task and not self._forward_task.done():
            self._forward_task.cancel()
            try:
                await self._forward_task
            except asyncio.CancelledError:
                pass
        self._forward_task = None
        self._forward_ws = None

    async def handle_reverse_ws(self, ws: WebSocket) -> None:
        """处理 NapCatQQ 作为 WebSocket 客户端连入。"""
        expected_token = (self.cfg_mgr.config.onebot.access_token or "").strip()
        if expected_token:
            auth_header = ws.headers.get("authorization", "")
            query_token = ws.query_params.get("access_token", "")
            bearer = auth_header.replace("Bearer ", "").replace("Token ", "").strip()
            if bearer != expected_token and query_token != expected_token:
                await ws.close(code=1008, reason="Invalid access_token")
                logger.warning("拒绝了一个未通过 access_token 校验的 OneBot 反向 WS 连接")
                return

        await ws.accept()
        self._reverse_ws = ws
        self.connected_mode = "reverse_ws"
        self.connected_at = int(time.time())
        self.bot_self_id = str(ws.headers.get("x-self-id") or self.bot_self_id)
        logger.info("OneBot 反向 WebSocket 已连接 (self_id=%s)", self.bot_self_id or "未知")

        if self.cfg_mgr.config.onebot.auto_pull_history_on_connect:
            asyncio.create_task(self.pull_all_whitelisted_history())

        try:
            while True:
                raw_text = await ws.receive_text()
                await self._on_raw_payload(raw_text)
        except Exception as exc:
            logger.info("OneBot 反向 WebSocket 连接断开: %s", exc)
        finally:
            if self._reverse_ws is ws:
                self._reverse_ws = None
                if not self._forward_ws:
                    self.connected_mode = ""

    async def _forward_ws_loop(self) -> None:
        backoff = 3
        while True:
            cfg = self.cfg_mgr.config.onebot
            if cfg.mode != "forward_ws":
                return
            url = cfg.forward_ws_url.strip()
            headers = {}
            if cfg.access_token.strip():
                headers["Authorization"] = f"Bearer {cfg.access_token.strip()}"
            try:
                async with websockets.connect(url, additional_headers=headers, ping_interval=20) as ws:
                    self._forward_ws = ws
                    self.connected_mode = "forward_ws"
                    self.connected_at = int(time.time())
                    backoff = 3
                    logger.info("已连接到 OneBot 正向 WebSocket: %s", url)
                    if cfg.auto_pull_history_on_connect:
                        asyncio.create_task(self.pull_all_whitelisted_history())

                    async for raw_text in ws:
                        if isinstance(raw_text, str):
                            await self._on_raw_payload(raw_text)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("OneBot 正向 WebSocket 连接中断 (%s)，%ds 后重试", exc, backoff)
                self._forward_ws = None
                if not self._reverse_ws:
                    self.connected_mode = ""
                await asyncio.sleep(backoff)
                backoff = min(20, backoff * 2)

    # ---------- 底层 Action 发送 ----------

    async def call_action(self, action: str, params: Dict[str, Any], timeout: float = 15.0) -> Optional[Dict[str, Any]]:
        """发送 OneBot v11 Action。严禁调用任何群聊发送类 Action。"""
        if action in ("send_group_msg", "send_group_forward_msg"):
            logger.error("安全拦截：本系统禁止向任何 QQ 群发送消息 (%s)", action)
            return None

        echo = uuid.uuid4().hex[:12]
        payload = json.dumps({"action": action, "params": params, "echo": echo}, ensure_ascii=False)

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending_actions[echo] = fut

        try:
            if self._reverse_ws is not None:
                await self._reverse_ws.send_text(payload)
            elif self._forward_ws is not None:
                await self._forward_ws.send(payload)
            else:
                self._pending_actions.pop(echo, None)
                return None

            return await asyncio.wait_for(fut, timeout=timeout)
        except Exception as exc:
            logger.warning("调用 OneBot Action %s 失败: %s", action, exc)
            return None
        finally:
            self._pending_actions.pop(echo, None)

    async def send_private_msg(self, user_id: str, message: str) -> bool:
        """
        安全发送私聊消息：
        1. 若开启【大号安全只读模式】，直接拦截，绝不发出任何 QQ 消息；
        2. 仅允许发给配置好的 admin_qqs 管理员账号。
        """
        cfg = self.cfg_mgr.config.onebot
        if cfg.safe_readonly_mode:
            logger.info("【大号安全只读模式已开启】已拦截私聊自动回复给 %s，请前往本地 Web 面板查看结果。", user_id)
            return False

        uid = str(user_id).strip()
        if uid not in [str(x).strip() for x in cfg.admin_qqs]:
            logger.warning("安全拦截：禁止向非管理员 QQ (%s) 发送私聊消息", uid)
            return False

        # QQ 单条私聊过长可能被风控或截断，限制在 2800 字内
        text = message.strip()
        if len(text) > 2800:
            text = text[:2750] + "\n\n...（完整内容较长，已永久存档，请前往本地 Web 面板查看全文）"

        resp = await self.call_action(
            "send_private_msg",
            {"user_id": int(uid) if uid.isdigit() else uid, "message": text},
            timeout=15.0,
        )
        return bool(resp and resp.get("status") == "ok")

    # ---------- 离线消息智能分页补抓与断层回填 ----------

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
        task_id = f"pull_{uuid.uuid4().hex[:10]}"
        self.pull_tasks[task_id] = {
            "task_id": task_id,
            "group_id": str(group_id),
            "group_name": group_name,
            "mode": mode,
            "status": "running",
            "pages": 0,
            "fetched": 0,
            "inserted": 0,
            "skipped_duplicate": 0,
            "max_count": int(self.cfg_mgr.config.onebot.pull_max_count or 5000),
            "earliest_ts": 0,
            "message": f"正在准备补抓「{group_name}」离线消息...",
            "result": None,
            "error": None,
            "created_at": int(time.time()),
        }
        self._pull_cancel_flags[task_id] = False
        return task_id

    def cancel_pull_task(self, task_id: str) -> bool:
        if task_id not in self.pull_tasks:
            return False
        self._pull_cancel_flags[task_id] = True
        t = self.pull_tasks[task_id]
        if t["status"] == "running":
            t["message"] = "正在安全停止补抓（已抓取到的消息均已保存）..."
        return True

    def _update_pull_task(self, task_id: Optional[str], **kwargs: Any) -> None:
        if not task_id or task_id not in self.pull_tasks:
            return
        self.pull_tasks[task_id].update(kwargs)

    async def _resolve_anchor_cursors(self, anchor_message_id: Optional[str]) -> tuple[Any, Any]:
        """将断层锚点 message_id 解析为 (首选 message_seq, 备用 message_id)。"""
        if not anchor_message_id:
            return None, None
        raw_val = self._to_int_or_str(anchor_message_id)
        resp = await self.call_action("get_msg", {"message_id": raw_val}, timeout=8.0)
        if resp and resp.get("status") == "ok":
            data = resp.get("data") or {}
            seq = data.get("message_seq")
            if seq is not None and str(seq).strip() not in ("", "0"):
                seq_val = self._to_int_or_str(seq)
                alt = raw_val if str(raw_val) != str(seq_val) else None
                return seq_val, alt
        return raw_val, None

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
        """
        智能分页补抓离线消息 / 断层精准回填：
        - 按 message_seq 自动向前翻页，每页温和节流保护大号
        - 最高支持补抓 5000 条
        - 普通补抓（stop_on_overlap=True）：遇到整页均已存在数据库时自动停止
        - 断层回填（提供 anchor_message_id / target_start_ts）：从断层后锚点向前翻页，直到覆盖 target_start_ts
        """
        if not self.is_connected:
            res = {"ok": False, "message": "OneBot 尚未连接，无法补抓离线消息", "inserted": 0}
            self._update_pull_task(task_id, status="failed", error=res["message"], message=res["message"], result=res)
            return res

        ob_cfg = self.cfg_mgr.config.onebot
        page_size = min(200, max(20, int(count or ob_cfg.pull_history_count or 80)))
        cap = min(5000, max(page_size, int(max_count or ob_cfg.pull_max_count or 5000)))
        delay_sec = max(0.5, float(ob_cfg.pull_page_delay_sec or 1.2))
        gid_val: Any = int(group_id) if str(group_id).isdigit() else str(group_id)

        self._update_pull_task(task_id, max_count=cap)

        next_cursor: Any = None
        alt_cursor: Any = None
        if anchor_message_id:
            self._update_pull_task(task_id, message="正在定位断层锚点消息，准备向前翻页回填...")
            next_cursor, alt_cursor = await self._resolve_anchor_cursors(anchor_message_id)

        seen_ids: set[str] = set()
        batch_by_id: Dict[str, Dict[str, Any]] = {}
        used_cursors: set[str] = set()

        def _lookup(gid: str, mid: str) -> Optional[Dict[str, Any]]:
            return batch_by_id.get(str(mid)) or self.db.get_message_by_id(gid, mid)

        pages = 0
        total_fetched = 0
        total_inserted = 0
        total_skipped = 0
        earliest_ts = 0
        latest_ts = 0
        stop_reason = "reached_cap"

        try:
            while total_fetched < cap:
                if task_id and self._pull_cancel_flags.get(task_id):
                    stop_reason = "cancelled"
                    break

                req_count = min(page_size, cap - total_fetched)
                params: Dict[str, Any] = {"group_id": gid_val, "count": int(req_count)}
                if next_cursor is not None:
                    params["message_seq"] = next_cursor
                    used_cursors.add(str(next_cursor))

                resp = await self.call_action("get_group_msg_history", params, timeout=25.0)
                if not resp or resp.get("status") != "ok":
                    # 首次传入锚点失败时尝试备用游标或降级从最新向前翻页
                    if pages == 0 and alt_cursor is not None:
                        next_cursor, alt_cursor = alt_cursor, None
                        continue
                    if pages == 0 and next_cursor is not None:
                        next_cursor = None
                        continue
                    if pages == 0:
                        err_msg = f"协议端返回失败: {resp}"
                        res = {"ok": False, "message": err_msg, "inserted": 0}
                        self._update_pull_task(task_id, status="failed", error=err_msg, message=err_msg, result=res)
                        return res
                    stop_reason = "api_error"
                    break

                raw_msgs = (resp.get("data") or {}).get("messages") or []
                if not raw_msgs:
                    stop_reason = "no_more_history"
                    break

                # 按时间升序排列，确保同页内引用回复能即时解析
                raw_sorted = sorted(
                    raw_msgs,
                    key=lambda m: (
                        int(m.get("time") or 0),
                        int(m.get("message_seq") or 0) if str(m.get("message_seq") or "").lstrip("-").isdigit() else 0,
                    ),
                )

                unseen_raw: List[Dict[str, Any]] = []
                for m in raw_sorted:
                    mid_str = str(m.get("message_id") or "").strip()
                    if not mid_str:
                        mid_str = f"raw_{m.get('time')}_{m.get('user_id')}_{len(seen_ids)}"
                    if mid_str not in seen_ids:
                        seen_ids.add(mid_str)
                        unseen_raw.append(m)

                if not unseen_raw:
                    # 协议端翻页返回完全重复页：若还有备用游标则切换重试一次，否则说明已到历史尽头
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

                inserted, skipped = self.db.save_messages_bulk(parsed_page)
                pages += 1
                total_fetched += len(unseen_raw)
                total_inserted += inserted
                total_skipped += skipped
                if page_min_ts > 0:
                    earliest_ts = page_min_ts if earliest_ts == 0 else min(earliest_ts, page_min_ts)
                if page_max_ts > 0:
                    latest_ts = max(latest_ts, page_max_ts)

                self._update_pull_task(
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

                # 停止条件 1：断层回填已覆盖到目标起点时间
                if target_start_ts and page_min_ts > 0 and page_min_ts <= int(target_start_ts):
                    stop_reason = "reached_target_start"
                    break

                # 停止条件 2：普通续抓模式，整页均已在数据库中，说明离线断层已接上
                if stop_on_overlap and not target_start_ts and len(parsed_page) > 0 and inserted == 0:
                    stop_reason = "overlapped_existing"
                    break

                # 计算下一页向前翻页的游标（取本页最早一条消息）
                oldest = raw_sorted[0]
                cand_seq = oldest.get("message_seq")
                cand_mid = oldest.get("message_id")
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

                if primary_next is None or (str(primary_next) in used_cursors and (backup_next is None or str(backup_next) in used_cursors)):
                    stop_reason = "reached_history_end"
                    break

                if str(primary_next) in used_cursors and backup_next is not None:
                    next_cursor = backup_next
                    alt_cursor = None
                else:
                    next_cursor = primary_next
                    alt_cursor = backup_next

                if total_fetched < cap:
                    await asyncio.sleep(delay_sec)

            reason_labels = {
                "overlapped_existing": "已与本地已有记录无缝衔接",
                "reached_target_start": "已完整覆盖断层起始时间",
                "reached_history_end": "已到达协议端可提供的最早记录",
                "no_more_history": "协议端无更多历史记录",
                "reached_cap": f"已达到单次上限 {cap} 条",
                "cancelled": "已手动停止（此前抓取的消息已保存）",
                "api_error": "后续翻页接口返回异常，已保留前序结果",
            }
            reason_text = reason_labels.get(stop_reason, stop_reason)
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
            self._update_pull_task(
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
            self._update_pull_task(task_id, status="failed", error=err_msg, message=err_msg, result=res)
            return res
        finally:
            if task_id:
                self._pull_cancel_flags.pop(task_id, None)

    async def pull_all_whitelisted_history(self, task_id: Optional[str] = None) -> List[Dict[str, Any]]:
        targets = [g for g in self.cfg_mgr.config.whitelist_groups if g.enabled and g.group_id.isdigit()]
        results: List[Dict[str, Any]] = []
        total_inserted = 0
        total_fetched = 0
        for idx, g in enumerate(targets, start=1):
            if task_id and self._pull_cancel_flags.get(task_id):
                break
            self._update_pull_task(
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
        self._update_pull_task(
            task_id,
            status="done",
            fetched=total_fetched,
            inserted=total_inserted,
            message=done_msg,
            result={"ok": True, "groups": results, "fetched": total_fetched, "inserted": total_inserted, "message": done_msg},
        )
        if task_id:
            self._pull_cancel_flags.pop(task_id, None)
        return results

    # ---------- 事件分发 ----------

    async def _on_raw_payload(self, raw_text: str) -> None:
        try:
            data = json.loads(raw_text)
        except Exception:
            return

        # 1) 匹配 Action 回执
        echo = data.get("echo")
        if echo and str(echo) in self._pending_actions:
            fut = self._pending_actions[str(echo)]
            if not fut.done():
                fut.set_result(data)
            return

        if data.get("self_id"):
            self.bot_self_id = str(data["self_id"])

        post_type = data.get("post_type")
        if post_type == "meta_event":
            return

        self.last_event_at = int(time.time())
        await self.handle_event(data)

    async def handle_event(self, event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """供实时 WebSocket 与自动化测试复用的统一事件处理入口。"""
        post_type = event.get("post_type")

        # 1) 白名单群消息（含自己发出的 message_sent）/ 群文件静默入库（0 Token）
        if (post_type in ("message", "message_sent") and event.get("message_type") == "group") or (
            post_type == "notice" and event.get("notice_type") == "group_upload"
        ):
            group_id = str(event.get("group_id") or "").strip()
            if not self.cfg_mgr.config.is_group_whitelisted(group_id):
                return {"action": "ignored_not_whitelisted"}

            parsed = parse_onebot_group_event(event, lookup_message=self.db.get_message_by_id)
            if not parsed:
                return {"action": "ignored_empty"}

            # 若为合并转发记录且已连接，尝试展开其中文本（失败则保留占位）
            if parsed["msg_type"] == "forward" and self.is_connected and not self.cfg_mgr.config.onebot.safe_readonly_mode:
                await self._try_expand_forward(event, parsed)

            inserted = self.db.save_message(**parsed)
            if inserted:
                self.received_group_events += 1
            return {"action": "saved_group_msg", "inserted": inserted, "group_id": group_id}

        # 2) 管理员私聊指令
        if post_type == "message" and event.get("message_type") == "private":
            sender_id = str(event.get("user_id") or "").strip()
            admins = [str(x).strip() for x in self.cfg_mgr.config.onebot.admin_qqs]
            if sender_id not in admins:
                return {"action": "ignored_non_admin_private"}

            raw_msg = self._extract_plain_text(event)
            if not raw_msg:
                return {"action": "ignored_empty_private"}

            asyncio.create_task(self._handle_admin_command(sender_id, raw_msg))
            return {"action": "dispatched_admin_command", "command": raw_msg}

        return None

    async def _try_expand_forward(self, event: Dict[str, Any], parsed: Dict[str, Any]) -> None:
        raw_msg = event.get("message")
        if not isinstance(raw_msg, list):
            return
        for seg in raw_msg:
            if seg.get("type") == "forward":
                fid = str((seg.get("data") or {}).get("id") or "")
                if fid:
                    resp = await self.call_action("get_forward_msg", {"id": fid}, timeout=10.0)
                    nodes = ((resp or {}).get("data") or {}).get("messages") or []
                    if nodes:
                        expanded = parse_forward_nodes_to_text(nodes)
                        if expanded:
                            parsed["content"] = f"[合并转发聊天记录展开]\n{expanded}"
                break

    @staticmethod
    def _extract_plain_text(event: Dict[str, Any]) -> str:
        msg = event.get("message")
        if isinstance(msg, list):
            return "".join(
                str((s.get("data") or {}).get("text") or "")
                for s in msg
                if s.get("type") == "text"
            ).strip()
        return str(event.get("raw_message") or msg or "").strip()

    async def _handle_admin_command(self, admin_qq: str, text: str) -> None:
        cmd = text.lstrip("/！!").strip()
        cfg = self.cfg_mgr.config

        if cmd in ("帮助", "help", "菜单"):
            help_txt = (
                "【QQ 群聊智能总结助手 · 指令说明】\n"
                "1. 总结 群名 [今天|昨天|近3天|近7天|增量]\n"
                "   例：总结 技术群  或  总结 技术群 今天\n"
                "2. 问 群名 你的问题\n"
                "   例：问 技术群 昨天说的代理工具叫什么\n"
                "3. 补抓 群名（补拉关机漏收的历史消息）\n"
                "4. 状态（查看各群消息统计与 Token 消耗）"
            )
            await self.send_private_msg(admin_qq, help_txt)
            return

        if cmd in ("状态", "status"):
            lines = ["【监听群聊状态】"]
            for g in cfg.whitelist_groups:
                allowed = g.normalized_allowed_senders()
                st = self.db.get_group_stats(
                    g.group_id, allowed_senders=allowed, tz_name=cfg.timezone
                )
                wl_tag = f" [仅看{len(allowed)}人]" if allowed else ""
                lines.append(
                    f"- {g.name} ({g.group_id}){wl_tag}: 今日 {st['today_messages']} 条 | 待总结 {st['pending_messages']} 条 | 7天共 {st['total_messages_7d']} 条"
                )
            tok = self.db.get_token_stats(tz_name=cfg.timezone)
            lines.append(f"\n今日 Token 消耗：{tok['today_tokens']} ({tok['today_calls']} 次调用)")
            lines.append(f"近 7 天累计：{tok['week_tokens']} Token")
            await self.send_private_msg(admin_qq, "\n".join(lines))
            return

        if cmd.startswith(("总结", "summary")):
            parts = cmd.split()
            if len(parts) < 2:
                await self.send_private_msg(admin_qq, "请指定群名或群号，例如：总结 技术群 今天")
                return
            grp = cfg.find_group_by_query(parts[1])
            if not grp:
                await self.send_private_msg(admin_qq, f"未在白名单中找到群「{parts[1]}」，请先在网页端添加。")
                return
            range_mode = parts[2] if len(parts) >= 3 else "incremental"
            await self.send_private_msg(admin_qq, f"收到！正在为「{grp.name}」生成【{range_mode}】总结，请稍候...")
            try:
                res = await self.service.run_summary(grp.group_id, range_mode=range_mode)
                if res.get("empty"):
                    await self.send_private_msg(admin_qq, res["message"])
                else:
                    header = f"✅ 「{grp.name}」总结完成并已归档（共 {res['raw_count']} 条消息，消耗 {res['total_tokens']} Token）\n\n"
                    await self.send_private_msg(admin_qq, header + res["content"])
            except Exception as exc:
                await self.send_private_msg(admin_qq, f"❌ 总结失败：{exc}")
            return

        if cmd.startswith(("问", "ask")):
            parts = cmd.split(None, 2)
            if len(parts) < 3:
                await self.send_private_msg(admin_qq, "格式：问 群名 你的问题")
                return
            grp = cfg.find_group_by_query(parts[1])
            if not grp:
                await self.send_private_msg(admin_qq, f"未在白名单中找到群「{parts[1]}」。")
                return
            try:
                res = await self.service.run_qa(grp.group_id, parts[2])
                await self.send_private_msg(admin_qq, f"【{grp.name} · 问答】\n\n{res['answer']}")
            except Exception as exc:
                await self.send_private_msg(admin_qq, f"❌ 问答失败：{exc}")
            return

        if cmd.startswith(("补抓", "pull")):
            parts = cmd.split()
            if len(parts) < 2:
                await self.send_private_msg(admin_qq, "格式：补抓 群名")
                return
            grp = cfg.find_group_by_query(parts[1])
            if not grp:
                await self.send_private_msg(admin_qq, f"未在白名单中找到群「{parts[1]}」。")
                return
            res = await self.pull_group_history(grp.group_id)
            if res.get("ok"):
                await self.send_private_msg(
                    admin_qq,
                    f"✅ 「{grp.name}」补抓完成：拉取 {res['fetched']} 条，新增入库 {res['inserted']} 条（跳过重复 {res['skipped_duplicate']} 条）。",
                )
            else:
                await self.send_private_msg(admin_qq, f"❌ 补抓失败：{res.get('message')}")
            return
