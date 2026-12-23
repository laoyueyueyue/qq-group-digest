"""日报中的逐字引文与原消息关联。只存已在日报中出现的片段。"""
from __future__ import annotations

import re
import sqlite3
from collections import defaultdict

from app.cleaner import expand_voice_content
from app.tz import DEFAULT_TIMEZONE, fmt_ts

_QUOTE = re.compile(
    r'^>\s*[「“"](.{4,500})[」”"]\s*(?:(?:—+|--+)\s*(.+?)\s*[(（](\d{1,2}:\d{2})[)）])?\s*$'
)


def quote_lines(content: str):
    fenced = False
    for line in content.splitlines():
        line = line.strip()
        if line.startswith(("```", "~~~")):
            fenced = not fenced
        if not fenced and (match := _QUOTE.fullmatch(line)):
            yield line, match.groups()


def index_quotes(conn: sqlite3.Connection, sid: int, content: str, messages,
                 tz_name=DEFAULT_TIMEZONE, *, legacy=False) -> None:
    """按归档原文逐字验证。保留标点，不为改写、重名同秒重复内容猜测出处。"""
    conn.execute("DELETE FROM citations WHERE summary_id=?", (sid,))
    lines = dict(quote_lines(content))
    if not lines:
        return
    by_name = defaultdict(list)
    for m in messages:
        by_name[m["sender_name"].strip()[:20]].append(m)
    for anchor, (quote, name, clock) in lines.items():
        quote = quote.strip()
        if len(quote) < 4 or (not name and (legacy or len(quote) < 8)):
            continue
        candidates = by_name.get(name.strip(), []) if name else messages
        hits = []
        for m in candidates:
            body = str(m.get("content") or "")
            expanded = expand_voice_content(m)
            if quote not in body and quote not in expanded:
                continue
            if clock and fmt_ts(m["timestamp"], "%H:%M", tz_name) != clock.zfill(5):
                continue
            hits.append(m)
            if len(hits) > 1:
                break
        if len(hits) != 1:
            continue
        m = hits[0]
        conn.execute(
            """INSERT INTO citations(summary_id, anchor, excerpt, sender_name, sent_at, message_row, legacy)
               VALUES (?,?,?,?,?,(SELECT id FROM messages WHERE id=? AND group_id=?),?)""",
            (sid, anchor, quote, m["sender_name"], m["timestamp"], m["id"], m["group_id"], int(legacy)),
        )


def link_existing_quotes(conn: sqlite3.Connection, tz_name: str) -> None:
    """升级时只处理仍有原文的归档。旧版缺少入选明细时额外要求署名和时间。"""
    for sid, gid, start, end, created, exact, content in conn.execute(
        "SELECT id,group_id,start_ts,end_ts,created_at,exact_sources,content FROM summaries WHERE instr(content,'>')"
    ):
        if not any(quote_lines(content)):
            continue
        sql = """SELECT id, group_id, timestamp, sender_name, content FROM messages
                 WHERE group_id=? AND timestamp BETWEEN ? AND ?"""
        if exact:
            sql += " AND id IN (SELECT message_row FROM summary_sources WHERE summary_id=?)"
        else:
            sql += " AND created_at<=?"
        rows = conn.execute(sql, (gid, start, end, sid if exact else created))
        names = [col[0] for col in rows.description]
        index_quotes(conn, sid, content, [dict(zip(names, r)) for r in rows], tz_name, legacy=not exact)
