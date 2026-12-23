from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

from app.cleaner import is_pure_noise
from app.config import ConfigManager, WhitelistGroup
from app.database import Database
from app.sample_data import generate_demo_messages
from app.tz import parse_date_bounds_ts


class GroupService:
    """白名单群管理、消息预览、归档原文溯源、群排序与成员白名单业务服务。"""

    def __init__(self, cfg_mgr: ConfigManager, db: Database):
        self.cfg_mgr = cfg_mgr
        self.db = db
        self._roster_requests: Dict[str, object] = {}
        self._qq_roster_cache: Dict[str, Dict[str, Any]] = {}

    def list_dashboard_groups(self) -> List[Dict[str, Any]]:
        cfg = self.cfg_mgr.config
        groups: List[Dict[str, Any]] = []
        for g in cfg.whitelist_groups:
            allowed = g.normalized_allowed_senders()
            st = self.db.get_group_stats(g.group_id, allowed_senders=allowed, tz_name=cfg.timezone)
            names = self.db.messages.selected_names(g.group_id, list(dict.fromkeys(allowed + g.featured_senders)))
            roster = self._qq_roster_cache.get(g.group_id, {})
            for member in roster.get("members", []):
                uid = member["sender_id"]
                if member.get("card") or member.get("nickname"):
                    names[uid] = member["sender_name"]
            groups.append({
                **g.model_dump(), "allowed_senders": allowed,
                "featured_members": [
                    {"identifier": uid, "name": names.get(uid, uid)} for uid in g.featured_senders
                ],
                "allowed_sender_names": [names.get(uid, uid) for uid in allowed], **st,
            })
        return groups

    def list_recent_archive_cards(self, limit: int = 4) -> List[Dict[str, Any]]:
        recent_raw = self.db.list_summaries(limit=limit)
        return [
            {
                "id": r["id"],
                "group_id": r["group_id"],
                "group_name": r["group_name"],
                "summary_date": r["summary_date"],
                "range_mode": r.get("range_mode") or "incremental",
                "message_count": r["message_count"],
                "total_tokens": r["total_tokens"],
                "model": r["model"],
                "created_at": r["created_at"],
            }
            for r in recent_raw
        ]

    def get_archive_source_messages(self, summary_id: int, include_all: bool = False) -> Optional[Dict[str, Any]]:
        rec = self.db.get_summary_by_id(summary_id)
        if not rec:
            return None

        cfg = self.cfg_mgr.config
        configured_allowed = cfg.get_allowed_senders(rec["group_id"])
        effective_allowed = [] if include_all else configured_allowed
        source_id = summary_id if rec.get("exact_sources") and not include_all else None
        raw_msgs = self.db.messages.get_messages(
            rec["group_id"], rec["start_ts"], rec["end_ts"], allowed_senders=effective_allowed,
            source_summary_id=source_id,
        )
        items = []
        sender_counts: Dict[str, int] = {}
        for idx, m in enumerate(raw_msgs, start=1):
            sname = str(m.get("sender_name") or "群友")
            sender_counts[sname] = sender_counts.get(sname, 0) + 1
            item = dict(m)
            item["floor"] = idx
            item["is_noise"] = is_pure_noise(m)
            items.append(item)
        self.db.media.attach_to_messages(items, group_id=rec["group_id"])
        for item in items:
            if item.get("media"):
                item["is_noise"] = False

        senders = sorted(
            [{"name": k, "count": v} for k, v in sender_counts.items()],
            key=lambda x: (-x["count"], x["name"]),
        )
        expired = not items and int(rec.get("message_count") or 0) > 0 and not self.db.messages.has_stored_messages(
            rec["group_id"], rec["start_ts"], rec["end_ts"], source_id
        )

        return {
            "summary_id": summary_id,
            "group_id": rec["group_id"],
            "group_name": rec["group_name"],
            "start_ts": rec["start_ts"],
            "end_ts": rec["end_ts"],
            "expected_count": rec["message_count"],
            "actual_count": len(items),
            "expired": expired,
            "retention_days": cfg.schedule.retention_days,
            "sender_whitelist_active": bool(configured_allowed),
            "allowed_senders": configured_allowed,
            "blocked_count": len(cfg.blocked_by_group().get(rec["group_id"], [])),
            "include_all": include_all,
            "senders": senders,
            "items": items,
        }

    def preview_messages(self, group_id: str, limit: int = 200, include_all: bool = False) -> Dict[str, Any]:
        cfg = self.cfg_mgr.config
        configured_allowed = cfg.get_allowed_senders(group_id)
        effective_allowed = [] if include_all else configured_allowed
        msgs = self.db.get_recent_messages(
            group_id, limit=min(10000, max(1, limit)), allowed_senders=effective_allowed
        )
        items = []
        for idx, m in enumerate(msgs, start=1):
            item = dict(m)
            item["floor"] = idx
            item["is_noise"] = is_pure_noise(m)
            items.append(item)
        self.db.media.attach_to_messages(items, group_id=group_id)
        for item in items:
            if item.get("media"):
                item["is_noise"] = False
        return {
            "items": items,
            "sender_whitelist_active": bool(configured_allowed),
            "allowed_senders": configured_allowed,
            "blocked_count": len(cfg.blocked_by_group().get(str(group_id), [])),
            "include_all": include_all,
        }

    def _query_member_history(
        self, group: WhitelistGroup, sender: str, *, summary_id: Optional[int],
        start_date: Optional[str], end_date: Optional[str], keyword: str, limit: int, offset: int,
    ) -> Optional[Dict[str, Any]]:
        cfg = self.cfg_mgr.config
        source_id = None
        if summary_id is not None:
            summary = self.db.get_summary_by_id(summary_id)
            if not summary or summary["group_id"] != group.group_id:
                return None
            if summary.get("exact_sources"):
                source_id = summary_id
            start_ts, end_ts = summary["start_ts"], summary["end_ts"]
        else:
            start_ts = parse_date_bounds_ts(start_date, tz_name=cfg.timezone)[0] if start_date else None
            end_ts = parse_date_bounds_ts(end_date, tz_name=cfg.timezone)[1] if end_date else None
            if start_ts is not None and end_ts is not None and start_ts > end_ts:
                raise ValueError("结束日期不能早于开始日期")

        items, total = self.db.messages.get_member_history(
            group.group_id, sender, start_ts=start_ts, end_ts=end_ts,
            keyword=keyword.strip(), limit=limit, offset=offset, source_id=source_id,
        )
        self.db.media.attach_to_messages(items, group_id=group.group_id)
        for floor, item in enumerate(items, start=total - offset - len(items) + 1):
            item["floor"] = floor
            item["is_noise"] = False if item.get("media") else is_pure_noise(item)
        return {"items": items, "total": total, "retention_days": cfg.schedule.retention_days}

    def featured_history(
        self, group_id: str, sender: str, *, summary_id: Optional[int],
        start_date: Optional[str], end_date: Optional[str], keyword: str, limit: int, offset: int,
    ) -> Optional[Dict[str, Any]]:
        group = self.cfg_mgr.config.get_group(group_id)
        if not group or sender not in group.featured_senders:
            return None
        return self._query_member_history(
            group, sender, summary_id=summary_id, start_date=start_date, end_date=end_date,
            keyword=keyword, limit=limit, offset=offset,
        )

    def member_history(
        self, group_id: str, sender: str, *, summary_id: Optional[int],
        start_date: Optional[str], end_date: Optional[str], keyword: str, limit: int, offset: int,
    ) -> Optional[Dict[str, Any]]:
        group = self.cfg_mgr.config.get_group(group_id)
        clean_sender = str(sender or "").strip()
        if not group or not group.enabled or not clean_sender:
            return None
        return self._query_member_history(
            group, clean_sender, summary_id=summary_id, start_date=start_date, end_date=end_date,
            keyword=keyword, limit=limit, offset=offset,
        )

    @staticmethod
    def _merge_members_with_roster(
        local_members: List[Dict[str, Any]],
        qq_members: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """将本地已有发言统计与 QQ 完整群成员名册合并去重，本地发过言的排在前面。"""
        by_id: Dict[str, Dict[str, Any]] = {}
        local_no_id: List[Dict[str, Any]] = []
        for m in local_members:
            item = dict(m)
            item.setdefault("card", "")
            item.setdefault("nickname", "")
            item.setdefault("role", "")
            item.setdefault("from_qq", False)
            sid = str(item.get("sender_id") or "").strip()
            if sid:
                by_id[sid] = item
            else:
                local_no_id.append(item)

        for qm in qq_members:
            uid = str(qm.get("sender_id") or "").strip()
            if not uid:
                continue
            card = str(qm.get("card") or "").strip()
            nickname = str(qm.get("nickname") or "").strip()
            display_name = str(qm.get("sender_name") or card or nickname or uid).strip()
            role = str(qm.get("role") or "member").strip().lower()
            last_sent = int(qm.get("last_sent_time") or 0)
            if uid in by_id:
                existing = by_id[uid]
                existing["card"] = card
                existing["nickname"] = nickname
                existing["role"] = role
                existing["from_qq"] = True
                if card or nickname or not existing.get("sender_name"):
                    existing["sender_name"] = display_name
                if last_sent > int(existing.get("last_ts") or 0):
                    existing["last_ts"] = last_sent
            else:
                by_id[uid] = {
                    "identifier": uid,
                    "sender_id": uid,
                    "sender_name": display_name,
                    "card": card,
                    "nickname": nickname,
                    "role": role,
                    "msg_count": 0,
                    "last_ts": last_sent,
                    "from_qq": True,
                }

        role_rank = {"owner": 0, "admin": 1, "member": 2, "": 3}
        merged = list(by_id.values()) + local_no_id
        merged.sort(
            key=lambda x: (
                0 if int(x.get("msg_count") or 0) > 0 else 1,
                -int(x.get("msg_count") or 0),
                role_rank.get(str(x.get("role") or ""), 3) if int(x.get("msg_count") or 0) == 0 else 0,
                -int(x.get("last_ts") or 0),
                str(x.get("sender_name") or ""),
            )
        )
        return merged

    def list_members(self, group_id: str, limit: int = 300) -> Dict[str, Any]:
        cfg = self.cfg_mgr.config
        gid = str(group_id).strip()
        grp = cfg.get_group(gid)
        allowed = grp.normalized_allowed_senders() if grp else []
        featured = grp.featured_senders if grp else []
        local_members = self.db.get_group_members(gid, limit=min(2000, max(1, limit)))
        cached = self._qq_roster_cache.get(gid)
        if cached and cached.get("members"):
            merged = self._merge_members_with_roster(local_members, cached["members"])
            return {
                "group_id": gid,
                "group_name": grp.name if grp else f"群{gid}",
                "allowed_senders": allowed,
                "blocked_senders": grp.blocked_senders if grp else [],
                "featured_senders": featured,
                "members": merged,
                "local_member_count": len(local_members),
                "qq_roster_synced": True,
                "qq_roster_synced_at": int(cached.get("synced_at") or 0),
                "qq_member_count": len(cached["members"]),
            }
        return {
            "group_id": gid,
            "group_name": grp.name if grp else f"群{gid}",
            "allowed_senders": allowed,
            "blocked_senders": grp.blocked_senders if grp else [],
            "featured_senders": featured,
            "members": local_members,
            "local_member_count": len(local_members),
            "qq_roster_synced": False,
            "qq_roster_synced_at": 0,
            "qq_member_count": 0,
        }

    async def sync_members_from_onebot(
        self,
        group_id: str,
        onebot_hub: Any,
        no_cache: bool = False,
    ) -> Dict[str, Any]:
        gid = str(group_id).strip()
        request = object()
        self._roster_requests[gid] = request
        try:
            res = await onebot_hub.fetch_group_member_list(gid, no_cache=no_cache)
            if self._roster_requests.get(gid) is not request:
                return {"ok": False, "error": "已有更新的同步请求，请查看最新名册"}
        except asyncio.TimeoutError:
            return {"ok": False, "error": "同步群成员超时，仍可手动添加 QQ 号"}
        finally:
            if self._roster_requests.get(gid) is request:
                del self._roster_requests[gid]
        if not res.get("ok"):
            return {"ok": False, "error": res.get("error") or "同步 QQ 群成员失败"}
        qq_members = res.get("members") or []
        synced_at = int(time.time())
        self._qq_roster_cache[gid] = {
            "synced_at": synced_at,
            "members": qq_members,
        }
        payload = self.list_members(gid, limit=2000)
        return {"ok": True, **payload}

    def reorder_groups(self, group_ids: List[str]) -> List[str]:
        with self.cfg_mgr.editing() as cfg:
            by_id = {g.group_id: g for g in cfg.whitelist_groups}
            ordered: List[WhitelistGroup] = []
            seen = set()
            for gid in group_ids or []:
                key = str(gid).strip()
                if key in by_id and key not in seen:
                    ordered.append(by_id[key])
                    seen.add(key)
            for g in cfg.whitelist_groups:
                if g.group_id not in seen:
                    ordered.append(g)
                    seen.add(g.group_id)
            saved = self.cfg_mgr.update_partial({"whitelist_groups": [g.model_dump() for g in ordered]})
        return [g.group_id for g in saved.whitelist_groups]

    def update_allowed_senders(
        self, group_id: str, allowed_senders: List[str], blocked_senders: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        with self.cfg_mgr.editing() as cfg:
            gid = str(group_id).strip()
            target = cfg.get_group(gid)
            if not target:
                return None

            temp_group = target.model_copy(update={"allowed_senders": allowed_senders or []})
            cleaned = temp_group.normalized_allowed_senders()
            filters = {"allowed_senders": cleaned}
            if blocked_senders is not None:
                filters["blocked_senders"] = blocked_senders
            updated_groups = [
                (g.model_copy(update=filters) if g.group_id == gid else g).model_dump()
                for g in cfg.whitelist_groups
            ]
            saved = self.cfg_mgr.update_partial({"whitelist_groups": updated_groups})
        return {
            "ok": True,
            "group_id": target.group_id,
            "group_name": target.name,
            "allowed_senders": cleaned,
            "blocked_senders": saved.get_group(gid).blocked_senders,
            "stats": self.db.get_group_stats(target.group_id, allowed_senders=cleaned, tz_name=saved.timezone),
        }

    def update_featured_senders(self, group_id: str, senders: List[str]) -> Optional[Dict[str, Any]]:
        with self.cfg_mgr.editing() as cfg:
            target = cfg.get_group(group_id)
            if not target:
                return None
            groups = [group.model_dump() for group in cfg.whitelist_groups]
            for group in groups:
                if group["group_id"] == target.group_id:
                    group["featured_senders"] = senders
            saved = self.cfg_mgr.update_partial({"whitelist_groups": groups})
        return {"ok": True, "group_id": target.group_id, "featured_senders": saved.get_group(group_id).featured_senders}

    def seed_demo_data(self) -> Dict[str, Any]:
        cfg = self.cfg_mgr.config
        gid, gname, msgs = generate_demo_messages(tz_name=cfg.timezone)
        if not cfg.get_group(gid):
            new_groups = [g.model_dump() for g in cfg.whitelist_groups] + [
                WhitelistGroup(
                    group_id=gid,
                    name=gname,
                    enabled=True,
                    auto_summary=False,
                    custom_focus="重点关注效率工具、AI 工程实践与踩坑经验",
                ).model_dump()
            ]
            self.cfg_mgr.update_partial({"whitelist_groups": new_groups})
        inserted, skipped = self.db.save_messages_bulk(msgs)
        return {
            "ok": True,
            "group_id": gid,
            "group_name": gname,
            "inserted": inserted,
            "skipped_duplicate": skipped,
            "total_demo": len(msgs),
        }
