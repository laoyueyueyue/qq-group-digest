from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.cleaner import is_pure_noise
from app.config import ConfigManager, WhitelistGroup
from app.database import Database
from app.sample_data import generate_demo_messages


class GroupService:
    """白名单群管理、消息预览、归档原文溯源、群排序与成员白名单业务服务。"""

    def __init__(self, cfg_mgr: ConfigManager, db: Database):
        self.cfg_mgr = cfg_mgr
        self.db = db

    def list_dashboard_groups(self) -> List[Dict[str, Any]]:
        cfg = self.cfg_mgr.config
        groups: List[Dict[str, Any]] = []
        for g in cfg.whitelist_groups:
            allowed = g.normalized_allowed_senders()
            st = self.db.get_group_stats(g.group_id, allowed_senders=allowed, tz_name=cfg.timezone)
            groups.append({**g.model_dump(), "allowed_senders": allowed, **st})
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
        raw_msgs = self.db.get_messages(
            rec["group_id"], rec["start_ts"], rec["end_ts"], allowed_senders=effective_allowed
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

        senders = sorted(
            [{"name": k, "count": v} for k, v in sender_counts.items()],
            key=lambda x: (-x["count"], x["name"]),
        )
        expired = False
        if len(items) == 0 and int(rec.get("message_count") or 0) > 0:
            if not effective_allowed:
                expired = True
            else:
                expired = len(self.db.get_messages(rec["group_id"], rec["start_ts"], rec["end_ts"], limit=1)) == 0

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
            "include_all": include_all,
            "senders": senders,
            "items": items,
        }

    def preview_messages(self, group_id: str, limit: int = 200, include_all: bool = False) -> Dict[str, Any]:
        configured_allowed = self.cfg_mgr.config.get_allowed_senders(group_id)
        effective_allowed = [] if include_all else configured_allowed
        msgs = self.db.get_recent_messages(
            group_id, limit=min(3000, max(1, limit)), allowed_senders=effective_allowed
        )
        items = []
        for idx, m in enumerate(msgs, start=1):
            item = dict(m)
            item["floor"] = idx
            item["is_noise"] = is_pure_noise(m)
            items.append(item)
        return {
            "items": items,
            "sender_whitelist_active": bool(configured_allowed),
            "allowed_senders": configured_allowed,
            "include_all": include_all,
        }

    def list_members(self, group_id: str, limit: int = 300) -> Dict[str, Any]:
        cfg = self.cfg_mgr.config
        grp = cfg.get_group(group_id)
        allowed = grp.normalized_allowed_senders() if grp else []
        members = self.db.get_group_members(group_id, limit=min(1000, max(1, limit)))
        return {
            "group_id": str(group_id),
            "group_name": grp.name if grp else f"群{group_id}",
            "allowed_senders": allowed,
            "members": members,
        }

    def reorder_groups(self, group_ids: List[str]) -> List[str]:
        cfg = self.cfg_mgr.config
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

    def update_allowed_senders(self, group_id: str, allowed_senders: List[str]) -> Optional[Dict[str, Any]]:
        cfg = self.cfg_mgr.config
        gid = str(group_id).strip()
        target = cfg.get_group(gid)
        if not target:
            return None

        temp_group = target.model_copy(update={"allowed_senders": allowed_senders or []})
        cleaned = temp_group.normalized_allowed_senders()
        updated_groups = [
            (g.model_copy(update={"allowed_senders": cleaned}) if g.group_id == gid else g).model_dump()
            for g in cfg.whitelist_groups
        ]
        saved = self.cfg_mgr.update_partial({"whitelist_groups": updated_groups})
        return {
            "ok": True,
            "group_id": target.group_id,
            "group_name": target.name,
            "allowed_senders": cleaned,
            "stats": self.db.get_group_stats(target.group_id, allowed_senders=cleaned, tz_name=saved.timezone),
        }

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
