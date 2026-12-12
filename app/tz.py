from __future__ import annotations

from datetime import datetime, timedelta, timezone, tzinfo
from typing import Optional, Tuple
from zoneinfo import ZoneInfo

DEFAULT_TIMEZONE = "Asia/Shanghai"

FIXED_OFFSET_FALLBACKS = {
    "Asia/Shanghai": timezone(timedelta(hours=8)),
    "Asia/Hong_Kong": timezone(timedelta(hours=8)),
    "Asia/Taipei": timezone(timedelta(hours=8)),
    "Asia/Singapore": timezone(timedelta(hours=8)),
    "Asia/Tokyo": timezone(timedelta(hours=9)),
    "UTC": timezone.utc,
}

TIMEZONE_PRESETS = [
    {"key": "Asia/Shanghai", "label": "北京时间 (Asia/Shanghai · UTC+8)"},
    {"key": "local", "label": "跟随电脑系统时区"},
    {"key": "America/New_York", "label": "美东时间 (America/New_York)"},
    {"key": "America/Los_Angeles", "label": "美西时间 (America/Los_Angeles)"},
    {"key": "Europe/London", "label": "伦敦时间 (Europe/London)"},
    {"key": "Asia/Tokyo", "label": "东京时间 (Asia/Tokyo · UTC+9)"},
    {"key": "UTC", "label": "协调世界时 (UTC)"},
]


def resolve_tz(tz_name: Optional[str] = DEFAULT_TIMEZONE) -> Optional[tzinfo]:
    """将 IANA 时区名解析为 tzinfo；传 'local' 或空时返回 None（跟随系统时区）。"""
    name = (tz_name or "").strip()
    if not name or name.lower() == "local":
        return None
    try:
        return ZoneInfo(name)
    except Exception:
        return FIXED_OFFSET_FALLBACKS.get(name, timezone(timedelta(hours=8)))


def now_in_tz(tz_name: Optional[str] = DEFAULT_TIMEZONE) -> datetime:
    tz = resolve_tz(tz_name)
    return datetime.now(tz) if tz is not None else datetime.now().astimezone()


def dt_from_ts(ts: int, tz_name: Optional[str] = DEFAULT_TIMEZONE) -> datetime:
    tz = resolve_tz(tz_name)
    return datetime.fromtimestamp(int(ts), tz=tz) if tz is not None else datetime.fromtimestamp(int(ts)).astimezone()


def fmt_ts(ts: int, fmt: str = "%Y-%m-%d %H:%M", tz_name: Optional[str] = DEFAULT_TIMEZONE) -> str:
    if not ts:
        return ""
    return dt_from_ts(ts, tz_name).strftime(fmt)


def day_bounds_ts(dt: datetime) -> Tuple[int, int]:
    start = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    end = dt.replace(hour=23, minute=59, second=59, microsecond=0)
    return int(start.timestamp()), int(end.timestamp())


def parse_date_bounds_ts(
    start_date: str,
    end_date: Optional[str] = None,
    tz_name: Optional[str] = DEFAULT_TIMEZONE,
) -> Tuple[int, int, str, str]:
    tz = resolve_tz(tz_name)
    s_raw = datetime.strptime(start_date, "%Y-%m-%d")
    e_raw = datetime.strptime(end_date or start_date, "%Y-%m-%d")
    if e_raw < s_raw:
        s_raw, e_raw = e_raw, s_raw
    if tz is not None:
        s_dt = s_raw.replace(hour=0, minute=0, second=0, tzinfo=tz)
        e_dt = e_raw.replace(hour=23, minute=59, second=59, tzinfo=tz)
    else:
        s_dt = s_raw.replace(hour=0, minute=0, second=0)
        e_dt = e_raw.replace(hour=23, minute=59, second=59)
    return int(s_dt.timestamp()), int(e_dt.timestamp()), s_dt.strftime("%Y-%m-%d"), e_dt.strftime("%Y-%m-%d")
