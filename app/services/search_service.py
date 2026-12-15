from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from app.config import ConfigManager
from app.database import Database


def extract_search_keywords(query: str) -> List[str]:
    """将用户输入拆分为检索关键词（同时保留完整短语与有效中英文词块）。"""
    q = (query or "").strip()
    if not q:
        return []
    parts = [p.strip() for p in re.split(r"[\s,，、;；]+", q) if p.strip()]
    return list(dict.fromkeys(parts))[:8]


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


class SearchService:
    """统一跨群全文检索服务（基于 SQLite FTS5 trigram + 短词混合回退，覆盖原始消息 / 归档日报 / 历史问答）。"""

    def __init__(self, cfg_mgr: ConfigManager, db: Database):
        self.cfg_mgr = cfg_mgr
        self.db = db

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
            for m in raw_msgs:
                gid = str(m["group_id"])
                messages_out.append(
                    {
                        **m,
                        "group_name": group_name_map.get(gid, f"群{gid}"),
                        "snippet": _make_snippet(m.get("content", ""), keywords),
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
        }
