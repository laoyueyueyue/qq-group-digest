from __future__ import annotations

from typing import Any, Awaitable, Callable, Dict

from app.config import ConfigManager
from app.database import Database
from app.service import DigestService


class AdminCommandRouter:
    """管理员私聊指令路由器（支持帮助 / 状态 / 总结 / 问 / 补抓），与 WebSocket 传输解耦。"""

    def __init__(
        self,
        *,
        cfg_mgr: ConfigManager,
        get_db: Callable[[], Database],
        service: DigestService,
        send_reply: Callable[[str, str], Awaitable[bool]],
        pull_group: Callable[[str], Awaitable[Dict[str, Any]]],
    ):
        self.cfg_mgr = cfg_mgr
        self._get_db = get_db
        self.service = service
        self._send_reply = send_reply
        self._pull_group = pull_group

    async def dispatch(self, admin_qq: str, text: str) -> None:
        cmd = text.lstrip("/！!").strip()
        if not cmd:
            return

        if cmd in ("帮助", "help", "菜单"):
            await self._cmd_help(admin_qq)
        elif cmd in ("状态", "status"):
            await self._cmd_status(admin_qq)
        elif cmd.startswith(("总结", "summary")):
            await self._cmd_summary(admin_qq, cmd)
        elif cmd.startswith(("问", "ask")):
            await self._cmd_ask(admin_qq, cmd)
        elif cmd.startswith(("补抓", "pull")):
            await self._cmd_pull(admin_qq, cmd)

    async def _cmd_help(self, admin_qq: str) -> None:
        help_txt = (
            "【QQ 群聊智能总结助手 · 指令说明】\n"
            "1. 总结 群名 [今天|昨天|本周|上周|近3天|近7天|增量]\n"
            "   例：总结 技术群  或  总结 技术群 今天\n"
            "2. 问 群名 你的问题\n"
            "   例：问 技术群 昨天说的代理工具叫什么\n"
            "3. 补抓 群名（补拉关机漏收的历史消息）\n"
            "4. 状态（查看各群消息统计与 Token 消耗）"
        )
        await self._send_reply(admin_qq, help_txt)

    async def _cmd_status(self, admin_qq: str) -> None:
        cfg = self.cfg_mgr.config
        db = self._get_db()
        lines = ["【监听群聊状态】"]
        for g in cfg.whitelist_groups:
            allowed = g.normalized_allowed_senders()
            st = db.get_group_stats(g.group_id, allowed_senders=allowed, tz_name=cfg.timezone)
            wl_tag = f" [仅看{len(allowed)}人]" if allowed else ""
            lines.append(
                f"- {g.name} ({g.group_id}){wl_tag}: 今日 {st['today_messages']} 条 | 待总结 {st['pending_messages']} 条 | 库存 {st['total_messages_retained']} 条"
            )
        tok = db.get_token_stats(tz_name=cfg.timezone)
        lines.append(f"\n今日 Token 消耗：{tok['today_tokens']} ({tok['today_calls']} 次调用)")
        lines.append(f"近 7 天累计：{tok['week_tokens']} Token")
        await self._send_reply(admin_qq, "\n".join(lines))

    async def _cmd_summary(self, admin_qq: str, cmd: str) -> None:
        parts = cmd.split()
        if len(parts) < 2:
            await self._send_reply(admin_qq, "请指定群名或群号，例如：总结 技术群 今天")
            return
        grp = self.cfg_mgr.config.find_group_by_query(parts[1])
        if not grp:
            await self._send_reply(admin_qq, f"未在白名单中找到群「{parts[1]}」，请先在网页端添加。")
            return
        range_mode = parts[2] if len(parts) >= 3 else "incremental"
        await self._send_reply(admin_qq, f"收到！正在为「{grp.name}」生成【{range_mode}】总结，请稍候...")
        try:
            res = await self.service.run_summary(grp.group_id, range_mode=range_mode)
            if res.get("empty"):
                await self._send_reply(admin_qq, res["message"])
            else:
                header = f"✅ 「{grp.name}」总结完成并已归档（共 {res['raw_count']} 条消息，消耗 {res['total_tokens']} Token）\n\n"
                await self._send_reply(admin_qq, header + res["content"])
        except Exception as exc:
            await self._send_reply(admin_qq, f"❌ 总结失败：{exc}")

    async def _cmd_ask(self, admin_qq: str, cmd: str) -> None:
        parts = cmd.split(None, 2)
        if len(parts) < 3:
            await self._send_reply(admin_qq, "格式：问 群名 你的问题")
            return
        grp = self.cfg_mgr.config.find_group_by_query(parts[1])
        if not grp:
            await self._send_reply(admin_qq, f"未在白名单中找到群「{parts[1]}」。")
            return
        try:
            res = await self.service.run_qa(grp.group_id, parts[2])
            await self._send_reply(admin_qq, f"【{grp.name} · 问答】\n\n{res['answer']}")
        except Exception as exc:
            await self._send_reply(admin_qq, f"❌ 问答失败：{exc}")

    async def _cmd_pull(self, admin_qq: str, cmd: str) -> None:
        parts = cmd.split()
        if len(parts) < 2:
            await self._send_reply(admin_qq, "格式：补抓 群名")
            return
        grp = self.cfg_mgr.config.find_group_by_query(parts[1])
        if not grp:
            await self._send_reply(admin_qq, f"未在白名单中找到群「{parts[1]}」。")
            return
        res = await self._pull_group(grp.group_id)
        if res.get("ok"):
            if res.get("incomplete"):
                await self._send_reply(
                    admin_qq,
                    f"⚠️ 「{grp.name}」{res.get('message') or '补抓未完全补齐（已保存已拉取部分）'}",
                )
            else:
                await self._send_reply(
                    admin_qq,
                    f"✅ 「{grp.name}」补抓完成：拉取 {res['fetched']} 条，新增入库 {res['inserted']} 条（跳过重复 {res['skipped_duplicate']} 条）。",
                )
        else:
            await self._send_reply(admin_qq, f"❌ 补抓失败：{res.get('message')}")
