from __future__ import annotations

import json
import os
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, Field

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
ARCHIVES_DIR = BASE_DIR / "archives"
CACHE_DIR = DATA_DIR / "chunk_cache"
AVATARS_DIR = DATA_DIR / "avatars"
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "qq_digest.db"

DEFAULT_SUMMARY_PROMPT = """你是一位顶级的「每日内参」主编，擅长把杂乱的 QQ 群聊提炼成**一眼看懂、排版清爽、高信息密度**的中文 Markdown 精读简报。

### 写作与排版铁律（务必严格遵守）：
1. **极度清晰，拒绝套娃和长段落**：
   - 每个要点只写 **1~2 句精炼短句**，用 **加粗关键词** 开头引导（例如 `- **核心分歧**：...`），绝不写超过 3 行的密密麻麻大段落。
   - **禁止使用二级/三级缩进嵌套列表**！所有要点统一使用单层简洁列表，层次分明。
   - **没有内容的板块直接省略，绝不写废话**（例如严禁写“今日未见 AI 工具讨论”、“今日暂无资源”这类凑字数的话）。
2. **详略分明**：
   - **高价值内容（认知洞察、方法论、技术方案、工具/项目推荐、踩坑经验、核心辩论）**：按主题展开精讲，讲清「聊了什么 → 关键观点/交锋 → 可带走的结论」。
   - **闲聊水群**：最后用 2~3 句轻松带过即可。
3. **群友原话引用（加分项）**：
   - 在真正有启发、有观点、有金句的地方，用独立引用块摘录 1~2 句原话，统一格式：
     > 「原话内容」 —— **群友昵称** (HH:MM)
4. **忠实原文**：绝不编造群里未出现的事实、人名或链接。

### 输出结构（严格使用以下标题层级）：

## 📊 今日概览
用 3 条极简要点总结今天最值得看的事（每条 1 句话，含活跃时段与主议题，让读者 10 秒读完）。

## 💡 核心干货与深度讨论
每个独立话题使用一个三级标题 `### 1. 简明扼要的话题标题`（不超过 18 字），下面直接按固定精简结构写：
- **背景与焦点**：1 句话说明大家在讨论什么。
- **核心观点 / 交锋**：2~4 条单层短要点（用 `**关键点**：...` 引导），把正反观点、方法步骤或干货讲透。
- **可带走的结论**：1 句话给出实操启发或结论。

> 「精选群友原话」 —— **昵称** (HH:MM)

## 🔗 资源、工具与文件汇总
仅当群里确实出现了网址、开源项目、文章、工具或群文件时输出此板块，每条格式：
- **资源/工具名**：一句话说明用途 + 链接（分享者：昵称）

## 💬 闲聊与水群速报
用 2~3 句轻松概括今天的闲聊热梗（若全天全是干货可省略）。

## ❓ 待跟进的好问题
仅当群里抛出明确有价值但尚未解决的问题时列出 1~3 条；否则直接省略本板块。
"""

DEFAULT_MAP_PROMPT = """你正在执行长群聊记录的【分段提炼】任务。请从这一段 QQ 群聊记录中，精准提取所有有价值的信息，过滤无意义水群。

请按以下格式输出本片段的提炼笔记（忠实原文，绝不编造）：
1. **本段高价值话题与干货**：按话题列出讨论背景、核心观点/经验/步骤/结论，保留关键术语、工具名、参数。
2. **值得引用的群友原话**：摘录本段最有营养的 1~5 句原话，格式：`昵称 (HH:MM): 原话`。
3. **提及的链接/工具/文件**：列出本段出现的所有 URL、项目名、文章标题或群文件。
4. **闲聊简述**：1~2 句话概括本段闲聊内容（若本段全是无意义闲聊，注明“本段主要为闲聊：[一句话概括]”）。
5. **未解问题**：本段抛出但尚未解决的好问题（如有）。
"""


class WhitelistGroup(BaseModel):
    group_id: str = Field(..., description="QQ 群号（纯数字字符串，手动导入群也可用自定义 ID）")
    name: str = Field(..., description="群聊显示名称 / 别名")
    enabled: bool = Field(default=True, description="是否启用消息采集")
    auto_summary: bool = Field(default=True, description="是否参与每日定时自动总结")
    custom_focus: str = Field(default="", description="该群专属关注点（可选，例如：重点关注AI工具、量化策略）")
    allowed_senders: List[str] = Field(
        default_factory=list,
        description="发言人白名单（填 QQ 号或昵称；留空表示接收全员，非空时在统计/预览/总结/问答中仅保留名单成员，并保留其引用回复摘要）",
    )

    def normalized_allowed_senders(self) -> List[str]:
        seen = set()
        result: List[str] = []
        for item in self.allowed_senders or []:
            val = str(item).strip()
            if val and val not in seen:
                seen.add(val)
                result.append(val)
        return result


class LLMConfig(BaseModel):
    base_url: str = Field(default="http://127.0.0.1:3425/v1", description="Magpie / OpenAI 兼容接口地址")
    api_key: str = Field(default="magpie-local", description="API Key（本地 Magpie 若无鉴权可保持默认）")
    model: str = Field(default="deepseek-chat", description="使用的模型名称，可在网页一键拉取选择")
    temperature: float = Field(default=0.3, ge=0.0, le=2.0)
    max_tokens: int = Field(default=4096, ge=256, le=32768)
    timeout_seconds: int = Field(default=120, ge=15, le=600)
    max_retries: int = Field(default=3, ge=1, le=6)
    chunk_max_chars: int = Field(default=12000, ge=3000, le=60000, description="分段总结时单段最大字符数")
    silence_split_minutes: int = Field(default=20, ge=5, le=180, description="群聊冷场超过该分钟数优先切段")


