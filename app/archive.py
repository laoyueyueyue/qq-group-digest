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


_SYNTHESIS_MODE_LABELS = {
    "period": "周期综述",
    "topic": "专题整合",
}

_SOURCE_KIND_LABELS = {
    "summary": "日报",
    "favorite": "知识收藏",
    "qa": "历史问答",
}


def render_synthesis_markdown(
    *,
    synthesis_id: int,
    mode: str,
    title: str,
    topic_query: str = "",
    period_label: str = "",
    start_date: str = "",
    end_date: str = "",
    group_names: Optional[list[str]] = None,
    model: str = "",
    total_tokens: int = 0,
    content: str = "",
    sources: Optional[list[dict]] = None,
    created_at: int = 0,
    tz_name: Optional[str] = DEFAULT_TIMEZONE,
    **_metadata,
) -> str:
    now = dt_from_ts(created_at, tz_name) if created_at else now_in_tz(tz_name)
    created_str = now.strftime("%Y-%m-%d %H:%M:%S")
    mode_label = _SYNTHESIS_MODE_LABELS.get(mode, mode or "知识整合")
    groups = [str(g) for g in (group_names or []) if str(g).strip()]
    src_list = list(sources or [])
    period_text = period_label or (f"{start_date} ~ {end_date}" if start_date and end_date else "")

    tag_lines = ["  - QQ群知识整合", f"  - {_yaml_quote(mode_label)}"]
    for g in groups[:10]:
        tag_lines.append(f"  - {_yaml_quote(g)}")

    frontmatter = (
        "---\n"
        f"synthesis_id: {int(synthesis_id)}\n"
        f"title: {_yaml_quote(title)}\n"
        f"mode: {_yaml_quote(mode)}\n"
        f"mode_label: {_yaml_quote(mode_label)}\n"
        f"topic: {_yaml_quote(topic_query)}\n"
        f"period: {_yaml_quote(period_text)}\n"
        f"groups: {json.dumps(groups, ensure_ascii=False)}\n"
        f"source_count: {len(src_list)}\n"
        f"model: {_yaml_quote(model)}\n"
        f"tokens_used: {int(total_tokens)}\n"
        f"created_at: {_yaml_quote(created_str)}\n"
        "tags:\n"
        + "\n".join(tag_lines)
        + "\n---\n\n"
    )

    meta_parts = [f"类型：**{mode_label}**"]
    if period_text:
        meta_parts.append(f"周期：`{period_text}`")
    if topic_query:
        meta_parts.append(f"专题：`{topic_query}`")
    if groups:
        meta_parts.append(f"群聊：{'、'.join(groups)}")
    meta_parts.append(f"来源素材：**{len(src_list)}** 份")
    meta_parts.append(f"模型：`{model}`")
    meta_parts.append(f"消耗 Token：`{int(total_tokens)}`")

    header = f"# {title}\n\n> {' | '.join(meta_parts)}\n\n"
    body = content.strip()

    sources_block = ""
    if src_list:
        src_lines = ["\n\n---\n\n## 引用来源清单\n"]
        for s in src_list:
            ref = s.get("ref_key", "")
            kind_lbl = _SOURCE_KIND_LABELS.get(s.get("source_kind", ""), s.get("source_kind", ""))
            gname = s.get("source_group_name") or ""
            sdate = s.get("source_date") or ""
            stitle = (s.get("source_title") or "").replace("\n", " ").strip()
            detail = " · ".join(part for part in (kind_lbl, gname, sdate, stitle) if part)
            src_lines.append(f"- `[{ref}]` {detail}")
        sources_block = "\n".join(src_lines)

    return frontmatter + header + body + sources_block + "\n"


