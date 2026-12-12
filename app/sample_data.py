from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

from app.tz import DEFAULT_TIMEZONE, now_in_tz


def generate_demo_messages(
    group_id: str = "demo_ai_group",
    tz_name: Optional[str] = DEFAULT_TIMEZONE,
) -> Tuple[str, str, List[Dict[str, Any]]]:
    """生成一份高度贴近真实活跃技术/效率交流群的模拟聊天记录（含干货、链接、引用、复读、闲聊与文件）。"""
    today = now_in_tz(tz_name)
    base_dt = today.replace(hour=9, minute=5, second=0, microsecond=0)
    if base_dt > today:
        base_dt = today.replace(hour=0, minute=5, second=0, microsecond=0)
    base = int(base_dt.timestamp())

    raw_events = [
        # 早晨闲聊 & 噪音
        (0, "1001", "摸鱼达人", "早安各位", "text", None, None, None),
        (25, "1002", "阿泽", "早", "text", None, None, None),
        (40, "1003", "小李", "[表情]", "sticker", None, None, None),
        (55, "1004", "老王", "早安", "text", None, None, None),
        (90, "1005", "可乐", "早安", "text", None, None, None),
        (110, "1006", "阿明", "早安", "text", None, None, None),
        # 话题1：SQLite WAL 并发与本地知识库选型
        (600, "1007", "架构师老陈", "顺便分享个踩坑经验：大家用 Python 写本地采集工具时，SQLite 千万别用默认 journal 模式，写多读多直接 database is locked。", "text", None, None, None),
        (640, "1002", "阿泽", "确实，我之前跑爬虫就被锁过，后来换了 PostgreSQL 结果太重了", "text", "demo_7", "架构师老陈: 顺便分享个踩坑经验：大家用 Python 写本地采集工具时...", None),
        (695, "1007", "架构师老陈", "其实根本不用上 PG，连接时执行两句 PRAGMA journal_mode=WAL; 和 PRAGMA synchronous=NORMAL; 再把 timeout 设成 30 秒，单机每天几十万条写入丝滑得一批，备份就是直接拷一个 .db 文件。", "text", "demo_8", "阿泽: 确实，我之前跑爬虫就被锁过...", None),
        (730, "1008", "全栈小周", "+1", "text", None, None, None),
        (745, "1009", "前端阿花", "+1", "text", None, None, None),
        (760, "1003", "小李", "+1", "text", None, None, None),
        (775, "1004", "老王", "确实", "text", None, None, None),
        (790, "1005", "可乐", "学到了，马上给我的小工具加上 WAL", "text", None, None, None),
        # 话题2：DeepSeek 长文本总结防漏信息（Map-Reduce & 清洗）
        (2400, "1010", "Prompt老手", "问一下大家，我拿 DeepSeek 总结几千条群消息，直接全塞进 prompt 经常漏掉中间几百条里的干货，怎么破？", "text", None, None, None),
        (2480, "1011", "算法小K", "典型的 Lost in the Middle 问题！长上下文超过 15k 字之后，模型对中间段落的注意力会明显下降。最佳工程实践是两步走：先做规则预清洗（去表情、合并连续+1复读机），再按冷场时间切段做 Map-Reduce。", "text", "demo_15", "Prompt老手: 问一下大家，我拿 DeepSeek 总结几千条群消息...", None),
        (2560, "1011", "算法小K", "具体来说，每段控制在 1 万字左右，Map 阶段只做信息抽取（保留人名、时间和原话），最后 Reduce 阶段按主题聚类去重，千万别按时间流水账拼。这样省 Token 效果还翻倍。", "text", None, None, None),
        (2620, "1012", "效率控琳琳", "补充一个细节：Map 阶段一定要把每段的抽取结果做本地缓存！用中转或者本地代理跑长任务时，万一第 4 段超时报错，重跑时前 3 段直接读缓存，一分钱额度都不浪费。", "text", None, None, None),
        (2680, "1010", "Prompt老手", "太干了，这个思路简直救命！另外大家用本地代理聚合多平台额度有什么推荐？", "text", None, None, None),
        (2740, "1012", "效率控琳琳", "[分享卡片: Magpie - 本地统一 AI 代理网关 | 聚合多种订阅与模型额度并转标准 OpenAI 接口 | https://usemagpie.ai]", "card", None, None, ["https://usemagpie.ai"]),
        (2790, "1012", "效率控琳琳", "我最近一直在用 Magpie，本地开在 3425 端口，能把 WorkBuddy 里的 DeepSeek 额度直接暴露成标准 OpenAI 接口给自己的 Python 脚本调用。", "text", None, None, None),
        # 中午闲聊
        (9000, "1001", "摸鱼达人", "中午吃啥呀，楼下黄焖鸡吃腻了", "text", None, None, None),
        (9045, "1003", "小李", "点个隆江猪脚饭吧，男人的浪漫", "text", None, None, None),
        (9080, "1009", "前端阿花", "哈哈哈哈又是猪脚饭", "text", None, None, None),
        (9120, "1001", "摸鱼达人", "[表情]", "sticker", None, None, None),
        # 下午话题3：开源工具 & 群文件 & 未解问题
        (18000, "1008", "全栈小周", "推荐一个超轻量的离线 OCR 库 RapidOCR（基于 PaddleOCR ONNX），不用装庞大的 PyTorch，CPU 上识别截图文字 0.2 秒出结果：https://github.com/RapidAI/RapidOCR", "text", None, None, ["https://github.com/RapidAI/RapidOCR"]),
        (18120, "1007", "架构师老陈", "[上传群文件: 2026_Prompt工程与长文本切分最佳实践.pdf (3.42MB)]", "file", None, None, None),
        (18180, "1007", "架构师老陈", "把我们团队内部整理的长文本切分与引文防幻觉手册传群文件了，有需要的自取。", "text", None, None, None),
        (18230, "1002", "阿泽", "感谢大佬！", "text", None, None, None),
        (18245, "1005", "可乐", "感谢大佬！", "text", None, None, None),
        (18260, "1006", "阿明", "感谢大佬！", "text", None, None, None),
        (18275, "1010", "Prompt老手", "感谢大佬！", "text", None, None, None),
        (19500, "1009", "前端阿花", "对了请教个问题：Obsidian 如果想把每天自动生成的 Markdown 日报再做一个每周自动汇总（周报），大家是用 Dataview 插件还是直接写脚本调 LLM 合并？目前还没找到特别顺手的方案。", "text", None, None, None),
        (19620, "1011", "算法小K", "这个我也蹲一个答案，目前我是每周日手动跑脚本合一次，还没自动化。", "text", None, None, None),
    ]

    messages: List[Dict[str, Any]] = []
    for idx, (offset, uid, name, content, mtype, reply_id, reply_preview, links) in enumerate(raw_events, start=1):
        messages.append(
            {
                "group_id": group_id,
                "message_id": f"demo_{idx}",
                "sender_id": uid,
                "sender_name": name,
                "content": content,
                "msg_type": mtype,
                "reply_to_id": reply_id,
                "reply_preview": reply_preview,
                "extracted_links": json.dumps(links, ensure_ascii=False) if links else None,
                "timestamp": base + offset,
                "source": "demo",
            }
        )

    return group_id, "演示群 · AI效率交流群", messages