class OneBotConfig(BaseModel):
    mode: str = Field(default="reverse_ws", description="连接模式: reverse_ws(推荐,NapCat连本程序) | forward_ws(本程序连NapCat)")
    forward_ws_url: str = Field(default="ws://127.0.0.1:3001", description="正向 WebSocket 地址（仅 forward_ws 模式使用）")
    access_token: str = Field(default="", description="OneBot WebSocket Access Token（可选）")
    safe_readonly_mode: bool = Field(
        default=True,
        description="大号安全只读模式：开启时绝不通过 QQ 自动发送任何消息（防止大号风控），仅静默收消息并由网页查看",
    )
    admin_qqs: List[str] = Field(default_factory=list, description="允许私聊发指令的管理员 QQ 号列表")
    auto_pull_history_on_connect: bool = Field(
        default=False,
        description="连上 NapCat 时自动补抓白名单群近期离线消息（大号保守起见默认关闭，可随时手动点补抓）",
    )
    pull_history_count: int = Field(default=80, ge=10, le=500, description="单次补抓离线消息条数")


class ScheduleConfig(BaseModel):
    retention_days: int = Field(default=15, ge=1, le=90, description="原始聊天记录保留天数")
    cleanup_hour: int = Field(default=3, ge=0, le=23, description="每天自动清理过期记录的小时(0-23)")
    auto_summary_enabled: bool = Field(default=False, description="是否开启每日定时自动总结")
    auto_summary_hour: int = Field(default=23, ge=0, le=23, description="每日自动总结小时(0-23)")
    auto_summary_minute: int = Field(default=0, ge=0, le=59, description="每日自动总结分钟(0-59)")
    backup_reminder_enabled: bool = Field(default=True, description="是否开启定时提醒打包上传网盘")
    backup_reminder_days: int = Field(default=15, ge=1, le=180, description="每隔多少天提醒一次上传网盘")
    last_backup_ts: int = Field(default=0, description="上次确认已上传网盘的时间戳（0 表示从首次使用开始计时）")
    backup_snooze_until_ts: int = Field(default=0, description="稍后提醒截止时间戳")


class AppConfig(BaseModel):
    host: str = Field(default="127.0.0.1")
    port: int = Field(default=8000)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    onebot: OneBotConfig = Field(default_factory=OneBotConfig)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    whitelist_groups: List[WhitelistGroup] = Field(default_factory=list)
    summary_prompt: str = Field(default=DEFAULT_SUMMARY_PROMPT)
    map_prompt: str = Field(default=DEFAULT_MAP_PROMPT)

    def get_group(self, group_id: str) -> Optional[WhitelistGroup]:
        gid = str(group_id).strip()
        for g in self.whitelist_groups:
            if g.group_id == gid:
                return g
        return None

    def find_group_by_query(self, query: str) -> Optional[WhitelistGroup]:
        q = query.strip().lower()
        if not q:
            return None
        # 优先精确匹配群号或群名
        for g in self.whitelist_groups:
            if g.group_id == q or g.name.lower() == q:
                return g
        # 其次模糊匹配群名
        for g in self.whitelist_groups:
            if q in g.name.lower():
                return g
        return None

    def is_group_whitelisted(self, group_id: str) -> bool:
        g = self.get_group(group_id)
        return bool(g and g.enabled)

    def get_allowed_senders(self, group_id: str) -> List[str]:
        g = self.get_group(group_id)
        return g.normalized_allowed_senders() if g else []


class ConfigManager:
    def __init__(self, path: Path = CONFIG_PATH):
        self.path = path
        self._config: AppConfig = self._load_or_init()

    def _ensure_dirs(self) -> None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        ARCHIVES_DIR.mkdir(parents=True, exist_ok=True)
        CACHE_DIR.mkdir(parents=True, exist_ok=True)

    def _load_or_init(self) -> AppConfig:
        self._ensure_dirs()
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                return AppConfig.model_validate(raw)
            except Exception:
                # 若配置文件损坏，保留备份并重建默认配置
                backup = self.path.with_suffix(".json.bak")
                try:
                    self.path.replace(backup)
                except Exception:
                    pass
        cfg = AppConfig()
        # 支持环境变量覆盖初始化
        if os.getenv("MAGPIE_BASE_URL"):
            cfg.llm.base_url = os.getenv("MAGPIE_BASE_URL", cfg.llm.base_url)
        if os.getenv("MAGPIE_API_KEY"):
            cfg.llm.api_key = os.getenv("MAGPIE_API_KEY", cfg.llm.api_key)
        if os.getenv("MAGPIE_MODEL"):
            cfg.llm.model = os.getenv("MAGPIE_MODEL", cfg.llm.model)
        self.save(cfg)
        return cfg

    @property
    def config(self) -> AppConfig:
        return self._config

    def save(self, new_config: AppConfig) -> AppConfig:
        self._ensure_dirs()
        self._config = new_config
        self.path.write_text(
            json.dumps(new_config.model_dump(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return self._config

    def reload(self) -> AppConfig:
        self._config = self._load_or_init()
        return self._config


config_manager = ConfigManager()