def matches_synthesis_archive(path: Path, row: dict) -> bool:
    """校验整合归档文件的标识与主体正文是否与数据库一致。"""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return False
    front, separator, rest = text.partition("\n---\n\n")
    if not separator or not front.startswith("---\n"):
        return False
    lines = front.splitlines()
    if f"synthesis_id: {int(row['id'])}" not in lines:
        return False
    if f"mode: {_yaml_quote(row['mode'])}" not in lines:
        return False
    parts = rest.split("\n\n", 2)
    if len(parts) < 3:
        return False
    body_section = parts[2].split("\n\n---\n\n## 引用来源清单\n", 1)[0]
    return body_section.strip() == row["content"].replace("\r\n", "\n").strip()


def write_synthesis_markdown(
    *,
    synthesis_id: int,
    mode: str,
    title: str,
    topic_query: str = "",
    period_label: str = "",
    start_date: str = "",
    end_date: str = "",
    group_names: Optional[list[str]] = None,
    model: str = "",
    total_tokens: int = 0,
    content: str = "",
    sources: Optional[list[dict]] = None,
    created_at: Optional[int] = None,
    tz_name: Optional[str] = DEFAULT_TIMEZONE,
    archives_dir: Optional[Path] = None,
    replace_owned: Optional[Path] = None,
) -> Path:
    """将知识整合笔记写入 archives/知识整合/<YYYY-MM>/ 目录（Obsidian 兼容）。"""
    root = archives_dir or ARCHIVES_DIR
    now = dt_from_ts(created_at, tz_name) if created_at is not None else now_in_tz(tz_name)
    data = render_synthesis_markdown(
        synthesis_id=synthesis_id,
        mode=mode,
        title=title,
        topic_query=topic_query,
        period_label=period_label,
        start_date=start_date,
        end_date=end_date,
        group_names=group_names,
        model=model,
        total_tokens=total_tokens,
        content=content,
        sources=sources,
        created_at=int(now.timestamp()),
        tz_name=tz_name,
    ).encode("utf-8")
    if replace_owned and is_archive_path(replace_owned, root):
        atomic_replace(replace_owned, data)
        return replace_owned

    folder = root / "知识整合" / f"{now:%Y-%m}"
    if not folder.resolve().is_relative_to(root.resolve()):
        raise ValueError("归档目录超出项目范围")
    folder.mkdir(parents=True, exist_ok=True)
    safe_title = sanitize_name(title)[:48]
    stem = f"{now:%Y-%m-%d}_{safe_title}_s{int(synthesis_id)}"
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


_CONFIDENCE_LABELS = {
    "fact": "🟢 自述事实",
    "inferred": "🟡 线索推断",
    "unknown": "⚪ 暂无依据",
}


