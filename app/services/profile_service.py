from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.archive import delete_archive_file, write_profile_markdown
from app.cleaner import (
    NOISE_EXACT,
    ONLY_STICKERS_RE,
    SHORT_CHATTER_RE,
    clean_messages,
    expand_voice_content,
    is_pure_noise,
    split_into_chunks,
)
from app.config import ConfigManager, WhitelistGroup
from app.database import Database
from app.llm import LLMClient
from app.paths import AppPaths
from app.prompts.profile import (
    PROFILE_DIMENSIONS,
    PROFILE_MAP_PROMPT,
    build_profile_final_prompt,
    build_profile_screen_prompt,
)
from app.services.profile_insights import (
    compare_profiles,
    interaction_graph,
    interaction_replies,
    mini_index,
    visible_profile,
)
from app.services.task_manager import TaskCancelledError, TaskManager
from app.storage.message_repo import MessageRepository
from app.tz import dt_from_ts, fmt_ts

logger = logging.getLogger("qq_digest.services.profile")

DEFAULT_MIN_EFFECTIVE_MSGS = 20
DEFAULT_MIN_CHARS = 300
DEFAULT_PROFILE_CONCURRENCY = 3
MAX_PROFILE_CONCURRENCY = 6
MAX_MAP_CONCURRENCY_PER_MEMBER = 3
_SCREEN_COMBINED_MAX_CHARS = 24000


def clamp_profile_concurrency(value: Optional[int]) -> int:
    """将并发数安全钳制在 1..MAX_PROFILE_CONCURRENCY，避免打爆上游模型代理。"""
    if value is None:
        return DEFAULT_PROFILE_CONCURRENCY
    return max(1, min(MAX_PROFILE_CONCURRENCY, int(value)))


