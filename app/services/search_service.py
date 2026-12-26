from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from app.cleaner import expand_voice_content
from app.config import ConfigManager
from app.database import Database
from app.services.profile_insights import profile_fields, visible_profile
from app.storage.message_repo import extract_search_keywords


def _make_snippet(text: str, keywords: List[str], max_len: int = 160) -> str:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    if len(clean) <= max_len:
        return clean
    lower = clean.lower()
    for kw in keywords:
        idx = lower.find(kw.lower())
        if idx >= 0:
            start = max(0, idx - 40)
            end = min(len(clean), start + max_len)
            prefix = "…" if start > 0 else ""
            suffix = "…" if end < len(clean) else ""
            return f"{prefix}{clean[start:end]}{suffix}"
    return clean[:max_len] + "…"


def _message_snippet(body: str, images: List[str], keywords: List[str]) -> str:
    terms = [kw.lower() for kw in keywords]
    hits = []
    for text in images:
        lower = text.lower()
        if any(term in lower for term in terms):
            excerpt = _make_snippet(text, keywords, 120)
            if excerpt not in hits:
                hits.append(excerpt)
                if len(hits) == 2:
                    break
    if not hits:
        return _make_snippet(body, keywords)
    lower = body.lower()
    prefix = _make_snippet(body, keywords, 100) + " " if any(term in lower for term in terms) else ""
    return prefix + "[图片文字] " + " / ".join(hits)


