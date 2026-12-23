from __future__ import annotations

import io
import time
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any, Dict, List, Tuple

from app.archive import sanitize_name
from app.config import ConfigManager
from app.database import Database
from app.paths import AppPaths
from app.tz import fmt_ts, now_in_tz

if TYPE_CHECKING:
    from app.scheduler import DigestScheduler


def _dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for f in path.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except Exception:
                pass
    return total


class BackupService:
    """网盘备份周期状态计算、一键打包 ZIP 导出与提醒重置服务。"""

    def __init__(
        self,
        cfg_mgr: ConfigManager,
        db: Database,
        scheduler: DigestScheduler,
        paths: AppPaths,
    ):
        self.cfg_mgr = cfg_mgr
        self.db = db
        self.scheduler = scheduler
        self.paths = paths

    def init_backup_anchor_if_needed(self) -> None:
        """在应用启动时初始化首次备份计时起点，确保 GET 接口纯只读无写盘副作用。"""
        cfg = self.cfg_mgr.config
        if int(cfg.schedule.last_backup_ts or 0) <= 0:
            earliest = self.db.get_earliest_message_ts()
            anchor = earliest if earliest > 0 else int(time.time())
            self.cfg_mgr.update_partial({"schedule": {"last_backup_ts": anchor}})

    def get_status(self) -> Dict[str, Any]:
        sched = self.cfg_mgr.config.schedule
        now = int(time.time())
        interval_days = max(1, int(sched.backup_reminder_days))

        anchor = int(sched.last_backup_ts or 0)
        if anchor <= 0:
            earliest = self.db.get_earliest_message_ts()
            anchor = earliest if earliest > 0 else now

        elapsed_sec = max(0, now - anchor)
        days_since = round(elapsed_sec / 86400.0, 1)
        days_remaining = max(0, int((anchor + interval_days * 86400 - now + 86399) // 86400))
        snoozed = now < int(sched.backup_snooze_until_ts or 0)
        due = bool(sched.backup_reminder_enabled and not snoozed and elapsed_sec >= interval_days * 86400)

        archives_bytes = _dir_size_bytes(self.paths.archives_dir)
        db_bytes = self.paths.db_path.stat().st_size if self.paths.db_path.exists() else 0
        avatars_bytes = _dir_size_bytes(self.paths.avatars_dir)
        media_bytes = _dir_size_bytes(self.paths.media_dir)
        total_bytes = archives_bytes + db_bytes + avatars_bytes + media_bytes

        return {
            "enabled": sched.backup_reminder_enabled,
            "reminder_days": interval_days,
            "last_backup_ts": anchor,
            "days_since": days_since,
            "days_remaining": days_remaining,
            "due": due,
            "snoozed": snoozed,
            "archive_count": self.db.count_summaries(),
            "raw_message_count": self.db.get_total_message_count(),
            "storage_mb": round(total_bytes / (1024 * 1024), 2),
            "archives_mb": round(archives_bytes / (1024 * 1024), 2),
            "db_mb": round(db_bytes / (1024 * 1024), 2),
            "media_mb": round(media_bytes / (1024 * 1024), 2),
        }

    def build_backup_zip(self, include_raw: bool = True, include_profiles: bool = False) -> Tuple[bytes, str, str]:
        """同步构建备份 ZIP 字节流（调用方应通过 asyncio.to_thread 执行，避免阻塞事件循环）。默认不含敏感群友画像。"""
        buf = io.BytesIO()
        cfg = self.cfg_mgr.config
        today_str = now_in_tz(cfg.timezone).strftime("%Y-%m-%d")

        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if self.paths.archives_dir.exists():
                for md_file in self.paths.archives_dir.rglob("*.md"):
                    rel = md_file.relative_to(self.paths.archives_dir)
                    if not include_profiles and rel.parts and rel.parts[0] == "群友画像":
                        continue
                    zf.write(md_file, arcname=str(Path("archives") / rel))

            if include_raw:
                all_msgs = self.db.get_all_messages_for_export()
                by_group: Dict[str, List[Dict[str, Any]]] = {}
                for m in all_msgs:
                    by_group.setdefault(str(m["group_id"]), []).append(m)

                for gid, msgs in by_group.items():
                    grp = cfg.get_group(gid)
                    gname = grp.name if grp else f"群{gid}"
                    allowed = grp.normalized_allowed_senders() if grp else []
                    export_msgs = (
                        self.db.get_messages(gid, 0, int(time.time()) + 86400, allowed_senders=allowed)
                        if allowed or (grp and grp.blocked_senders)
                        else msgs
                    )
                    wl_note = (
                        f"# 成员白名单过滤已启用（仅导出 {len(allowed)} 位成员，保留被引用回复摘要）"
                        if allowed
                        else ""
                    )
                    lines = [
                        f"# {gname} ({gid}) 原始聊天记录导出 - {today_str}",
                        f"# 共 {len(export_msgs)} 条消息",
                    ]
                    if wl_note:
                        lines.append(wl_note)
                    lines.append("")
                    for m in export_msgs:
                        t_str = fmt_ts(int(m["timestamp"]), "%Y-%m-%d %H:%M:%S", cfg.timezone)
                        sname = m.get("sender_name") or "群友"
                        sid = m.get("sender_id") or ""
                        lines.append(f"{t_str} {sname}({sid})")
                        if m.get("reply_preview"):
                            lines.append(f"[回复 {m['reply_preview']}]")
                        lines.append(str(m.get("content") or ""))
                        lines.append("")
                    safe_fname = sanitize_name(f"{gname}_{gid}") + ".txt"
                    zf.writestr(f"raw_messages/{safe_fname}", "\n".join(lines).encode("utf-8"))

        return buf.getvalue(), f"QQ群聊备份_{today_str}.zip", f"qq_digest_backup_{today_str}.zip"

    def mark_done(self, cleanup_after: bool = False) -> Dict[str, Any]:
        self.cfg_mgr.update_partial(
            {"schedule": {"last_backup_ts": int(time.time()), "backup_snooze_until_ts": 0}}
        )
        deleted = self.scheduler.run_cleanup() if cleanup_after else 0
        return {"ok": True, "deleted_messages": deleted, "backup": self.get_status()}

    def snooze(self, seconds: int = 86400) -> Dict[str, Any]:
        self.cfg_mgr.update_partial(
            {"schedule": {"backup_snooze_until_ts": int(time.time()) + int(seconds)}}
        )
        return {"ok": True, "backup": self.get_status()}
