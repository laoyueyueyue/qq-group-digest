from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from app.config import ARCHIVES_DIR
from app.tz import DEFAULT_TIMEZONE, fmt_ts, now_in_tz

INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def sanitize_name(name: str) -> str:
    cleaned = INVALID_FILENAME_RE.sub("_", name.strip()).strip(". ")
    return cleaned or "unnamed_group"


def write_archive_markdown(
    group_id: str,
    group_name: str,
    summary_date: str,
    start_ts: int,
    end_ts: int,
    message_count: int,
    cleaned_count: int,
    model: str,
    total_tokens: int,
    content: str,
    range_mode: str = "incremental",
    overwrite_daily: bool = False,
    tz_name: Optional[str] = DEFAULT_TIMEZONE,
    archives_dir: Optional[Path] = None,
) -> Path:
    """
    将总结内容写入标准 Markdown 存档文件（兼容 Obsidian YAML Frontmatter）。
    - 当 overwrite_daily=True（例如“今天全天”模式）时，覆盖更新当天的标准 YYYY-MM-DD.md 文件，避免重复碎片；
    - 其他模式若当天已有同名文件，自动追加时间戳后缀独立保留。
    """
    root_dir = archives_dir if archives_dir is not None else ARCHIVES_DIR
    folder = root_dir / sanitize_name(f"{group_name}_{group_id}")
    folder.mkdir(parents=True, exist_ok=True)

    now = now_in_tz(tz_name)
    base_file = folder / f"{summary_date}.md"
    if overwrite_daily or not base_file.exists():
        target_file = base_file
    else:
        suffix = now.strftime("%H%M%S")
        target_file = folder / f"{summary_date}_{suffix}.md"

    start_str = fmt_ts(start_ts, "%Y-%m-%d %H:%M", tz_name) if start_ts else ""
    end_str = fmt_ts(end_ts, "%Y-%m-%d %H:%M", tz_name) if end_ts else ""
    created_str = now.strftime("%Y-%m-%d %H:%M:%S")

    frontmatter = (
        "---\n"
        f"title: \"{group_name} 群聊总结 ({summary_date})\"\n"
        f"group_id: \"{group_id}\"\n"
        f"group_name: \"{group_name}\"\n"
        f"date: \"{summary_date}\"\n"
        f"range_mode: \"{range_mode}\"\n"
        f"time_range: \"{start_str} ~ {end_str}\"\n"
        f"raw_messages: {message_count}\n"
        f"cleaned_lines: {cleaned_count}\n"
        f"model: \"{model}\"\n"
        f"tokens_used: {total_tokens}\n"
        f"created_at: \"{created_str}\"\n"
        "tags:\n"
        "  - QQ群总结\n"
        f"  - \"{group_name}\"\n"
        "---\n\n"
    )

    header = (
        f"# {group_name} · 群聊总结 ({summary_date})\n\n"
        f"> 时间范围：`{start_str}` ~ `{end_str}` | 原始消息：**{message_count}** 条（清洗后 {cleaned_count} 行）| 模型：`{model}` | 消耗 Token：`{total_tokens}`\n\n"
    )

    target_file.write_text(frontmatter + header + content.strip() + "\n", encoding="utf-8")
    return target_file


def delete_archive_file(archive_path: str) -> bool:
    try:
        p = Path(archive_path)
        if p.exists() and p.is_file():
            p.unlink()
            return True
    except Exception:
        pass
    return False
