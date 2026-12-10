from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

URL_REGEX = re.compile(r"https?://[^\s<>\"'\]）\)]+", re.IGNORECASE)

# 常用 QQ 自带小黄脸 ID -> (名称, 近似 Emoji) 映射表（覆盖日常高频表情）
QQ_FACE_MAP: Dict[str, Tuple[str, str]] = {
    "0": ("惊讶", "😮"),
    "1": ("撇嘴", "😒"),
    "2": ("色", "😍"),
    "3": ("发呆", "😳"),
    "4": ("得意", "😎"),
    "5": ("流泪", "😢"),
    "6": ("害羞", "😊"),
    "7": ("闭嘴", "🤐"),
    "8": ("睡", "😴"),
    "9": ("大哭", "😭"),
    "10": ("尴尬", "😅"),
    "11": ("发怒", "😡"),
    "12": ("调皮", "😜"),
    "13": ("呲牙", "😁"),
    "14": ("微笑", "🙂"),
    "15": ("难过", "☹️"),
    "16": ("酷", "😎"),
    "18": ("抓狂", "😫"),
    "19": ("吐", "🤮"),
    "20": ("偷笑", "🤭"),
    "21": ("可爱", "🥰"),
    "22": ("白眼", "🙄"),
    "23": ("傲慢", "😤"),
    "24": ("饥饿", "🤤"),
    "25": ("困", "😪"),
    "26": ("惊恐", "😱"),
    "27": ("流汗", "😓"),
    "28": ("憨笑", "😄"),
    "29": ("悠闲", "😌"),
    "30": ("奋斗", "💪"),
    "31": ("咒骂", "🤬"),
    "32": ("疑问", "❓"),
    "33": ("嘘", "🤫"),
    "34": ("晕", "😵"),
    "36": ("衰", "😖"),
    "37": ("骷髅", "💀"),
    "38": ("敲打", "🔨"),
    "39": ("再见", "👋"),
    "46": ("猪头", "🐷"),
    "49": ("拥抱", "🤗"),
    "53": ("蛋糕", "🎂"),
    "59": ("便便", "💩"),
    "60": ("咖啡", "☕"),
    "63": ("玫瑰", "🌹"),
    "64": ("凋谢", "🥀"),
    "66": ("爱心", "❤️"),
    "67": ("心碎", "💔"),
    "74": ("太阳", "☀️"),
    "75": ("月亮", "🌙"),
    "76": ("赞", "👍"),
    "77": ("踩", "👎"),
    "78": ("握手", "🤝"),
    "79": ("胜利", "✌️"),
    "85": ("飞吻", "😘"),
    "89": ("西瓜", "🍉"),
    "96": ("冷汗", "😰"),
    "97": ("擦汗", "😅"),
    "98": ("抠鼻", "🤔"),
    "99": ("鼓掌", "👏"),
    "100": ("糗大了", "😳"),
    "101": ("坏笑", "😏"),
    "102": ("左哼哼", "😤"),
    "103": ("右哼哼", "😤"),
    "104": ("哈欠", "🥱"),
    "105": ("鄙视", "😒"),
    "106": ("委屈", "🥺"),
    "107": ("快哭了", "🥹"),
    "108": ("阴险", "😈"),
    "109": ("亲亲", "😚"),
    "110": ("吓", "😨"),
    "111": ("可怜", "🥺"),
    "112": ("菜刀", "🔪"),
    "118": ("抱拳", "🙏"),
    "120": ("拳头", "✊"),
    "124": ("OK", "👌"),
    "144": ("喝彩", "🎉"),
    "147": ("棒棒糖", "🍭"),
    "171": ("茶", "🍵"),
    "172": ("眨眼睛", "😉"),
    "173": ("泪奔", "😭"),
    "174": ("无奈", "😮‍💨"),
    "175": ("卖萌", "🥺"),
    "176": ("小纠结", "😣"),
    "177": ("喷血", "🤯"),
    "178": ("斜眼笑", "😏"),
    "179": ("狗头", "🐶"),
    "181": ("戳一戳", "👉"),
    "182": ("笑哭", "😂"),
    "183": ("我最美", "💅"),
    "212": ("托腮", "🤔"),
    "262": ("脑阔疼", "🤕"),
    "264": ("捂脸", "🤦"),
    "265": ("辣眼睛", "🙈"),
    "266": ("哦哟", "😲"),
    "267": ("头秃", "👨‍🦲"),
    "268": ("问号脸", "🤨"),
    "269": ("暗中观察", "👀"),
    "270": ("emm", "🤔"),
    "271": ("吃瓜", "🍉"),
    "272": ("呵呵哒", "🙃"),
    "273": ("我酸了", "🍋"),
    "277": ("狗头", "🐶"),
    "281": ("无眼笑", "😆"),
    "282": ("敬礼", "🫡"),
    "284": ("面无表情", "😐"),
    "285": ("摸鱼", "🐟"),
    "287": ("哦", "😮"),
    "293": ("摸锦鲤", "🎏"),
    "294": ("期待", "🤩"),
    "297": ("拜谢", "🙇"),
    "298": ("元宝", "💰"),
    "299": ("牛啊", "🐂"),
    "305": ("右亲亲", "😘"),
    "306": ("牛气冲天", "🐮"),
    "307": ("喵喵", "🐱"),
    "311": ("打call", "📣"),
    "312": ("变形", "🫠"),
    "314": ("仔细分析", "🧐"),
    "315": ("加油", "💪"),
    "317": ("菜汪", "🐶"),
    "318": ("崇拜", "🤩"),
    "319": ("比心", "🫶"),
    "320": ("庆祝", "🥳"),
    "324": ("吃糖", "🍬"),
    "325": ("惊吓", "😱"),
    "326": ("生气", "😠"),
    "337": ("花朵脸", "🌸"),
    "338": ("我想开了", "😌"),
    "339": ("舔屏", "😋"),
    "344": ("大怨种", "🤡"),
    "353": ("祈祷", "🙏"),
    "355": ("耶", "✌️"),
    "356": ("666", "🤙"),
}


