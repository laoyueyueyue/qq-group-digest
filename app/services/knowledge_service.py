from __future__ import annotations

import hashlib
import json
import re

from app.cleaner import expand_voice_content
from app.config import ConfigManager
from app.database import Database
from app.tz import fmt_ts


KIND_LABELS = {
    "message": "聊天消息",
    "summary": "日报",
    "citation": "原话摘录",
    "qa": "问答",
    "synthesis": "知识整合",
    "media": "图片",
}


def revision(content):
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def metadata(title, category, tags, note):
    normalized = list(dict.fromkeys(t.strip() for t in tags if t.strip()))
    return dict(title=title.strip(), category=category.strip(), note=note.strip(),
                tags_json=json.dumps(normalized, ensure_ascii=False))


class KnowledgeService:
    def __init__(self, cfg_mgr: ConfigManager, db: Database):
        self.cfg_mgr = cfg_mgr
        self.db = db
        self.repo = db.knowledge

    def save(self, *, kind, source_id, excerpt="", summary_revision="", **details):
        with self.db.conn_mgr.write() as conn:
            row = self.repo.source(kind, source_id)
            if row is None:
                return None
            fields = metadata(**details)
            fields.update(kind=kind, message_row=None, summary_id=None, session_id=None, synthesis_id=None)
            media_ids = []
            if kind == "qa":
                group_ids = json.loads(row["group_ids_json"])
                content = row["content"]
                if row["role"] == "assistant" and row["question"]:
                    content = f"提问\n\n{row['question']}\n\n回答\n\n{content}"
                fields.update(session_id=row["session_id"], summary_id=row["summary_id"],
                              source_label=row["title"] or "历史问答", source_ts=row["created_at"])
            elif kind == "synthesis":
                if summary_revision and summary_revision != revision(row["content"]):
                    raise ValueError("知识整合已更新，请重新打开后选择片段")
                group_ids = json.loads(row.get("group_ids_json") or "[]")
                content = excerpt.strip() or row["content"]
                mode_lbl = "专题整合" if row.get("mode") == "topic" else "周期综述"
                fields.update(
                    synthesis_id=source_id,
                    source_ts=row["updated_at"] or row["created_at"],
                    source_label=f"{mode_lbl} · {row['title']}",
                )
            elif kind == "media":
                if row.get("status") != "ready":
                    raise ValueError("该媒体尚未就绪或已失效，无法收藏")
                gid = str(row["group_id"])
                group_ids = [gid]
                group = self.cfg_mgr.config.get_group(gid)
                group_name = group.name if group else gid
                is_audio = str(row.get("media_type") or "") == "audio"
                fallback_label = "[聊天语音]" if is_audio else "[聊天图片]"
                tx_text = str(row.get("transcript_text") or "").strip() if is_audio else ""
                parent_msg = conn.execute(
                    "SELECT id, sender_name, content, timestamp FROM messages WHERE group_id=? AND message_id=? LIMIT 1",
                    (gid, str(row["message_id"])),
                ).fetchone()
                if parent_msg:
                    fields.update(
                        message_row=int(parent_msg["id"]),
                        source_label=f"{group_name} · {parent_msg['sender_name']}",
                        source_ts=int(parent_msg["timestamp"]),
                    )
                    parent_body = str(parent_msg["content"] or "").strip()
                    if is_audio and tx_text:
                        parent_body = expand_voice_content({
                            "content": parent_body or "[语音]",
                            "voice_transcript": tx_text,
                            "voice_duration_sec": float(row.get("duration_sec") or 0.0),
                        })
                    content = excerpt.strip() or parent_body or fallback_label
                else:
                    fields.update(
                        source_label=f"{group_name} · {'聊天语音' if is_audio else '聊天图片'}",
                        source_ts=int(row["created_at"]),
                    )
                    content = excerpt.strip() or tx_text or str(row.get("original_name") or "").strip() or fallback_label
                media_ids = [int(row["id"])]
            else:
                group_ids = [row["group_id"]]
                if kind == "summary":
                    if summary_revision and summary_revision != revision(row["content"]):
                        raise ValueError("日报已更新，请重新打开后选择片段")
                    content = excerpt.strip() or row["content"]
                    fields.update(summary_id=source_id, source_ts=row["created_at"],
                                  source_label=f"{row['group_name']} · {row['summary_date']}")
                elif kind == "citation":
                    content = row["excerpt"]
                    fields.update(summary_id=row["summary_id"], message_row=row["message_row"],
                                  source_label=f"{row['group_name']} · {row['sender_name']}",
                                  source_ts=row["sent_at"])
                    if row.get("message_row"):
                        msg_ref = conn.execute(
                            "SELECT group_id, message_id FROM messages WHERE id=? LIMIT 1",
                            (int(row["message_row"]),),
                        ).fetchone()
                        if msg_ref:
                            media_ids = [
                                int(r["id"])
                                for r in conn.execute(
                                    "SELECT id FROM message_media WHERE group_id=? AND message_id=? AND status IN ('ready', 'pending')",
                                    (str(msg_ref["group_id"]), str(msg_ref["message_id"])),
                                ).fetchall()
                            ]
                else:
                    group = self.cfg_mgr.config.get_group(row["group_id"])
                    name = group.name if group else row["group_id"]
                    msg_media_rows = conn.execute(
                        "SELECT id, media_type, duration_sec, transcript_text FROM message_media WHERE group_id=? AND message_id=? AND status IN ('ready', 'pending') ORDER BY media_index ASC, id ASC",
                        (str(row["group_id"]), str(row["message_id"])),
                    ).fetchall()
                    media_ids = [int(r["id"]) for r in msg_media_rows]
                    msg_dict = dict(row)
                    msg_dict["media"] = [dict(r) for r in msg_media_rows]
                    content = expand_voice_content(msg_dict)
                    fields.update(message_row=source_id, source_label=f"{name} · {row['sender_name']}",
                                  source_ts=row["timestamp"])
            if not content.strip():
                raise ValueError("不能收藏空内容")
            fields["content"] = content
            fields["title"] = fields["title"] or fields["source_label"][:100]
            fields["group_ids_json"] = json.dumps(group_ids, ensure_ascii=False)
            fields["fingerprint"] = revision(f"{kind}:{source_id}:{content}")
            return self.repo.add(fields, media_ids=media_ids)

    def export(self, items):
        """用 YAML 和 Markdown 引用保留用户的文本，避免将原始聊天当作 HTML。"""
        tz = self.cfg_mgr.config.timezone
        tags = list(dict.fromkeys(t for item in items for t in item["tags"]))
        lines = ["---", 'title: "知识收藏"', "tags: " + json.dumps(tags, ensure_ascii=False), "---", ""]

        def plain(s):
            text = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            return re.sub(r"!(?=\[)", "&#33;", text)

        for item in items:
            date = fmt_ts(item["source_ts"], "%Y-%m-%d %H:%M:%S", tz)
            lines.extend([
                "## " + plain(item["title"].replace("\n", " ")), "",
                f"- 来源 · {KIND_LABELS[item['kind']]} · {plain(item['source_label'])} · {date}",
                "- 分类 · " + plain(item["category"] or "未分类"),
                "- 标签 · " + plain("、".join(item["tags"]) or "无"), "",
            ])
            lines.extend("> " + plain(line) for line in item["content"].splitlines())
            if item["note"]:
                lines.extend(["", "**备注**", "", plain(item["note"])])
            lines.extend(["", "---", ""])
        return "\n".join(lines)