class SearchService:
    """统一跨群全文检索服务（基于 SQLite FTS5 trigram + 短词混合回退，覆盖原始消息 / 归档日报 / 历史问答）。"""

    def __init__(self, cfg_mgr: ConfigManager, db: Database):
        self.cfg_mgr = cfg_mgr
        self.db = db

    def search_profiles(self, keywords, group_ids=None, limit=40, respect_allowed=True):
        if not keywords:
            return []
        cfg = self.cfg_mgr.config
        gids = [g.group_id for g in cfg.whitelist_groups if g.enabled and (not group_ids or g.group_id in group_ids)]
        if not gids:
            return []

        def visible(p):
            return visible_profile(cfg, p, respect_allowed=respect_allowed)

        items = self.db.profiles.search(keywords, group_ids=gids, limit=limit, visible=visible)
        if len(gids) > 1:
            items += self.db.profiles.search_cross_group(keywords, group_ids=gids, limit=limit, visible=visible)
        items.sort(key=lambda p: (-p["match_count"], -p["updated_at"]))
        hits = []
        for p in items[:limit]:
            fields = list(profile_fields(p))
            fields.sort(key=lambda x: (
                -sum(k.lower() in x["value"].lower() for k in keywords), x["confidence"] != "fact"
            ))
            facts = []
            for f in fields[:5]:
                confidence = "自述" if f["confidence"] == "fact" and f.get("evidence") else "推断"
                basis = f.get("evidence") or f.get("basis") or ""
                facts.append(f"{f['label']}（{confidence}）{f['value'][:80]} {basis[:70]}")
            sources = p.get("source_group_ids") or [p["group_id"]]
            tags = list(dict.fromkeys(p["tags"] + p["user_tags"]))
            text = "\n".join([p["one_liner"], *facts, *tags, p["user_note"], p["biography_md"],
                              *(d["summary"] for d in p.get("group_differences", []))])
            hits.append({
                "id": p["id"], "cross_group": len(sources) > 1, "group_ids": sources,
                "group_id": sources[0], "group_name": "、".join(cfg.get_group(g).name for g in sources),
                "sender_id": p["sender_id"], "display_name": p["display_name"], "tags": tags,
                "one_liner": p["one_liner"], "snippet": _make_snippet(text, keywords, 200),
                "facts": facts, "user_note": p["user_note"][:120], "updated_at": p["updated_at"],
            })
        return hits

    def search(
        self,
        query: str,
        *,
        scope: str = "all",
        group_ids: Optional[List[str]] = None,
        days: Optional[int] = None,
        limit: int = 40,
        respect_sender_whitelist: bool = True,
    ) -> Dict[str, Any]:
        keywords = extract_search_keywords(query)
        if not keywords:
            return {
                "query": query,
                "keywords": [],
                "messages": [],
                "summaries": [],
                "qa_sessions": [],
                "syntheses": [], "profiles": [],
            }

        cfg = self.cfg_mgr.config
        group_name_map = {g.group_id: g.name for g in cfg.whitelist_groups}
        target_gids = [str(g).strip() for g in (group_ids or []) if str(g).strip()]
        scope_norm = (scope or "all").strip().lower()
        lim = min(200, max(1, int(limit)))

        messages_out: List[Dict[str, Any]] = []
        summaries_out: List[Dict[str, Any]] = []
        qa_out: List[Dict[str, Any]] = []
        syntheses_out: List[Dict[str, Any]] = []

        if scope_norm in ("all", "messages"):
            wl_map: Dict[str, List[str]] = {}
            if respect_sender_whitelist:
                for g in cfg.whitelist_groups:
                    allowed = g.normalized_allowed_senders()
                    if allowed:
                        wl_map[g.group_id] = allowed
            raw_msgs = self.db.search_messages_cross_group(
                group_ids=target_gids or None,
                keywords=keywords,
                days=days,
                limit=lim,
                allowed_senders_by_group=wl_map or None,
            )
            self.db.media.attach_to_messages(raw_msgs)
            image_texts = self.db.messages.image_texts(raw_msgs)
            for m in raw_msgs:
                gid = str(m["group_id"])
                expanded_body = expand_voice_content(m)
                images = image_texts.get((gid, str(m["message_id"])), [])
                messages_out.append(
                    {
                        **m,
                        "group_name": group_name_map.get(gid, f"群{gid}"),
                        "snippet": _message_snippet(expanded_body, images, keywords),
                    }
                )

        if scope_norm in ("all", "summaries"):
            raw_sums = self.db.search_summaries(
                keywords,
                group_ids=target_gids or None,
                limit=lim,
            )
            for s in raw_sums:
                summaries_out.append(
                    {
                        "id": s["id"],
                        "group_id": s["group_id"],
                        "group_name": s["group_name"],
                        "summary_date": s["summary_date"],
                        "range_mode": s.get("range_mode") or "incremental",
                        "message_count": s["message_count"],
                        "model": s["model"],
                        "created_at": s["created_at"],
                        "snippet": _make_snippet(s.get("content", ""), keywords, max_len=200),
                    }
                )

        if scope_norm in ("all", "qa"):
            # 历史问答库检索
            joined_kw = " ".join(keywords)
            single_gid = target_gids[0] if len(target_gids) == 1 else None
            sessions = self.db.qa.list_sessions(
                group_id=single_gid,
                keyword=joined_kw,
                limit=lim,
            )
            if len(target_gids) > 1:
                gid_set = set(target_gids)
                sessions = [s for s in sessions if gid_set.intersection(s.get("group_ids") or [])]
            qa_out = sessions

        if scope_norm in ("all", "syntheses"):
            raw_syns = self.db.syntheses.search(
                keywords,
                group_ids=target_gids or None,
                limit=lim,
            )
            for syn in raw_syns:
                syntheses_out.append(
                    {
                        "id": syn["id"],
                        "mode": syn["mode"],
                        "title": syn["title"],
                        "topic_query": syn.get("topic_query") or "",
                        "period_label": syn.get("period_label") or "",
                        "group_names": syn.get("group_names") or [],
                        "source_count": syn.get("source_count") or 0,
                        "model": syn.get("model") or "",
                        "updated_at": syn.get("updated_at") or syn.get("created_at") or 0,
                        "snippet": _make_snippet(syn.get("content", ""), keywords, max_len=200),
                    }
                )

        return {
            "query": query,
            "keywords": keywords,
            "messages": messages_out,
            "summaries": summaries_out,
            "qa_sessions": qa_out,
            "syntheses": syntheses_out,
            "profiles": self.search_profiles(keywords, target_gids, lim, respect_sender_whitelist)
            if scope_norm in ("all", "profiles") else [],
        }
