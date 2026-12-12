from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any, Dict, List, Optional

import websockets
from fastapi import WebSocket

from app.config import ConfigManager
from app.database import Database
from app.parser import parse_forward_nodes_to_text, parse_onebot_group_event
from app.service import DigestService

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

    # ---------- 离线消息补抓 ----------

    async def pull_group_history(self, group_id: str, count: Optional[int] = None) -> Dict[str, Any]:
        if not self.is_connected:
            return {"ok": False, "message": "OneBot 尚未连接，无法补抓离线消息", "inserted": 0}

        n = count or self.cfg_mgr.config.onebot.pull_history_count
        gid_val: Any = int(group_id) if str(group_id).isdigit() else str(group_id)
        resp = await self.call_action(
            "get_group_msg_history",
            {"group_id": gid_val, "count": int(n)},
            timeout=20.0,
        )
        if not resp or resp.get("status") != "ok":
            return {"ok": False, "message": f"协议端返回失败: {resp}", "inserted": 0}

        raw_msgs = (resp.get("data") or {}).get("messages") or []
        parsed_list: List[Dict[str, Any]] = []
        batch_by_id: Dict[str, Dict[str, Any]] = {}

        def _lookup(gid: str, mid: str) -> Optional[Dict[str, Any]]:
            return batch_by_id.get(str(mid)) or self.db.get_message_by_id(gid, mid)

        for m in raw_msgs:
            # 补全群消息事件结构便于统一解析
            event_like = dict(m)
            event_like.setdefault("post_type", "message")
            event_like.setdefault("message_type", "group")
            event_like.setdefault("group_id", group_id)
            parsed = parse_onebot_group_event(event_like, lookup_message=_lookup)
            if parsed:
                parsed["source"] = "onebot_history"
                parsed_list.append(parsed)
                batch_by_id[str(parsed["message_id"])] = parsed

        inserted, skipped = self.db.save_messages_bulk(parsed_list)
        return {
            "ok": True,
            "group_id": str(group_id),
            "fetched": len(raw_msgs),
            "inserted": inserted,
            "skipped_duplicate": skipped,
        }

    async def pull_all_whitelisted_history(self) -> List[Dict[str, Any]]:
        results = []
        for g in self.cfg_mgr.config.whitelist_groups:
            if g.enabled and g.group_id.isdigit():
                res = await self.pull_group_history(g.group_id)
                results.append(res)
                # 温和节流，避免短时间连发请求触发风控
                await asyncio.sleep(1.5)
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
                st = self.db.get_group_stats(g.group_id, allowed_senders=allowed)
                wl_tag = f" [仅看{len(allowed)}人]" if allowed else ""
                lines.append(
                    f"- {g.name} ({g.group_id}){wl_tag}: 今日 {st['today_messages']} 条 | 待总结 {st['pending_messages']} 条 | 7天共 {st['total_messages_7d']} 条"
                )
            tok = self.db.get_token_stats()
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