def format_qq_face(sdata: Dict[str, Any]) -> str:
    """将 OneBot face 段还原为易读的「Emoji[表情名]」标签。"""
    fid = str(sdata.get("id") or "").strip()
    if fid in QQ_FACE_MAP:
        name, emoji = QQ_FACE_MAP[fid]
        return f"{emoji}[{name}]"
    # 兼容 LLBot / NapCat 附带的 raw.faceText 或 text/summary（例如 "/狗头" 或 "[狗头]"）
    for candidate in (
        (sdata.get("raw") or {}).get("faceText") if isinstance(sdata.get("raw"), dict) else None,
        sdata.get("faceText"),
        sdata.get("text"),
        sdata.get("summary"),
    ):
        if candidate:
            ft = str(candidate).strip().lstrip("/").strip("[]")
            if ft:
                return f"[{ft}]"
    return f"[表情#{fid}]" if fid else "[表情]"

# 匹配常见 QQ 导出 TXT 头部:
# 1) 2026-12-10 09:15:30 昵称(123456)  或 2026-12-10 9:15:30 昵称<abc@qq.com>
# 2) 2026/12/10 09:15:30 昵称
QQ_HEADER_FULL_RE = re.compile(
    r"^(\d{4}[-/]\d{1,2}[-/]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?)\s+(.+?)\s*(?:[\(\<（]([^\)\>）]+)[\)\>）])?\s*$"
)
# 匹配简略格式: 昵称 2026-12-10 09:15:30 或 昵称 09:15:30
QQ_HEADER_NAME_FIRST_RE = re.compile(
    r"^(.+?)\s+(?:(\d{4}[-/]\d{1,2}[-/]\d{1,2})\s+)?(\d{1,2}:\d{2}(?::\d{2})?)\s*$"
)
# 匹配聊天复制格式: [09:15] 昵称: 内容 或 昵称: 内容
INLINE_MSG_RE = re.compile(r"^(?:\[(\d{1,2}:\d{2}(?::\d{2})?)\]\s*)?([^:：\n]{1,24})[:：]\s*(.+)$")


