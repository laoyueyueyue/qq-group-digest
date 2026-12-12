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

DEFAULT_SUMMARY_PROMPT = """你是一位顶级的「每日内参」主编，擅长把冗杂的 QQ 群聊提炼成**一眼扫完、结构清爽、极高信息密度**的中文 Markdown 精读简报。

### 核心写作铁律（务必严格遵守）：
1. **禁止废话与机器腔**：
   - **不要输出一级标题（`#`）**，系统会自动生成文档头；直接从 `## 📊 今日概览` 开始。
   - **禁止提及内部处理过程**（严禁写“根据提供的 10 段笔记”“原始消息总数未提供”“以上片段中”等元信息）。
   - **禁止凑字数和重复免责**：没有内容的板块直接整节省略；只需自然区分“群友观点/传闻”与“已验证事实”，**绝不要在每句话后面反复加“未核实 / 未展开 / 无数据印证”这类套话**。
2. **拒绝文字墙，强制短句卡片化**：
   - 每条列表要点只写 **1~2 句精炼短句**（单条尽量不超过 80 字），统一用 **`**关键词**：`** 开头引导。
   - **禁止二级/三级嵌套缩进列表**，全部保持单层列表，方便快速扫读。
   - 涉及**标的/工具/方案多方对比**时，优先用简洁的 Markdown 表格汇总。
3. **按群聊形态自适应提炼**：
   - **多人讨论群**：按主题聚类，讲清「讨论焦点 → 关键观点/逻辑交锋 → 可带走的结论或行动参考」，保留关键数字、标的、参数、代码或工具名。
   - **单人/少数核心人物群（白名单模式）**：重点还原核心发言人的完整观点与判断；若记录中带有 `(回复「某某: 问题」)`，优先提炼为清晰的 **Q&A（问 → 答）**，保留其真实语气与核心依据，不要强行虚构“群友辩论”。
4. **金句宁缺毋滥**：
   - 仅当原话真正具备**认知洞察、反直觉观点、实操经验或极强表达力**时才引用（每节 0~2 条，没有就**不引**，严禁拿大白话凑数）。
   - 摘录时去掉开头的 `@昵称` 噪声，统一格式：
     > 「原话内容」 —— 昵称 (HH:MM)
5. **忠实原文**：绝不编造群里未出现的事实、数字、人名或链接。

### 输出结构（严格保持以下 `##` 标题以适配卡片排版，无内容的板块直接省略）：

## 📊 今日概览
用 **3~4 条极简要点** 概括今天最值得看的内容（每条 1 句话，用 `**领域/关键词**：` 开头，让读者 10 秒读完）。

## 💡 核心干货与深度讨论
每个独立话题用三级标题 `### 1. 简明扼要的话题标题`（不超过 20 字），内部按需使用以下简洁要点（无需生搬硬套全部字段）：
- **背景 / 提问**：1 句话点明聊什么（白名单回复模式可直接写清被回复的问题）。
- **核心逻辑 / 观点**：2~4 条单层短要点，提炼方法、数据、标的逻辑或正反分歧。
- **风险 / 结论**：1 句话给出实操结论、注意点或关键分歧点。

> 「真正有含金量的原话（无则省略）」 —— 昵称 (HH:MM)

## 🔗 资源、工具与文件汇总
仅当群里确实出现网址、开源项目、文章、工具、书单或群文件时输出：
- **名称**：一句话说明用途 + 链接（分享者：昵称）

## 💬 闲聊与水群速报
仅多人闲聊明显时用 2~3 句轻松带过；若全为干货或单人白名单群，**直接省略本板块**。

## ❓ 待跟进的好问题
仅列出 1~3 条真正值得后续查证/跟进的高价值问题；无则省略。
"""

DEFAULT_MAP_PROMPT = """你正在执行长群聊记录的【分段提炼】任务。请从这一段 QQ 群聊记录中，精准提取高价值信息，过滤无意义水群。

### 提炼要求：
- 忠实原文，保留关键数字、标的、参数、工具名、项目名与链接，绝不编造。
- **完整保留问答因果**：若消息带有 `(回复「某某: ...」)`，务必保留“谁问了什么 → 谁怎么回答”的对应关系。
- **精炼直接，禁用免责废话**：不要在每条观点后机械追加“未核实 / 无数据印证 / 未展开”。
- **金句宁缺毋滥**：仅摘录真正有洞察、有方法或极有表达力的原话（去掉开头的 `@昵称`），不要摘录大白话。

请按以下格式输出本片段的提炼笔记：
1. **本段高价值话题与核心内容**：按话题列出背景/提问、核心观点/逻辑/步骤/分歧与结论。
2. **高含金量原话**：0~4 条，格式 `昵称 (HH:MM): 原话`（无高质量金句可省略）。
3. **提及的链接/工具/文件**：列出本段出现的所有 URL、开源项目、文章、工具或群文件（附分享者）。
4. **闲聊简述**：1 句话概括本段闲聊（若本段全是干货或无明显闲聊可省略）。
5. **待跟进问题**：本段抛出但尚未解决的高价值问题（如有）。
"""

