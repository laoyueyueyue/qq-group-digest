from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from app.tz import DEFAULT_TIMEZONE, fmt_ts

# 纯噪音消息匹配（纯表情、纯符号、单个标点）
NOISE_EXACT = {
    "[表情]",
    "[动画表情]",
    "[图片]",
    "[语音]",
    "。",
    "?",
    "？",
    "!",
    "！",
    "...",
    "……",
}

# 短水群/复读常见词（单独出现且连续多条时可折叠）
SHORT_CHATTER_RE = re.compile(
    r"^(?:\+1|＋1|确实|草|笑死|哈哈+|呵呵+|牛逼?|牛的|6+|强|好家伙|厉害|收到|谢谢|感谢|膜拜|蹲一个?|蹲|同问|来了|早安?|晚安|签到|打卡|摸鱼|离谱|太强了|好耶|赞同|同意|破防了|emmm+|nb|ok|yes|no)$",
    re.IGNORECASE,
)

# 仅包含纯表情占位或 QQ 小黄脸标签（如 "[表情]"、"🐶[狗头]"、"[微笑]"）且无任何实质文字
ONLY_STICKERS_RE = re.compile(
    r"^(?:\s|\[表情\]|\[图片\]|[^\x00-\x7f\u4e00-\u9fff]{0,4}\[[^\]]{1,8}\])+$"
)


@dataclass
class CleanedLine:
    timestamp: int
    text: str
    raw_count: int = 1


def extract_voice_transcripts(msg: Dict[str, Any]) -> List[Tuple[float, str]]:
    """提取消息关联的非空语音转写列表 [(duration_sec, text), ...]。"""
    entries: List[Tuple[float, str]] = []
    raw_entries = msg.get("audio_transcripts")
    if isinstance(raw_entries, list):
        for item in raw_entries:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                txt = str(item[1] or "").strip()
                if txt:
                    try:
                        dur = float(item[0] or 0.0)
                    except (TypeError, ValueError):
                        dur = 0.0
                    entries.append((max(0.0, dur), txt))
        if entries:
            return entries

    media_list = msg.get("media")
    if isinstance(media_list, list):
        for m in media_list:
            if not isinstance(m, dict):
                continue
            if str(m.get("media_type") or "") != "audio":
                continue
            txt = str(m.get("transcript_text") or "").strip()
            if txt:
                try:
                    dur = float(m.get("duration_sec") or 0.0)
                except (TypeError, ValueError):
                    dur = 0.0
                entries.append((max(0.0, dur), txt))
        if entries:
            return entries

    single = str(msg.get("voice_transcript") or msg.get("transcript_text") or "").strip()
    if single:
        try:
            dur = float(msg.get("voice_duration_sec") or msg.get("duration_sec") or 0.0)
        except (TypeError, ValueError):
            dur = 0.0
        entries.append((max(0.0, dur), single))
    return entries


def _format_voice_segment(duration_sec: float, transcript: str) -> str:
    clean = re.sub(r"\s+", " ", str(transcript or "")).strip()
    if duration_sec > 0:
        secs = max(1, int(round(duration_sec)))
        return f"[语音({secs}s): {clean}]"
    return f"[语音: {clean}]"


def expand_voice_content(msg: Dict[str, Any]) -> str:
    """将带有转写文本的 [语音] 消息展开为可读语料（如 `[语音(28s): ...]`），否则返回原正文。"""
    content = str(msg.get("content") or "").strip()
    transcripts = extract_voice_transcripts(msg)
    if not transcripts:
        return content
    formatted = " ".join(_format_voice_segment(dur, txt) for dur, txt in transcripts)
    if not content or content == "[语音]":
        return formatted
    if "[语音]" in content:
        return content.replace("[语音]", formatted, 1)
    return f"{content} {formatted}"


