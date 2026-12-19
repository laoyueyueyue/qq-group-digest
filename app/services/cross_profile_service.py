from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

from app.archive import is_archive_path, matches_cross_profile_archive, write_cross_profile_markdown
from app.prompts.profile import build_cross_group_merge_prompt
from app.services.profile_insights import visible_profile
from app.services.profile_service import parse_profile_llm_output, preserve_profile_history, validated_profile_json
from app.services.task_manager import TaskCancelledError


class CrossProfileService:
    def __init__(self, cfg_mgr, db, llm_client, task_manager, paths):
        self.cfg_mgr = cfg_mgr
        self.db = db
        self.repo = db.profiles
        self.client = llm_client
        self.tasks = task_manager
        self.paths = paths

    def visible(self, item):
        return bool(item and visible_profile(self.cfg_mgr.config, item))

    def list_profiles(self, keyword="", pinned_only=False, limit=100, offset=0):
        rows = self.repo.search_cross_group([keyword], pinned_only=pinned_only, limit=None, visible=self.visible)
        return {"items": rows[offset:offset + limit if limit is not None else None], "total": len(rows)}

    def candidates(self, keyword=""):
        members = defaultdict(list)
        for group in self.cfg_mgr.config.whitelist_groups:
            if not group.enabled:
                continue
            gid = group.group_id
            profiles = {p["sender_id"]: p for p in self.repo.list_by_group(gid)}
            with self.db.conn_mgr.read() as conn:
                live = {r[0]: (r[1], r[2]) for r in conn.execute("""
                    SELECT sender_id,sender_name,count(*),max(timestamp) FROM messages
                    WHERE group_id=? AND sender_id<>'' GROUP BY sender_id
                """, (gid,))}
            for sid in sorted(set(live) | set(profiles)):
                if not re.fullmatch(r"[0-9]{5,13}", sid):
                    continue
                p = profiles.get(sid, {})
                name, count = live.get(sid, (p.get("display_name", sid), p.get("behavior_stats", {}).get("total_msgs", 0)))
                if not self.visible({**p, "sender_id": sid, "group_id": gid, "display_name": name}):
                    continue
                members[sid].append({"group_id": gid, "group_name": group.name, "display_name": name,
                                     "total_msgs": count, "profile_id": p.get("id"), "has_profile": bool(p),
                                     "one_liner": p.get("one_liner", ""), "updated_at": p.get("updated_at", 0)})
        existing = {p["sender_id"]: p for p in self.list_profiles(limit=None)["items"]}
        # 单群档案被手动删除、原始消息到期后，仍允许查看独立存储的跨群快照。
        for sid, cross in existing.items():
            live_gids = {g["group_id"] for g in members[sid]}
            for g in cross["behavior_summary"].get("groups", []):
                if g["group_id"] not in live_gids:
                    members[sid].append({
                        "group_id": g["group_id"], "group_name": g["group_name"],
                        "display_name": g["display_name"], "total_msgs": g["total_msgs"],
                        "has_profile": False, "profile_id": None, "one_liner": "", "updated_at": 0,
                    })
        result = []
        for sid, groups in members.items():
            if len(groups) < 2:
                continue
            cross = existing.get(sid, {})
            names = [g["display_name"] for g in groups]
            if keyword.strip().lower() not in " ".join([sid, *names, cross.get("one_liner", "")]).lower():
                continue
            result.append({"sender_id": sid, "display_name": cross.get("display_name") or names[0],
                           "groups": groups, "profile_count": sum(g["has_profile"] for g in groups),
                           "cross_id": cross.get("id"), "pinned": cross.get("pinned", False),
                           "total_msgs": sum(g["total_msgs"] for g in groups)})
        result.sort(key=lambda p: (-int(p["pinned"]), -p["profile_count"], -p["total_msgs"], p["sender_id"]))
        return {"items": result, "total": len(result)}

    def sources(self, sid, group_ids):
        if not re.fullmatch(r"[0-9]{5,13}", sid):
            raise ValueError("跨群融合需要 5 至 13 位数字 QQ 号")
        existing = self.repo.get_cross_group_by_sender(sid)
        if existing and not self.visible(existing):
            raise ValueError("已有跨群档案含不可见来源，请先检查白名单和屏蔽设置")
        rows = [p for p in self.repo.list_by_sender(sid)
                if self.visible(p) and (group_ids is None or p["group_id"] in group_ids)]
        if len(rows) < 2 or (group_ids is not None and len(rows) != len(set(group_ids))):
            raise ValueError("请先在至少两个已启用的来源群为该 QQ 建档")
        for p in rows:
            p["group_name"] = self.cfg_mgr.config.get_group(p["group_id"]).name
        return rows

    def start(self, sender_id, group_ids=None, model=""):
        rows = self.sources(sender_id, group_ids)
        running = self.tasks.find_running("member_profile_cross", sender_id)
        if running:
            return {"already_running": True, "task_id": running["task_id"]}
        tid = self.tasks.create_task(
            kind="member_profile_cross", group_id=sender_id, group_name=rows[0]["display_name"],
            id_prefix="xprof_", initial_fields={"source_ids": [p["group_id"] for p in rows],
                                                "model": model.strip(), "message": "准备融合跨群档案"},
        )
        return {"task_id": tid, "already_running": False}

    async def run(self, tid):
        t = self.tasks.get_task(tid)
        sid, gids = t["group_id"], t["source_ids"]
        try:
            if self.tasks.is_cancelled(tid):
                raise TaskCancelledError()
            sources = self.sources(sid, gids)
            cfg = self.cfg_mgr.config
            previous = self.repo.get_cross_group_by_sender(sid)
            old = previous
            if previous and set(previous["source_group_ids"]) != set(gids):
                previous = None
            # 只传生成内容，人工备注和标签仅在本地保留。
            keys = ("group_id", "group_name", "display_name", "one_liner", "tags", "card",
                    "evidences", "change_log", "biography_md")
            context = [{k: p[k] for k in keys} for p in sources]
            self.tasks.update_task(tid, stage="merge", message=f"正在融合 {len(gids)} 份单群画像")
            llm = cfg.llm.model_copy(update={"model": t["model"] or cfg.llm.model})
            result = await self.client.chat_completion(
                cfg=llm, messages=[
                    {"role": "system", "content": build_cross_group_merge_prompt(previous)},
                    {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
                ], task_type="member_profile_cross_merge", group_id=",".join(gids),
            )
            if self.tasks.is_cancelled(tid):
                raise TaskCancelledError()
            data = validated_profile_json(result.content)
            parsed = parse_profile_llm_output(result.content)
            preserve_profile_history(parsed, previous)
            differences = {str(d.get("group_id")): str(d.get("summary") or "").strip()[:1200]
                           for d in data.get("group_differences", []) if isinstance(d, dict)}
            if set(differences) != set(gids) or not all(differences.values()):
                raise ValueError("模型未完整返回各群差异，请重新融合")
            if old and not self.repo.get_cross_group(old["id"]):
                raise ValueError("总档案已删除，本次融合已停止")
            if not all(self.visible(p) for p in sources):
                raise ValueError("来源群可见性已变化，请重新选择")
            groups = [{**{k: p[k] for k in ("group_id", "group_name", "display_name", "aliases")},
                       "total_msgs": p["behavior_stats"].get("total_msgs", p["analyzed_msg_count"])}
                      for p in sources]
            cid = self.repo.upsert_cross_group(
                **parsed, sender_id=sid, display_name=sources[0]["display_name"],
                aliases=[a for p in sources for a in p["aliases"]],
                source_group_ids=[p["group_id"] for p in sources],
                source_group_names=[p["group_name"] for p in sources],
                source_profile_ids=[p["id"] for p in sources],
                group_differences=[{"group_id": p["group_id"], "group_name": p["group_name"],
                                    "summary": differences[p["group_id"]]} for p in sources],
                behavior_summary={"groups": groups, "total_msgs": sum(g["total_msgs"] for g in groups)},
                model=result.model or llm.model, prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens, total_tokens=result.total_tokens,
            )
            self.sync_archive(self.repo.get_cross_group(cid), old)
            self.tasks.update_task(tid, status="done", stage="done", current=1, message="跨群总档案已归档",
                                   result={"cross_id": cid, "total_tokens": result.total_tokens})
        except TaskCancelledError:
            self.tasks.update_task(tid, status="cancelled", stage="cancelled", message="已停止融合")
        except Exception as exc:
            self.tasks.update_task(tid, status="failed", stage="failed", message="融合失败", error=str(exc))

    def sync_archive(self, item, old=None):
        path = Path(item["archive_path"])
        tz = self.cfg_mgr.config.timezone
        owned = old and is_archive_path(path, self.paths.archives_dir) and matches_cross_profile_archive(path, old, tz)
        new = write_cross_profile_markdown(item, self.paths.archives_dir, tz, path if owned else None)
        self.repo.set_cross_group_archive_path(item["id"], new)
        item["archive_path"] = str(new)
        return item

    def annotate(self, item, **fields):
        updated = self.repo.update_user_fields(item["id"], cross=True, **fields)
        return self.sync_archive(updated, item)

    def delete(self, item):
        path = Path(item["archive_path"])
        root = self.paths.archives_dir
        if self.repo.delete_cross_group(item["id"]) and is_archive_path(path, root) and (
            is_archive_path(path, root / "群友画像" / "跨群总档案")
            and matches_cross_profile_archive(path, item, self.cfg_mgr.config.timezone)
        ):
            path.unlink(missing_ok=True)
