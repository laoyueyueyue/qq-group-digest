from __future__ import annotations

import hashlib
import json
import re

from app.config import ConfigManager
from app.database import Database
from app.tz import fmt_ts


KIND_LABELS = {
    "message": "聊天消息",
    "summary": "日报",
    "citation": "原话摘录",
    "qa": "问答",
    "synthesis": "知识整合",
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
        with self.db.conn_mgr.write():
            row = self.repo.source(kind, source_id)
            if row is None:
                return None
            fields = metadata(**details)
            fields.update(kind=kind, message_row=None, summary_id=None, session_id=None, synthesis_id=None)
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
                else:
                    group = self.cfg_mgr.config.get_group(row["group_id"])
                    name = group.name if group else row["group_id"]
                    content = row["content"]
                    fields.update(message_row=source_id, source_label=f"{name} · {row['sender_name']}",
                                  source_ts=row["timestamp"])
            if not content.strip():
                raise ValueError("不能收藏空内容")
            fields["content"] = content
            fields["title"] = fields["title"] or fields["source_label"][:100]
            fields["group_ids_json"] = json.dumps(group_ids, ensure_ascii=False)
            fields["fingerprint"] = revision(f"{kind}:{source_id}:{content}")
            return self.repo.add(fields)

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