def render_profile_markdown(
    *,
    profile_id: int,
    group_id: str,
    group_name: str,
    sender_id: str,
    display_name: str,
    version: int = 1,
    one_liner: str = "",
    tags: Optional[list[str]] = None,
    user_tags: Optional[list[str]] = None,
    aliases: Optional[list[dict]] = None,
    card: Optional[dict] = None,
    biography_md: str = "",
    evidences: Optional[list[dict]] = None,
    change_log: Optional[list[dict]] = None,
    behavior_stats: Optional[dict] = None,
    user_note: str = "",
    model: str = "",
    total_tokens: int = 0,
    updated_at: int = 0,
    tz_name: Optional[str] = DEFAULT_TIMEZONE,
    **_metadata,
) -> str:
    from app.prompts.profile import PROFILE_DIMENSIONS

    now = dt_from_ts(updated_at, tz_name) if updated_at else now_in_tz(tz_name)
    updated_str = now.strftime("%Y-%m-%d %H:%M:%S")
    ai_tags = [str(t).strip() for t in (tags or []) if str(t).strip()]
    custom_tags = [str(t).strip() for t in (user_tags or []) if str(t).strip()]
    all_tags = list(dict.fromkeys(["QQ群友画像", group_name, *ai_tags, *custom_tags]))
    tag_lines = [f"  - {_yaml_quote(t)}" for t in all_tags if t]

    frontmatter = (
        "---\n"
        f"profile_id: {int(profile_id)}\n"
        f"group_id: {_yaml_quote(group_id)}\n"
        f"group_name: {_yaml_quote(group_name)}\n"
        f"sender_id: {_yaml_quote(sender_id)}\n"
        f"display_name: {_yaml_quote(display_name)}\n"
        f"version: {int(version or 1)}\n"
        f"model: {_yaml_quote(model)}\n"
        f"tokens_used: {int(total_tokens or 0)}\n"
        f"updated_at: {_yaml_quote(updated_str)}\n"
        "tags:\n"
        + "\n".join(tag_lines)
        + "\n---\n\n"
    )

    sections: list[str] = [
        f"# {display_name} · 群友画像\n",
        (
            f"> 群聊：**{group_name}** (`{group_id}`) | 标识：`{sender_id}` | "
            f"版本：`v{int(version or 1)}` | 模型：`{model or '-'}` | "
            f"更新时间：`{updated_str}`"
        ),
    ]

    if one_liner or ai_tags or custom_tags:
        summary_lines = ["## 一句话速写"]
        if one_liner:
            summary_lines.append(f"\n{one_liner.strip()}")
        if ai_tags:
            summary_lines.append("\n- **AI 特征标签**：" + "、".join(f"`{t}`" for t in ai_tags))
        if custom_tags:
            summary_lines.append("- **自定义标签**：" + "、".join(f"`{t}`" for t in custom_tags))
        sections.append("\n".join(summary_lines))

    # 客观行为统计
    bstats = behavior_stats if isinstance(behavior_stats, dict) else {}
    alias_list = [a for a in (aliases or []) if isinstance(a, dict) and a.get("name")]
    if bstats or alias_list:
        beh_lines = ["## 客观行为统计（0 Token）"]
        if bstats:
            beh_lines.append(
                f"- 累计发言：**{bstats.get('total_msgs', 0)}** 条（有效发言 **{bstats.get('effective_msgs', 0)}** 条，"
                f"平均 **{bstats.get('avg_chars', 0)}** 字/条，活跃 **{bstats.get('active_days', 0)}** 天）"
            )
            if bstats.get("peak_period"):
                beh_lines.append(f"- 活跃高峰：{bstats['peak_period']}")
        if alias_list:
            alias_str = " → ".join(f"{a['name']}({a.get('count', 0)}条)" for a in alias_list[:12])
            beh_lines.append(f"- 曾用名 / 群名片：{alias_str}")
        top_inter = bstats.get("top_interactions") or []
        if top_inter:
            inter_str = "、".join(
                f"{x.get('sender_name') or x.get('sender_id')}({x.get('total_count', 0)}次)"
                for x in top_inter[:5]
            )
            beh_lines.append(f"- 高频互动对象：{inter_str}")
        sections.append("\n".join(beh_lines))

    # 结构化档案卡片
    card_data = card if isinstance(card, dict) else {}
    card_lines = ["## 结构化档案卡片"]
    for dim_key, dim_label, fields in PROFILE_DIMENSIONS:
        dim_obj = card_data.get(dim_key) if isinstance(card_data.get(dim_key), dict) else {}
        card_lines.append(f"\n### {dim_label}\n")
        card_lines.append("| 字段 | 内容 | 置信度 | 依据 / 出处 |")
        card_lines.append("| --- | --- | --- | --- |")
        for f_key, f_label in fields:
            entry = dim_obj.get(f_key) if isinstance(dim_obj.get(f_key), dict) else {}
            conf = str(entry.get("confidence") or "unknown").lower()
            conf_lbl = _CONFIDENCE_LABELS.get(conf, _CONFIDENCE_LABELS["unknown"])
            val = str(entry.get("value") or "").replace("|", "\\|").replace("\n", " ").strip()
            ev_parts = [str(entry.get("evidence") or "").strip(), str(entry.get("basis") or "").strip()]
            ev_txt = "；".join(p for p in ev_parts if p).replace("|", "\\|").replace("\n", " ")
            card_lines.append(f"| {f_label} | {val or '—'} | {conf_lbl} | {ev_txt or '—'} |")
    sections.append("\n".join(card_lines))

    # 深度人物志正文（固定锚点方便一致性校验）
    bio_clean = (biography_md or "").replace("\r\n", "\n").strip()
    sections.append(f"## 深度人物志\n\n{bio_clean}")

    # 证据链
    ev_list = [e for e in (evidences or []) if isinstance(e, dict) and e.get("quote")]
    if ev_list:
        ev_lines = ["## 证据链原话"]
        for e in ev_list:
            dt_str = " ".join(p for p in (str(e.get("date") or ""), str(e.get("time") or "")) if p)
            conf_lbl = _CONFIDENCE_LABELS.get(str(e.get("confidence") or "fact").lower(), "🟢 自述事实")
            dim = str(e.get("dimension") or "").strip()
            note = str(e.get("note") or "").strip()
            meta = " · ".join(p for p in (dt_str, dim, conf_lbl) if p)
            line = f"- **{meta}**：> 「{str(e.get('quote')).strip()}」"
            if note:
                line += f"（{note}）"
            ev_lines.append(line)
        sections.append("\n".join(ev_lines))

    # 信息变更记录
    chg_list = [c for c in (change_log or []) if isinstance(c, dict)]
    if chg_list:
        chg_lines = ["## 信息变更与矛盾轨迹"]
        for c in chg_list:
            dt_str = str(c.get("date") or "").strip()
            dim = str(c.get("dimension") or "").strip()
            prev = str(c.get("previous") or "").strip()
            curr = str(c.get("current") or "").strip()
            ev = str(c.get("evidence") or "").strip()
            line = f"- **{dt_str} · {dim}**：{prev} → {curr}"
            if ev:
                line += f"（依据：{ev}）"
            chg_lines.append(line)
        sections.append("\n".join(chg_lines))

    # 手动备注
    if (user_note or "").strip():
        sections.append(f"## 我的手动备注\n\n{user_note.strip()}")

    return frontmatter + "\n\n".join(sections) + "\n"


