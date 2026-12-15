from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from typing import Optional

from app.config import ARCHIVES_DIR
from app.tz import DEFAULT_TIMEZONE, dt_from_ts, fmt_ts, now_in_tz

INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _yaml_quote(value: str) -> str:
    """安全转义 YAML 双引号字符串，防止群名或模型名含引号/反斜杠破坏 Obsidian Frontmatter。"""
    return json.dumps(str(value or ""), ensure_ascii=False)


def sanitize_name(name: str) -> str:
    cleaned = INVALID_FILENAME_RE.sub("_", name.strip()).strip(". ")
    return cleaned or "unnamed_group"


def render_markdown(
    group_id, group_name, summary_date, start_ts, end_ts, message_count, cleaned_count,
    model, total_tokens, content, range_mode, created_at, tz_name=DEFAULT_TIMEZONE, **_metadata,
) -> str:
    now = dt_from_ts(created_at, tz_name)
    start_str = fmt_ts(start_ts, "%Y-%m-%d %H:%M", tz_name) if start_ts else ""
    end_str = fmt_ts(end_ts, "%Y-%m-%d %H:%M", tz_name) if end_ts else ""
    created_str = now.strftime("%Y-%m-%d %H:%M:%S")

    frontmatter = (
        "---\n"
        f"title: {_yaml_quote(f'{group_name} 群聊总结 ({summary_date})')}\n"
        f"group_id: {_yaml_quote(group_id)}\n"
        f"group_name: {_yaml_quote(group_name)}\n"
        f"date: {_yaml_quote(summary_date)}\n"
        f"range_mode: {_yaml_quote(range_mode)}\n"
        f"time_range: {_yaml_quote(f'{start_str} ~ {end_str}')}\n"
        f"raw_messages: {message_count}\n"
        f"cleaned_lines: {cleaned_count}\n"
        f"model: {_yaml_quote(model)}\n"
        f"tokens_used: {total_tokens}\n"
        f"created_at: {_yaml_quote(created_str)}\n"
        "tags:\n"
        "  - QQ群总结\n"
        f"  - {_yaml_quote(group_name)}\n"
        "---\n\n"
    )

    header = (
        f"# {group_name} · 群聊总结 ({summary_date})\n\n"
        f"> 时间范围：`{start_str}` ~ `{end_str}` | 原始消息：**{message_count}** 条（清洗后 {cleaned_count} 行）| 模型：`{model}` | 消耗 Token：`{total_tokens}`\n\n"
    )

    return frontmatter + header + content.strip() + "\n"


def is_archive_path(path: Path, root: Path) -> bool:
    return (
        path.suffix.lower() == ".md"
        and not path.is_symlink()
        and path.resolve().is_relative_to(root.resolve())
    )


def matches_archive(path: Path, row: dict) -> bool:
    """检查归属与正文，兼容旧版换行符及创建时间和时区差异。"""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return False
    front, separator, rest = text.partition("\n---\n\n")
    if not separator or not front.startswith("---\n"):
        return False
    for key, field in (("group_id", "group_id"), ("date", "summary_date"), ("range_mode", "range_mode")):
        if f"{key}: {_yaml_quote(row[field])}" not in front.splitlines():
            return False
    parts = rest.split("\n\n", 2)
    return len(parts) == 3 and parts[2].strip() == row["content"].replace("\r\n", "\n").strip()


def atomic_replace(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        temp.write_bytes(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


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
    *,
    created_at: Optional[int] = None,
    replace_owned: Optional[Path] = None,
) -> Path:
    """日期主文件留给全天总结。只有上层核实独占的旧文件才可原位更新。"""
    root = archives_dir or ARCHIVES_DIR
    now = dt_from_ts(created_at, tz_name) if created_at is not None else now_in_tz(tz_name)
    data = render_markdown(
        group_id, group_name, summary_date, start_ts, end_ts, message_count, cleaned_count,
        model, total_tokens, content, range_mode, int(now.timestamp()), tz_name,
    ).encode("utf-8")
    if overwrite_daily and replace_owned and is_archive_path(replace_owned, root):
        atomic_replace(replace_owned, data)
        return replace_owned

    folder = root / sanitize_name(f"{group_name}_{group_id}")
    if not folder.resolve().is_relative_to(root.resolve()):
        raise ValueError("归档目录超出项目范围")
    folder.mkdir(parents=True, exist_ok=True)
    day = sanitize_name(summary_date)
    kind = {"incremental": "增量", "custom": "自定义"}.get(range_mode, sanitize_name(range_mode))
    stem = day if overwrite_daily else f"{day}_{now:%H%M%S}_{kind}"
    seq = 0
    while True:
        path = folder / (f"{stem}_{seq}.md" if seq else f"{stem}.md")
        try:
            file = path.open("xb")
        except FileExistsError:
            seq += 1
            continue
        try:
            with file:
                file.write(data)
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return path


def delete_archive_file(archive_path: str) -> bool:
    try:
        p = Path(archive_path)
        if p.exists() and p.is_file():
            p.unlink()
            return True
    except Exception:
        pass
    return False