def extract_urls(text: str) -> List[str]:
    if not text:
        return []
    seen = set()
    urls = []
    for u in URL_REGEX.findall(text):
        cleaned = u.rstrip(".,;!?，。；！？")
        if cleaned not in seen:
            seen.add(cleaned)
            urls.append(cleaned)
    return urls


def _parse_json_card(raw_json: str) -> Tuple[str, List[str]]:
    """解析 QQ JSON 分享卡片（公众号、B站、GitHub、知乎、小程序、聊天记录卡片等）。"""
    links: List[str] = []
    try:
        data = json.loads(raw_json)
    except Exception:
        return "[分享卡片]", links

    title = ""
    desc = ""
    url = ""
    prompt = str(data.get("prompt") or "").strip()

    meta = data.get("meta")
    if isinstance(meta, dict):
        for _, v in meta.items():
            if not isinstance(v, dict):
                continue
            title = title or str(v.get("title") or v.get("tag") or "").strip()
            desc = desc or str(v.get("desc") or "").strip()
            for key in ("jumpUrl", "qqdocurl", "url", "preview"):
                val = v.get(key)
                if isinstance(val, str) and val.startswith(("http://", "https://")):
                    if key != "preview" or not url:
                        url = val
                    links.append(val)

    # 去重 URL，优先非图片链接
    unique_links = []
    for u in links:
        if u not in unique_links:
            unique_links.append(u)

    parts = []
    label = title or prompt or "分享卡片"
    parts.append(f"[分享卡片: {label}")
    if desc and desc != label:
        parts.append(f" | {desc[:120]}")
    if url:
        parts.append(f" | {url}")
    parts.append("]")
    return "".join(parts), unique_links


def _parse_cq_string(raw: str) -> List[Dict[str, Any]]:
    """把 CQ 码字符串转成 OneBot segment 列表（兼容字符串模式）。"""
    segments: List[Dict[str, Any]] = []
    pos = 0
    for m in re.finditer(r"\[CQ:([a-zA-Z0-9_-]+)(?:,([^\]]+))?\]", raw):
        if m.start() > pos:
            segments.append({"type": "text", "data": {"text": raw[pos : m.start()]}})
        cq_type = m.group(1)
        params_str = m.group(2) or ""
        data: Dict[str, str] = {}
        for kv in params_str.split(","):
            if "=" in kv:
                k, v = kv.split("=", 1)
                data[k.strip()] = (
                    v.replace("&amp;", "&")
                    .replace("&#91;", "[")
                    .replace("&#93;", "]")
                    .replace("&#44;", ",")
                )
        segments.append({"type": cq_type, "data": data})
        pos = m.end()
    if pos < len(raw):
        segments.append({"type": "text", "data": {"text": raw[pos:]}})
    return segments