def matches_profile_archive(path: Path, row: dict) -> bool:
    """校验群友画像 Markdown 归档文件的身份标识、版本与核心人物志内容是否与数据库一致。"""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError):
        return False
    front, separator, rest = text.partition("\n---\n\n")
    if not separator or not front.startswith("---\n"):
        return False
    lines = front.splitlines()
    if f"profile_id: {int(row['id'])}" not in lines:
        return False
    if f"group_id: {_yaml_quote(row['group_id'])}" not in lines:
        return False
    if f"sender_id: {_yaml_quote(row['sender_id'])}" not in lines:
        return False
    if f"version: {int(row.get('version') or 1)}" not in lines:
        return False
    marker = "## 深度人物志\n\n"
    if marker not in rest:
        return False
    after_bio = rest.split(marker, 1)[1]
    for stop in ("\n\n## 证据链原话", "\n\n## 信息变更与矛盾轨迹", "\n\n## 我的手动备注"):
        if stop in after_bio:
            after_bio = after_bio.split(stop, 1)[0]
    expected_bio = str(row.get("biography_md") or "").replace("\r\n", "\n").strip()
    return after_bio.strip() == expected_bio


def write_profile_markdown(
    *,
    profile_id: int,
    group_id: str,
    group_name: str,
    sender_id: str,
    display_name: str,
    version: int = 1,
    one_liner: str = "",
    tags: Optional[list[str]] = None,
    user_tags: Optional[list[str]] = None,
    aliases: Optional[list[dict]] = None,
    card: Optional[dict] = None,
    biography_md: str = "",
    evidences: Optional[list[dict]] = None,
    change_log: Optional[list[dict]] = None,
    behavior_stats: Optional[dict] = None,
    user_note: str = "",
    model: str = "",
    total_tokens: int = 0,
    updated_at: Optional[int] = None,
    tz_name: Optional[str] = DEFAULT_TIMEZONE,
    archives_dir: Optional[Path] = None,
    replace_owned: Optional[Path] = None,
) -> Path:
    """将群友画像归档至 archives/群友画像/<群名_群号>/ 目录（Obsidian 兼容）。"""
    root = archives_dir or ARCHIVES_DIR
    now = dt_from_ts(updated_at, tz_name) if updated_at is not None else now_in_tz(tz_name)
    data = render_profile_markdown(
        profile_id=profile_id,
        group_id=group_id,
        group_name=group_name,
        sender_id=sender_id,
        display_name=display_name,
        version=version,
        one_liner=one_liner,
        tags=tags,
        user_tags=user_tags,
        aliases=aliases,
        card=card,
        biography_md=biography_md,
        evidences=evidences,
        change_log=change_log,
        behavior_stats=behavior_stats,
        user_note=user_note,
        model=model,
        total_tokens=total_tokens,
        updated_at=int(now.timestamp()),
        tz_name=tz_name,
    ).encode("utf-8")

    if replace_owned and is_archive_path(replace_owned, root) and replace_owned.parent.exists():
        atomic_replace(replace_owned, data)
        return replace_owned

    folder = root / "群友画像" / sanitize_name(f"{group_name}_{group_id}")
    if not folder.resolve().is_relative_to(root.resolve()):
        raise ValueError("归档目录超出项目范围")
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{sanitize_name(display_name)[:36]}_{sanitize_name(sender_id)[:24]}_p{int(profile_id)}"
    return _new_profile_file(folder, stem, data)


