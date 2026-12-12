from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from app.parsers.onebot_parser import extract_urls
from app.tz import DEFAULT_TIMEZONE, now_in_tz, resolve_tz

QQ_HEADER_FULL_RE = re.compile(
    r"^(\d{4}[-/]\d{1,2}[-/]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?)\s+(.+?)\s*(?:[\(\<（]([^\)\>）]+)[\)\>）])?\s*$"
)
QQ_HEADER_NAME_FIRST_RE = re.compile(
    r"^(.+?)\s+(?:(\d{4}[-/]\d{1,2}[-/]\d{1,2})\s+)?(\d{1,2}:\d{2}(?::\d{2})?)\s*$"
)
INLINE_MSG_RE = re.compile(r"^(?:\[(\d{1,2}:\d{2}(?::\d{2})?)\]\s*)?([^:：\n]{1,24})[:：]\s*(.+)$")


def _parse_dt(
    date_str: Optional[str],
    time_str: str,
    fallback_day: datetime,
    tz_name: Optional[str] = DEFAULT_TIMEZONE,
) -> int:
    t_parts = time_str.split(":")
    hour = int(t_parts[0])
    minute = int(t_parts[1])
    second = int(t_parts[2]) if len(t_parts) >= 3 else 0
    tz = resolve_tz(tz_name)
    if date_str:
        norm = date_str.replace("/", "-")
        y, m, d = [int(x) for x in norm.split("-")]
        dt = datetime(y, m, d, hour, minute, second, tzinfo=tz) if tz is not None else datetime(y, m, d, hour, minute, second)
        return int(dt.timestamp())
    dt = (
        datetime(fallback_day.year, fallback_day.month, fallback_day.day, hour, minute, second, tzinfo=tz)
        if tz is not None
        else datetime(fallback_day.year, fallback_day.month, fallback_day.day, hour, minute, second)
    )
    return int(dt.timestamp())


def parse_imported_text(
    raw_text: str,
    group_id: str,
    default_date: Optional[str] = None,
    tz_name: Optional[str] = DEFAULT_TIMEZONE,
) -> List[Dict[str, Any]]:
    """
    解析手动粘贴或从 QQ 导出的聊天记录文本（支持 QQ 官方 TXT / 简略头 / 行内格式 / 纯文本）。
    严格按配置的独立时区解析时间戳。
    """
    tz = resolve_tz(tz_name)
    if default_date:
        try:
            parsed_day = datetime.strptime(default_date, "%Y-%m-%d")
            base_day = parsed_day.replace(tzinfo=tz) if tz is not None else parsed_day
        except Exception:
            base_day = now_in_tz(tz_name)
    else:
        base_day = now_in_tz(tz_name)

    lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    records: List[Dict[str, Any]] = []

    current_header: Optional[Dict[str, Any]] = None
    body_buf: List[str] = []

    def flush_current() -> None:
        nonlocal current_header, body_buf
        if not current_header:
            return
        content = "\n".join(body_buf).strip()
        if content:
            links = extract_urls(content)
            sig = f"{group_id}|{current_header['ts']}|{current_header['sender']}|{content}"
            mid = "imp_" + hashlib.sha1(sig.encode("utf-8")).hexdigest()[:16]
            records.append(
                {
                    "group_id": str(group_id),
                    "message_id": mid,
                    "sender_id": current_header.get("sender_id", ""),
                    "sender_name": current_header["sender"],
                    "content": content,
                    "msg_type": "text",
                    "reply_to_id": None,
                    "reply_preview": None,
                    "extracted_links": json.dumps(links, ensure_ascii=False) if links else None,
                    "timestamp": current_header["ts"],
                    "source": "import",
                }
            )
        current_header = None
        body_buf = []

    has_qq_headers = any(
        QQ_HEADER_FULL_RE.match(ln.strip()) or QQ_HEADER_NAME_FIRST_RE.match(ln.strip())
        for ln in lines[:80]
        if ln.strip()
    )

    if has_qq_headers:
        for line in lines:
            stripped = line.strip()
            if stripped.startswith("===") or stripped.startswith("消息分组:") or stripped.startswith("消息对象:"):
                continue

            m_full = QQ_HEADER_FULL_RE.match(stripped)
            if m_full:
                flush_current()
                dt_part, sender, sid = m_full.group(1), m_full.group(2).strip(), (m_full.group(3) or "").strip()
                d_str, t_str = dt_part.split(None, 1)
                try:
                    ts = _parse_dt(d_str, t_str, base_day, tz_name=tz_name)
                except Exception:
                    ts = int(base_day.timestamp())
                current_header = {"ts": ts, "sender": sender or "群友", "sender_id": sid}
                continue

            m_name = QQ_HEADER_NAME_FIRST_RE.match(stripped)
            if m_name and len(m_name.group(1).strip()) <= 32:
                flush_current()
                sender = m_name.group(1).strip()
                d_str = m_name.group(2)
                t_str = m_name.group(3)
                try:
                    ts = _parse_dt(d_str, t_str, base_day, tz_name=tz_name)
                except Exception:
                    ts = int(base_day.timestamp())
                current_header = {"ts": ts, "sender": sender or "群友", "sender_id": ""}
                continue

            if current_header is not None:
                body_buf.append(line)
        flush_current()
        if records:
            return records

    base_dt_9am = (
        datetime(base_day.year, base_day.month, base_day.day, 9, 0, 0, tzinfo=tz)
        if tz is not None
        else datetime(base_day.year, base_day.month, base_day.day, 9, 0, 0)
    )
    base_ts = int(base_dt_9am.timestamp())
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        m_inline = INLINE_MSG_RE.match(stripped)
        if m_inline and not stripped.startswith(("http://", "https://")):
            t_str, sender, content = m_inline.group(1), m_inline.group(2).strip(), m_inline.group(3).strip()
            if t_str:
                try:
                    ts = _parse_dt(None, t_str, base_day, tz_name=tz_name)
                except Exception:
                    ts = base_ts + idx * 10
            else:
                ts = base_ts + idx * 10
        else:
            sender = "群友"
            content = stripped
            ts = base_ts + idx * 10

        links = extract_urls(content)
        sig = f"{group_id}|{ts}|{idx}|{sender}|{content}"
        mid = "imp_" + hashlib.sha1(sig.encode("utf-8")).hexdigest()[:16]
        records.append(
            {
                "group_id": str(group_id),
                "message_id": mid,
                "sender_id": "",
                "sender_name": sender,
                "content": content,
                "msg_type": "text",
                "reply_to_id": None,
                "reply_preview": None,
                "extracted_links": json.dumps(links, ensure_ascii=False) if links else None,
                "timestamp": ts,
                "source": "import",
            }
        )
    return records
