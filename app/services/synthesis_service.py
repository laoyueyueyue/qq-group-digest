from __future__ import annotations

import asyncio
import json
import time
from datetime import timedelta
from typing import Any, Dict, List, Optional, Tuple

from app.archive import delete_archive_file, is_archive_path, write_synthesis_markdown
from app.config import ConfigManager
from app.database import Database
from app.llm import LLMClient
from app.paths import AppPaths
from app.prompts.synthesis import (
    PERIOD_FINAL_PROMPT,
    PERIOD_MAP_PROMPT,
    TOPIC_FINAL_PROMPT,
    TOPIC_MAP_PROMPT,
)
from app.services.search_service import SearchService, extract_search_keywords
from app.services.task_manager import TaskCancelledError, TaskManager
from app.tz import fmt_ts, now_in_tz, parse_date_bounds_ts


PERIOD_PRESETS = {
    "this_week": "本周综述（周一至今）",
    "last_week": "上周周报",
    "7days": "近 7 天综述",
    "30days": "近 30 天综述",
    "this_month": "本月综述",
    "last_month": "上月月报",
    "custom": "自定义时段",
}


def resolve_period_dates(
    preset: str = "7days",
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    tz_name: str = "Asia/Shanghai",
) -> Tuple[str, str, int, int, str]:
    """根据业务时区解析周期预设为 (start_date, end_date, start_ts, end_ts, label)。"""
    now = now_in_tz(tz_name)
    today = now.date()
    key = (preset or "7days").strip().lower()

    if key == "this_week":
        s_day = today - timedelta(days=today.weekday())
        e_day = today
        s_str, e_str = s_day.isoformat(), e_day.isoformat()
        label = f"本周 ({s_str} ~ {e_str})"
    elif key == "last_week":
        this_mon = today - timedelta(days=today.weekday())
        s_day = this_mon - timedelta(days=7)
        e_day = this_mon - timedelta(days=1)
        s_str, e_str = s_day.isoformat(), e_day.isoformat()
        label = f"上周 ({s_str} ~ {e_str})"
    elif key == "30days":
        s_day = today - timedelta(days=29)
        e_day = today
        s_str, e_str = s_day.isoformat(), e_day.isoformat()
        label = f"近30天 ({s_str} ~ {e_str})"
    elif key == "this_month":
        s_day = today.replace(day=1)
        e_day = today
        s_str, e_str = s_day.isoformat(), e_day.isoformat()
        label = f"{today:%Y年%m月} ({s_str} ~ {e_str})"
    elif key == "last_month":
        first_this = today.replace(day=1)
        e_day = first_this - timedelta(days=1)
        s_day = e_day.replace(day=1)
        s_str, e_str = s_day.isoformat(), e_day.isoformat()
        label = f"{s_day:%Y年%m月} ({s_str} ~ {e_str})"
    elif key == "custom":
        if not start_date or not end_date:
            raise ValueError("自定义时段请填写完整的开始和结束日期")
        s_str, e_str = start_date.strip(), end_date.strip()
        label = f"{s_str} ~ {e_str}"
    else:
        # default: 7days
        s_day = today - timedelta(days=6)
        e_day = today
        s_str, e_str = s_day.isoformat(), e_day.isoformat()
        label = f"近7天 ({s_str} ~ {e_str})"

    start_ts, end_ts, norm_start, norm_end = parse_date_bounds_ts(s_str, e_str, tz_name)
    if key == "custom":
        label = f"{norm_start} ~ {norm_end}"
    return norm_start, norm_end, start_ts, end_ts, label


def _make_excerpt(text: str, max_len: int = 180) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= max_len:
        return clean
    return clean[:max_len].rstrip() + "…"


