from __future__ import annotations

import json
import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from app.prompts.defaults import (
    DEFAULT_MAP_PROMPT,
    DEFAULT_SUMMARY_PROMPT,
    SUMMARY_STYLE_PRESETS,
)

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
ARCHIVES_DIR = BASE_DIR / "archives"
CACHE_DIR = DATA_DIR / "chunk_cache"
AVATARS_DIR = DATA_DIR / "avatars"
MEDIA_DIR = DATA_DIR / "media"
MODELS_DIR = DATA_DIR / "models"
CONFIG_PATH = DATA_DIR / "config.json"
DB_PATH = DATA_DIR / "qq_digest.db"


class WhitelistGroup(BaseModel):
    group_id: str = Field(..., description="QQ 群号（纯数字字符串，手动导入群也可用自定义 ID）")
    name: str = Field(..., description="群聊显示名称 / 别名")
    enabled: bool = Field(default=True, description="是否启用消息采集")
    save_images: bool = Field(
        default=True,
        description="是否收纳该群的正经聊天图片（自动跳过表情包/贴纸；关闭后不再下载落盘）",
    )
    save_audio: bool = Field(
        default=True,
        description="是否收纳该群聊语音消息（后台异步拉取并本地落盘；关闭后不再下载与转写）",
    )
    auto_profile: bool = False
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
    blocked_senders: List[str] = Field(
        default_factory=list,
        description="群内黑名单，按 QQ 号或昵称排除原消息和总结输入，优先于白名单和精选",
    )
    featured_senders: List[str] = Field(
        default_factory=list,
        description="精选群友的 QQ 号或昵称，用于个人历史与日报观点提炼，不改变成员白名单",
    )

    @field_validator("featured_senders", "blocked_senders")
    @classmethod
    def normalize_sender_list(cls, values: List[str]) -> List[str]:
        return list(dict.fromkeys(v.strip() for v in values if v.strip()))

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
    pull_max_count: int = Field(default=10000, ge=80, le=10000, description="单次补抓最大消息上限（最高 10000 条）")
    pull_page_delay_sec: float = Field(default=1.2, ge=0.5, le=10.0, description="分页补抓每页间隔秒数（节流防风控）")


class ScheduleConfig(BaseModel):
    auto_profile_enabled: bool = False
    auto_profile_frequency: Literal["daily", "weekly"] = "weekly"
    auto_profile_weekday: int = Field(6, ge=0, le=6)
    auto_profile_hour: int = Field(2, ge=0, le=23)
    auto_profile_minute: int = Field(30, ge=0, le=59)
    auto_profile_min_new_msgs: int = Field(15, ge=1, le=5000)
    auto_profile_max_members_per_run: int = Field(10, ge=1, le=500)
    auto_profile_model: str = Field("workbuddy/deepseek-v4.1-flash", max_length=160)

    retention_days: int = Field(default=15, ge=1, le=90, description="原始聊天记录保留天数")
    cleanup_hour: int = Field(default=3, ge=0, le=23, description="每天自动清理过期记录的小时(0-23)")
    auto_summary_enabled: bool = Field(default=False, description="是否开启每日定时自动总结")
    auto_summary_hour: int = Field(default=23, ge=0, le=23, description="每日自动总结小时(0-23)")
    auto_summary_minute: int = Field(default=0, ge=0, le=59, description="每日自动总结分钟(0-59)")
    backup_reminder_enabled: bool = Field(default=True, description="是否开启定时提醒打包上传网盘")
    backup_reminder_days: int = Field(default=15, ge=1, le=180, description="每隔多少天提醒一次上传网盘")
    last_backup_ts: int = Field(default=0, description="上次确认已上传网盘的时间戳（0 表示从首次使用开始计时）")
    backup_snooze_until_ts: int = Field(default=0, description="稍后提醒截止时间戳")


class OCRConfig(BaseModel):
    enabled: bool = False
    include_in_summary: bool = False


