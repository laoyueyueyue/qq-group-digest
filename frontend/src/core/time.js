export const TIMEZONE_BADGE_LABELS = {
  "Asia/Shanghai": "🕒 北京时间 (UTC+8)",
  local: "🕒 跟随系统时区",
  "America/New_York": "🕒 美东时间",
  "America/Los_Angeles": "🕒 美西时间",
  "Europe/London": "🕒 伦敦时间",
  "Asia/Tokyo": "🕒 东京时间 (UTC+9)",
  UTC: "🕒 UTC 时间",
};

export function getTimezoneBadgeLabel(tz) {
  const key = tz || "Asia/Shanghai";
  return TIMEZONE_BADGE_LABELS[key] || `🕒 ${key}`;
}

const dateFormatters = new Map();

export function getDatePartsInTz(tsSec, tz = "Asia/Shanghai") {
  const d = new Date(Number(tsSec) * 1000);
  const pad = (n) => String(n).padStart(2, "0");
  if (tz && tz !== "local") {
    try {
      if (!dateFormatters.has(tz)) dateFormatters.set(tz, new Intl.DateTimeFormat("en-CA", {
        timeZone: tz,
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      }));
      const parts = dateFormatters.get(tz).formatToParts(d);
      const map = {};
      for (const p of parts) {
        if (p.type !== "literal") map[p.type] = p.value;
      }
      const hr = map.hour === "24" ? "00" : map.hour;
      return {
        year: map.year,
        month: map.month,
        day: map.day,
        hour: hr,
        minute: map.minute,
        second: map.second,
      };
    } catch (_) {}
  }
  return {
    year: String(d.getFullYear()),
    month: pad(d.getMonth() + 1),
    day: pad(d.getDate()),
    hour: pad(d.getHours()),
    minute: pad(d.getMinutes()),
    second: pad(d.getSeconds()),
  };
}

export function formatTime(ts, tz = "Asia/Shanghai") {
  if (!ts) return "暂无";
  const p = getDatePartsInTz(ts, tz);
  return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}`;
}

export function formatShortTime(ts, tz = "Asia/Shanghai") {
  if (!ts) return "暂无";
  const p = getDatePartsInTz(ts, tz);
  return `${p.month}-${p.day} ${p.hour}:${p.minute}`;
}

export function formatClock(ts, tz = "Asia/Shanghai") {
  if (!ts) return "";
  const p = getDatePartsInTz(ts, tz);
  return `${p.hour}:${p.minute}:${p.second}`;
}

export function getDateOffsetStr(daysOffset = 0, tz = "Asia/Shanghai") {
  // 先取工作时区的日历日期，再按天偏移，避免夏令时切换导致跨日偏差。
  const p = getDatePartsInTz(Date.now() / 1000, tz);
  return new Date(Date.UTC(+p.year, +p.month - 1, +p.day + daysOffset)).toISOString().slice(0, 10);
}

export function formatRelativeTime(ts, tz = "Asia/Shanghai") {
  if (!ts) return "暂无消息";
  const diff = Math.max(0, Math.floor(Date.now() / 1000) - Number(ts));
  if (diff < 60) return "刚刚";
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
  return formatShortTime(ts, tz);
}