def _pack_blocks_into_chunks(blocks: List[str], max_chars: int) -> List[str]:
    """按素材块边界装入分段；单份超大素材则按段落切分，确保不截断句子。"""
    limit = max(3000, int(max_chars or 12000))
    chunks: List[str] = []
    buf: List[str] = []
    buf_len = 0

    def flush() -> None:
        nonlocal buf, buf_len
        if buf:
            chunks.append("\n\n".join(buf))
            buf = []
            buf_len = 0

    for block in blocks:
        b = block.strip()
        if not b:
            continue
        if len(b) > limit:
            flush()
            # 拆超大素材：保留首行标题头作为后续切片上下文
            lines = b.splitlines()
            header = lines[0] if lines else ""
            sub_buf: List[str] = []
            sub_len = 0
            for para in b.split("\n\n"):
                p = para.strip()
                if not p:
                    continue
                if sub_buf and sub_len + len(p) + 2 > limit:
                    chunks.append("\n\n".join(sub_buf))
                    sub_buf = [f"{header}（续）"] if header else []
                    sub_len = len(sub_buf[0]) if sub_buf else 0
                if len(p) > limit:
                    for i in range(0, len(p), limit - len(header) - 20):
                        piece = p[i : i + limit - len(header) - 20]
                        if sub_buf:
                            chunks.append("\n\n".join(sub_buf))
                            sub_buf = [f"{header}（续）"] if header else []
                            sub_len = len(sub_buf[0]) if sub_buf else 0
                        sub_buf.append(piece)
                        sub_len += len(piece) + 2
                else:
                    sub_buf.append(p)
                    sub_len += len(p) + 2
            if sub_buf:
                chunks.append("\n\n".join(sub_buf))
            continue

        if buf and buf_len + len(b) + 2 > limit:
            flush()
        buf.append(b)
        buf_len += len(b) + 2

    flush()
    return chunks