def _new_profile_file(folder: Path, stem: str, data: bytes) -> Path:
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


def render_cross_profile_markdown(row: dict, tz_name=DEFAULT_TIMEZONE) -> str:
    text = render_profile_markdown(
        profile_id=row["id"], group_id="cross", group_name="、".join(row["source_group_names"]),
        tz_name=tz_name, **row,
    ).replace("\nprofile_id:", "\ncross_profile_id:", 1).replace(" · 群友画像\n", " · 跨群总档案\n", 1)
    lines = ["## 各群表现与身份差异"]
    for diff in row["group_differences"]:
        lines.append(f"- **{diff['group_name']}**（{diff['group_id']}） {diff['summary']}")
    lines.append("\n## 跨群发言统计（建档时快照）")
    for group in row["behavior_summary"].get("groups", []):
        lines.append(f"- {group['group_name']} · {group['total_msgs']} 条")
    return text + "\n" + "\n".join(lines) + "\n"


def matches_cross_profile_archive(path: Path, row: dict, tz_name=DEFAULT_TIMEZONE) -> bool:
    try:
        return path.read_text(encoding="utf-8-sig") == render_cross_profile_markdown(row, tz_name).replace("\r\n", "\n")
    except (OSError, UnicodeError):
        return False


def write_cross_profile_markdown(row: dict, archives_dir: Path, tz_name=DEFAULT_TIMEZONE,
                                 replace_owned: Optional[Path] = None) -> Path:
    folder = archives_dir / "群友画像" / "跨群总档案"
    if not folder.resolve().is_relative_to(archives_dir.resolve()):
        raise ValueError("归档目录超出项目范围")
    folder.mkdir(parents=True, exist_ok=True)
    data = render_cross_profile_markdown(row, tz_name).encode("utf-8")
    if replace_owned and is_archive_path(replace_owned, folder) and replace_owned.is_file():
        atomic_replace(replace_owned, data)
        return replace_owned
    stem = f"{sanitize_name(row['display_name'])[:36]}_{sanitize_name(row['sender_id'])[:24]}_c{row['id']}"
    return _new_profile_file(folder, stem, data)
