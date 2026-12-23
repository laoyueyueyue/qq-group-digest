from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.parsers.qq_faces import format_qq_face

URL_REGEX = re.compile(r"https?://[^\s<>\"'\]）\)]+", re.IGNORECASE)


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

    unique_links = list(dict.fromkeys(links))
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


def _extract_event_segments(event: Dict[str, Any]) -> List[Dict[str, Any]]:
    raw_message = event.get("message")
    if isinstance(raw_message, str):
        return _parse_cq_string(raw_message)
    if isinstance(raw_message, list):
        return raw_message
    fallback = str(event.get("raw_message") or "").strip()
    return _parse_cq_string(fallback) if fallback else []


def _is_sticker_image_segment(sdata: Dict[str, Any]) -> bool:
    """识别 OneBot image 段中伪装的表情包/贴纸，Phase 1 自动跳过不落盘。"""
    sub_raw = sdata.get("subType") if sdata.get("subType") is not None else sdata.get("sub_type")
    sub_type = str(sub_raw if sub_raw is not None else "").strip()
    summary = str(sdata.get("summary") or "").strip()
    if sub_type == "1":
        return True
    if summary and "表情" in summary:
        return True
    if sdata.get("emoji_id") or sdata.get("emoji_package_id"):
        return True
    return False


def normalize_onebot_group_event(raw_msg: Dict[str, Any], group_id: str) -> Dict[str, Any]:
    """将 get_group_msg_history / get_msg 返回的消息对象规范化为标准群消息事件字典。"""
    event_like = dict(raw_msg or {})
    if not str(event_like.get("post_type") or "").strip():
        event_like["post_type"] = "message"
    if not str(event_like.get("message_type") or "").strip():
        event_like["message_type"] = "group"
    if not str(event_like.get("group_id") or "").strip() and str(group_id or "").strip():
        event_like["group_id"] = str(group_id).strip()
    return event_like


def extract_onebot_media_candidates(
    event: Dict[str, Any],
    *,
    include_images: bool = True,
    include_audio: bool = True,
    allow_raw_message: bool = False,
) -> List[Dict[str, Any]]:
    """从 OneBot v11 群消息事件中按顺序提取图片与语音候选列表，保证单条消息内 media_index 唯一不冲突。"""
    if not allow_raw_message:
        post_type = event.get("post_type")
        if post_type not in ("message", "message_sent") or event.get("message_type") != "group":
            return []

    segments = _extract_event_segments(event)
    candidates: List[Dict[str, Any]] = []
    media_index = 0
    for seg in segments:
        if not isinstance(seg, dict):
            continue
        stype = seg.get("type", "")
        sdata = seg.get("data") or {}
        if not isinstance(sdata, dict):
            continue

        if stype == "image":
            if _is_sticker_image_segment(sdata):
                continue
            source_url = str(sdata.get("url") or "").strip()
            file_key = str(sdata.get("file") or "").strip()
            local_path = str(sdata.get("path") or "").strip()
            original_name = str(sdata.get("filename") or sdata.get("file") or local_path or "").strip()
            try:
                file_size_hint = int(sdata.get("file_size") or 0)
            except (TypeError, ValueError):
                file_size_hint = 0
            if not source_url and not file_key and not local_path:
                continue
            if include_images:
                candidates.append(
                    {
                        "media_index": media_index,
                        "media_type": "image",
                        "source_url": source_url,
                        "file_key": file_key,
                        "local_path": local_path,
                        "original_name": original_name[:255],
                        "file_size_hint": max(0, file_size_hint),
                    }
                )
            media_index += 1
        elif stype == "record":
            source_url = str(sdata.get("url") or "").strip()
            file_key = str(sdata.get("file") or "").strip()
            local_path = str(sdata.get("path") or "").strip()
            original_name = str(sdata.get("filename") or sdata.get("file") or local_path or "").strip()
            try:
                file_size_hint = int(sdata.get("file_size") or 0)
            except (TypeError, ValueError):
                file_size_hint = 0
            raw_dur = sdata.get("duration") if sdata.get("duration") is not None else sdata.get("time")
            try:
                duration_hint = float(raw_dur or 0)
            except (TypeError, ValueError):
                duration_hint = 0.0
            if not source_url and not file_key and not local_path:
                continue
            if include_audio:
                candidates.append(
                    {
                        "media_index": media_index,
                        "media_type": "audio",
                        "source_url": source_url,
                        "file_key": file_key,
                        "local_path": local_path,
                        "original_name": original_name[:255],
                        "file_size_hint": max(0, file_size_hint),
                        "duration_hint": max(0.0, duration_hint),
                    }
                )
            media_index += 1
    return candidates


def extract_onebot_image_candidates(event: Dict[str, Any]) -> List[Dict[str, Any]]:
    """从 OneBot v11 群消息事件中提取正经图片候选列表（自动跳过表情包/贴纸/商城表情）。"""
    return extract_onebot_media_candidates(event, include_images=True, include_audio=False)


def extract_onebot_audio_candidates(event: Dict[str, Any]) -> List[Dict[str, Any]]:
    """从 OneBot v11 群消息事件中提取语音 record 候选列表。"""
    return extract_onebot_media_candidates(event, include_images=False, include_audio=True)


def parse_onebot_group_event(
    event: Dict[str, Any],
    lookup_message: Optional[Callable[[str, str], Optional[Dict[str, Any]]]] = None,
) -> Optional[Dict[str, Any]]:
    """将 OneBot v11 群消息/群文件事件解析为标准入库字典；返回 None 表示无需入库。"""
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

    segments = _extract_event_segments(event)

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
            if _is_sticker_image_segment(sdata):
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
