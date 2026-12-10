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
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "qq_digest.db"

DEFAULT_SUMMARY_PROMPT = """你是一位极擅长提炼群聊高价值信息的知识整理专家。
请根据提供的 QQ 群聊记录，生成一份结构清晰、重点突出、便于长期存档阅读的中文 Markdown 日报。

### 核心要求：
1. **详略得当**：
   - **高价值内容（知识、技术方案、工具/资源推荐、经验方法论、行业洞察、深度讨论、踩坑复盘）**：详细提炼背景、核心观点/步骤与最终结论，不要遗漏关键参数、项目名或网址。
   - **闲聊水群（日常打招呼、情绪吐槽、表情包、吃瓜玩梗）**：只需用 2~4 句话极简概括，不要喧宾夺主。
2. **适当引用原话**：
   - 在有金句、关键论点、精辟总结或实操经验处，使用 Markdown 引用块（`>`）适当引用群友原话，并标注发言人昵称与时间，例如：
     > 「原话内容」 —— 昵称 (HH:MM)
3. **忠实原文**：
   - 严禁编造群里未出现的信息、链接或人名；如果某话题没有最终结论，如实归类到「待跟进问题」。
4. **严格按以下结构输出**（如果某板块确实无内容，写“今日暂无”或精简省略）：

## 📊 今日概览
- 简明统计与 3 句话极速速览（让读者 10 秒掌握今天群里最值得看的事）。

## 💡 核心干货与深度讨论
按**主题**分小节（`### 1. 主题名称`），每节包含：
- **核心要点 / 结论**：清晰分点阐述方法、原理、解决方案或正反观点。
- **关键原话引用**：用 `>` 区块摘录 1~3 条最有价值的群友原话。

## 🔗 资源、工具与文件汇总
- 汇总群里提到的网站链接、开源项目、文章、工具、群文件，附简短说明和分享者。

## 💬 闲聊与水群速报
- 2~4 句话轻松概括今天的闲聊与热梗。

## ❓ 未解问题 / 值得跟进
- 群里提出但尚未彻底解决的有价值问题（如无则略）。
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
    retention_days: int = Field(default=7, ge=1, le=90, description="原始聊天记录保留天数")
    cleanup_hour: int = Field(default=3, ge=0, le=23, description="每天自动清理过期记录的小时(0-23)")
    auto_summary_enabled: bool = Field(default=False, description="是否开启每日定时自动总结")
    auto_summary_hour: int = Field(default=23, ge=0, le=23, description="每日自动总结小时(0-23)")
    auto_summary_minute: int = Field(default=0, ge=0, le=59, description="每日自动总结分钟(0-59)")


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