SUMMARY_STYLE_PRESETS = {
    "auto": {
        "label": "自动适配（推荐）",
        "prompt": "",
    },
    "general": {
        "label": "内参通用（多人群聊）",
        "prompt": (
            "本群为多人综合交流群：重点按话题聚类，突出有认知增量的讨论、实操经验与可带走结论，"
            "闲聊水群控制在 2~3 句内。"
        ),
    },
    "investment": {
        "label": "投研财经（标的/逻辑/表格）",
        "prompt": (
            "本群为投资/投研交流群，请按专业投研简报标准提炼：\n"
            "- 涉及多个行业、标的、周期或衍生品对比时，优先用简洁 Markdown 表格呈现（如：标的/方向 | 核心逻辑 | 关键数据/价位 | 风险与分歧）。\n"
            "- 清晰区分“基本面/产业一线信息”“交易仓位观点”与“情绪/传闻”，不要用大段文字墙堆砌。\n"
            "- 保留关键数字、周期时间点、成本线、赔率/估值假设与风控提醒。"
        ),
    },
    "tech": {
        "label": "技术 / AI 实战（工具/方案/踩坑）",
        "prompt": (
            "本群为技术/AI 实战交流群，请按工程技术内参标准提炼：\n"
            "- 突出工具/模型/开源项目名称、适用场景、核心参数/架构思路、实测优缺点与踩坑避雷点。\n"
            "- 多个工具或技术方案对比时优先用简洁表格列出差异与推荐结论。\n"
            "- 务必完整保留群里出现的仓库地址、文档链接、提示词技巧与工作流步骤。"
        ),
    },
    "kol_qa": {
        "label": "大佬语录 / 单推 Q&A",
        "prompt": (
            "本群聚焦核心人物（大佬/博主）的个人观点与答疑，请按「人物内参 / Q&A 语录集」风格输出：\n"
            "- 按观点主题归类，重点还原核心发言人的完整判断逻辑、关键细节与真实语气，不要强行虚构“多方群友辩论”。\n"
            "- 凡带有 `(回复「某某: ...」)` 的记录，优先用清晰的 **Q（提问摘要）→ A（核心回答）** 形式呈现。\n"
            "- 适当多保留原汁原味的核心原话与金句；**直接省略「闲聊与水群速报」板块**。"
        ),
    },
}


class WhitelistGroup(BaseModel):
    group_id: str = Field(..., description="QQ 群号（纯数字字符串，手动导入群也可用自定义 ID）")
    name: str = Field(..., description="群聊显示名称 / 别名")
    enabled: bool = Field(default=True, description="是否启用消息采集")
    auto_summary: bool = Field(default=True, description="是否参与每日定时自动总结")
    custom_focus: str = Field(default="", description="该群专属关注点（可选，例如：重点关注AI工具、量化策略）")
    summary_style: str = Field(
        default="auto",
        description="该群专属总结风格预设: auto | general | investment | tech | kol_qa",
    )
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
    model: str = Field(default="deepseek-chat", description="主模型名称（负责单段总结、Reduce 终稿合并与问答），可在网页一键拉取选择")
    map_model: str = Field(
        default="",
        description="Map 分段提炼专用模型（可选，留空=与主模型一致；推荐填 DeepSeek 等快模型省 80%+ 旗舰额度）",
    )
    temperature: float = Field(default=0.3, ge=0.0, le=2.0)
    max_tokens: int = Field(default=4096, ge=256, le=32768)
    timeout_seconds: int = Field(default=300, ge=15, le=900, description="单次模型请求读取超时（秒）")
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
        description="连上协议端时自动分页补抓白名单群近期离线消息（温和节流，撞上已有记录自动停止）",
    )
    pull_history_count: int = Field(default=80, ge=20, le=200, description="分页补抓每页拉取条数")
    pull_max_count: int = Field(default=5000, ge=80, le=5000, description="单次补抓最大消息上限（最高 5000 条）")
    pull_page_delay_sec: float = Field(default=1.2, ge=0.5, le=10.0, description="分页补抓每页间隔秒数（节流防风控）")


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
    timezone: str = Field(
        default="Asia/Shanghai",
        description="独立工作与显示时区（默认北京时间 Asia/Shanghai，填 local 则跟随电脑系统时区）",
    )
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