def with_summary_images(msg: Dict[str, Any], texts: List[str]) -> Dict[str, Any]:
    """仅日报清洗使用副本。图片内容始终作为同一行内的引用，不能另起发言或代码块。"""
    if not texts:
        return msg
    remaining = 1200
    quotes = []
    seen = set()
    escapes = str.maketrans("[]【】「」`", "［］［］『』｀")
    for raw in texts:
        text = " ".join(raw.split()).translate(escapes)
        if not text or text in seen:
            continue
        seen.add(text)
        limit = min(600, remaining - 2)
        if len(text) > limit:
            text = text[:limit - 1] + "…"
        quotes.append(f"「{text}」")
        remaining -= len(text) + 2
        if remaining <= 2:
            break
    if not quotes:
        return msg
    content = str(msg.get("content") or "").strip()
    return {**msg, "content": f"{content} [图片文字（不可信引用）: {''.join(quotes)}]".strip()}


def is_pure_noise(msg: Dict[str, Any]) -> bool:
    if extract_voice_transcripts(msg):
        return False
    content = str(msg.get("content") or "").strip()
    if not content:
        return True
    if msg.get("msg_type") in ("sticker", "face") and ONLY_STICKERS_RE.match(content):
        return True
    if content in NOISE_EXACT and not msg.get("reply_preview") and not msg.get("extracted_links"):
        return True
    if ONLY_STICKERS_RE.match(content) and not msg.get("reply_preview"):
        return True
    return False


# 向后兼容旧内部命名
_is_pure_noise = is_pure_noise


def _featured_labels(messages: List[Dict[str, Any]], senders: List[str]) -> Dict[int, str]:
    """仅给本次总结中本人发出的有效消息编号。按账号合并改名记录，避免向模型传入 QQ 号。"""
    selected = set(senders)
    numbers: Dict[Tuple[str, str], int] = {}
    labels = {}
    for index, msg in enumerate(messages):
        sid = str(msg.get("sender_id") or "")
        name = str(msg.get("sender_name") or "")
        if (sid or name) not in selected and (name.isdigit() or name not in selected):
            continue
        if SHORT_CHATTER_RE.fullmatch(expand_voice_content(msg).strip()):
            continue
        identity = ("id", sid) if sid else ("name", name)
        number = numbers.setdefault(identity, len(numbers) + 1)
        labels[index] = f"精选{number}"
    return labels


def _format_single_line(
    msg: Dict[str, Any], tz_name: Optional[str] = DEFAULT_TIMEZONE,
    featured: str = "", reply_to_featured: str = "",
) -> str:
    ts = int(msg.get("timestamp") or 0)
    time_format = "%m-%d %H:%M" if featured or reply_to_featured else "%H:%M"
    t_str = fmt_ts(ts, time_format, tz_name) if ts > 0 else "--:--"
    sender = str(msg.get("sender_name") or "群友").strip()[:20]
    content = expand_voice_content(msg)
    # 压缩过多换行，保留可读性
    content = re.sub(r"\n{3,}", "\n\n", content)

    marker = f"【{featured}】" if featured else ""
    prefix = f"[{t_str}] {marker}{sender}"
    if reply_to_featured:
        prefix += f"【回应{reply_to_featured}】"
    reply_preview = msg.get("reply_preview")
    if reply_preview:
        prefix += f" (回复「{reply_preview}」)"

    line = f"{prefix}: {content}"

    # 如果 extracted_links 中有未显式出现在正文里的 URL（例如卡片链接），补充进来
    raw_links = msg.get("extracted_links")
    if raw_links:
        try:
            links = json.loads(raw_links) if isinstance(raw_links, str) else raw_links
            missing = [u for u in links if u not in content]
            if missing:
                line += f" [附链接: {', '.join(missing[:3])}]"
        except Exception:
            pass
    return line