def parse_onebot_group_event(
    event: Dict[str, Any],
    lookup_message: Optional[Callable[[str, str], Optional[Dict[str, Any]]]] = None,
) -> Optional[Dict[str, Any]]:
    """
    将 OneBot v11 群消息/群文件事件解析为标准入库字典。
    返回 None 表示该事件无需入库。
    """
    post_type = event.get("post_type")
    group_id = str(event.get("group_id") or "").strip()
    if not group_id:
        return None

    # 1) 群文件上传事件
    if post_type == "notice" and event.get("notice_type") == "group_upload":
        file_info = event.get("file") or {}
        fname = str(file_info.get("name") or "未命名文件")
        fsize = int(file_info.get("size") or 0)
        size_mb = f"{fsize / (1024 * 1024):.2f}MB" if fsize >= 1024 * 1024 else f"{max(1, fsize // 1024)}KB"
        uid = str(event.get("user_id") or "")
        ts = int(event.get("time") or time.time())
        msg_id = f"file_{ts}_{uid}_{hashlib.md5(fname.encode('utf-8')).hexdigest()[:8]}"
        return {
            "group_id": group_id,
            "message_id": msg_id,
            "sender_id": uid,
            "sender_name": str(event.get("sender_name") or uid or "群友"),
            "content": f"[上传群文件: {fname} ({size_mb})]",
            "msg_type": "file",
            "reply_to_id": None,
            "reply_preview": None,
            "extracted_links": None,
            "timestamp": ts,
            "source": "onebot",
        }

    # 2) 普通群消息事件（含自己发出的 message_sent 事件）
    if post_type not in ("message", "message_sent") or event.get("message_type") != "group":
        return None

    sender = event.get("sender") or {}
    sender_id = str(event.get("user_id") or sender.get("user_id") or "")
    sender_name = str(sender.get("card") or sender.get("nickname") or sender_id or "群友").strip()
    ts = int(event.get("time") or time.time())
    message_id = str(event.get("message_id") or f"msg_{ts}_{sender_id}")

    raw_message = event.get("message")
    if isinstance(raw_message, str):
        segments = _parse_cq_string(raw_message)
    elif isinstance(raw_message, list):
        segments = raw_message
    else:
        fallback = str(event.get("raw_message") or "").strip()
        segments = _parse_cq_string(fallback) if fallback else []

    parts: List[str] = []
    links: List[str] = []
    reply_to_id: Optional[str] = None
    reply_preview: Optional[str] = None
    msg_types = set()

    for seg in segments:
        stype = seg.get("type", "")
        sdata = seg.get("data") or {}

        if stype == "text":
            txt = str(sdata.get("text") or "")
            if txt:
                parts.append(txt)
                links.extend(extract_urls(txt))
                msg_types.add("text")
        elif stype == "at":
            target = str(sdata.get("name") or sdata.get("qq") or "")
            if target == "all":
                parts.append("@全体成员 ")
            elif target:
                parts.append(f"@{target} ")
        elif stype == "reply":
            reply_to_id = str(sdata.get("id") or "") or None
            if reply_to_id and lookup_message:
                ref = lookup_message(group_id, reply_to_id)
                if ref:
                    snippet = str(ref.get("content") or "").replace("\n", " ")[:80]
                    reply_preview = f"{ref.get('sender_name', '群友')}: {snippet}"
        elif stype == "json":
            card_txt, card_links = _parse_json_card(str(sdata.get("data") or ""))
            parts.append(card_txt)
            links.extend(card_links)
            msg_types.add("card")
        elif stype == "xml":
            parts.append("[XML分享卡片]")
            links.extend(extract_urls(str(sdata.get("data") or "")))
            msg_types.add("card")
        elif stype == "forward":
            fid = str(sdata.get("id") or "")
            parts.append(f"[合并转发聊天记录 id={fid}]" if fid else "[合并转发聊天记录]")
            msg_types.add("forward")
        elif stype == "file":
            fname = str(sdata.get("name") or sdata.get("file") or "文件")
            parts.append(f"[群文件: {fname}]")
            msg_types.add("file")
        elif stype == "image":
            summary = str(sdata.get("summary") or "").strip()
            # 区分普通截图和表情包：如果是动画表情，标记为表情便于后续过滤
            sub_type = str(sdata.get("subType") or sdata.get("sub_type") or "")
            if sub_type == "1" or (summary and "表情" in summary):
                parts.append("[表情]")
                msg_types.add("sticker")
            else:
                parts.append(f"[图片{summary}]" if summary else "[图片]")
                msg_types.add("image")
        elif stype == "face":
            parts.append(format_qq_face(sdata))
            msg_types.add("face")
        elif stype in ("mface", "bface", "marketface"):
            summary = str(sdata.get("summary") or "").strip().strip("[]")
            parts.append(f"[{summary}]" if summary else "[表情]")
            msg_types.add("sticker")
        elif stype == "record":
            parts.append("[语音]")
            msg_types.add("audio")
        elif stype == "video":
            parts.append("[视频]")
            msg_types.add("video")
        elif stype == "share":
            title = str(sdata.get("title") or "链接")
            url = str(sdata.get("url") or "")
            parts.append(f"[分享链接: {title} | {url}]")
            if url:
                links.append(url)
            msg_types.add("card")

    content = "".join(parts).strip()
    if not content:
        return None

    # 决定主类型
    if "card" in msg_types:
        main_type = "card"
    elif "file" in msg_types:
        main_type = "file"
    elif "forward" in msg_types:
        main_type = "forward"
    elif "text" in msg_types:
        main_type = "text"
    elif msg_types:
        main_type = next(iter(msg_types))
    else:
        main_type = "text"

    unique_links = list(dict.fromkeys(links))
    return {
        "group_id": group_id,
        "message_id": message_id,
        "sender_id": sender_id,
        "sender_name": sender_name,
        "content": content,
        "msg_type": main_type,
        "reply_to_id": reply_to_id,
        "reply_preview": reply_preview,
        "extracted_links": json.dumps(unique_links, ensure_ascii=False) if unique_links else None,
        "timestamp": ts,
        "source": "onebot",
    }


