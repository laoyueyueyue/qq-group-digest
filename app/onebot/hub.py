from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

from fastapi import WebSocket

from app.config import ConfigManager
from app.database import Database
from app.onebot.commands import AdminCommandRouter
from app.onebot.history_puller import HistoryPuller
from app.onebot.transport import OneBotTransport
from app.parsers.onebot_parser import parse_forward_nodes_to_text, parse_onebot_group_event
from app.service import DigestService
from app.services.media_service import MediaService
from app.services.task_manager import TaskManager


class OneBotHub:
    """
    OneBot v11 协调门面：
    组合传输层与只读护栏（OneBotTransport）、分页补抓引擎（HistoryPuller）与私聊指令路由（AdminCommandRouter）。
    """

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        db: Database,
        service: DigestService,
        task_manager: Optional[TaskManager] = None,
        media_service: Optional[MediaService] = None,
    ):
        self.cfg_mgr = cfg_mgr
        self.db = db
        self.service = service
        self.task_manager = task_manager or getattr(service, "task_manager", None) or TaskManager()
        self.media_service = media_service
        self.received_group_events: int = 0

        self.transport = OneBotTransport(cfg_mgr)
        if self.media_service is not None:
            self.media_service.set_onebot_image_resolver(self.resolve_image_readonly)
            self.media_service.set_onebot_record_resolver(self.resolve_record_readonly)
            self.media_service.set_onebot_msg_resolver(self.resolve_msg_readonly)
        self.puller = HistoryPuller(
            cfg_mgr=cfg_mgr,
            get_db=lambda: self.db,
            is_connected=lambda: self.is_connected,
            call_action=lambda action, params, timeout=15.0: self.call_action(action, params, timeout=timeout),
            task_manager=self.task_manager,
            media_service=self.media_service,
        )
        self.commands = AdminCommandRouter(
            cfg_mgr=cfg_mgr,
            get_db=lambda: self.db,
            service=service,
            send_reply=self.send_private_msg,
            pull_group=self.pull_group_history,
        )

    # ---------- 传输状态代理 ----------

    @property
    def _forward_ws(self) -> Any:
        return self.transport._forward_ws

    @_forward_ws.setter
    def _forward_ws(self, value: Any) -> None:
        self.transport._forward_ws = value

    @property
    def is_connected(self) -> bool:
        return self.transport.is_connected

    @property
    def pull_tasks(self) -> Dict[str, Dict[str, Any]]:
        return self.task_manager.list_tasks("pull")

    def get_status(self) -> Dict[str, Any]:
        cfg = self.cfg_mgr.config.onebot
        return {
            "connected": self.is_connected,
            "mode": self.transport.connected_mode or cfg.mode,
            "configured_mode": cfg.mode,
            "bot_self_id": self.transport.bot_self_id,
            "connected_at": self.transport.connected_at,
            "last_event_at": self.transport.last_event_at,
            "received_group_events": self.received_group_events,
            "safe_readonly_mode": cfg.safe_readonly_mode,
        }

    # ---------- 连接管理 ----------

    async def _on_connected(self) -> None:
        pre_connect_map = self.puller.record_pre_connect_snapshot()
        if self.media_service is not None:
            self.media_service.resume_pending_from_db()
        if self.cfg_mgr.config.onebot.auto_pull_history_on_connect:
            asyncio.create_task(
                self.pull_all_whitelisted_history(pre_connect_latest_ts=pre_connect_map)
            )

    async def start_background_if_needed(self) -> None:
        await self.transport.start_forward_if_needed(
            on_event=self.handle_event,
            on_connected=self._on_connected,
        )

    async def stop_forward_client(self) -> None:
        await self.transport.stop_forward_client()

    async def handle_reverse_ws(self, ws: WebSocket) -> None:
        await self.transport.handle_reverse_ws(
            ws,
            on_event=self.handle_event,
            on_connected=self._on_connected,
        )

    # ---------- Action 与私聊护栏 ----------

    async def call_action(self, action: str, params: Dict[str, Any], timeout: float = 15.0) -> Optional[Dict[str, Any]]:
        return await self.transport.call_action(action, params, timeout=timeout)

    async def send_private_msg(self, user_id: str, message: str) -> bool:
        return await self.transport.send_private_msg(
            user_id,
            message,
            call_action_fn=lambda a, p, t: self.call_action(a, p, timeout=t),
        )

    # ---------- 离线补抓代理 ----------

    def create_pull_task(self, group_id: str, group_name: str, mode: str = "catchup") -> str:
        return self.puller.create_pull_task(group_id, group_name, mode=mode)

    def get_pull_task(self, task_id: str) -> Optional[Dict[str, Any]]:
        return self.puller.get_pull_task(task_id)

    def cancel_pull_task(self, task_id: str) -> bool:
        return self.puller.cancel_pull_task(task_id)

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
        gap_scan_hours: int = 72,
        gap_threshold_sec: int = 1800,
    ) -> Dict[str, Any]:
        return await self.puller.pull_group_history(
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
        )

    async def pull_all_whitelisted_history(
        self,
        task_id: Optional[str] = None,
        *,
        pre_connect_latest_ts: Optional[Dict[str, int]] = None,
        scan_gaps: bool = True,
        gap_scan_hours: int = 72,
        gap_threshold_sec: int = 1800,
    ) -> List[Dict[str, Any]]:
        return await self.puller.pull_all_whitelisted_history(
            task_id=task_id,
            pre_connect_latest_ts=pre_connect_latest_ts,
            scan_gaps=scan_gaps,
            gap_scan_hours=gap_scan_hours,
            gap_threshold_sec=gap_threshold_sec,
        )

    async def fetch_group_member_list(self, group_id: str, no_cache: bool = False) -> Dict[str, Any]:
        """按需通过 OneBot 只读接口拉取 QQ 完整群成员名册（仅手动点击触发，不发送任何消息）。"""
        gid = str(group_id).strip()
        if not self.is_connected:
            return {
                "ok": False,
                "error": "OneBot 协议端尚未连接，无法拉取 QQ 完整群成员（你仍可直接手动添加 QQ 号）",
                "members": [],
            }
        if not gid.isdigit():
            return {
                "ok": False,
                "error": "该群号不是纯数字 QQ 群号（如手动导入群），不支持从 QQ 拉取群成员",
                "members": [],
            }

        resp = await self.call_action(
            "get_group_member_list",
            {"group_id": int(gid), "no_cache": bool(no_cache)},
            timeout=20.0,
        )
        if not resp or resp.get("status") == "failed":
            msg = str((resp or {}).get("message") or (resp or {}).get("wording") or "协议端未返回成员列表")
            return {"ok": False, "error": f"拉取 QQ 群成员失败：{msg}", "members": []}

        raw_list = resp.get("data")
        if not isinstance(raw_list, list):
            return {"ok": False, "error": "协议端返回的群成员数据格式异常", "members": []}

        members: List[Dict[str, Any]] = []
        seen_ids = set()
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            uid = str(item.get("user_id") or "").strip()
            if not uid or uid in seen_ids:
                continue
            seen_ids.add(uid)
            card = str(item.get("card") or "").strip()
            nickname = str(item.get("nickname") or "").strip()
            display_name = card or nickname or uid
            role = str(item.get("role") or "member").strip().lower()
            try:
                last_sent_time = int(item.get("last_sent_time") or 0)
            except (TypeError, ValueError):
                last_sent_time = 0
            members.append(
                {
                    "sender_id": uid,
                    "sender_name": display_name,
                    "card": card,
                    "nickname": nickname,
                    "role": role,
                    "last_sent_time": last_sent_time,
                }
            )
        return {"ok": True, "members": members}

    # ---------- 事件分发 ----------

    async def resolve_image_readonly(self, file_key: str) -> Optional[Dict[str, Any]]:
        """只读调用 OneBot get_image 兜底获取图片下载链接，绝不外发任何消息。"""
        key = str(file_key or "").strip()
        if not key or not self.is_connected:
            return None
        resp = await self.call_action("get_image", {"file": key}, timeout=10.0)
        if not resp or resp.get("status") == "failed":
            return None
        data = resp.get("data")
        return data if isinstance(data, dict) else None

    async def resolve_record_readonly(
        self, file_key: str, out_format: str = "mp3"
    ) -> Optional[Dict[str, Any]]:
        """只读调用 OneBot get_record 获取语音本地路径 / URL / base64，绝不外发任何消息。"""
        key = str(file_key or "").strip()
        if not key or not self.is_connected:
            return None
        params: Dict[str, Any] = {"file": key}
        fmt = str(out_format or "").strip().lower()
        if fmt:
            params["out_format"] = fmt
        resp = await self.call_action("get_record", params, timeout=15.0)
        if not resp or resp.get("status") == "failed":
            return None
        data = resp.get("data")
        return data if isinstance(data, dict) else None

    async def resolve_msg_readonly(self, message_id: str) -> Optional[Dict[str, Any]]:
        """只读调用 OneBot get_msg 刷新原始消息段（用于过期媒体链接兜底），绝不外发任何消息。"""
        raw = str(message_id or "").strip()
        if not raw or not self.is_connected:
            return None
        msg_val: Any = int(raw) if (raw.isdigit() or (raw.startswith("-") and raw[1:].isdigit())) else raw
        resp = await self.call_action("get_msg", {"message_id": msg_val}, timeout=10.0)
        if not resp or resp.get("status") == "failed":
            return None
        data = resp.get("data")
        return data if isinstance(data, dict) else None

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

            if parsed["msg_type"] == "forward" and self.is_connected and not self.cfg_mgr.config.onebot.safe_readonly_mode:
                await self._try_expand_forward(event, parsed)

            inserted = self.db.save_message(**parsed)
            if inserted:
                self.received_group_events += 1
            if self.media_service is not None:
                self.media_service.enqueue_event_media(group_id, parsed["message_id"], event)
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

            asyncio.create_task(self.commands.dispatch(sender_id, raw_msg))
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