def compute_map_concurrency(member_concurrency: int, total_members: int) -> int:
    """根据批量成员并发数动态分配每成员 Map 分段并发度，防止并发乘法超限触发限流。"""
    eff_members = min(clamp_profile_concurrency(member_concurrency), max(1, int(total_members or 1)))
    return min(MAX_MAP_CONCURRENCY_PER_MEMBER, max(1, MAX_PROFILE_CONCURRENCY // eff_members))


def parse_profile_screen_output(raw_text: str) -> Optional[Tuple[bool, str]]:
    """解析快模型变更侦察输出；无法严格识别 has_new_info 布尔值时返回 None 以安全回退常规增量。"""
    obj = _extract_json_object(raw_text)
    if not isinstance(obj, dict) or "has_new_info" not in obj:
        return None
    raw_flag = obj.get("has_new_info")
    if isinstance(raw_flag, bool):
        has_new = raw_flag
    elif isinstance(raw_flag, str) and raw_flag.strip().lower() in ("true", "false"):
        has_new = raw_flag.strip().lower() == "true"
    else:
        return None
    reason = str(obj.get("reason") or "").strip()[:120]
    return has_new, reason

_JSON_BLOCK_RE = re.compile(
    r"<!--\s*PROFILE_JSON_START\s*-->(.*?)<!--\s*PROFILE_JSON_END\s*-->",
    re.DOTALL | re.IGNORECASE,
)
_BIO_BLOCK_RE = re.compile(
    r"<!--\s*PROFILE_BIO_START\s*-->(.*?)(?:<!--\s*PROFILE_BIO_END\s*-->|$)",
    re.DOTALL | re.IGNORECASE,
)
_FENCED_JSON_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)


def _canonical_sender(msg: Dict[str, Any]) -> Tuple[str, str]:
    sid = str(msg.get("sender_id") or "").strip()
    sname = str(msg.get("sender_name") or "群友").strip() or "群友"
    return (sid or sname), sname


def _is_effective_raw(
    content_raw: Any,
    msg_type: Any,
    reply_preview: Any,
    extracted_links: Any,
) -> Tuple[bool, int]:
    """与 _is_effective_msg 完全等价的无 dict 分配快速判定，返回 (是否有效, 清洗后字数)。"""
    content = content_raw.strip() if isinstance(content_raw, str) else str(content_raw or "").strip()
    if not content:
        return False, 0
    has_bracket = "[" in content
    if has_bracket and msg_type in ("sticker", "face") and ONLY_STICKERS_RE.match(content):
        return False, 0
    if len(content) <= 6 and content in NOISE_EXACT and not reply_preview and not extracted_links:
        return False, 0
    if has_bracket and not reply_preview and ONLY_STICKERS_RE.match(content):
        return False, 0
    if SHORT_CHATTER_RE.fullmatch(content):
        return False, 0
    return True, len(content)


def _is_effective_msg(msg: Dict[str, Any]) -> bool:
    if is_pure_noise(msg):
        return False
    content = expand_voice_content(msg).strip()
    if not content:
        return False
    if SHORT_CHATTER_RE.fullmatch(content):
        return False
    return True


def _is_sender_blocked(group: WhitelistGroup, sender_id: str, display_name: str = "") -> bool:
    blocked = set(group.blocked_senders or [])
    if not blocked:
        return False
    if sender_id in blocked:
        return True
    if display_name and not display_name.isdigit() and display_name in blocked:
        return True
    return False


def _merge_aliases(
    persisted: List[Dict[str, Any]],
    live: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    by_name: Dict[str, Dict[str, Any]] = {}
    for entry in persisted or []:
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        by_name[name] = {
            "name": name,
            "first_ts": int(entry.get("first_ts") or 0),
            "last_ts": int(entry.get("last_ts") or 0),
            "count": int(entry.get("count") or 0),
        }
    for entry in live or []:
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        fts = int(entry.get("first_ts") or 0)
        lts = int(entry.get("last_ts") or 0)
        cnt = int(entry.get("count") or 0)
        if name not in by_name:
            by_name[name] = {"name": name, "first_ts": fts, "last_ts": lts, "count": cnt}
        else:
            cur = by_name[name]
            if fts > 0 and (cur["first_ts"] == 0 or fts < cur["first_ts"]):
                cur["first_ts"] = fts
            if lts > cur["last_ts"]:
                cur["last_ts"] = lts
            cur["count"] = max(cur["count"], cnt)
    return sorted(by_name.values(), key=lambda x: (x["first_ts"] or x["last_ts"], x["name"]))


def _compute_peak_period(hourly: List[int]) -> str:
    if not hourly or sum(hourly) == 0:
        return "暂无分布"
    buckets = [
        ("凌晨 (00:00-06:00)", sum(hourly[0:6])),
        ("早间 (06:00-11:00)", sum(hourly[6:11])),
        ("午间 (11:00-14:00)", sum(hourly[11:14])),
        ("下午 (14:00-18:00)", sum(hourly[14:18])),
        ("晚间 (18:00-22:00)", sum(hourly[18:22])),
        ("深夜 (22:00-24:00)", sum(hourly[22:24])),
    ]
    top_label, top_cnt = max(buckets, key=lambda x: x[1])
    total = sum(hourly)
    pct = round((top_cnt / total) * 100) if total else 0
    peak_hour = max(range(24), key=lambda h: hourly[h])
    return f"{top_label}（占比 {pct}% · 峰值 {peak_hour:02d}:00）"


def normalize_card(raw_card: Any) -> Dict[str, Dict[str, Dict[str, str]]]:
    """规范化 5 维结构化档案卡片，严格执行三档置信度与 unknown 留空约束。"""
    src = raw_card if isinstance(raw_card, dict) else {}
    normalized: Dict[str, Dict[str, Dict[str, str]]] = {}
    for dim_key, _dim_label, fields in PROFILE_DIMENSIONS:
        dim_src = src.get(dim_key) if isinstance(src.get(dim_key), dict) else {}
        dim_out: Dict[str, Dict[str, str]] = {}
        for f_key, _f_label in fields:
            entry = dim_src.get(f_key) if isinstance(dim_src.get(f_key), dict) else {}
            conf = str(entry.get("confidence") or "unknown").strip().lower()
            if conf not in ("fact", "inferred", "unknown"):
                conf = "unknown"
            val = str(entry.get("value") or "").strip()
            ev = str(entry.get("evidence") or "").strip()
            basis = str(entry.get("basis") or "").strip()
            if not val or conf == "unknown":
                conf = "unknown"
                val = ""
                ev = ""
                basis = ""
            dim_out[f_key] = {
                "value": val[:400],
                "confidence": conf,
                "evidence": ev[:300],
                "basis": basis[:300],
            }
        normalized[dim_key] = dim_out
    return normalized


def _extract_json_object(text: str) -> Optional[Dict[str, Any]]:
    raw = (text or "").strip()
    if not raw:
        return None
    fenced = _FENCED_JSON_RE.search(raw)
    candidates = []
    if fenced:
        candidates.append(fenced.group(1).strip())
    candidates.append(raw)
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        candidates.append(raw[start : end + 1])
    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            # 容错清理尾逗号
            cleaned = re.sub(r",\s*([}\]])", r"\1", cand)
            try:
                obj = json.loads(cleaned)
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                continue
    return None


def parse_profile_llm_output(raw_text: str) -> Dict[str, Any]:
    """容错解析双段输出（结构化 JSON 块 + 深度人物志 Markdown）。"""
    text = str(raw_text or "").strip()
    parsed_json: Optional[Dict[str, Any]] = None
    biography_md = ""

    json_match = _JSON_BLOCK_RE.search(text)
    bio_match = _BIO_BLOCK_RE.search(text)

    if json_match:
        parsed_json = _extract_json_object(json_match.group(1))
    if bio_match:
        biography_md = bio_match.group(1).strip()

    if parsed_json is None:
        fenced = _FENCED_JSON_RE.search(text)
        if fenced:
            parsed_json = _extract_json_object(fenced.group(1))
            if not biography_md:
                biography_md = (text[: fenced.start()] + "\n" + text[fenced.end() :]).strip()
        else:
            parsed_json = _extract_json_object(text)

    if not biography_md and json_match:
        after = text[json_match.end() :].strip()
        after = re.sub(r"<!--\s*PROFILE_BIO_(?:START|END)\s*-->", "", after, flags=re.IGNORECASE).strip()
        biography_md = after

    if not biography_md and isinstance(parsed_json, dict) and parsed_json.get("biography_md"):
        biography_md = str(parsed_json.get("biography_md") or "").strip()

    if not biography_md:
        # 最终降级：去掉显式 JSON 标记后将正文作为人物志保留
        cleaned = _JSON_BLOCK_RE.sub("", text).strip()
        biography_md = cleaned if cleaned else "（模型未输出人物志正文）"

    # 清理残余定界注释
    biography_md = re.sub(r"<!--\s*PROFILE_(?:JSON|BIO)_(?:START|END)\s*-->", "", biography_md, flags=re.IGNORECASE).strip()

    data = parsed_json if isinstance(parsed_json, dict) else {}
    one_liner = str(data.get("one_liner") or "").strip()[:240]

    raw_tags = data.get("tags") if isinstance(data.get("tags"), list) else []
    tags = list(dict.fromkeys(str(t).strip()[:24] for t in raw_tags if str(t).strip()))[:12]

    card = normalize_card(data.get("card"))

    evidences: List[Dict[str, str]] = []
    for item in (data.get("evidences") if isinstance(data.get("evidences"), list) else []):
        if not isinstance(item, dict):
            continue
        quote = str(item.get("quote") or "").strip()
        if not quote:
            continue
        conf = str(item.get("confidence") or "fact").strip().lower()
        if conf not in ("fact", "inferred"):
            conf = "fact"
        evidences.append(
            {
                "date": str(item.get("date") or "").strip()[:32],
                "time": str(item.get("time") or "").strip()[:16],
                "quote": quote[:320],
                "dimension": str(item.get("dimension") or "").strip()[:48],
                "confidence": conf,
                "note": str(item.get("note") or "").strip()[:240],
            }
        )

    change_log: List[Dict[str, str]] = []
    for item in (data.get("change_log") if isinstance(data.get("change_log"), list) else []):
        if not isinstance(item, dict):
            continue
        curr = str(item.get("current") or "").strip()
        prev = str(item.get("previous") or "").strip()
        if not (curr or prev):
            continue
        change_log.append(
            {
                "date": str(item.get("date") or "").strip()[:32],
                "dimension": str(item.get("dimension") or "").strip()[:48],
                "previous": prev[:240],
                "current": curr[:240],
                "evidence": str(item.get("evidence") or "").strip()[:320],
            }
        )

    return {
        "one_liner": one_liner,
        "tags": tags,
        "card": card,
        "biography_md": biography_md,
        "evidences": evidences[:60],
        "change_log": change_log[:40],
    }


def validated_profile_json(text: str) -> dict:
    """自动写入不能依赖手动模式的空卡片、缺失正文等降级路径。"""
    match = _JSON_BLOCK_RE.search(text)
    bio = re.search(r"<!--\s*PROFILE_BIO_START\s*-->(.+?)<!--\s*PROFILE_BIO_END\s*-->", text, re.S)
    if not match or not bio or not bio[1].strip() or match.end() > bio.start():
        raise ValueError("档案格式不完整")
    data = _extract_json_object(match[1])
    if not data or not isinstance(data.get("card"), dict) or not str(data.get("one_liner") or "").strip():
        raise ValueError("缺少结构化档案")
    if not all(isinstance(data.get(k), list) for k in ("tags", "change_log", "evidences")):
        raise ValueError("档案缺少标签、证据或变更记录")
    if any(not isinstance(change, dict) or not change.get("current") or not change.get("previous")
           for change in data["change_log"]):
        raise ValueError("档案变更记录不完整")
    for dim, _, fields in PROFILE_DIMENSIONS:
        section = data["card"].get(dim)
        for key, _ in fields:
            field = section.get(key) if isinstance(section, dict) else None
            if not isinstance(field, dict) or field.get("confidence") not in ("unknown", "fact", "inferred"):
                raise ValueError("档案缺少有效字段或置信度")
            if field["confidence"] != "unknown" and not str(field.get("value") or "").strip():
                raise ValueError("有效档案字段缺少内容")
            if field["confidence"] == "fact" and not field.get("evidence"):
                raise ValueError("自述事实缺少证据")
    return data


def preserve_profile_history(parsed: dict, existing: Optional[dict]) -> None:
    """模型可能省略旧证据或变更，重新融合时按原始出处去重并保留历史。"""
    if not existing:
        return
    for field, identity in (("evidences", ("date", "time", "quote")),
                            ("change_log", ("date", "dimension", "previous", "current"))):
        seen = set()
        merged = []
        for entry in [*parsed[field], *existing.get(field, [])]:
            key = tuple(entry.get(k, "") for k in identity)
            if key not in seen:
                seen.add(key)
                merged.append(entry)
        parsed[field] = merged


class ProfileService:
    """群友画像核心服务：0 Token 行为统计、预检、防串味双模型增量滚雪球生成、批量队列与归档管理。"""

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        db: Database,
        llm_client: LLMClient,
        task_manager: TaskManager,
        paths: AppPaths,
    ):
        self.cfg_mgr = cfg_mgr
        self.db = db
        self.llm_client = llm_client
        self.task_manager = task_manager
        self.paths = paths
        self._agg_cache_lock = threading.Lock()
        self._group_agg_cache: Dict[
            Tuple[str, Tuple[str, ...]],
            Tuple[Tuple[int, int, int, int], Dict[str, Dict[str, Any]]],
        ] = {}

    def _require_group(self, group_id: str) -> WhitelistGroup:
        group = self.cfg_mgr.config.get_group(group_id)
        if not group:
            raise ValueError(f"未在白名单群聊中找到群 {group_id}")
        return group

    def _fetch_member_rows(
        self,
        group: WhitelistGroup,
        sender_id: str,
        *,
        after_ts: int = 0,
        after_id: int = 0,
    ) -> List[Dict[str, Any]]:
        """精确拉取目标成员的发言（支持复合水位线 (timestamp, id) > (after_ts, after_id)）。"""
        sid_clean = str(sender_id or "").strip()
        has_wm = after_ts > 0 or after_id > 0
        wm_sql = " AND (timestamp > ? OR (timestamp = ? AND id > ?))" if has_wm else ""
        wm_params: List[Any] = [int(after_ts), int(after_ts), int(after_id)] if has_wm else []

        # 纯数字 QQ 号走 UNION ALL 拆分，使两个分支均命中 idx_messages_sender(group_id, sender_id, timestamp, id)
        if sid_clean.isdigit():
            sql = (
                f"SELECT * FROM messages WHERE group_id = ? AND sender_id = ?{wm_sql} "
                f"UNION ALL "
                f"SELECT * FROM messages WHERE group_id = ? AND sender_id = '' AND sender_name = ?{wm_sql} "
                f"ORDER BY timestamp ASC, id ASC"
            )
            params: List[Any] = [group.group_id, sid_clean, *wm_params, group.group_id, sid_clean, *wm_params]
            with self.db.conn_mgr.read() as conn:
                rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

        identity_sql, identity_params = MessageRepository._sender_filter_clause([sid_clean])
        clauses = ["group_id = ?", identity_sql]
        params = [group.group_id, *identity_params]
        if has_wm:
            clauses.append("(timestamp > ? OR (timestamp = ? AND id > ?))")
            params.extend(wm_params)
        where = " AND ".join(clauses)
        with self.db.conn_mgr.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM messages WHERE {where} ORDER BY timestamp ASC, id ASC",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def _get_group_message_agg(self, group: WhitelistGroup) -> Dict[str, Dict[str, Any]]:
        """获取群内非屏蔽消息的按成员单趟聚合结果，并按消息表覆盖索引指纹做内存缓存。"""
        blocked_key = tuple(str(x).strip() for x in (group.blocked_senders or []) if str(x).strip())
        cache_key = (group.group_id, blocked_key)

        with self.db.conn_mgr.read() as conn:
            fp_row = conn.execute(
                "SELECT COUNT(*), COALESCE(MIN(id), 0), COALESCE(MAX(id), 0), COALESCE(MAX(timestamp), 0) "
                "FROM messages WHERE group_id = ?",
                (group.group_id,),
            ).fetchone()
            fingerprint = (int(fp_row[0]), int(fp_row[1]), int(fp_row[2]), int(fp_row[3]))

            with self._agg_cache_lock:
                cached = self._group_agg_cache.get(cache_key)
                if cached is not None and cached[0] == fingerprint:
                    return cached[1]

            if fingerprint[0] == 0:
                agg: Dict[str, Dict[str, Any]] = {}
            else:
                blocked_sql, blocked_params = MessageRepository._sender_filter_clause(group.blocked_senders)
                where = "group_id = ?" + (f" AND NOT {blocked_sql}" if blocked_sql else "")
                cur = conn.execute(
                    f"""
                    SELECT id, sender_id, sender_name, content, msg_type, reply_preview, extracted_links, timestamp
                    FROM messages
                    WHERE {where}
                    """,
                    [group.group_id, *blocked_params],
                )
                agg = {}
                while True:
                    batch = cur.fetchmany(4096)
                    if not batch:
                        break
                    for r in batch:
                        mid = int(r[0] or 0)
                        sid_raw = (r[1] or "").strip() if isinstance(r[1], str) else str(r[1] or "").strip()
                        sname_raw = (r[2] or "").strip() if isinstance(r[2], str) else str(r[2] or "").strip()
                        sname = sname_raw or "群友"
                        sid = sid_raw or sname
                        ts = int(r[7] or 0)
                        eff, ch_len = _is_effective_raw(r[3], r[4], r[5], r[6])

                        entry = agg.get(sid)
                        if entry is None:
                            agg[sid] = {
                                "sender_id": sid,
                                "display_name": sname,
                                "alias_names": {sname},
                                "total_msgs": 1,
                                "effective_msgs": 1 if eff else 0,
                                "total_chars": ch_len,
                                "first_msg_ts": ts,
                                "last_msg_ts": ts,
                                "last_msg_id": mid,
                            }
                            continue

                        entry["alias_names"].add(sname)
                        last_ts = entry["last_msg_ts"]
                        if ts > last_ts or (ts == last_ts and mid >= entry["last_msg_id"]):
                            entry["display_name"] = sname
                            entry["last_msg_ts"] = ts
                            entry["last_msg_id"] = mid
                        if ts > 0 and (entry["first_msg_ts"] == 0 or ts < entry["first_msg_ts"]):
                            entry["first_msg_ts"] = ts
                        entry["total_msgs"] += 1
                        if eff:
                            entry["effective_msgs"] += 1
                            entry["total_chars"] += ch_len

                for entry in agg.values():
                    entry["alias_names"] = frozenset(entry["alias_names"])

        with self._agg_cache_lock:
            if len(self._group_agg_cache) >= 32 and cache_key not in self._group_agg_cache:
                self._group_agg_cache.pop(next(iter(self._group_agg_cache)))
            self._group_agg_cache[cache_key] = (fingerprint, agg)
        return agg

    @staticmethod
    def _count_member_new_since(
        conn: Any,
        group_id: str,
        sid: str,
        wm_ts: int,
        wm_id: int,
    ) -> Tuple[int, int]:
        """利用 idx_messages_sender 索引只扫描水位线之后的增量消息，统计新增总数与有效数。"""
        rows = conn.execute(
            """
            SELECT content, msg_type, reply_preview, extracted_links
            FROM messages
            WHERE group_id = ? AND sender_id = ?
              AND (timestamp > ? OR (timestamp = ? AND id > ?))
            UNION ALL
            SELECT content, msg_type, reply_preview, extracted_links
            FROM messages
            WHERE group_id = ? AND sender_id = '' AND sender_name = ?
              AND (timestamp > ? OR (timestamp = ? AND id > ?))
            """,
            (group_id, sid, wm_ts, wm_ts, wm_id, group_id, sid, wm_ts, wm_ts, wm_id),
        ).fetchall()
        new_total = len(rows)
        new_eff = 0
        for r in rows:
            eff, _ = _is_effective_raw(r[0], r[1], r[2], r[3])
            if eff:
                new_eff += 1
        return new_total, new_eff

    # ---------- 0 Token 群成员列表与门槛状态 ----------

    def list_group_members_status(
        self,
        group_id: str,
        *,
        min_effective_msgs: int = DEFAULT_MIN_EFFECTIVE_MSGS,
        min_chars: int = DEFAULT_MIN_CHARS,
        keyword: str = "",
        filter_mode: str = "all",
        sort_by: str = "effective",
    ) -> Dict[str, Any]:
        group = self._require_group(group_id)
        min_eff = max(1, int(min_effective_msgs))
        min_ch = max(1, int(min_chars))
        featured_set = set(group.featured_senders or [])

        # 已建档画像轻量摘要映射（跳过 biography_md / card_json 等大字段）
        profiles_by_sid: Dict[str, Dict[str, Any]] = {
            p["sender_id"]: p for p in self.db.profiles.list_summary_by_group(group.group_id)
        }

        # 读取本群非屏蔽消息的缓存聚合结果（0 Token）
        agg = self._get_group_message_agg(group)

        # 仅为「已建档且最新消息超过水位线」的成员用索引精确统计新增发言数
        dirty_profiled: List[Tuple[str, int, int]] = []
        for sid, prof in profiles_by_sid.items():
            live = agg.get(sid)
            if not live:
                continue
            wm_ts = int(prof.get("last_analyzed_msg_ts") or 0)
            wm_id = int(prof.get("last_analyzed_msg_id") or 0)
            if live["last_msg_ts"] > wm_ts or (live["last_msg_ts"] == wm_ts and live["last_msg_id"] > wm_id):
                dirty_profiled.append((sid, wm_ts, wm_id))

        new_counts_by_sid: Dict[str, Tuple[int, int]] = {}
        if dirty_profiled:
            with self.db.conn_mgr.read() as conn:
                for sid, wm_ts, wm_id in dirty_profiled:
                    new_counts_by_sid[sid] = self._count_member_new_since(conn, group.group_id, sid, wm_ts, wm_id)

        # 合并「原始消息已过期清理但仍有画像」的成员
        all_sids = set(agg.keys()) | set(profiles_by_sid.keys())
        kw = (keyword or "").strip().lower()
        items: List[Dict[str, Any]] = []
        visible_total = 0
        qualified_total = 0
        profiled_total = 0

        for sid in all_sids:
            live = agg.get(sid)
            prof = profiles_by_sid.get(sid)
            bstats = (prof.get("behavior_stats") or {}) if prof else {}
            display_name = (
                live["display_name"]
                if live
                else (prof.get("display_name") if prof else sid)
            )
            if _is_sender_blocked(group, sid, display_name):
                continue

            visible_total += 1
            if prof:
                profiled_total += 1

            total_msgs = live["total_msgs"] if live else int(bstats.get("total_msgs") or 0)
            eff_msgs = live["effective_msgs"] if live else int(bstats.get("effective_msgs") or (prof.get("analyzed_msg_count") if prof else 0))
            total_chars = live["total_chars"] if live else int(bstats.get("total_chars") or (prof.get("analyzed_char_count") if prof else 0))
            avg_chars = round(total_chars / eff_msgs, 1) if eff_msgs > 0 else 0.0
            qualified = bool(live and (live["effective_msgs"] >= min_eff or live["total_chars"] >= min_ch))
            if qualified:
                qualified_total += 1

            prof_alias_names = {a.get("name") for a in (prof.get("aliases") or []) if a.get("name")} if prof else set()
            live_alias_names = set(live["alias_names"]) if live else set()
            merged_alias_names = sorted(live_alias_names | prof_alias_names)
            new_msgs, new_eff = new_counts_by_sid.get(sid, (0, 0))

            item = {
                "sender_id": sid,
                "display_name": display_name,
                "aliases": merged_alias_names,
                "aliases_count": len(merged_alias_names),
                "live_raw_available": bool(live),
                "total_msgs": total_msgs,
                "effective_msgs": eff_msgs,
                "total_chars": total_chars,
                "avg_chars": avg_chars,
                "first_msg_ts": live["first_msg_ts"] if live else int(prof.get("first_msg_ts") or 0),
                "last_msg_ts": live["last_msg_ts"] if live else int(prof.get("last_msg_ts") or 0),
                "qualified": qualified,
                "is_featured": sid in featured_set or display_name in featured_set,
                "has_profile": bool(prof),
                "profile_id": int(prof["id"]) if prof else None,
                "profile_version": int(prof.get("version") or 0) if prof else 0,
                "one_liner": (prof.get("one_liner") or "") if prof else "",
                "tags": (prof.get("tags") or []) if prof else [],
                "user_tags": (prof.get("user_tags") or []) if prof else [],
                "user_note": (prof.get("user_note") or "") if prof else "",
                "pinned": bool(prof.get("pinned")) if prof else False,
                "profile_updated_at": int(prof.get("updated_at") or 0) if prof else 0,
                "new_msgs_since_profile": new_msgs,
                "new_effective_since_profile": new_eff,
            }

            if kw:
                haystack = " ".join(
                    [
                        item["display_name"],
                        item["sender_id"],
                        item["one_liner"],
                        " ".join(item["tags"]),
                        " ".join(item["user_tags"]),
                        item["user_note"],
                        " ".join(merged_alias_names),
                    ]
                ).lower()
                if kw not in haystack:
                    continue

            if filter_mode == "profiled" and not item["has_profile"]:
                continue
            elif filter_mode == "qualified_unprofiled" and not (item["qualified"] and not item["has_profile"]):
                continue
            elif filter_mode == "has_new" and not (item["has_profile"] and item["new_effective_since_profile"] > 0):
                continue

            items.append(item)

        if sort_by == "new_msgs":
            items.sort(key=lambda x: (-int(x["pinned"]), -x["new_effective_since_profile"], -x["effective_msgs"], x["display_name"]))
        elif sort_by == "recent":
            items.sort(key=lambda x: (-int(x["pinned"]), -x["last_msg_ts"], -x["effective_msgs"], x["display_name"]))
        elif sort_by == "updated":
            items.sort(key=lambda x: (-int(x["pinned"]), -x["profile_updated_at"], -x["effective_msgs"], x["display_name"]))
        else:
            items.sort(key=lambda x: (-int(x["pinned"]), -int(x["has_profile"]), -x["effective_msgs"], -x["total_chars"], x["display_name"]))

        return {
            "group_id": group.group_id,
            "group_name": group.name,
            "thresholds": {"min_effective_msgs": min_eff, "min_chars": min_ch},
            "summary": {
                "total_members": visible_total,
                "qualified_members": qualified_total,
                "profiled_members": profiled_total,
            },
            "items": items,
        }

    # ---------- 0 Token 单人客观行为面板 ----------

    def compute_member_objective_stats(
        self,
        group_id: str,
        sender_id: str,
        *,
        existing_profile: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        group = self._require_group(group_id)
        cfg = self.cfg_mgr.config
        tz = cfg.timezone
        sid_clean = str(sender_id or "").strip()
        prof = existing_profile if existing_profile is not None else self.db.profiles.get_by_member(group.group_id, sid_clean)

        own_rows = self._fetch_member_rows(group, sid_clean)
        if not own_rows:
            saved_stats = (prof.get("behavior_stats") or {}) if prof else {}
            saved_aliases = (prof.get("aliases") or []) if prof else []
            return {
                "group_id": group.group_id,
                "group_name": group.name,
                "sender_id": sid_clean,
                "display_name": (prof.get("display_name") if prof else sid_clean),
                "live_raw_available": False,
                "total_msgs": int(saved_stats.get("total_msgs") or 0),
                "effective_msgs": int(saved_stats.get("effective_msgs") or (prof.get("analyzed_msg_count") if prof else 0)),
                "noise_msgs": int(saved_stats.get("noise_msgs") or 0),
                "total_chars": int(saved_stats.get("total_chars") or (prof.get("analyzed_char_count") if prof else 0)),
                "avg_chars": float(saved_stats.get("avg_chars") or 0.0),
                "active_days": int(saved_stats.get("active_days") or 0),
                "first_msg_ts": int(saved_stats.get("first_msg_ts") or (prof.get("first_msg_ts") if prof else 0)),
                "last_msg_ts": int(saved_stats.get("last_msg_ts") or (prof.get("last_msg_ts") if prof else 0)),
                "new_msgs_since_profile": 0,
                "new_effective_since_profile": 0,
                "aliases": saved_aliases,
                "hourly_distribution": saved_stats.get("hourly_distribution") or [0] * 24,
                "peak_period": saved_stats.get("peak_period") or "原始消息已过期清理（展示历史快照）",
                "top_interactions": saved_stats.get("top_interactions") or [],
            }

        alias_map: Dict[str, Dict[str, Any]] = {}
        hourly = [0] * 24
        active_day_set = set()
        total_msgs = len(own_rows)
        effective_msgs = 0
        total_chars = 0
        own_msg_ids: List[str] = []
        reply_targets: List[str] = []
        new_msgs = 0
        new_eff = 0
        wm_ts = int(prof.get("last_analyzed_msg_ts") or 0) if prof else 0
        wm_id = int(prof.get("last_analyzed_msg_id") or 0) if prof else 0

        for m in own_rows:
            ts = int(m.get("timestamp") or 0)
            mid_row = int(m.get("id") or 0)
            sname = str(m.get("sender_name") or "群友").strip() or "群友"
            if sname not in alias_map:
                alias_map[sname] = {"name": sname, "first_ts": ts, "last_ts": ts, "count": 1}
            else:
                alias_map[sname]["count"] += 1
                if ts > alias_map[sname]["last_ts"]:
                    alias_map[sname]["last_ts"] = ts
                if ts > 0 and (alias_map[sname]["first_ts"] == 0 or ts < alias_map[sname]["first_ts"]):
                    alias_map[sname]["first_ts"] = ts

            if ts > 0:
                dt = dt_from_ts(ts, tz)
                hourly[dt.hour] += 1
                active_day_set.add(dt.strftime("%Y-%m-%d"))

            eff, ch_len = _is_effective_raw(
                m.get("content"),
                m.get("msg_type"),
                m.get("reply_preview"),
                m.get("extracted_links"),
            )
            if eff:
                effective_msgs += 1
                total_chars += ch_len

            if prof and (ts > wm_ts or (ts == wm_ts and mid_row > wm_id)):
                new_msgs += 1
                if eff:
                    new_eff += 1

            msg_id_str = str(m.get("message_id") or "").strip()
            if msg_id_str:
                own_msg_ids.append(msg_id_str)
            rt = str(m.get("reply_to_id") or "").strip()
            if rt:
                reply_targets.append(rt)

        # 基于 reply_to_id 双向统计高频互动对象 Top 5（过滤本人自回与黑名单）
        interactions: Dict[str, Dict[str, Any]] = {}
        blocked_sql, blocked_params = MessageRepository._sender_filter_clause(group.blocked_senders)
        not_blocked = f" AND NOT {blocked_sql}" if blocked_sql else ""

        def _touch_peer(peer_sid: str, peer_name: str, *, out_inc: int = 0, in_inc: int = 0) -> None:
            if not peer_sid or peer_sid == sid_clean:
                return
            if _is_sender_blocked(group, peer_sid, peer_name):
                return
            entry = interactions.get(peer_sid)
            if entry is None:
                entry = {
                    "sender_id": peer_sid,
                    "sender_name": peer_name,
                    "total_count": 0,
                    "replied_to_them": 0,
                    "replied_by_them": 0,
                }
                interactions[peer_sid] = entry
            if peer_name:
                entry["sender_name"] = peer_name
            entry["replied_to_them"] += out_inc
            entry["replied_by_them"] += in_inc
            entry["total_count"] += out_inc + in_inc

        with self.db.conn_mgr.read() as conn:
            # 1) 本人主动回复了谁
            if reply_targets:
                rt_counts: Dict[str, int] = defaultdict(int)
                for rt in reply_targets:
                    rt_counts[rt] += 1
                unique_rts = list(rt_counts.keys())
                for i in range(0, len(unique_rts), 200):
                    batch = unique_rts[i : i + 200]
                    placeholders = ",".join("?" for _ in batch)
                    p_rows = conn.execute(
                        f"SELECT message_id, sender_id, sender_name FROM messages WHERE group_id = ? AND message_id IN ({placeholders}){not_blocked}",
                        [group.group_id, *batch, *blocked_params],
                    ).fetchall()
                    for pr in p_rows:
                        p_sid, p_name = _canonical_sender(dict(pr))
                        _touch_peer(p_sid, p_name, out_inc=rt_counts.get(str(pr["message_id"]), 1))

            # 2) 谁回复了本人（显式命中 idx_messages_group_reply，避免 SQLite 无 ANALYZE 统计时退化为按群全扫）
            if own_msg_ids:
                use_reply_idx = True
                for i in range(0, len(own_msg_ids), 200):
                    batch = own_msg_ids[i : i + 200]
                    placeholders = ",".join("?" for _ in batch)
                    params = [group.group_id, *batch, *blocked_params]
                    if use_reply_idx:
                        try:
                            c_rows = conn.execute(
                                f"""
                                SELECT sender_id, sender_name, COUNT(*) AS cnt
                                FROM messages INDEXED BY idx_messages_group_reply
                                WHERE group_id = ? AND reply_to_id IN ({placeholders}){not_blocked}
                                GROUP BY sender_id, sender_name
                                """,
                                params,
                            ).fetchall()
                        except sqlite3.OperationalError:
                            use_reply_idx = False
                            c_rows = conn.execute(
                                f"""
                                SELECT sender_id, sender_name, COUNT(*) AS cnt
                                FROM messages
                                WHERE group_id = ? AND reply_to_id IN ({placeholders}){not_blocked}
                                GROUP BY sender_id, sender_name
                                """,
                                params,
                            ).fetchall()
                    else:
                        c_rows = conn.execute(
                            f"""
                            SELECT sender_id, sender_name, COUNT(*) AS cnt
                            FROM messages
                            WHERE group_id = ? AND reply_to_id IN ({placeholders}){not_blocked}
                            GROUP BY sender_id, sender_name
                            """,
                            params,
                        ).fetchall()
                    for cr in c_rows:
                        c_sid, c_name = _canonical_sender(dict(cr))
                        _touch_peer(c_sid, c_name, in_inc=int(cr["cnt"] or 0))

        top_interactions = sorted(
            interactions.values(),
            key=lambda x: (-x["total_count"], -x["replied_to_them"], x["sender_name"]),
        )[:5]

        live_aliases = sorted(alias_map.values(), key=lambda x: (x["first_ts"] or x["last_ts"], x["name"]))
        merged_aliases = _merge_aliases(prof.get("aliases") if prof else [], live_aliases)
        display_name = str(own_rows[-1].get("sender_name") or sid_clean).strip() or sid_clean
        avg_chars = round(total_chars / effective_msgs, 1) if effective_msgs > 0 else 0.0

        return {
            "group_id": group.group_id,
            "group_name": group.name,
            "sender_id": sid_clean,
            "display_name": display_name,
            "live_raw_available": True,
            "total_msgs": total_msgs,
            "effective_msgs": effective_msgs,
            "noise_msgs": max(0, total_msgs - effective_msgs),
            "total_chars": total_chars,
            "avg_chars": avg_chars,
            "active_days": len(active_day_set),
            "first_msg_ts": int(own_rows[0].get("timestamp") or 0),
            "last_msg_ts": int(own_rows[-1].get("timestamp") or 0),
            "new_msgs_since_profile": new_msgs,
            "new_effective_since_profile": new_eff,
            "aliases": merged_aliases,
            "hourly_distribution": hourly,
            "peak_period": _compute_peak_period(hourly),
            "top_interactions": top_interactions,
        }

    # ---------- 0 Token 预检 ----------

    def preflight(
        self,
        *,
        group_id: str,
        sender_ids: Optional[List[str]] = None,
        top_n: int = 0,
        mode: str = "incremental",
        force: bool = False,
        min_effective_msgs: int = DEFAULT_MIN_EFFECTIVE_MSGS,
        min_chars: int = DEFAULT_MIN_CHARS,
    ) -> Dict[str, Any]:
        group = self._require_group(group_id)
        cfg = self.cfg_mgr.config
        mode_norm = "full" if str(mode or "").strip().lower() == "full" else "incremental"
        min_eff = max(1, int(min_effective_msgs))
        min_ch = max(1, int(min_chars))
        chunk_max = max(3000, int(cfg.llm.chunk_max_chars or 12000))

        roster = self.list_group_members_status(
            group.group_id,
            min_effective_msgs=min_eff,
            min_chars=min_ch,
        )
        roster_map = {x["sender_id"]: x for x in roster["items"]}

        selected_sids: List[str] = []
        if sender_ids:
            for raw in sender_ids:
                s = str(raw or "").strip()
                if s and s not in selected_sids:
                    selected_sids.append(s)
        elif int(top_n or 0) > 0:
            limit_n = max(1, min(50, int(top_n)))
            candidates = [x for x in roster["items"] if x["live_raw_available"] and (force or x["qualified"])]
            candidates.sort(key=lambda x: (-x["effective_msgs"], -x["total_chars"], x["display_name"]))
            selected_sids = [x["sender_id"] for x in candidates[:limit_n]]

        items: List[Dict[str, Any]] = []
        runnable_count = 0
        skipped_count = 0
        total_msgs = 0
        total_eff_msgs = 0
        total_chars = 0
        total_chunks = 0

        for sid in selected_sids:
            meta = roster_map.get(sid)
            prof = self.db.profiles.get_by_member(group.group_id, sid)
            dname = (meta["display_name"] if meta else (prof["display_name"] if prof else sid))

            if _is_sender_blocked(group, sid, dname):
                skipped_count += 1
                items.append(
                    {
                        "sender_id": sid,
                        "display_name": dname,
                        "has_profile": bool(prof),
                        "effective_mode": "skip",
                        "status": "blocked",
                        "reason": "该成员已在本群黑名单中，已跳过",
                        "msg_count": 0,
                        "effective_msg_count": 0,
                        "char_count": 0,
                        "estimated_chunks": 0,
                    }
                )
                continue

            use_incremental = mode_norm == "incremental" and prof is not None
            after_ts = int(prof["last_analyzed_msg_ts"]) if use_incremental else 0
            after_id = int(prof["last_analyzed_msg_id"]) if use_incremental else 0
            rows = self._fetch_member_rows(group, sid, after_ts=after_ts, after_id=after_id)
            self.db.media.enrich_messages_with_transcripts(rows, group_id=group.group_id)
            eff_rows = [m for m in rows if _is_effective_msg(m)]
            non_empty_rows = [m for m in rows if expand_voice_content(m).strip()]
            raw_cnt = len(rows)
            eff_cnt = len(eff_rows)
            ch_cnt = sum(len(expand_voice_content(m).strip()) for m in (eff_rows or (non_empty_rows if force else [])))

            # 判定是否满足门槛（针对首次建档或全量重算；增量更新只要已有画像且有新消息即可）
            all_eff_cnt = meta["effective_msgs"] if meta else eff_cnt
            all_ch_cnt = meta["total_chars"] if meta else ch_cnt
            qualified = (all_eff_cnt >= min_eff) or (all_ch_cnt >= min_ch)

            if use_incremental:
                if eff_cnt == 0 and not (force and non_empty_rows):
                    skipped_count += 1
                    items.append(
                        {
                            "sender_id": sid,
                            "display_name": dname,
                            "has_profile": True,
                            "effective_mode": "skip",
                            "status": "no_new_messages",
                            "reason": "自上次画像水位线以来暂无新增有效发言（如需重算请切换全量模式）",
                            "msg_count": raw_cnt,
                            "effective_msg_count": 0,
                            "char_count": 0,
                            "estimated_chunks": 0,
                        }
                    )
                    continue
                eff_mode = "incremental"
                status = "ready"
                reason = f"增量融合：将在 v{prof['version']} 基础上融合 {eff_cnt or len(non_empty_rows)} 条新增发言"
            else:
                if raw_cnt == 0 or (eff_cnt == 0 and not (force and non_empty_rows)):
                    skipped_count += 1
                    items.append(
                        {
                            "sender_id": sid,
                            "display_name": dname,
                            "has_profile": bool(prof),
                            "effective_mode": "skip",
                            "status": "no_messages",
                            "reason": "本地暂无可分析的发言记录",
                            "msg_count": raw_cnt,
                            "effective_msg_count": eff_cnt,
                            "char_count": ch_cnt,
                            "estimated_chunks": 0,
                        }
                    )
                    continue
                if not qualified and not force:
                    skipped_count += 1
                    items.append(
                        {
                            "sender_id": sid,
                            "display_name": dname,
                            "has_profile": bool(prof),
                            "effective_mode": "skip",
                            "status": "below_threshold",
                            "reason": f"未达活跃门槛（当前有效 {all_eff_cnt} 条 / {all_ch_cnt} 字，门槛 {min_eff} 条或 {min_ch} 字；可勾选「无视门槛强制分析」）",
                            "msg_count": raw_cnt,
                            "effective_msg_count": eff_cnt,
                            "char_count": ch_cnt,
                            "estimated_chunks": 0,
                        }
                    )
                    continue
                eff_mode = "full" if prof else "initial"
                status = "ready"
                if not qualified and force:
                    reason = "已开启强制分析：语料偏少，证据不足字段将如实标注「暂无依据」"
                elif prof:
                    reason = f"全量重算：重新分析全部 {eff_cnt} 条有效发言（不覆盖手动备注与标签）"
                else:
                    reason = f"首次建档：分析 {eff_cnt} 条有效发言"

            # 预估字符含对话引用上下文约 1.35 倍系数
            est_context_chars = max(ch_cnt, int(ch_cnt * 1.35) + (eff_cnt or len(non_empty_rows)) * 28)
            est_chunks = max(1, (est_context_chars + chunk_max - 1) // chunk_max)
            runnable_count += 1
            total_msgs += raw_cnt
            total_eff_msgs += eff_cnt or len(non_empty_rows)
            total_chars += ch_cnt
            total_chunks += est_chunks

            items.append(
                {
                    "sender_id": sid,
                    "display_name": dname,
                    "has_profile": bool(prof),
                    "effective_mode": eff_mode,
                    "status": status,
                    "reason": reason,
                    "low_data": not qualified,
                    "msg_count": raw_cnt,
                    "effective_msg_count": eff_cnt or len(non_empty_rows),
                    "char_count": ch_cnt,
                    "estimated_chunks": est_chunks,
                }
            )

        return {
            "group_id": group.group_id,
            "group_name": group.name,
            "mode": mode_norm,
            "force": bool(force),
            "thresholds": {"min_effective_msgs": min_eff, "min_chars": min_ch},
            "selected_count": len(selected_sids),
            "runnable_count": runnable_count,
            "incremental_count": sum(1 for x in items if x["status"] == "ready" and x["effective_mode"] == "incremental"),
            "skipped_count": skipped_count,
            "total_messages": total_msgs,
            "total_effective_messages": total_eff_msgs,
            "total_chars": total_chars,
            "estimated_chunks": total_chunks,
            "model": cfg.llm.model,
            "map_model": cfg.llm.map_model or cfg.llm.model,
            "default_concurrency": DEFAULT_PROFILE_CONCURRENCY,
            "max_concurrency": MAX_PROFILE_CONCURRENCY,
            "items": items,
        }

    # ---------- 防串味语料装配 ----------

    def _prepare_member_chunks(
        self,
        group: WhitelistGroup,
        sender_id: str,
        *,
        mode: str,
        force: bool,
        existing_profile: Optional[Dict[str, Any]],
        tz_name: str,
    ) -> Dict[str, Any]:
        """复用 member_reports.py 的防串味隔离思路：严格区分本人发言与直接对话上下文，重建安全引用。"""
        use_incremental = (mode == "incremental") and (existing_profile is not None)
        after_ts = int(existing_profile["last_analyzed_msg_ts"]) if use_incremental else 0
        after_id = int(existing_profile["last_analyzed_msg_id"]) if use_incremental else 0

        own_all = self._fetch_member_rows(group, sender_id, after_ts=after_ts, after_id=after_id)
        if not own_all:
            raise ValueError("没有可分析的新增发言")
        self.db.media.enrich_messages_with_transcripts(own_all, group_id=group.group_id)

        own_eff = [m for m in own_all if _is_effective_msg(m)]
        low_data_fallback = False
        if not own_eff:
            if force:
                own_eff = [m for m in own_all if str(m.get("content") or "").strip()]
                low_data_fallback = True
            if not own_eff:
                raise ValueError("没有可分析的有效本人发言")

        own_ids = {str(m["message_id"]) for m in own_eff if m.get("message_id")}
        parent_ids = {str(m["reply_to_id"]) for m in own_eff if m.get("reply_to_id")}

        # 拉取与本人直接互为引用的非屏蔽上下文消息
        sources: Dict[str, Dict[str, Any]] = {}
        for m in own_eff:
            copy_m = dict(m)
            key = str(copy_m.get("message_id") or f"row_{copy_m['id']}")
            sources[key] = copy_m

        blocked_sql, blocked_params = MessageRepository._sender_filter_clause(group.blocked_senders)
        not_blocked = f" AND NOT {blocked_sql}" if blocked_sql else ""

        with self.db.conn_mgr.read() as conn:
            if parent_ids:
                p_list = list(parent_ids)
                for i in range(0, len(p_list), 200):
                    batch = p_list[i : i + 200]
                    placeholders = ",".join("?" for _ in batch)
                    p_rows = conn.execute(
                        f"SELECT * FROM messages WHERE group_id = ? AND message_id IN ({placeholders}){not_blocked}",
                        [group.group_id, *batch, *blocked_params],
                    ).fetchall()
                    p_dicts = [dict(r) for r in p_rows]
                    self.db.media.enrich_messages_with_transcripts(p_dicts, group_id=group.group_id)
                    for rm in p_dicts:
                        mid = str(rm["message_id"])
                        if mid not in sources and not is_pure_noise(rm):
                            sources[mid] = rm

            if own_ids:
                o_list = list(own_ids)
                for i in range(0, len(o_list), 200):
                    batch = o_list[i : i + 200]
                    placeholders = ",".join("?" for _ in batch)
                    c_rows = conn.execute(
                        f"SELECT * FROM messages WHERE group_id = ? AND reply_to_id IN ({placeholders}){not_blocked}",
                        [group.group_id, *batch, *blocked_params],
                    ).fetchall()
                    c_dicts = [dict(r) for r in c_rows]
                    self.db.media.enrich_messages_with_transcripts(c_dicts, group_id=group.group_id)
                    for rm in c_dicts:
                        mid = str(rm["message_id"])
                        if mid not in sources and not is_pure_noise(rm):
                            sources[mid] = rm

        # 仅基于本次可信且未屏蔽的 sources 重建 reply_preview，彻底防止屏蔽成员或域外内容串味泄露
        for m in sources.values():
            parent = sources.get(str(m.get("reply_to_id") or ""))
            m["reply_preview"] = (
                f"{parent['sender_name']}: {expand_voice_content(parent)[:100]}" if parent else None
            )

        ordered_sources = sorted(
            sources.values(),
            key=lambda x: (int(x.get("timestamp") or 0), int(x.get("id") or 0)),
        )
        cleaned_lines, clean_stats = clean_messages(
            ordered_sources,
            tz_name=tz_name,
            featured_senders=[sender_id],
        )

        # 若因强制分析全部落入短水群词导致 clean_messages 未打标【精选1】，手动格式化保留【精选1】前缀
        if clean_stats.get("featured_messages", 0) == 0 and low_data_fallback:
            from app.cleaner import CleanedLine

            manual_lines = []
            for m in own_eff:
                ts = int(m.get("timestamp") or 0)
                t_str = fmt_ts(ts, "%m-%d %H:%M", tz_name) if ts > 0 else "--:--"
                sname = str(m.get("sender_name") or "群友").strip()[:20]
                content = str(m.get("content") or "").strip()
                manual_lines.append(CleanedLine(timestamp=ts, text=f"[{t_str}] 【精选1】{sname}: {content}", raw_count=1))
            cleaned_lines = manual_lines

        cfg = self.cfg_mgr.config
        chunks = split_into_chunks(
            cleaned_lines,
            max_chars=cfg.llm.chunk_max_chars,
            silence_minutes=cfg.llm.silence_split_minutes,
        )
        if not chunks:
            raise ValueError("清洗后无有效语料可供分析")

        char_count = sum(len(expand_voice_content(m).strip()) for m in own_eff)
        start_ts = int(own_eff[0].get("timestamp") or 0)
        end_ts = int(own_all[-1].get("timestamp") or 0)
        end_id = int(own_all[-1].get("id") or 0)
        display_name = str(own_all[-1].get("sender_name") or sender_id).strip() or sender_id

        return {
            "display_name": display_name,
            "use_incremental": use_incremental,
            "chunks": chunks,
            "effective_count": len(own_eff),
            "char_count": char_count,
            "start_ts": start_ts,
            "end_ts": end_ts,
            "end_id": end_id,
            "low_data": low_data_fallback or (len(own_eff) < 10 and char_count < 200),
            "time_range_label": f"{fmt_ts(start_ts, '%Y-%m-%d', tz_name)} 至 {fmt_ts(end_ts, '%Y-%m-%d', tz_name)} · {display_name}",
        }

    # ---------- 异步单人 / 批量生成 ----------

    def start_generate(
        self,
        *,
        group_id: str,
        sender_ids: Optional[List[str]] = None,
        top_n: int = 0,
        mode: str = "incremental",
        force: bool = False,
        min_effective_msgs: int = DEFAULT_MIN_EFFECTIVE_MSGS,
        min_chars: int = DEFAULT_MIN_CHARS,
        model: str = "",
        concurrency: Optional[int] = DEFAULT_PROFILE_CONCURRENCY,
        fast_screen: bool = True,
    ) -> Dict[str, Any]:
        group = self._require_group(group_id)

        existing_task = self.task_manager.find_running("member_profile", group.group_id)
        if existing_task:
            return {
                "task_id": existing_task["task_id"],
                "already_running": True,
                "task": dict(existing_task),
            }

        plan = self.preflight(
            group_id=group.group_id,
            sender_ids=sender_ids,
            top_n=top_n,
            mode=mode,
            force=force,
            min_effective_msgs=min_effective_msgs,
            min_chars=min_chars,
        )
        runnable = [x for x in plan["items"] if x["status"] == "ready"]
        if not runnable:
            first_reason = plan["items"][0]["reason"] if plan["items"] else "未选择任何可分析成员"
            raise ValueError(f"没有可执行的成员：{first_reason}")

        safe_concurrency = clamp_profile_concurrency(concurrency)
        effective_concurrency = min(safe_concurrency, max(1, len(runnable)))
        effective_map_concurrency = compute_map_concurrency(safe_concurrency, len(runnable))
        effective_fast_screen = bool(fast_screen) and plan["mode"] == "incremental"

        target_list = [
            {
                "sender_id": x["sender_id"],
                "display_name": x["display_name"],
                "effective_mode": x["effective_mode"],
                "low_data": bool(x.get("low_data")),
            }
            for x in runnable
        ]
        skipped_list = [
            {
                "sender_id": x["sender_id"],
                "display_name": x["display_name"],
                "reason": x["reason"],
            }
            for x in plan["items"]
            if x["status"] != "ready"
        ]

        task_id = self.task_manager.create_task(
            kind="member_profile",
            group_id=group.group_id,
            group_name=group.name,
            id_prefix="prof_",
            initial_fields={
                "mode": plan["mode"],
                "force": bool(force),
                "model_override": str(model or "").strip(),
                "concurrency": effective_concurrency,
                "requested_concurrency": safe_concurrency,
                "map_concurrency": effective_map_concurrency,
                "fast_screen": effective_fast_screen,
                "targets": target_list,
                "total": len(target_list),
                "current": 0,
                "total_members": len(target_list),
                "current_member_index": 0,
                "current_member_name": target_list[0]["display_name"],
                "active_members": [],
                "completed_members": [],
                "skipped_no_change": [],
                "failed_members": [],
                "skipped_members": skipped_list,
                "message": f"准备分析 {len(target_list)} 位群友画像（并发 {effective_concurrency}）...",
            },
        )
        return {
            "task_id": task_id,
            "already_running": False,
            "task": dict(self.task_manager.get_task(task_id) or {}),
        }

    def _sync_archive(self, profile: Dict[str, Any]) -> str:
        cfg = self.cfg_mgr.config
        old_path = Path(profile["archive_path"]) if profile.get("archive_path") else None
        new_path = write_profile_markdown(
            profile_id=int(profile["id"]),
            group_id=profile["group_id"],
            group_name=profile["group_name"],
            sender_id=profile["sender_id"],
            display_name=profile["display_name"],
            version=int(profile.get("version") or 1),
            one_liner=profile.get("one_liner", ""),
            tags=profile.get("tags") or [],
            user_tags=profile.get("user_tags") or [],
            aliases=profile.get("aliases") or [],
            card=profile.get("card") or {},
            biography_md=profile.get("biography_md", ""),
            evidences=profile.get("evidences") or [],
            change_log=profile.get("change_log") or [],
            behavior_stats=profile.get("behavior_stats") or {},
            user_note=profile.get("user_note", ""),
            model=profile.get("model", ""),
            total_tokens=int(profile.get("total_tokens") or 0),
            updated_at=int(profile.get("updated_at") or 0),
            tz_name=cfg.timezone,
            archives_dir=self.paths.archives_dir,
            replace_owned=old_path,
        )
        path_str = str(new_path)
        if path_str != profile.get("archive_path"):
            self.db.profiles.set_archive_path(int(profile["id"]), path_str)
        return path_str

    async def _screen_incremental_changes(
        self,
        *,
        group: WhitelistGroup,
        existing: Dict[str, Any],
        prepared: Dict[str, Any],
        model_override: str,
        task_id: str,
        on_progress: Callable[[str, int, int, str], None],
    ) -> Tuple[bool, str, int]:
        """快模型变更侦察兵：判断新增发言是否含值得更新画像的实质线索；异常或解析失败一律安全回退 True。"""
        cfg = self.cfg_mgr.config
        screen_model = (cfg.llm.map_model or "").strip() or (model_override or "").strip() or cfg.llm.model
        screen_cfg = cfg.llm.model_copy(update={"model": screen_model})
        sys_prompt = build_profile_screen_prompt(existing)
        chunks: List[str] = list(prepared.get("chunks") or [])
        if not chunks:
            return True, "无可预筛片段，回退常规增量", 0

        if sum(len(c) for c in chunks) <= _SCREEN_COMBINED_MAX_CHARS:
            batches = [("全部新增发言", "\n\n".join(chunks))]
        else:
            batches = [(f"第 {i}/{len(chunks)} 段新增发言", c) for i, c in enumerate(chunks, start=1)]

        screen_tokens = 0
        last_reason = ""
        for idx, (label, text) in enumerate(batches, start=1):
            if self.task_manager.is_cancelled(task_id):
                raise TaskCancelledError("已手动停止群友画像任务")
            on_progress("screening", idx, len(batches), f"正在用 {screen_model} 快筛{label}是否有实质新线索...")
            user_content = (
                f"群聊名称：{group.name}\n"
                f"时间范围：{prepared['time_range_label']}\n"
                f"审查片段：{label}\n\n"
                f"```text\n{text}\n```"
            )
            try:
                res = await self.llm_client.chat_completion(
                    cfg=screen_cfg,
                    messages=[
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_content},
                    ],
                    task_type="member_profile_screen",
                    group_id=group.group_id,
                    max_tokens_override=256,
                )
            except (TaskCancelledError, asyncio.CancelledError):
                raise
            except Exception as exc:
                logger.warning("群友画像快筛调用异常，回退常规增量 group=%s sender=%s: %s", group.group_id, existing.get("sender_id"), exc)
                return True, f"快筛异常已回退常规增量：{exc}", screen_tokens

            screen_tokens += int(res.total_tokens or 0)
            parsed = parse_profile_screen_output(res.content)
            if parsed is None:
                logger.warning("群友画像快筛结果无法解析，回退常规增量 group=%s sender=%s", group.group_id, existing.get("sender_id"))
                return True, "快筛结果解析失败，已自动回退常规增量", screen_tokens
            has_new, reason = parsed
            if has_new:
                return True, reason or "检测到新增个人线索", screen_tokens
            if reason:
                last_reason = reason

        return False, last_reason or "本批新增发言无实质个人线索变更", screen_tokens

    async def _generate_single_member(
        self,
        *,
        group: WhitelistGroup,
        sender_id: str,
        mode: str,
        force: bool,
        model_override: str,
        task_id: str,
        member_idx: int,
        total_members: int,
        member_name: str,
        automatic: bool = False,
        fast_screen: bool = True,
        map_concurrency: int = 1,
        on_stage: Optional[Callable[[str, str], None]] = None,
        persist_lock: Optional[asyncio.Lock] = None,
    ) -> Dict[str, Any]:
        cfg = self.cfg_mgr.config
        existing = self.db.profiles.get_by_member(group.group_id, sender_id)

        def sub_progress(stage: str, cur: int, tot: int, msg: str) -> None:
            if on_stage is not None:
                on_stage(stage, msg)
                return
            prefix = f"[{member_idx}/{total_members} · {member_name}] " if total_members > 1 else f"[{member_name}] "
            self.task_manager.update_task(
                task_id,
                stage=stage,
                current=member_idx - 1,
                total=total_members,
                current_member_index=member_idx,
                current_member_name=member_name,
                message=f"{prefix}{msg}",
            )

        sub_progress("reading", 0, 1, "正在整理本人发言与对话引用（防串味隔离）...")
        prepared = await asyncio.to_thread(
            self._prepare_member_chunks,
            group,
            sender_id,
            mode=mode,
            force=force,
            existing_profile=existing,
            tz_name=cfg.timezone,
        )
        if self.task_manager.is_cancelled(task_id):
            raise TaskCancelledError("已手动停止群友画像任务")

        # 增量更新快模型变更侦察兵：无实质新信息时跳过旗舰模型重写，仅推进水位线与客观统计
        if (not automatic) and fast_screen and prepared["use_incremental"] and existing is not None:
            has_new, screen_reason, screen_tokens = await self._screen_incremental_changes(
                group=group,
                existing=existing,
                prepared=prepared,
                model_override=model_override,
                task_id=task_id,
                on_progress=sub_progress,
            )
            if self.task_manager.is_cancelled(task_id):
                raise TaskCancelledError("已手动停止群友画像任务")
            if not has_new:
                sub_progress("advancing", 1, 1, f"快筛判定无新线索，正在推进水位线与行为统计...")
                obj_stats = await asyncio.to_thread(
                    self.compute_member_objective_stats,
                    group.group_id,
                    sender_id,
                    existing_profile=existing,
                )
                if self.task_manager.is_cancelled(task_id):
                    raise TaskCancelledError("已手动停止群友画像任务")
                total_analyzed_msgs = int(existing.get("analyzed_msg_count") or 0) + prepared["effective_count"]
                total_analyzed_chars = int(existing.get("analyzed_char_count") or 0) + prepared["char_count"]
                behavior_stats_payload = {
                    "total_msgs": obj_stats["total_msgs"],
                    "effective_msgs": obj_stats["effective_msgs"],
                    "noise_msgs": obj_stats["noise_msgs"],
                    "total_chars": obj_stats["total_chars"],
                    "avg_chars": obj_stats["avg_chars"],
                    "active_days": obj_stats["active_days"],
                    "first_msg_ts": obj_stats["first_msg_ts"],
                    "last_msg_ts": obj_stats["last_msg_ts"],
                    "hourly_distribution": obj_stats["hourly_distribution"],
                    "peak_period": obj_stats["peak_period"],
                    "top_interactions": obj_stats["top_interactions"],
                }

                def _persist_advance() -> Tuple[Optional[Dict[str, Any]], str]:
                    if self.task_manager.is_cancelled(task_id):
                        raise TaskCancelledError("已停止生成画像")
                    updated_row = self.db.profiles.advance_watermark_and_stats(
                        int(existing["id"]),
                        display_name=obj_stats["display_name"] or prepared["display_name"],
                        aliases=obj_stats["aliases"],
                        behavior_stats=behavior_stats_payload,
                        last_analyzed_msg_ts=prepared["end_ts"],
                        last_analyzed_msg_id=prepared["end_id"],
                        analyzed_msg_count=total_analyzed_msgs,
                        analyzed_char_count=total_analyzed_chars,
                        first_msg_ts=obj_stats["first_msg_ts"] or prepared["start_ts"],
                        last_msg_ts=obj_stats["last_msg_ts"] or prepared["end_ts"],
                    )
                    apath = self._sync_archive(updated_row) if updated_row else str(existing.get("archive_path") or "")
                    return updated_row, apath

                if persist_lock is not None:
                    async with persist_lock:
                        updated, archive_path = _persist_advance()
                else:
                    updated, archive_path = _persist_advance()

                return {
                    "outcome": "skipped_no_change",
                    "profile_id": int(existing["id"]),
                    "sender_id": sender_id,
                    "display_name": updated["display_name"] if updated else member_name,
                    "version": int(updated["version"] if updated else existing.get("version") or 1),
                    "reason": screen_reason,
                    "screen_tokens": int(screen_tokens or 0),
                    "new_effective_count": int(prepared["effective_count"] or 0),
                    "archive_path": archive_path,
                }

        llm_cfg = (
            cfg.llm.model_copy(update={"model": model_override})
            if model_override
            else cfg.llm
        )
        if automatic:
            if not existing or not prepared["use_incremental"] or not visible_profile(cfg, existing):
                raise ValueError("自动刷新仅支持可见的已有档案")
            if prepared["effective_count"] < cfg.schedule.auto_profile_min_new_msgs:
                raise ValueError("新增有效发言不足")
            llm_cfg = cfg.llm.model_copy(update={"model": model_override, "map_model": model_override})
        final_prompt = build_profile_final_prompt(
            existing_profile=existing if prepared["use_incremental"] else None,
            low_data_warning=bool(prepared["low_data"]),
        )

        summarize_kwargs: Dict[str, Any] = {
            "cfg": llm_cfg,
            "group_id": group.group_id,
            "group_name": group.name,
            "time_range_label": prepared["time_range_label"],
            "chunks": prepared["chunks"],
            "summary_prompt": final_prompt,
            "map_prompt": PROFILE_MAP_PROMPT,
            "custom_focus": group.custom_focus,
            "summary_style": "auto",
            "allowed_senders_count": 0,
            "append_citation_instruction": False,
            "task_type_prefix": "member_profile",
            "on_progress": sub_progress,
            "should_cancel": lambda: self.task_manager.is_cancelled(task_id),
        }
        if map_concurrency > 1:
            summarize_kwargs["map_concurrency"] = map_concurrency
        result = await self.llm_client.summarize_chunks(**summarize_kwargs)
        if automatic:
            self._count_refresh_tokens(task_id, result.total_tokens)
        if self.task_manager.is_cancelled(task_id):
            raise TaskCancelledError("已手动停止群友画像任务")
        if not (result.content or "").strip():
            raise ValueError("模型返回了空画像，本次未保存")

        if automatic:
            try:
                validated_profile_json(result.content)
            except ValueError as exc:
                sub_progress("repair", 0, 1, "正在重新整理不完整的输出")
                retry = await self.llm_client.chat_completion(
                    cfg=llm_cfg, group_id=group.group_id, task_type="member_profile_repair",
                    messages=[
                        {"role": "system", "content": final_prompt},
                        {"role": "user", "content": f"上次输出存在问题（{exc}）。仅根据下列草稿恢复完整格式，"
                         "不要编造缺失内容。必须包含 JSON 与人物志的四个完整标记。\n" + result.content},
                    ],
                )
                self._count_refresh_tokens(task_id, retry.total_tokens)
                if self.task_manager.is_cancelled(task_id):
                    raise TaskCancelledError("已停止自动刷新")
                validated_profile_json(retry.content)
                result.content = retry.content
                result.prompt_tokens += retry.prompt_tokens
                result.completion_tokens += retry.completion_tokens
                result.total_tokens += retry.total_tokens
        parsed = parse_profile_llm_output(result.content)
        if automatic:
            preserve_profile_history(parsed, existing)
            for dim, _, fields in PROFILE_DIMENSIONS:
                for key, _ in fields:
                    old = existing.get("card", {}).get(dim, {}).get(key, {})
                    new = parsed["card"][dim][key]
                    if old.get("confidence") == "fact" and new["confidence"] == "unknown":
                        parsed["card"][dim][key] = old
        obj_stats = await asyncio.to_thread(
            self.compute_member_objective_stats,
            group.group_id,
            sender_id,
            existing_profile=existing,
        )

        if prepared["use_incremental"] and existing:
            total_analyzed_msgs = int(existing.get("analyzed_msg_count") or 0) + prepared["effective_count"]
            total_analyzed_chars = int(existing.get("analyzed_char_count") or 0) + prepared["char_count"]
        else:
            total_analyzed_msgs = prepared["effective_count"]
            total_analyzed_chars = prepared["char_count"]

        if self.task_manager.is_cancelled(task_id):
            raise TaskCancelledError("已停止生成画像")

        def _persist_generated() -> Tuple[int, Optional[Dict[str, Any]], str]:
            if self.task_manager.is_cancelled(task_id):
                raise TaskCancelledError("已停止生成画像")
            if automatic:
                current = self.db.profiles.get(existing["id"])
                if not current or current["version"] != existing["version"] or not visible_profile(self.cfg_mgr.config, current):
                    raise ValueError("原档案已变化，跳过本次自动更新")
            new_pid = self.db.profiles.upsert_generated(
                group_id=group.group_id,
                group_name=group.name,
                sender_id=sender_id,
                display_name=obj_stats["display_name"] or prepared["display_name"],
                aliases=obj_stats["aliases"],
                one_liner=parsed["one_liner"],
                tags=parsed["tags"],
                card=parsed["card"],
                biography_md=parsed["biography_md"],
                evidences=parsed["evidences"],
                change_log=parsed["change_log"],
                behavior_stats={
                    "total_msgs": obj_stats["total_msgs"],
                    "effective_msgs": obj_stats["effective_msgs"],
                    "noise_msgs": obj_stats["noise_msgs"],
                    "total_chars": obj_stats["total_chars"],
                    "avg_chars": obj_stats["avg_chars"],
                    "active_days": obj_stats["active_days"],
                    "first_msg_ts": obj_stats["first_msg_ts"],
                    "last_msg_ts": obj_stats["last_msg_ts"],
                    "hourly_distribution": obj_stats["hourly_distribution"],
                    "peak_period": obj_stats["peak_period"],
                    "top_interactions": obj_stats["top_interactions"],
                },
                last_analyzed_msg_ts=prepared["end_ts"],
                last_analyzed_msg_id=prepared["end_id"],
                analyzed_msg_count=total_analyzed_msgs,
                analyzed_char_count=total_analyzed_chars,
                first_msg_ts=obj_stats["first_msg_ts"] or prepared["start_ts"],
                last_msg_ts=obj_stats["last_msg_ts"] or prepared["end_ts"],
                model=result.model or llm_cfg.model,
                prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens,
                total_tokens=result.total_tokens,
            )
            saved_row = self.db.profiles.get(new_pid)
            apath = self._sync_archive(saved_row) if saved_row else ""
            return new_pid, saved_row, apath

        if persist_lock is not None:
            async with persist_lock:
                pid, saved, archive_path = _persist_generated()
        else:
            pid, saved, archive_path = _persist_generated()

        return {
            "outcome": "completed",
            "profile_id": pid,
            "sender_id": sender_id,
            "display_name": saved["display_name"] if saved else member_name,
            "version": int(saved["version"]) if saved else 1,
            "total_tokens": int(result.total_tokens or 0),
            "archive_path": archive_path,
        }

    async def run_generate_task(self, task_id: str) -> None:
        task = self.task_manager.get_task(task_id)
        if not task:
            return
        group_id = task["group_id"]
        targets: List[Dict[str, Any]] = list(task.get("targets") or [])
        mode = task.get("mode", "incremental")
        force = bool(task.get("force", False))
        model_override = str(task.get("model_override") or "")
        fast_screen = bool(task.get("fast_screen", True)) and mode == "incremental"
        total_members = len(targets)
        requested_conc = clamp_profile_concurrency(task.get("requested_concurrency", task.get("concurrency")))
        effective_concurrency = min(requested_conc, max(1, total_members))
        map_concurrency = compute_map_concurrency(requested_conc, total_members)

        lock = self.task_manager.group_lock("member_profile", group_id)
        async with lock:
            completed: List[Dict[str, Any]] = []
            skipped_no_change: List[Dict[str, Any]] = []
            failed: List[Dict[str, Any]] = []
            active_members: Dict[str, Dict[str, Any]] = {}
            state_lock = asyncio.Lock()
            persist_lock = asyncio.Lock()
            sem = asyncio.Semaphore(effective_concurrency)

            def _build_progress_msg(latest_msg: str = "") -> str:
                active_names = [v["display_name"] for v in active_members.values()]
                if total_members <= 1:
                    name0 = active_names[0] if active_names else (targets[0]["display_name"] if targets else "")
                    return f"[{name0}] {latest_msg}" if latest_msg else f"正在处理：{name0}"
                counts_prefix = f"已完成 {len(completed)} / 跳过 {len(skipped_no_change)} / 失败 {len(failed)}"
                if not active_names:
                    return counts_prefix
                names_preview = "、".join(active_names[:4]) + (" 等" if len(active_names) > 4 else "")
                if effective_concurrency > 1 or len(active_names) > 1:
                    return f"{counts_prefix} · 正在并行处理 {len(active_names)} 人：{names_preview}"
                return f"{counts_prefix} · 正在处理：{names_preview}" + (f"（{latest_msg}）" if latest_msg else "")

            def _publish_progress(stage: str = "running", latest_msg: str = "") -> None:
                done_cnt = len(completed) + len(skipped_no_change) + len(failed)
                active_snapshot = [
                    {
                        "sender_id": v["sender_id"],
                        "display_name": v["display_name"],
                        "stage": v["stage"],
                    }
                    for v in active_members.values()
                ]
                self.task_manager.update_task(
                    task_id,
                    stage=stage,
                    current=done_cnt,
                    total=total_members,
                    concurrency=effective_concurrency,
                    map_concurrency=map_concurrency,
                    active_members=active_snapshot,
                    current_member_index=done_cnt,
                    current_member_name=active_snapshot[0]["display_name"] if active_snapshot else "",
                    completed_members=list(completed),
                    skipped_no_change=list(skipped_no_change),
                    failed_members=list(failed),
                    message=_build_progress_msg(latest_msg),
                )

            try:
                group = self._require_group(group_id)

                async def _run_member(idx: int, target: Dict[str, Any]) -> None:
                    sid = target["sender_id"]
                    dname = target["display_name"]
                    if self.task_manager.is_cancelled(task_id):
                        raise TaskCancelledError("已手动停止群友画像任务")
                    async with sem:
                        if self.task_manager.is_cancelled(task_id):
                            raise TaskCancelledError("已手动停止群友画像任务")
                        async with state_lock:
                            active_members[sid] = {"sender_id": sid, "display_name": dname, "stage": "reading"}
                            _publish_progress("reading")

                        def _on_stage(stage: str, msg: str) -> None:
                            if sid in active_members:
                                active_members[sid]["stage"] = stage
                            _publish_progress(stage, msg)

                        try:
                            done_item = await self._generate_single_member(
                                group=group,
                                sender_id=sid,
                                mode=mode,
                                force=force,
                                model_override=model_override,
                                task_id=task_id,
                                member_idx=idx,
                                total_members=total_members,
                                member_name=dname,
                                fast_screen=fast_screen,
                                map_concurrency=map_concurrency,
                                on_stage=_on_stage,
                                persist_lock=persist_lock,
                            )
                            async with state_lock:
                                active_members.pop(sid, None)
                                if done_item.get("outcome") == "skipped_no_change":
                                    skipped_no_change.append(done_item)
                                else:
                                    completed.append(done_item)
                                _publish_progress("running")
                        except (TaskCancelledError, asyncio.CancelledError):
                            async with state_lock:
                                active_members.pop(sid, None)
                                _publish_progress("cancelling")
                            raise TaskCancelledError("已手动停止群友画像任务")
                        except Exception as exc:
                            logger.warning("群友画像生成失败 group=%s sender=%s: %s", group_id, sid, exc)
                            async with state_lock:
                                active_members.pop(sid, None)
                                failed.append({"sender_id": sid, "display_name": dname, "error": str(exc)})
                                _publish_progress("running", f"{dname} 生成失败：{exc}")
                            if total_members == 1:
                                raise

                worker_tasks = [
                    asyncio.create_task(_run_member(idx, target))
                    for idx, target in enumerate(targets, start=1)
                ]
                pending = set(worker_tasks)
                single_error: Optional[BaseException] = None
                cancelled_triggered = False
                while pending:
                    done, pending = await asyncio.wait(
                        pending,
                        timeout=0.15,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for t in done:
                        if t.cancelled():
                            cancelled_triggered = True
                            continue
                        exc = t.exception()
                        if isinstance(exc, TaskCancelledError):
                            cancelled_triggered = True
                        elif exc is not None and single_error is None:
                            single_error = exc
                    if cancelled_triggered or self.task_manager.is_cancelled(task_id):
                        cancelled_triggered = True
                        for p in pending:
                            p.cancel()
                        if pending:
                            await asyncio.gather(*pending, return_exceptions=True)
                        break
                    if single_error is not None:
                        for p in pending:
                            p.cancel()
                        if pending:
                            await asyncio.gather(*pending, return_exceptions=True)
                        raise single_error

                if cancelled_triggered or self.task_manager.is_cancelled(task_id):
                    kept_parts = [f"已完成 {len(completed)} 位"]
                    if skipped_no_change:
                        kept_parts.append(f"跳过 {len(skipped_no_change)} 位")
                    raise TaskCancelledError(
                        f"已停止生成（{'、'.join(kept_parts)}/{total_members} 位群友画像并保留结果）"
                    )

                if not completed and not skipped_no_change and failed:
                    self.task_manager.update_task(
                        task_id,
                        status="failed",
                        stage="failed",
                        active_members=[],
                        completed_members=list(completed),
                        skipped_no_change=list(skipped_no_change),
                        failed_members=list(failed),
                        message="群友画像生成失败",
                        error=failed[0]["error"],
                        result={
                            "completed": completed,
                            "skipped_no_change": skipped_no_change,
                            "failed": failed,
                        },
                    )
                    return

                if completed and skipped_no_change:
                    summary_msg = f"已完成 {len(completed)} 位群友画像并归档，快筛跳过 {len(skipped_no_change)} 位（无新线索）"
                elif skipped_no_change and not completed:
                    summary_msg = f"快筛跳过 {len(skipped_no_change)} 位群友（无实质新线索，已推进水位线与行为统计）"
                else:
                    summary_msg = f"已完成 {len(completed)} 位群友画像并归档"
                if failed:
                    summary_msg += f"（另有 {len(failed)} 位失败）"

                last_profile_id = (
                    completed[-1]["profile_id"]
                    if completed
                    else (skipped_no_change[-1]["profile_id"] if skipped_no_change else None)
                )
                self.task_manager.update_task(
                    task_id,
                    status="done",
                    stage="done",
                    current=total_members,
                    total=total_members,
                    active_members=[],
                    completed_members=list(completed),
                    skipped_no_change=list(skipped_no_change),
                    failed_members=list(failed),
                    message=summary_msg,
                    result={
                        "profile_id": last_profile_id,
                        "completed": completed,
                        "skipped_no_change": skipped_no_change,
                        "failed": failed,
                    },
                )
            except TaskCancelledError as exc:
                msg = str(exc) or f"已停止生成（已完成 {len(completed)}/{total_members} 位群友画像并保留结果）"
                self.task_manager.update_task(
                    task_id,
                    status="cancelled",
                    stage="cancelled",
                    active_members=[],
                    completed_members=list(completed),
                    skipped_no_change=list(skipped_no_change),
                    failed_members=list(failed),
                    message=msg,
                    result={
                        "completed": completed,
                        "skipped_no_change": skipped_no_change,
                        "failed": failed,
                    },
                )
            except Exception as exc:
                self.task_manager.update_task(
                    task_id,
                    status="failed",
                    stage="failed",
                    active_members=[],
                    completed_members=list(completed),
                    skipped_no_change=list(skipped_no_change),
                    failed_members=list(failed),
                    message="群友画像生成失败",
                    error=str(exc),
                    result={
                        "completed": completed,
                        "skipped_no_change": skipped_no_change,
                        "failed": failed,
                    },
                )

    # ---------- 详情 / 手动标注 / 删除 ----------

    def get_member_workspace(self, group_id: str, sender_id: str) -> Dict[str, Any]:
        """获取单群某成员的完整工作区视图：0 Token 实时行为统计 + 已有画像（如已建档）。"""
        group = self._require_group(group_id)
        sid = str(sender_id or "").strip()
        profile = self.db.profiles.get_by_member(group.group_id, sid)
        stats = self.compute_member_objective_stats(group.group_id, sid, existing_profile=profile)
        return {
            "group_id": group.group_id,
            "group_name": group.name,
            "sender_id": sid,
            "display_name": stats["display_name"],
            "stats": stats,
            "profile": profile,
        }

    def update_user_annotations(
        self,
        profile_id: int,
        *,
        user_note: Optional[str] = None,
        user_tags: Optional[List[str]] = None,
        pinned: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        updated = self.db.profiles.update_user_fields(
            profile_id, user_note=user_note, user_tags=user_tags, pinned=pinned
        )
        if not updated:
            return None
        self._sync_archive(updated)
        return self.db.profiles.get(profile_id)

    def delete_profile(self, profile_id: int) -> bool:
        removed = self.db.profiles.delete(profile_id)
        if not removed:
            return False
        if removed.get("archive_path"):
            delete_archive_file(removed["archive_path"])
        return True

    def get_mini_index(self, group_id=""):
        return mini_index(self.db, self.cfg_mgr.config, group_id)

    def compare(self, profile_ids):
        return compare_profiles(self.db, self.cfg_mgr.config, profile_ids)

    def compute_interaction_graph(self, group_id, min_weight=2, max_nodes=24):
        return interaction_graph(self.db, self._require_group(group_id), min_weight, max_nodes)

    def compute_interaction_replies(self, group_id, member_a, member_b, *, limit=100, offset=0, order="asc"):
        return interaction_replies(
            self.db,
            self._require_group(group_id),
            member_a,
            member_b,
            limit=limit,
            offset=offset,
            order=order,
        )

    def _count_refresh_tokens(self, tid, count):
        task = self.task_manager.get_task(tid)
        self.task_manager.update_task(tid, tokens_used=task.get("tokens_used", 0) + count)

    def start_refresh(self):
        running = self.task_manager.find_running("member_profile_refresh", "*")
        if running:
            return {"task_id": running["task_id"], "already_running": True}
        tid = self.task_manager.create_task(
            kind="member_profile_refresh", group_id="*", group_name="自动画像", id_prefix="refresh_",
            initial_fields={"tokens_used": 0, "message": "正在检查各群新增发言"},
        )
        return {"task_id": tid, "already_running": False}

    def _refresh_candidates(self):
        cfg = self.cfg_mgr.config
        candidates = []
        for group in cfg.whitelist_groups:
            if not group.enabled or not group.auto_profile:
                continue
            gid = group.group_id
            for member in self.list_group_members_status(gid, filter_mode="has_new")["items"]:
                if member["new_effective_since_profile"] >= cfg.schedule.auto_profile_min_new_msgs:
                    candidates.append((member["profile_updated_at"], gid, member["sender_id"], member["display_name"]))
        return sorted(candidates)

    async def run_scheduled_auto_refresh(self, task_id=None):
        if not task_id:
            started = self.start_refresh()
            if started["already_running"]:
                return {"refreshed": 0, "skipped": 0, "tokens_used": 0, "stopped_reason": "already_running"}
            task_id = started["task_id"]
        tm = self.task_manager
        sched = self.cfg_mgr.config.schedule
        model = sched.auto_profile_model.strip()
        summary = {"refreshed": 0, "skipped": 0, "failed": [], "tokens_used": 0, "stopped_reason": ""}
        status = "done"
        try:
            if not sched.auto_profile_enabled:
                summary["stopped_reason"] = "disabled"
            elif not re.fullmatch(r"(?:[\w.-]+/)*deepseek[\w.:-]*", model, re.I):
                raise ValueError("请设置有效的专用 DeepSeek 模型，禁止回退至主模型")
            else:
                candidates = await asyncio.to_thread(self._refresh_candidates)
                total = min(len(candidates), sched.auto_profile_max_members_per_run)
                tm.update_task(task_id, total=total, model=model)
                attempts = 0
                for i, (_, gid, sid, name) in enumerate(candidates):
                    if tm.is_cancelled(task_id):
                        raise TaskCancelledError()
                    if attempts >= total:
                        summary["skipped"] += len(candidates) - i
                        summary["stopped_reason"] = "member_limit"
                        break
                    group = self.cfg_mgr.config.get_group(gid)
                    lock = tm.group_lock("member_profile", gid)
                    if (not group or not group.auto_profile or not group.enabled or
                            not self.cfg_mgr.config.schedule.auto_profile_enabled or
                            lock.locked() or tm.find_running("member_profile", gid)):
                        summary["skipped"] += 1
                        continue
                    attempts += 1
                    try:
                        async with lock:
                            await self._generate_single_member(
                                group=group, sender_id=sid, mode="incremental", force=False, model_override=model,
                                task_id=task_id, member_idx=attempts, total_members=total, member_name=name,
                                automatic=True,
                            )
                        summary["refreshed"] += 1
                    except TaskCancelledError:
                        raise
                    except Exception as exc:
                        summary["failed"].append({"group_id": gid, "sender_id": sid, "error": str(exc)})
                    tm.update_task(task_id, current=attempts)
                if summary["failed"] and not summary["refreshed"]:
                    status = "failed"
        except TaskCancelledError:
            status = summary["stopped_reason"] = "cancelled"
        except Exception as exc:
            status = summary["stopped_reason"] = "failed"
            summary["failed"].append({"error": str(exc)})
        summary["tokens_used"] = tm.get_task(task_id)["tokens_used"]
        msg = f"已刷新 {summary['refreshed']} 人，跳过 {summary['skipped']} 人，失败 {len(summary['failed'])} 人"
        if summary["stopped_reason"] == "disabled":
            msg = "自动画像尚未开启"
        tm.update_task(task_id, status=status, stage=status, result=summary, message=msg,
                       error=summary["failed"][0]["error"] if summary["failed"] else None)
        return summary