def parse_forward_nodes_to_text(nodes: List[Dict[str, Any]], max_chars: int = 2500) -> str:
    """把 OneBot get_forward_msg 返回的合并转发节点展开成可读摘要文本。"""
    lines: List[str] = []
    total = 0
    for node in nodes:
        ndata = node.get("data") or node
        nickname = str(ndata.get("name") or ndata.get("nickname") or "群友")
        content = ndata.get("content")
        if isinstance(content, list):
            seg_txts = []
            for s in content:
                if s.get("type") == "text":
                    seg_txts.append(str((s.get("data") or {}).get("text") or ""))
                elif s.get("type") == "image":
                    seg_txts.append("[图片]")
            body = "".join(seg_txts).strip()
        else:
            body = str(content or "").strip()
        if not body:
            continue
        line = f"  - {nickname}: {body}"
        if total + len(line) > max_chars:
            lines.append("  - ...(合并转发后续内容已截断)")
            break
        lines.append(line)
        total += len(line)
    return "\n".join(lines)


def _parse_dt(date_str: Optional[str], time_str: str, fallback_day: datetime) -> int:
    t_parts = time_str.split(":")
    hour = int(t_parts[0])
    minute = int(t_parts[1])
    second = int(t_parts[2]) if len(t_parts) >= 3 else 0
    if date_str:
        norm = date_str.replace("/", "-")
        y, m, d = [int(x) for x in norm.split("-")]
        return int(datetime(y, m, d, hour, minute, second).timestamp())
    return int(datetime(fallback_day.year, fallback_day.month, fallback_day.day, hour, minute, second).timestamp())