class ASRConfig(BaseModel):
    mode: Literal["disabled", "local", "openai_api"] = Field(
        default="disabled",
        description="自动语音转文字模式: disabled(仅收纳播放) | local(本地免费离线模型) | openai_api(OpenAI 兼容 API)",
    )
    local_engine: Literal["faster_whisper", "sherpa_onnx"] = Field(
        default="faster_whisper",
        description="本地离线转写引擎: faster_whisper(推荐, 一行安装) | sherpa_onnx(SenseVoice-Small)",
    )
    local_model: str = Field(
        default="small",
        max_length=160,
        description="本地模型规格（faster-whisper 如 tiny/base/small/medium/large-v3-turbo；sherpa-onnx 为 data/models/ 下模型目录名）",
    )
    local_device: Literal["auto", "cpu", "cuda"] = Field(
        default="auto",
        description="本地推理设备: auto | cpu | cuda",
    )
    local_compute_type: Literal["int8", "float16", "float32"] = Field(
        default="int8",
        description="本地推理精度: int8(CPU 推荐) | float16(GPU 推荐) | float32",
    )
    language: str = Field(
        default="zh",
        max_length=16,
        description="识别语种代码（zh 为中文，留空自动检测）",
    )
    api_base_url: str = Field(
        default="",
        max_length=300,
        description="OpenAI 兼容语音转写接口 Base URL（如 https://api.siliconflow.cn/v1）",
    )
    api_key: str = Field(
        default="",
        max_length=300,
        description="OpenAI 兼容语音转写接口 API Key",
    )
    api_model: str = Field(
        default="FunAudioLLM/SenseVoiceSmall",
        max_length=160,
        description="OpenAI 兼容语音转写模型名称（如 FunAudioLLM/SenseVoiceSmall 或 whisper-1）",
    )
    timeout_seconds: int = Field(
        default=60,
        ge=10,
        le=300,
        description="单次语音转写 API 请求超时（秒）",
    )
    max_concurrency: int = Field(
        default=1,
        ge=1,
        le=4,
        description="后台语音转写并发数（本地引擎建议保持 1）",
    )
    max_audio_duration_sec: int = Field(
        default=600,
        ge=30,
        le=3600,
        description="允许自动转写的单条语音最大时长（秒）",
    )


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
    asr: ASRConfig = Field(default_factory=ASRConfig)
    ocr: OCRConfig = Field(default_factory=OCRConfig)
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

    def blocked_by_group(self) -> Dict[str, List[str]]:
        return {g.group_id: g.blocked_senders for g in self.whitelist_groups if g.blocked_senders}

    def get_allowed_senders(self, group_id: str) -> List[str]:
        g = self.get_group(group_id)
        return g.normalized_allowed_senders() if g else []


class ConfigManager:
    def __init__(self, path: Path = CONFIG_PATH):
        self.path = path
        self._lock = threading.RLock()
        self._config: AppConfig = self._load_or_init()

    def _ensure_dirs(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load_or_init(self) -> AppConfig:
        with self._lock:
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

    def _write_atomic(self, payload_text: str) -> None:
        self._ensure_dirs()
        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=str(self.path.parent),
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(payload_text)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_path, self.path)
        except Exception:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
            raise

    def save(self, new_config: AppConfig) -> AppConfig:
        with self._lock:
            serialized = json.dumps(new_config.model_dump(), ensure_ascii=False, indent=2)
            self._write_atomic(serialized)
            self._config = new_config
            return self._config

    @contextmanager
    def editing(self):
        """在同一把锁内读取、修改和保存配置快照，防止多群更新互相覆盖。"""
        with self._lock:
            yield self._config

    def update_partial(self, patch: Dict[str, Any]) -> AppConfig:
        """按区块/字段局部合并并校验配置，避免覆盖未被编辑的运行时状态（如网盘备份时间戳）。"""
        with self._lock:
            merged = self._config.model_dump()
            for key, value in patch.items():
                if value is None:
                    continue
                if key in ("llm", "onebot", "schedule", "asr", "ocr") and isinstance(value, dict) and isinstance(merged.get(key), dict):
                    merged[key] = {**merged[key], **value}
                else:
                    merged[key] = value
            validated = AppConfig.model_validate(merged)
            return self.save(validated)

    def reload(self) -> AppConfig:
        with self._lock:
            self._config = self._load_or_init()
            return self._config
