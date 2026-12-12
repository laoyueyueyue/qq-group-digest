from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any, Awaitable, Callable, Dict, Optional

import websockets
from fastapi import WebSocket

from app.config import ConfigManager

logger = logging.getLogger("qq_digest.onebot.transport")

# 硬安全红线：代码层永久禁止向任何 QQ 群发送消息
FORBIDDEN_GROUP_SEND_ACTIONS = frozenset({"send_group_msg", "send_group_forward_msg"})


class OneBotTransport:
    """
    OneBot v11 WebSocket 传输层与大号只读安全护栏：
    - 双向兼容反向 WS（NapCat/LLBot 连本程序）与正向 WS（本程序连协议端）
    - 维护 echo -> Future 的 RPC Action 多路复用
    - 独立可审计的安全拦截：永久禁止群聊发送，开启只读模式时拦截一切私聊外发
    """

    def __init__(self, cfg_mgr: ConfigManager):
        self.cfg_mgr = cfg_mgr
        self._reverse_ws: Optional[WebSocket] = None
        self._forward_ws: Optional[Any] = None
        self._forward_task: Optional[asyncio.Task] = None
        self._pending_actions: Dict[str, asyncio.Future] = {}

        self.bot_self_id: str = ""
        self.connected_mode: str = ""
        self.connected_at: int = 0
        self.last_event_at: int = 0

    @property
    def is_connected(self) -> bool:
        return self._reverse_ws is not None or self._forward_ws is not None

    async def start_forward_if_needed(
        self,
        *,
        on_event: Callable[[Dict[str, Any]], Awaitable[Any]],
        on_connected: Optional[Callable[[], Awaitable[None]]] = None,
    ) -> None:
        await self.stop_forward_client()
        if self.cfg_mgr.config.onebot.mode == "forward_ws":
            self._forward_task = asyncio.create_task(
                self._forward_ws_loop(on_event=on_event, on_connected=on_connected)
            )

    async def stop_forward_client(self) -> None:
        if self._forward_task and not self._forward_task.done():
            self._forward_task.cancel()
            try:
                await self._forward_task
            except asyncio.CancelledError:
                pass
        self._forward_task = None
        self._forward_ws = None

    async def handle_reverse_ws(
        self,
        ws: WebSocket,
        *,
        on_event: Callable[[Dict[str, Any]], Awaitable[Any]],
        on_connected: Optional[Callable[[], Awaitable[None]]] = None,
    ) -> None:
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

        if on_connected:
            await on_connected()

        try:
            while True:
                raw_text = await ws.receive_text()
                await self._on_raw_payload(raw_text, on_event=on_event)
        except Exception as exc:
            logger.info("OneBot 反向 WebSocket 连接断开: %s", exc)
        finally:
            if self._reverse_ws is ws:
                self._reverse_ws = None
                if not self._forward_ws:
                    self.connected_mode = ""

    async def _forward_ws_loop(
        self,
        *,
        on_event: Callable[[Dict[str, Any]], Awaitable[Any]],
        on_connected: Optional[Callable[[], Awaitable[None]]] = None,
    ) -> None:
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
                    if on_connected:
                        await on_connected()

                    async for raw_text in ws:
                        if isinstance(raw_text, str):
                            await self._on_raw_payload(raw_text, on_event=on_event)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("OneBot 正向 WebSocket 连接中断 (%s)，%ds 后重试", exc, backoff)
                self._forward_ws = None
                if not self._reverse_ws:
                    self.connected_mode = ""
                await asyncio.sleep(backoff)
                backoff = min(20, backoff * 2)

    async def _on_raw_payload(
        self,
        raw_text: str,
        *,
        on_event: Callable[[Dict[str, Any]], Awaitable[Any]],
    ) -> None:
        try:
            data = json.loads(raw_text)
        except Exception:
            return

        echo = data.get("echo")
        if echo and str(echo) in self._pending_actions:
            fut = self._pending_actions[str(echo)]
            if not fut.done():
                fut.set_result(data)
            return

        if data.get("self_id"):
            self.bot_self_id = str(data["self_id"])

        if data.get("post_type") == "meta_event":
            return

        self.last_event_at = int(time.time())
        await on_event(data)

    # ---------- Action 发送与安全护栏 ----------

    async def call_action(self, action: str, params: Dict[str, Any], timeout: float = 15.0) -> Optional[Dict[str, Any]]:
        """发送 OneBot v11 Action。严禁调用任何群聊发送类 Action。"""
        if action in FORBIDDEN_GROUP_SEND_ACTIONS:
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

    async def send_private_msg(
        self,
        user_id: str,
        message: str,
        *,
        call_action_fn: Optional[Callable[[str, Dict[str, Any], float], Awaitable[Optional[Dict[str, Any]]]]] = None,
    ) -> bool:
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

        text = message.strip()
        if len(text) > 2800:
            text = text[:2750] + "\n\n...（完整内容较长，已永久存档，请前往本地 Web 面板查看全文）"

        caller = call_action_fn or self.call_action
        resp = await caller(
            "send_private_msg",
            {"user_id": int(uid) if uid.isdigit() else uid, "message": text},
            15.0,
        )
        return bool(resp and resp.get("status") == "ok")