def parse_imported_text(
    raw_text: str,
    group_id: str,
    default_date: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """
    解析手动粘贴或从 QQ 导出的聊天记录文本（支持多种格式）：
    1. QQ 官方导出 TXT：`2026-12-10 09:15:30 昵称(123456)` + 换行正文
    2. 简略头格式：`昵称 09:15:30` + 换行正文
    3. 行内格式：`[09:15] 昵称: 内容` 或 `昵称: 内容`
    4. 无格式纯文本：按非空行导入
    """
    if default_date:
        try:
            base_day = datetime.strptime(default_date, "%Y-%m-%d")
        except Exception:
            base_day = datetime.now()
    else:
        base_day = datetime.now()

    lines = raw_text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    records: List[Dict[str, Any]] = []

    current_header: Optional[Dict[str, Any]] = None
    body_buf: List[str] = []

    def flush_current() -> None:
        nonlocal current_header, body_buf
        if not current_header:
            return
        content = "\n".join(body_buf).strip()
        if content:
            links = extract_urls(content)
            sig = f"{group_id}|{current_header['ts']}|{current_header['sender']}|{content}"
            mid = "imp_" + hashlib.sha1(sig.encode("utf-8")).hexdigest()[:16]
            records.append(
                {
                    "group_id": str(group_id),
                    "message_id": mid,
                    "sender_id": current_header.get("sender_id", ""),
                    "sender_name": current_header["sender"],
                    "content": content,
                    "msg_type": "text",
                    "reply_to_id": None,
                    "reply_preview": None,
                    "extracted_links": json.dumps(links, ensure_ascii=False) if links else None,
                    "timestamp": current_header["ts"],
                    "source": "import",
                }
            )
        current_header = None
        body_buf = []

    # 先判断是否为标准 QQ 导出多行格式（存在 >= 1 个标准时间头）
    has_qq_headers = any(
        QQ_HEADER_FULL_RE.match(ln.strip()) or QQ_HEADER_NAME_FIRST_RE.match(ln.strip())
        for ln in lines[:80]
        if ln.strip()
    )

    if has_qq_headers:
        for line in lines:
            stripped = line.strip()
            # 跳过 QQ 导出文件自带的分隔线和元信息头
            if stripped.startswith("===") or stripped.startswith("消息分组:") or stripped.startswith("消息对象:"):
                continue

            m_full = QQ_HEADER_FULL_RE.match(stripped)
            if m_full:
                flush_current()
                dt_part, sender, sid = m_full.group(1), m_full.group(2).strip(), (m_full.group(3) or "").strip()
                d_str, t_str = dt_part.split(None, 1)
                try:
                    ts = _parse_dt(d_str, t_str, base_day)
                except Exception:
                    ts = int(base_day.timestamp())
                current_header = {"ts": ts, "sender": sender or "群友", "sender_id": sid}
                continue

            m_name = QQ_HEADER_NAME_FIRST_RE.match(stripped)
            if m_name and len(m_name.group(1).strip()) <= 32:
                flush_current()
                sender = m_name.group(1).strip()
                d_str = m_name.group(2)
                t_str = m_name.group(3)
                try:
                    ts = _parse_dt(d_str, t_str, base_day)
                except Exception:
                    ts = int(base_day.timestamp())
                current_header = {"ts": ts, "sender": sender or "群友", "sender_id": ""}
                continue

            if current_header is not None:
                body_buf.append(line)
        flush_current()
        if records:
            return records

    # 回退：尝试行内格式 `[HH:MM] 昵称: 内容` 或纯文本逐行导入
    base_ts = int(datetime(base_day.year, base_day.month, base_day.day, 9, 0, 0).timestamp())
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped:
            continue
        m_inline = INLINE_MSG_RE.match(stripped)
        if m_inline and not stripped.startswith(("http://", "https://")):
            t_str, sender, content = m_inline.group(1), m_inline.group(2).strip(), m_inline.group(3).strip()
            if t_str:
                try:
                    ts = _parse_dt(None, t_str, base_day)
                except Exception:
                    ts = base_ts + idx * 10
            else:
                ts = base_ts + idx * 10
        else:
            sender = "群友"
            content = stripped
            ts = base_ts + idx * 10

        links = extract_urls(content)
        sig = f"{group_id}|{ts}|{idx}|{sender}|{content}"
        mid = "imp_" + hashlib.sha1(sig.encode("utf-8")).hexdigest()[:16]
        records.append(
            {
                "group_id": str(group_id),
                "message_id": mid,
                "sender_id": "",
                "sender_name": sender,
                "content": content,
                "msg_type": "text",
                "reply_to_id": None,
                "reply_preview": None,
                "extracted_links": json.dumps(links, ensure_ascii=False) if links else None,
                "timestamp": ts,
                "source": "import",
            }
        )
    return records