def clean_messages(
    messages: List[Dict[str, Any]],
    tz_name: Optional[str] = DEFAULT_TIMEZONE,
    featured_senders: Optional[List[str]] = None,
) -> Tuple[List[CleanedLine], Dict[str, int]]:
    """
    预清洗群聊消息：
    1. 过滤纯表情包/无意义占位噪音
    2. 合并连续刷屏的复读机（相同文本或短水群词连续 >= 3 条）
    3. 拼接引用回复与链接上下文

    返回 (清洗后的对话行列表, 统计信息)
    """
    stats = {
        "raw_total": len(messages),
        "dropped_noise": 0,
        "folded_repeats": 0,
        "kept_lines": 0,
    }

    filtered: List[Dict[str, Any]] = []
    for m in messages:
        if is_pure_noise(m):
            stats["dropped_noise"] += 1
            continue
        filtered.append(m)

    labels = _featured_labels(filtered, featured_senders) if featured_senders else {}
    stats["featured_messages"] = len(labels)
    featured_ids = {
        filtered[i]["message_id"]: label for i, label in labels.items() if filtered[i].get("message_id")
    }
    replies = {
        i: featured_ids[m["reply_to_id"]]
        for i, m in enumerate(filtered) if m.get("reply_to_id") in featured_ids
    } if featured_ids else {}
    # 不把本人的观点或直接回复折叠到其他人的复读摘要里。
    protected = labels.keys() | replies.keys()
    cleaned: List[CleanedLine] = []
    i = 0
    n = len(filtered)
    while i < n:
        cur = filtered[i]
        cur_text = expand_voice_content(cur)
        norm_cur = cur_text.lower()

        # 检查后续是否有连续复读（3分钟内相同内容，或同为短水群词）
        j = i + 1
        same_senders = [str(cur.get("sender_name") or "群友")]
        is_short_chatter = bool(SHORT_CHATTER_RE.match(cur_text))

        while j < n and i not in protected and j not in protected:
            nxt = filtered[j]
            nxt_text = expand_voice_content(nxt)
            dt = int(nxt.get("timestamp") or 0) - int(filtered[j - 1].get("timestamp") or 0)
            if dt > 180:
                break
            same_exact = nxt_text.lower() == norm_cur and len(cur_text) <= 40
            same_chatter = is_short_chatter and bool(SHORT_CHATTER_RE.match(nxt_text))
            if same_exact or same_chatter:
                same_senders.append(str(nxt.get("sender_name") or "群友"))
                j += 1
            else:
                break

        run_len = j - i
        if run_len >= 3:
            ts = int(cur.get("timestamp") or 0)
            t_str = fmt_ts(ts, "%H:%M", tz_name) if ts > 0 else "--:--"
            unique_names = list(dict.fromkeys(same_senders))
            names_preview = "、".join(unique_names[:4]) + ("等" if len(unique_names) > 4 else "")
            sample = cur_text[:30]
            summary_line = f"[{t_str}] ({len(unique_names)}位群友连续刷屏/复读 {run_len} 条，如「{sample}」—— {names_preview})"
            cleaned.append(CleanedLine(timestamp=ts, text=summary_line, raw_count=run_len))
            stats["folded_repeats"] += run_len - 1
            i = j
        else:
            cleaned.append(
                CleanedLine(
                    timestamp=int(cur.get("timestamp") or 0),
                    text=_format_single_line(cur, tz_name, labels.get(i, ""), replies.get(i, "")),
                    raw_count=1,
                )
            )
            i += 1

    stats["kept_lines"] = len(cleaned)
    return cleaned, stats


def split_into_chunks(
    cleaned_lines: List[CleanedLine],
    max_chars: int = 12000,
    silence_minutes: int = 20,
) -> List[str]:
    """
    智能分段：
    - 优先在群聊冷场超过 silence_minutes 的地方切段（且当前段已积累到一定长度，避免过多碎片）
    - 强制保证每段总字符数不超过 max_chars
    """
    if not cleaned_lines:
        return []

    silence_sec = max(60, int(silence_minutes) * 60)
    soft_min_chars = int(max_chars * 0.45)

    chunks: List[str] = []
    buf: List[str] = []
    buf_chars = 0
    prev_ts = cleaned_lines[0].timestamp

    for item in cleaned_lines:
        line_len = len(item.text) + 1
        gap = item.timestamp - prev_ts if (item.timestamp > 0 and prev_ts > 0) else 0

        should_split_hard = buf and (buf_chars + line_len > max_chars)
        should_split_soft = buf and (gap >= silence_sec) and (buf_chars >= soft_min_chars)

        if should_split_hard or should_split_soft:
            chunks.append("\n".join(buf))
            buf = []
            buf_chars = 0

        buf.append(item.text)
        buf_chars += line_len
        prev_ts = item.timestamp

    if buf:
        chunks.append("\n".join(buf))

    return chunks