class SynthesisService:
    """跨日报知识整合核心服务：0 Token 候选召回与去重、双模型异步整合、归档与来源追溯。"""

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        db: Database,
        llm_client: LLMClient,
        search_service: SearchService,
        task_manager: TaskManager,
        paths: AppPaths,
    ):
        self.cfg_mgr = cfg_mgr
        self.db = db
        self.llm_client = llm_client
        self.search_service = search_service
        self.task_manager = task_manager
        self.paths = paths

    # ---------- 0 Token 候选召回 ----------

    def find_candidates(
        self,
        *,
        mode: str = "period",
        period_preset: str = "7days",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        group_ids: Optional[List[str]] = None,
        topic_query: str = "",
        include_favorites: bool = True,
        include_qa: bool = True,
        limit: int = 80,
    ) -> Dict[str, Any]:
        cfg = self.cfg_mgr.config
        tz = cfg.timezone
        mode_norm = "topic" if (mode or "").strip().lower() == "topic" else "period"
        target_gids = [str(g).strip() for g in (group_ids or []) if str(g).strip()]
        gid_set = set(target_gids)
        lim = max(1, min(150, int(limit)))

        s_date, e_date, s_ts, e_ts, period_label = "", "", 0, 0, ""
        if mode_norm == "period":
            s_date, e_date, s_ts, e_ts, period_label = resolve_period_dates(
                period_preset, start_date, end_date, tz
            )
        elif start_date and end_date:
            s_ts, e_ts, s_date, e_date = parse_date_bounds_ts(start_date, end_date, tz)
            period_label = f"{s_date} ~ {e_date}"

        summaries = self._find_candidate_summaries(
            mode=mode_norm,
            target_gids=target_gids,
            start_date=s_date,
            end_date=e_date,
            topic_query=topic_query,
            limit=lim,
        )
        favorites = (
            self._find_candidate_favorites(
                mode=mode_norm,
                gid_set=gid_set,
                start_ts=s_ts,
                end_ts=e_ts,
                topic_query=topic_query,
                tz_name=tz,
                limit=min(50, lim),
            )
            if include_favorites
            else []
        )
        qa_sessions = (
            self._find_candidate_qa(
                mode=mode_norm,
                gid_set=gid_set,
                start_ts=s_ts,
                end_ts=e_ts,
                topic_query=topic_query,
                tz_name=tz,
                limit=min(40, lim),
            )
            if include_qa
            else []
        )

        rec_chars = (
            sum(x["char_count"] for x in summaries if x["recommended"])
            + sum(x["char_count"] for x in favorites if x["recommended"])
            + sum(x["char_count"] for x in qa_sessions if x["recommended"])
        )
        chunk_max = max(3000, int(cfg.llm.chunk_max_chars or 12000))
        est_chunks = max(1, (rec_chars + chunk_max - 1) // chunk_max) if rec_chars else 0

        suggested_title = self._suggest_title(
            mode=mode_norm,
            topic_query=topic_query,
            period_label=period_label,
            target_gids=target_gids,
            summaries=summaries,
        )

        return {
            "mode": mode_norm,
            "period_label": period_label,
            "start_date": s_date,
            "end_date": e_date,
            "suggested_title": suggested_title,
            "summaries": summaries,
            "favorites": favorites,
            "qa_sessions": qa_sessions,
            "estimated_chars": rec_chars,
            "estimated_chunks": est_chunks,
            "chunk_max_chars": chunk_max,
        }

    def _suggest_title(
        self,
        *,
        mode: str,
        topic_query: str,
        period_label: str,
        target_gids: List[str],
        summaries: List[Dict[str, Any]],
    ) -> str:
        cfg = self.cfg_mgr.config
        if mode == "topic":
            q = topic_query.strip()
            return f"{q} · 专题整合" if q else "跨日报专题整合"
        if len(target_gids) == 1:
            g = cfg.get_group(target_gids[0])
            prefix = g.name if g else (summaries[0]["group_name"] if summaries else f"群{target_gids[0]}")
        elif len(target_gids) > 1:
            prefix = f"{len(target_gids)}个群聊"
        else:
            prefix = "全群"
        return f"{prefix} · {period_label or '周期综述'}"

    def _find_candidate_summaries(
        self,
        *,
        mode: str,
        target_gids: List[str],
        start_date: str,
        end_date: str,
        topic_query: str,
        limit: int,
    ) -> List[Dict[str, Any]]:
        if mode == "topic" and topic_query.strip():
            keywords = extract_search_keywords(topic_query)
            raw = self.db.search_summaries(
                keywords,
                group_ids=target_gids or None,
                limit=limit,
            )
            if start_date and end_date:
                raw = [r for r in raw if start_date <= (r.get("summary_date") or "") <= end_date]
            raw.sort(key=lambda r: (r.get("summary_date") or "", int(r.get("created_at") or 0)))
        else:
            clauses: List[str] = []
            params: List[Any] = []
            if target_gids:
                placeholders = ",".join("?" for _ in target_gids)
                clauses.append(f"group_id IN ({placeholders})")
                params.extend(target_gids)
            if start_date and end_date:
                clauses.append("summary_date >= ? AND summary_date <= ?")
                params.extend([start_date, end_date])
            where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
            with self.db.conn_mgr.read() as conn:
                rows = conn.execute(
                    f"SELECT * FROM summaries{where} ORDER BY summary_date ASC, created_at ASC, id ASC LIMIT ?",
                    [*params, limit],
                ).fetchall()
                raw = [dict(r) for r in rows]

        # 同群同日去重：有 today 全天日报时，默认推荐最新一份全天日报，同日增量标记 dedup_hint 且默认不勾选
        latest_today: Dict[Tuple[str, str], int] = {}
        for r in raw:
            if (r.get("range_mode") or "") == "today":
                key = (str(r["group_id"]), str(r["summary_date"]))
                latest_today[key] = int(r["id"])

        items: List[Dict[str, Any]] = []
        for r in raw:
            key = (str(r["group_id"]), str(r["summary_date"]))
            rmode = r.get("range_mode") or "incremental"
            recommended = True
            dedup_hint = ""
            if mode == "period" and key in latest_today:
                if rmode == "incremental":
                    recommended = False
                    dedup_hint = "同日已有全天日报，默认跳过防重复"
                elif rmode == "today" and int(r["id"]) != latest_today[key]:
                    recommended = False
                    dedup_hint = "同日有更新的全天日报"
            content = r.get("content") or ""
            items.append(
                {
                    "id": int(r["id"]),
                    "group_id": str(r["group_id"]),
                    "group_name": r.get("group_name") or str(r["group_id"]),
                    "summary_date": r.get("summary_date") or "",
                    "range_mode": rmode,
                    "message_count": int(r.get("message_count") or 0),
                    "model": r.get("model") or "",
                    "created_at": int(r.get("created_at") or 0),
                    "char_count": len(content),
                    "snippet": _make_excerpt(content, 160),
                    "recommended": recommended,
                    "dedup_hint": dedup_hint,
                }
            )
        return items

    def _find_candidate_favorites(
        self,
        *,
        mode: str,
        gid_set: set[str],
        start_ts: int,
        end_ts: int,
        topic_query: str,
        tz_name: str,
        limit: int,
    ) -> List[Dict[str, Any]]:
        kw = topic_query.strip() if mode == "topic" else ""
        res = self.db.knowledge.find(keyword=kw, limit=200, offset=0)
        items: List[Dict[str, Any]] = []
        for fav in res["items"]:
            # 避免把整合笔记自己再次套娃为默认候选
            if fav.get("kind") == "synthesis":
                continue
            fgids = set(str(g) for g in (fav.get("group_ids") or []))
            if gid_set and fgids and not gid_set.intersection(fgids):
                continue
            ts = int(fav.get("source_ts") or fav.get("created_at") or 0)
            if start_ts and end_ts and not (start_ts <= ts <= end_ts):
                continue
            content = fav.get("content") or ""
            note = fav.get("note") or ""
            items.append(
                {
                    "id": int(fav["id"]),
                    "kind": fav.get("kind") or "message",
                    "title": fav.get("title") or "知识收藏",
                    "category": fav.get("category") or "",
                    "tags": fav.get("tags") or [],
                    "source_label": fav.get("source_label") or "",
                    "source_date": fmt_ts(ts, "%Y-%m-%d", tz_name) if ts else "",
                    "char_count": len(content) + len(note),
                    "snippet": _make_excerpt(content, 140),
                    # 专题模式下命中的收藏默认推荐；周期模式下默认不抢占比重，由用户按需勾选
                    "recommended": mode == "topic" and bool(kw),
                }
            )
            if len(items) >= limit:
                break
        return items

    def _find_candidate_qa(
        self,
        *,
        mode: str,
        gid_set: set[str],
        start_ts: int,
        end_ts: int,
        topic_query: str,
        tz_name: str,
        limit: int,
    ) -> List[Dict[str, Any]]:
        kw = topic_query.strip() if mode == "topic" else ""
        sessions = self.db.qa.list_sessions(keyword=kw or None, limit=150)
        items: List[Dict[str, Any]] = []
        for s in sessions:
            if int(s.get("turn_count") or 0) <= 0:
                continue
            sgids = set(str(g) for g in (s.get("group_ids") or []))
            if gid_set and sgids and not gid_set.intersection(sgids):
                continue
            ts = int(s.get("updated_at") or s.get("created_at") or 0)
            if start_ts and end_ts and not (start_ts <= ts <= end_ts):
                continue
            detail = self.db.qa.get_session(int(s["id"]))
            if not detail or not detail.get("messages"):
                continue
            chars = sum(len(m.get("content") or "") for m in detail["messages"])
            preview_src = next(
                (m["content"] for m in reversed(detail["messages"]) if m.get("role") == "assistant"),
                detail["messages"][-1].get("content", ""),
            )
            items.append(
                {
                    "id": int(s["id"]),
                    "title": s.get("title") or "历史问答",
                    "source_type": s.get("source_type") or "group_qa",
                    "turn_count": int(s.get("turn_count") or 0),
                    "group_ids": s.get("group_ids") or [],
                    "source_date": fmt_ts(ts, "%Y-%m-%d", tz_name) if ts else "",
                    "char_count": chars,
                    "snippet": _make_excerpt(preview_src, 140),
                    "recommended": mode == "topic" and bool(kw),
                }
            )
            if len(items) >= limit:
                break
        return items

    # ---------- 异步整合任务编排 ----------

    def start_generate(
        self,
        *,
        mode: str = "period",
        title: str = "",
        topic_query: str = "",
        period_label: str = "",
        start_date: str = "",
        end_date: str = "",
        summary_ids: Optional[List[int]] = None,
        favorite_ids: Optional[List[int]] = None,
        qa_session_ids: Optional[List[int]] = None,
        style: str = "auto",
        custom_focus: str = "",
        model: str = "",
    ) -> Dict[str, Any]:
        s_ids = list(dict.fromkeys(int(x) for x in (summary_ids or []) if int(x) > 0))
        f_ids = list(dict.fromkeys(int(x) for x in (favorite_ids or []) if int(x) > 0))
        q_ids = list(dict.fromkeys(int(x) for x in (qa_session_ids or []) if int(x) > 0))
        if not (s_ids or f_ids or q_ids):
            raise ValueError("请至少勾选 1 份历史日报、知识收藏或历史问答作为整合素材")

        existing = self.task_manager.find_running("synthesis", "global")
        if existing:
            return {
                "task_id": existing["task_id"],
                "already_running": True,
                "task": dict(existing),
            }

        mode_norm = "topic" if (mode or "").strip().lower() == "topic" else "period"
        clean_title = title.strip() or (
            f"{topic_query.strip()} · 专题整合" if mode_norm == "topic" and topic_query.strip()
            else f"{period_label.strip() or '跨日报'} · 知识整合"
        )

        task_id = self.task_manager.create_task(
            kind="synthesis",
            group_id="global",
            group_name=clean_title,
            id_prefix="syn_",
            initial_fields={
                "mode": mode_norm,
                "title": clean_title,
                "topic_query": topic_query.strip(),
                "period_label": period_label.strip(),
                "start_date": start_date.strip(),
                "end_date": end_date.strip(),
                "summary_ids": s_ids,
                "favorite_ids": f_ids,
                "qa_session_ids": q_ids,
                "style": (style or "auto").strip().lower(),
                "custom_focus": custom_focus.strip(),
                "model_override": model.strip(),
                "message": "正在整理已选素材...",
            },
        )
        return {
            "task_id": task_id,
            "already_running": False,
            "task": dict(self.task_manager.get_task(task_id) or {}),
        }

    def _assemble_materials(
        self,
        *,
        summary_ids: List[int],
        favorite_ids: List[int],
        qa_session_ids: List[int],
        tz_name: str,
    ) -> Tuple[List[str], List[Dict[str, Any]], List[str], List[str], str, str]:
        """组装确定性编号素材块，同时收集来源元数据、覆盖群聊与日期边界。"""
        cfg = self.cfg_mgr.config
        blocks: List[str] = []
        sources: List[Dict[str, Any]] = []
        group_ids: List[str] = []
        group_names: List[str] = []
        dates: List[str] = []

        def track_group(gid: str, gname: str = "") -> None:
            g = str(gid or "").strip()
            if not g:
                return
            if g not in group_ids:
                group_ids.append(g)
            resolved = gname.strip()
            if not resolved:
                grp = cfg.get_group(g)
                resolved = grp.name if grp else f"群{g}"
            if resolved and resolved not in group_names:
                group_names.append(resolved)

        # 1. 历史日报（按日期顺序编号 D1, D2...）
        loaded_summaries = []
        for sid in summary_ids:
            row = self.db.get_summary_by_id(sid)
            if row:
                loaded_summaries.append(row)
        loaded_summaries.sort(key=lambda r: (r.get("summary_date") or "", int(r.get("created_at") or 0), int(r["id"])))

        for idx, row in enumerate(loaded_summaries, start=1):
            ref = f"D{idx}"
            sdate = row.get("summary_date") or ""
            gname = row.get("group_name") or str(row["group_id"])
            rmode = row.get("range_mode") or "incremental"
            track_group(str(row["group_id"]), gname)
            if sdate:
                dates.append(sdate)
            content = (row.get("content") or "").strip()
            blocks.append(
                f"=== [{ref}] 历史日报 | 群聊：{gname} | 日期：{sdate} | 模式：{rmode} ===\n{content}"
            )
            sources.append(
                {
                    "ref_key": ref,
                    "source_kind": "summary",
                    "source_id": int(row["id"]),
                    "source_title": f"{gname} · {sdate} ({rmode})",
                    "source_group_name": gname,
                    "source_date": sdate,
                    "source_excerpt": _make_excerpt(content, 160),
                }
            )

        # 2. 知识收藏（编号 F1, F2...）
        loaded_favs = []
        for fid in favorite_ids:
            row = self.db.knowledge.get(fid)
            if row:
                loaded_favs.append(row)
        loaded_favs.sort(key=lambda r: (int(r.get("source_ts") or r.get("created_at") or 0), int(r["id"])))

        for idx, row in enumerate(loaded_favs, start=1):
            ref = f"F{idx}"
            ts = int(row.get("source_ts") or row.get("created_at") or 0)
            sdate = fmt_ts(ts, "%Y-%m-%d", tz_name) if ts else ""
            if sdate:
                dates.append(sdate)
            for gid in row.get("group_ids") or []:
                track_group(str(gid))
            glabel = row.get("source_label") or "知识收藏"
            note_part = f"\n用户备注：{row['note']}" if row.get("note") else ""
            content = (row.get("content") or "").strip()
            blocks.append(
                f"=== [{ref}] 知识收藏 | 标题：{row.get('title') or ''} | 来源：{glabel} | 日期：{sdate} ===\n"
                f"{content}{note_part}"
            )
            sources.append(
                {
                    "ref_key": ref,
                    "source_kind": "favorite",
                    "source_id": int(row["id"]),
                    "source_title": row.get("title") or "知识收藏",
                    "source_group_name": glabel,
                    "source_date": sdate,
                    "source_excerpt": _make_excerpt(content, 160),
                }
            )

        # 3. 历史问答（编号 Q1, Q2...，省略思考过程）
        loaded_qas = []
        for qid in qa_session_ids:
            detail = self.db.qa.get_session(qid)
            if detail and detail.get("messages"):
                loaded_qas.append(detail)
        loaded_qas.sort(key=lambda r: (int(r.get("updated_at") or r.get("created_at") or 0), int(r["id"])))

        for idx, detail in enumerate(loaded_qas, start=1):
            ref = f"Q{idx}"
            ts = int(detail.get("updated_at") or detail.get("created_at") or 0)
            sdate = fmt_ts(ts, "%Y-%m-%d", tz_name) if ts else ""
            if sdate:
                dates.append(sdate)
            for gid in detail.get("group_ids") or []:
                track_group(str(gid))
            turns = []
            for m in detail["messages"]:
                role_lbl = "提问" if m.get("role") == "user" else "回答"
                body = (m.get("content") or "").strip()
                if body:
                    turns.append(f"{role_lbl}：{body}")
            qa_text = "\n\n".join(turns)
            qtitle = detail.get("title") or "历史问答"
            blocks.append(
                f"=== [{ref}] 历史问答 | 主题：{qtitle} | 日期：{sdate} ===\n{qa_text}"
            )
            sources.append(
                {
                    "ref_key": ref,
                    "source_kind": "qa",
                    "source_id": int(detail["id"]),
                    "source_title": qtitle,
                    "source_group_name": "历史问答",
                    "source_date": sdate,
                    "source_excerpt": _make_excerpt(qa_text, 160),
                }
            )

        min_date = min(dates) if dates else ""
        max_date = max(dates) if dates else ""
        return blocks, sources, group_ids, group_names, min_date, max_date

    async def run_generate_task(self, task_id: str) -> None:
        task = self.task_manager.get_task(task_id)
        if not task:
            return
        cfg = self.cfg_mgr.config
        mode = task["mode"]
        title = task["title"]
        topic_query = task["topic_query"]
        period_label = task["period_label"]
        style = task["style"]
        custom_focus = task["custom_focus"]
        model_override = task["model_override"]

        def progress(stage: str, current: int, total: int, message: str) -> None:
            self.task_manager.update_task(
                task_id, stage=stage, current=current, total=total, message=message
            )

        lock = self.task_manager.group_lock("synthesis", "global")
        async with lock:
            try:
                progress("reading", 0, 1, "正在读取并编号所选日报、收藏与问答素材...")
                blocks, sources, group_ids, group_names, min_d, max_d = await asyncio.to_thread(
                    self._assemble_materials,
                    summary_ids=task["summary_ids"],
                    favorite_ids=task["favorite_ids"],
                    qa_session_ids=task["qa_session_ids"],
                    tz_name=cfg.timezone,
                )
                if not blocks:
                    raise ValueError("所选素材已不存在或内容为空，请重新勾选后再试")
                if self.task_manager.is_cancelled(task_id):
                    raise TaskCancelledError("已手动停止整合任务")

                start_date = task["start_date"] or min_d
                end_date = task["end_date"] or max_d
                eff_period = period_label or (f"{start_date} ~ {end_date}" if start_date and end_date else "")

                chunks = _pack_blocks_into_chunks(blocks, cfg.llm.chunk_max_chars)
                llm_cfg = (
                    cfg.llm.model_copy(update={"model": model_override})
                    if model_override
                    else cfg.llm
                )

                if mode == "topic":
                    summary_prompt = TOPIC_FINAL_PROMPT
                    map_prompt = TOPIC_MAP_PROMPT
                    extra_focus = f"目标专题：{topic_query or title}"
                    if custom_focus:
                        extra_focus += f"\n额外关注重点：{custom_focus}"
                else:
                    summary_prompt = PERIOD_FINAL_PROMPT
                    map_prompt = PERIOD_MAP_PROMPT
                    extra_focus = custom_focus

                group_label = "、".join(group_names[:5]) + (
                    f" 等{len(group_names)}个群" if len(group_names) > 5 else ""
                )
                range_label = (
                    f"专题：{topic_query or title}（覆盖 {eff_period}）"
                    if mode == "topic" and eff_period
                    else (f"专题：{topic_query or title}" if mode == "topic" else (eff_period or title))
                )

                result = await self.llm_client.summarize_chunks(
                    cfg=llm_cfg,
                    group_id=group_ids[0] if len(group_ids) == 1 else "synthesis",
                    group_name=group_label or "跨群知识整合",
                    time_range_label=range_label,
                    chunks=chunks,
                    summary_prompt=summary_prompt,
                    map_prompt=map_prompt,
                    custom_focus=extra_focus,
                    summary_style=style,
                    allowed_senders_count=0,
                    append_citation_instruction=False,
                    task_type_prefix="synthesis",
                    on_progress=progress,
                    should_cancel=lambda: self.task_manager.is_cancelled(task_id),
                )
                if self.task_manager.is_cancelled(task_id):
                    raise TaskCancelledError("已手动停止整合任务")
                if not (result.content or "").strip():
                    raise ValueError("模型返回了空内容，本次未保存")

                progress("saving", 1, 1, "正在写入数据库与 Obsidian 知识整合归档...")
                sid = self.db.syntheses.create(
                    mode=mode,
                    title=title,
                    topic_query=topic_query,
                    period_label=eff_period,
                    start_date=start_date,
                    end_date=end_date,
                    group_ids=group_ids,
                    group_names=group_names,
                    style=style,
                    model=result.model or llm_cfg.model,
                    prompt_tokens=result.prompt_tokens,
                    completion_tokens=result.completion_tokens,
                    total_tokens=result.total_tokens,
                    archive_path="",
                    content=result.content.strip(),
                    sources=sources,
                )
                saved = self.db.syntheses.get(sid)
                archive_path = write_synthesis_markdown(
                    synthesis_id=sid,
                    mode=mode,
                    title=title,
                    topic_query=topic_query,
                    period_label=eff_period,
                    start_date=start_date,
                    end_date=end_date,
                    group_names=group_names,
                    model=result.model or llm_cfg.model,
                    total_tokens=result.total_tokens,
                    content=result.content.strip(),
                    sources=sources,
                    created_at=saved["created_at"] if saved else int(time.time()),
                    tz_name=cfg.timezone,
                    archives_dir=self.paths.archives_dir,
                )
                self.db.syntheses.set_archive_path(sid, str(archive_path))
                self.task_manager.update_task(
                    task_id,
                    status="done",
                    stage="done",
                    current=1,
                    total=1,
                    message="知识整合已生成并归档",
                    result={"synthesis_id": sid, "archive_path": str(archive_path)},
                )
            except TaskCancelledError as exc:
                self.task_manager.update_task(
                    task_id, status="cancelled", message=str(exc) or "已手动停止整合任务"
                )
            except Exception as exc:
                self.task_manager.update_task(
                    task_id, status="failed", message="知识整合失败", error=str(exc)
                )

    def delete_synthesis(self, synthesis_id: int) -> bool:
        deleted = self.db.syntheses.delete(synthesis_id)
        if not deleted:
            return False
        apath = deleted.get("archive_path") or ""
        if apath:
            from pathlib import Path
            p = Path(apath)
            if is_archive_path(p, self.paths.archives_dir):
                delete_archive_file(str(p))
        return True
