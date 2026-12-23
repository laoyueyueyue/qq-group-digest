"""离线归档检查、无覆盖修复和本地 SQLite 快照。不会启动应用、联网或调用模型。"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
from collections import Counter
from contextlib import ExitStack, closing
from pathlib import Path

from app.archive import (
    is_archive_path,
    matches_archive,
    matches_profile_archive,
    matches_cross_profile_archive,
    write_cross_profile_markdown,
    matches_synthesis_archive,
    write_archive_markdown,
    write_profile_markdown,
    write_synthesis_markdown,
)
from app.config import AppConfig, BASE_DIR
from app.paths import AppPaths
from app.storage.media_repo import is_safe_rel_path, resolve_media_path
from app.storage.profile_repo import decode_cross_profile
from app.storage.migrations import LATEST_SCHEMA_VERSION, get_schema_version, run_migrations


def _open(path: Path, *, writable: bool = False) -> sqlite3.Connection:
    mode = "rw" if writable else "ro"
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode={mode}", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _validate(conn: sqlite3.Connection) -> None:
    if not 3 <= get_schema_version(conn) <= LATEST_SCHEMA_VERSION:
        raise ValueError("请使用兼容当前数据库版本的维护工具")
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise ValueError("SQLite 完整性检查失败")
    if conn.execute("PRAGMA foreign_key_check").fetchone():
        raise ValueError("数据库存在无效关联")


def _config(paths: AppPaths) -> AppConfig:
    return AppConfig.model_validate_json(paths.config_path.read_bytes())


def _scan(conn, paths, timezone, *, repair=False, rebuild=False):
    """恢复时忽略源数据库中所有绝对路径。修复仅新增文件和重定向记录。"""
    issues = {}
    with ExitStack() as rollback:
        managed_tx = not conn.in_transaction
        if managed_tx and repair:
            conn.execute("BEGIN IMMEDIATE")
        try:
            counts = Counter() if rebuild else Counter(
                Path(r[0]) for r in conn.execute("SELECT archive_path FROM summaries")
            )
            ids = [r[0] for r in conn.execute("SELECT id FROM summaries ORDER BY id")]
            for sid in ids:
                row = dict(conn.execute("SELECT * FROM summaries WHERE id=?", (sid,)).fetchone())
                path = Path(row["archive_path"])
                if rebuild:
                    reason = "重新生成"
                elif not is_archive_path(path, paths.archives_dir):
                    reason = "路径不在归档目录"
                elif counts[path] > 1:
                    reason = "共用路径"
                elif not path.is_file():
                    reason = "文件缺失"
                elif not matches_archive(path, row):
                    reason = "文件内容与数据库不同"
                else:
                    continue
                issues[sid] = reason
                if not repair:
                    continue
                keys = ("group_id", "group_name", "summary_date", "start_ts", "end_ts",
                        "message_count", "cleaned_count", "model", "total_tokens", "content",
                        "range_mode", "created_at")
                new_path = write_archive_markdown(
                    **{key: row[key] for key in keys}, archives_dir=paths.archives_dir,
                    tz_name=timezone, overwrite_daily=row["range_mode"] == "today",
                )
                rollback.callback(new_path.unlink, missing_ok=True)
                conn.execute("UPDATE summaries SET archive_path=? WHERE id=?", (str(new_path), sid))
            has_syntheses = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='syntheses'"
            ).fetchone()
            if has_syntheses:
                syn_counts = Counter() if rebuild else Counter(
                    Path(r[0]) for r in conn.execute("SELECT archive_path FROM syntheses") if r[0]
                )
                syn_ids = [r[0] for r in conn.execute("SELECT id FROM syntheses ORDER BY id")]
                for sid in syn_ids:
                    row = dict(conn.execute("SELECT * FROM syntheses WHERE id=?", (sid,)).fetchone())
                    path = Path(row["archive_path"]) if row.get("archive_path") else Path()
                    if rebuild:
                        reason = "重新生成"
                    elif not row.get("archive_path") or not is_archive_path(path, paths.archives_dir):
                        reason = "路径不在归档目录"
                    elif syn_counts[path] > 1:
                        reason = "共用路径"
                    elif not path.is_file():
                        reason = "文件缺失"
                    elif not matches_synthesis_archive(path, row):
                        reason = "文件内容与数据库不同"
                    else:
                        continue
                    issues[f"S{sid}"] = reason
                    if not repair:
                        continue
                    src_rows = [
                        dict(r) for r in conn.execute(
                            "SELECT * FROM synthesis_sources WHERE synthesis_id=? ORDER BY id ASC",
                            (sid,),
                        ).fetchall()
                    ]
                    group_names = json.loads(row.get("group_names_json") or "[]")
                    new_path = write_synthesis_markdown(
                        synthesis_id=sid,
                        mode=row["mode"],
                        title=row["title"],
                        topic_query=row.get("topic_query", ""),
                        period_label=row.get("period_label", ""),
                        start_date=row.get("start_date", ""),
                        end_date=row.get("end_date", ""),
                        group_names=group_names,
                        model=row.get("model", ""),
                        total_tokens=row.get("total_tokens", 0),
                        content=row.get("content", ""),
                        sources=src_rows,
                        created_at=row.get("created_at"),
                        tz_name=timezone,
                        archives_dir=paths.archives_dir,
                    )
                    rollback.callback(new_path.unlink, missing_ok=True)
                    conn.execute("UPDATE syntheses SET archive_path=? WHERE id=?", (str(new_path), sid))
            has_profiles = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='member_profiles'"
            ).fetchone()
            if has_profiles:
                prof_counts = Counter() if rebuild else Counter(
                    Path(r[0]) for r in conn.execute("SELECT archive_path FROM member_profiles") if r[0]
                )
                prof_ids = [r[0] for r in conn.execute("SELECT id FROM member_profiles ORDER BY id")]
                for pid in prof_ids:
                    row = dict(conn.execute("SELECT * FROM member_profiles WHERE id=?", (pid,)).fetchone())
                    path = Path(row["archive_path"]) if row.get("archive_path") else Path()
                    if rebuild:
                        reason = "重新生成"
                    elif not row.get("archive_path") or not is_archive_path(path, paths.archives_dir):
                        reason = "路径不在归档目录"
                    elif prof_counts[path] > 1:
                        reason = "共用路径"
                    elif not path.is_file():
                        reason = "文件缺失"
                    elif not matches_profile_archive(path, row):
                        reason = "文件内容与数据库不同"
                    else:
                        continue
                    issues[f"P{pid}"] = reason
                    if not repair:
                        continue
                    new_path = write_profile_markdown(
                        profile_id=pid,
                        group_id=row["group_id"],
                        group_name=row.get("group_name") or row["group_id"],
                        sender_id=row["sender_id"],
                        display_name=row.get("display_name") or row["sender_id"],
                        version=int(row.get("version") or 1),
                        one_liner=row.get("one_liner") or "",
                        tags=json.loads(row.get("tags_json") or "[]"),
                        user_tags=json.loads(row.get("user_tags_json") or "[]"),
                        aliases=json.loads(row.get("aliases_json") or "[]"),
                        card=json.loads(row.get("card_json") or "{}"),
                        biography_md=row.get("biography_md") or "",
                        evidences=json.loads(row.get("evidences_json") or "[]"),
                        change_log=json.loads(row.get("change_log_json") or "[]"),
                        behavior_stats=json.loads(row.get("behavior_stats_json") or "{}"),
                        user_note=row.get("user_note") or "",
                        model=row.get("model") or "",
                        total_tokens=int(row.get("total_tokens") or 0),
                        updated_at=int(row.get("updated_at") or 0),
                        tz_name=timezone,
                        archives_dir=paths.archives_dir,
                    )
                    rollback.callback(new_path.unlink, missing_ok=True)
                    conn.execute("UPDATE member_profiles SET archive_path=? WHERE id=?", (str(new_path), pid))
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cross_group_profiles'").fetchone():
                root = paths.archives_dir / "群友画像" / "跨群总档案"
                counts = Counter(Path(r[0]) for r in conn.execute("SELECT archive_path FROM cross_group_profiles") if r[0])
                for raw in conn.execute("SELECT * FROM cross_group_profiles ORDER BY id").fetchall():
                    row = decode_cross_profile(raw)
                    cid, path = row["id"], Path(row["archive_path"])
                    if rebuild:
                        reason = "重新生成"
                    elif not is_archive_path(path, root) or not is_archive_path(path, paths.archives_dir):
                        reason = "归档路径异常"
                    elif counts[path] > 1:
                        reason = "共用路径"
                    elif not path.is_file():
                        reason = "文件缺失"
                    elif not matches_cross_profile_archive(path, row, timezone):
                        reason = "文件内容与数据库不同"
                    else:
                        continue
                    issues[f"C{cid}"] = reason
                    if repair:
                        new_path = write_cross_profile_markdown(row, paths.archives_dir, timezone)
                        rollback.callback(new_path.unlink, missing_ok=True)
                        conn.execute("UPDATE cross_group_profiles SET archive_path=? WHERE id=?", (str(new_path), cid))
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='message_media'").fetchone():
                media_rows = conn.execute(
                    "SELECT id, sha256, rel_path FROM message_media WHERE status='ready' ORDER BY id"
                ).fetchall()
                for mrow in media_rows:
                    mid = int(mrow["id"])
                    rel_path = str(mrow["rel_path"] or "").strip()
                    expected_sha = str(mrow["sha256"] or "").strip()
                    if not is_safe_rel_path(rel_path):
                        issues[f"M{mid}"] = "媒体路径非法"
                        continue
                    resolved = resolve_media_path(paths.media_dir, rel_path)
                    if resolved is None:
                        issues[f"M{mid}"] = "媒体路径越界"
                        continue
                    if not resolved.is_file():
                        issues[f"M{mid}"] = "媒体文件缺失"
                        continue
                    if expected_sha and _digest(resolved) != expected_sha:
                        issues[f"M{mid}"] = "媒体文件哈希校验不匹配"
            if managed_tx and conn.in_transaction:
                conn.commit()
        except BaseException:
            if managed_tx and conn.in_transaction:
                conn.rollback()
            raise
        rollback.pop_all()
    return issues


def check_archives(root: Path, repair: bool = False) -> dict[int, str]:
    paths = AppPaths.from_root(root)
    with closing(_open(paths.db_path, writable=repair)) as db:
        _validate(db)
        return _scan(db, paths, _config(paths).timezone, repair=repair)


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def backup(root: Path, target: Path) -> None:
    """只保存数据库和重建知识库需要的配置。快照不复制网关及 OneBot 凭证。"""
    paths = AppPaths.from_root(root)
    cfg = _config(paths)
    if target.resolve().is_relative_to(paths.base_dir):
        raise ValueError("请将私密快照保存到项目目录之外")
    with closing(_open(paths.db_path)) as src:
        target.mkdir(parents=True, exist_ok=False)
        db_file = target / "snapshot.sqlite"
        with closing(sqlite3.connect(db_file)) as dest:
            src.backup(dest)
            dest.execute("PRAGMA journal_mode=DELETE")
            _validate(dest)
    settings = cfg.model_dump(include={"whitelist_groups", "timezone", "summary_prompt", "map_prompt"})
    settings["schedule"] = {"retention_days": cfg.schedule.retention_days}
    config_file = target / "groups.json"
    config_file.write_text(json.dumps(settings, ensure_ascii=False), encoding="utf-8")
    manifest = {f.name: _digest(f) for f in (db_file, config_file)}
    if paths.media_dir.exists():
        media_dst_root = target / "media"
        for src_file in sorted(paths.media_dir.rglob("*")):
            if not src_file.is_file() or src_file.is_symlink() or src_file.suffix == ".tmp":
                continue
            rel = src_file.relative_to(paths.media_dir).as_posix()
            if not is_safe_rel_path(rel):
                continue
            dst_file = resolve_media_path(media_dst_root, rel)
            if dst_file is None:
                continue
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)
            manifest[f"media/{rel}"] = _digest(dst_file)
    (target / "sha256.json").write_text(json.dumps(manifest), encoding="utf-8")


def restore(snapshot: Path, target: Path) -> None:
    """只还原到不存在的目录。恢复后默认只读，禁用自动总结。"""
    manifest = json.loads((snapshot / "sha256.json").read_text(encoding="utf-8"))
    for name in ("snapshot.sqlite", "groups.json"):
        if _digest(snapshot / name) != manifest.get(name):
            raise ValueError(f"快照校验失败 {name}")
    media_entries: list[tuple[str, Path, str]] = []
    for key, expected_digest in manifest.items():
        if not key.startswith("media/"):
            continue
        rel = key[len("media/"):]
        if not is_safe_rel_path(rel):
            raise ValueError(f"快照包含非法媒体路径 {key}")
        src_media = resolve_media_path(snapshot / "media", rel)
        if src_media is None or not src_media.is_file():
            raise ValueError(f"快照媒体文件缺失 {key}")
        if _digest(src_media) != expected_digest:
            raise ValueError(f"快照校验失败 {key}")
        media_entries.append((rel, src_media, expected_digest))
    cfg = AppConfig.model_validate_json((snapshot / "groups.json").read_bytes())
    cfg.schedule.auto_profile_enabled = False
    for group in cfg.whitelist_groups:
        group.auto_profile = False
    paths = AppPaths.from_root(target)
    target.mkdir(parents=True, exist_ok=False)
    paths.data_dir.mkdir()
    paths.archives_dir.mkdir()
    paths.media_dir.mkdir(parents=True, exist_ok=True)
    paths.config_path.write_text(cfg.model_dump_json(indent=2), encoding="utf-8")
    for rel, src_media, _ in media_entries:
        dst_media = resolve_media_path(paths.media_dir, rel)
        if dst_media is None:
            raise ValueError(f"目标媒体路径非法 {rel}")
        dst_media.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_media, dst_media)
    with closing(_open(snapshot / "snapshot.sqlite")) as src, closing(sqlite3.connect(paths.db_path)) as db:
        src.backup(db)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        _validate(db)
        with db:
            run_migrations(db, cfg.timezone)
        _scan(db, paths, cfg.timezone, repair=True, rebuild=True)
        _validate(db)
        if _scan(db, paths, cfg.timezone):
            raise ValueError("恢复后归档校验失败")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=BASE_DIR, help="项目根目录")
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("check", help="只读检查数据库和归档")
    commands.add_parser("repair", help="从数据库另建异常归档，保留原文件")
    commands.add_parser("backup", help="生成含未筛选原文的私密快照").add_argument("target", type=Path)
    restore_cmd = commands.add_parser("restore", help="恢复到新目录")
    restore_cmd.add_argument("snapshot", type=Path)
    restore_cmd.add_argument("target", type=Path)
    args = parser.parse_args()
    if args.action == "backup":
        backup(args.root, args.target)
        print("快照已生成并通过数据库检查")
    elif args.action == "restore":
        restore(args.snapshot, args.target)
        print("已恢复并验证数据库与归档")
    else:
        repair = args.action == "repair"
        issues = check_archives(args.root, repair=repair)
        for sid, reason in issues.items():
            print(f"#{sid} {reason}")
        print(f"{'已重建' if repair else '发现异常'} {len(issues)} 份归档")
        if issues and not repair:
            raise SystemExit(1)


if __name__ == "__main__":
    main()
