from __future__ import annotations

import logging
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.config import ConfigManager
from app.database import Database
from app.llm.cache import ChunkCache
from app.llm.client import LLMClient
from app.maintenance import _scan as scan_archives
from app.onebot import OneBotHub
from app.paths import AppPaths
from app.scheduler import DigestScheduler
from app.services.media_service import MediaService
from app.storage.migrations import LATEST_SCHEMA_VERSION, get_schema_version
from app.tz import now_in_tz, resolve_tz

logger = logging.getLogger("qq_digest.services.monitor")

TASK_TYPE_META: Dict[str, Tuple[str, str, str]] = {
    # task_type -> (category_key, category_label, detail_label)
    "summary": ("summary", "日报总结", "日报总结"),
    "summary_direct": ("summary", "日报总结", "日报总结 · 直出"),
    "summary_map": ("summary", "日报总结", "日报总结 · 分段提炼"),
    "summary_reduce": ("summary", "日报总结", "日报总结 · 终稿合并"),
    "synthesis": ("synthesis", "知识整合", "知识整合"),
    "synthesis_direct": ("synthesis", "知识整合", "知识整合 · 直出"),
    "synthesis_map": ("synthesis", "知识整合", "知识整合 · 分段提炼"),
    "synthesis_reduce": ("synthesis", "知识整合", "知识整合 · 终稿合并"),
    "member_profile_cross_merge": ("member_profile", "群友画像", "群友画像 · 跨群融合"),
    "member_profile_repair": ("member_profile", "群友画像", "群友画像 · 格式修复"),
    "member_profile": ("member_profile", "群友画像", "群友画像"),
    "member_profile_screen": ("member_profile", "群友画像", "群友画像 · 变更预筛"),
    "member_profile_direct": ("member_profile", "群友画像", "群友画像 · 直出"),
    "member_profile_map": ("member_profile", "群友画像", "群友画像 · 分段取材"),
    "member_profile_reduce": ("member_profile", "群友画像", "群友画像 · 融合归档"),
    "qa": ("qa", "智能问答", "智能问答"),
    "qa_stream": ("qa", "智能问答", "流式问答"),
    "asr_local": ("asr", "语音转文字", "语音转文字 · 本地离线"),
    "asr_openai_api": ("asr", "语音转文字", "语音转文字 · API"),
    "asr_test": ("asr", "语音转文字", "语音转文字 · 连通测试"),
    "test": ("test", "连通测试", "连通性测试"),
}

ERROR_DIAGNOSIS: Dict[str, Tuple[str, str]] = {
    "timeout": (
        "响应超时",
        "等待模型响应超时。若使用深度思考或长文本模型，建议在「系统设置」调大单次请求超时时间（如 240~300 秒），或配置更轻快的 Map 分段模型。",
    ),
    "connect": (
        "连接失败",
        "无法连接到模型网关。请确认 Magpie 或目标接口服务已启动，并核对「系统设置」中的 Base URL 与端口。",
    ),
    "rate_limit": (
        "触发限流 (429)",
        "上游接口触发频率或配额限制。请稍后重试，避免同时发起多个群总结，或切换至更宽松的模型渠道。",
    ),
    "server_error": (
        "上游服务异常 (5xx)",
        "上游模型服务或网关返回 5xx 临时故障。系统已自动退避重试，如持续出现请检查上游状态或临时切换备用模型。",
    ),
    "auth_error": (
        "鉴权失败 (401/403)",
        "API Key 无效、已过期或无权访问所选模型。请前往「系统设置」核对 API Key 与模型权限。",
    ),
    "bad_request": (
        "请求或模型错误 (4xx)",
        "模型 ID 不存在、上下文超限或参数不被支持。请先在设置页刷新可用模型列表，或调小单次分段字数上限。",
    ),
    "stream_abort": (
        "流式输出中断",
        "SSE 流式连接在结束前意外断开。若发生在长群聊总结中，已完成分段已自动写入断点缓存，直接重跑即可免重复消耗续跑。",
    ),
    "empty_response": (
        "返回内容为空",
        "模型未输出有效正文（可能触发内容过滤或空流提前结束）。建议更换模型或微调提示词后重试。",
    ),
    "unknown": (
        "其他异常",
        "请展开错误原文定位具体细节，并可在「系统体检」中实时探测模型网关连通性。",
    ),
}


def get_task_meta(task_type: str) -> Tuple[str, str, str]:
    key = str(task_type or "").strip()
    if key in TASK_TYPE_META:
        return TASK_TYPE_META[key]
    if key.startswith("summary"):
        return ("summary", "日报总结", f"日报总结 ({key})")
    if key.startswith("synthesis"):
        return ("synthesis", "知识整合", f"知识整合 ({key})")
    if key.startswith("member_profile"):
        return ("member_profile", "群友画像", f"群友画像 ({key})")
    if key.startswith("qa"):
        return ("qa", "智能问答", f"智能问答 ({key})")
    if key.startswith("asr"):
        return ("asr", "语音转文字", f"语音转文字 ({key})")
    return ("other", "其他任务", key or "未知任务")


def get_error_diagnosis(error_type: str) -> Tuple[str, str]:
    key = str(error_type or "").strip().lower()
    if not key:
        return ("", "")
    return ERROR_DIAGNOSIS.get(key, ERROR_DIAGNOSIS["unknown"])


def _dir_stats(directory: Path, pattern: str = "*") -> Tuple[int, int]:
    """统计目录下匹配文件数量与总字节数。"""
    if not directory.exists():
        return 0, 0
    count = 0
    total = 0
    for item in directory.rglob(pattern):
        if item.is_file():
            try:
                total += item.stat().st_size
                count += 1
            except OSError:
                pass
    return count, total


class MonitorService:
    """模型监控、调用诊断日志、一键系统健康体检与分段缓存管理服务。"""

    def __init__(
        self,
        config_manager: ConfigManager,
        db: Database,
        llm_client: LLMClient,
        onebot_hub: OneBotHub,
        scheduler: DigestScheduler,
        paths: AppPaths,
    ):
        self.config_manager = config_manager
        self.db = db
        self.llm_client = llm_client
        self.onebot_hub = onebot_hub
        self.scheduler = scheduler
        self.paths = paths

    def _group_name_map(self) -> Dict[str, str]:
        mapping: Dict[str, str] = {}
        for grp in self.config_manager.config.whitelist_groups:
            mapping[str(grp.group_id)] = grp.name
        return mapping

    def _resolve_group_name(self, group_id: str, group_map: Dict[str, str]) -> str:
        gid = str(group_id or "").strip()
        if not gid:
            return "跨群 / 全局任务"
        if "," in gid:
            names = [group_map.get(part.strip(), f"群 {part.strip()}") for part in gid.split(",") if part.strip()]
            return " / ".join(names[:3]) + (f" 等 {len(names)} 群" if len(names) > 3 else "")
        return group_map.get(gid, f"群 {gid}")

    def _cache(self) -> ChunkCache:
        return ChunkCache(self.paths.cache_dir)

    def get_overview(self, days: int = 7) -> Dict[str, Any]:
        window_days = max(1, min(90, int(days)))
        cfg = self.config_manager.config
        tz_name = cfg.timezone
        tz = resolve_tz(tz_name)
        now = now_in_tz(tz_name)
        start_dt = (now - timedelta(days=window_days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        since_ts = int(start_dt.timestamp())

        rows = self.db.tokens.list_usage_since(since_ts)
        group_map = self._group_name_map()

        # 初始化连续日期桶
        day_buckets: Dict[str, Dict[str, Any]] = {}
        ordered_dates: List[str] = []
        for offset in range(window_days):
            d = start_dt + timedelta(days=offset)
            key = d.strftime("%Y-%m-%d")
            ordered_dates.append(key)
            day_buckets[key] = {
                "date": key,
                "label": d.strftime("%m-%d"),
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "ok_calls": 0,
                "error_calls": 0,
                "cache_hits": 0,
            }

        # 汇总器
        total_prompt = 0
        total_completion = 0
        total_tokens = 0
        ok_calls = 0
        error_calls = 0
        cache_hits = 0
        retry_calls = 0
        map_real_calls = 0

        ttft_sum = 0
        ttft_count = 0
        dur_sum = 0
        dur_count = 0
        tps_comp_sum = 0
        tps_dur_sum = 0

        cat_agg: Dict[str, Dict[str, Any]] = {}
        grp_agg: Dict[str, Dict[str, Any]] = {}
        model_agg: Dict[str, Dict[str, Any]] = {}
        err_agg: Dict[str, int] = defaultdict(int)

        for row in rows:
            status = str(row.get("status") or "ok").lower()
            is_cache = bool(row.get("cache_hit")) or status == "cache_hit"
            if is_cache:
                status = "cache_hit"

            p_tok = int(row.get("prompt_tokens") or 0)
            c_tok = int(row.get("completion_tokens") or 0)
            t_tok = int(row.get("total_tokens") or (p_tok + c_tok))
            dur = int(row.get("duration_ms") or 0)
            ttft = int(row.get("ttft_ms") or 0)
            retries = int(row.get("retries") or 0)
            created_at = int(row.get("created_at") or 0)
            model_name = str(row.get("model") or "未知模型").strip() or "未知模型"
            task_type = str(row.get("task_type") or "")
            gid = str(row.get("group_id") or "").strip()
            err_type = str(row.get("error_type") or "").strip()

            # 1) 按天分桶
            if created_at > 0:
                date_key = datetime.fromtimestamp(created_at, tz=tz).strftime("%Y-%m-%d")
                if date_key in day_buckets:
                    b = day_buckets[date_key]
                    if status == "ok":
                        b["prompt_tokens"] += p_tok
                        b["completion_tokens"] += c_tok
                        b["total_tokens"] += t_tok
                        b["ok_calls"] += 1
                    elif status == "error":
                        b["error_calls"] += 1
                    else:
                        b["cache_hits"] += 1

            # 2) 全局 KPI
            if status == "ok":
                ok_calls += 1
                total_prompt += p_tok
                total_completion += c_tok
                total_tokens += t_tok
                if retries > 0:
                    retry_calls += 1
                if ttft > 0:
                    ttft_sum += ttft
                    ttft_count += 1
                if dur > 0:
                    dur_sum += dur
                    dur_count += 1
                    if c_tok > 0:
                        tps_comp_sum += c_tok
                        tps_dur_sum += dur
                if task_type.endswith("_map"):
                    map_real_calls += 1
            elif status == "error":
                error_calls += 1
                if retries > 0:
                    retry_calls += 1
                if task_type.endswith("_map"):
                    map_real_calls += 1
                err_agg[err_type or "unknown"] += 1
            else:
                cache_hits += 1

            # 3) 业务分类聚合
            cat_key, cat_label, _ = get_task_meta(task_type)
            if cat_key not in cat_agg:
                cat_agg[cat_key] = {
                    "category": cat_key,
                    "label": cat_label,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "calls": 0,
                    "error_calls": 0,
                    "cache_hits": 0,
                }
            ca = cat_agg[cat_key]
            if status == "ok":
                ca["prompt_tokens"] += p_tok
                ca["completion_tokens"] += c_tok
                ca["total_tokens"] += t_tok
                ca["calls"] += 1
            elif status == "error":
                ca["error_calls"] += 1
            else:
                ca["cache_hits"] += 1

            # 4) 群聊聚合
            grp_key = gid or "__global__"
            if grp_key not in grp_agg:
                grp_agg[grp_key] = {
                    "group_id": gid,
                    "group_name": self._resolve_group_name(gid, group_map),
                    "total_tokens": 0,
                    "calls": 0,
                    "error_calls": 0,
                    "cache_hits": 0,
                }
            ga = grp_agg[grp_key]
            if status == "ok":
                ga["total_tokens"] += t_tok
                ga["calls"] += 1
            elif status == "error":
                ga["error_calls"] += 1
            else:
                ga["cache_hits"] += 1

            # 5) 模型榜单聚合
            if model_name not in model_agg:
                model_agg[model_name] = {
                    "model": model_name,
                    "ok_calls": 0,
                    "error_calls": 0,
                    "cache_hits": 0,
                    "retry_calls": 0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                    "ttft_sum": 0,
                    "ttft_count": 0,
                    "dur_sum": 0,
                    "dur_count": 0,
                    "tps_comp_sum": 0,
                    "tps_dur_sum": 0,
                    "last_used_at": 0,
                }
            ma = model_agg[model_name]
            if created_at > ma["last_used_at"]:
                ma["last_used_at"] = created_at
            if status == "ok":
                ma["ok_calls"] += 1
                ma["prompt_tokens"] += p_tok
                ma["completion_tokens"] += c_tok
                ma["total_tokens"] += t_tok
                if retries > 0:
                    ma["retry_calls"] += 1
                if ttft > 0:
                    ma["ttft_sum"] += ttft
                    ma["ttft_count"] += 1
                if dur > 0:
                    ma["dur_sum"] += dur
                    ma["dur_count"] += 1
                    if c_tok > 0:
                        ma["tps_comp_sum"] += c_tok
                        ma["tps_dur_sum"] += dur
            elif status == "error":
                ma["error_calls"] += 1
                if retries > 0:
                    ma["retry_calls"] += 1
            else:
                ma["cache_hits"] += 1

        real_calls = ok_calls + error_calls
        success_rate = round((ok_calls / real_calls) * 100, 1) if real_calls > 0 else 100.0
        retry_rate = round((retry_calls / real_calls) * 100, 1) if real_calls > 0 else 0.0
        map_total = map_real_calls + cache_hits
        cache_hit_rate = round((cache_hits / map_total) * 100, 1) if map_total > 0 else 0.0
        avg_ttft_ms = round(ttft_sum / ttft_count) if ttft_count > 0 else 0
        avg_duration_ms = round(dur_sum / dur_count) if dur_count > 0 else 0
        avg_tps = round(tps_comp_sum / (tps_dur_sum / 1000.0), 1) if tps_dur_sum > 0 else 0.0

        by_task_type = sorted(cat_agg.values(), key=lambda x: (-x["total_tokens"], -x["calls"]))
        for item in by_task_type:
            item["share_pct"] = (
                round((item["total_tokens"] / total_tokens) * 100, 1) if total_tokens > 0 else 0.0
            )

        by_group = sorted(grp_agg.values(), key=lambda x: (-x["total_tokens"], -x["calls"]))[:12]
        for item in by_group:
            item["share_pct"] = (
                round((item["total_tokens"] / total_tokens) * 100, 1) if total_tokens > 0 else 0.0
            )

        models_list: List[Dict[str, Any]] = []
        for ma in model_agg.values():
            m_real = ma["ok_calls"] + ma["error_calls"]
            m_success = round((ma["ok_calls"] / m_real) * 100, 1) if m_real > 0 else 100.0
            m_retry = round((ma["retry_calls"] / m_real) * 100, 1) if m_real > 0 else 0.0
            m_ttft = round(ma["ttft_sum"] / ma["ttft_count"]) if ma["ttft_count"] > 0 else 0
            m_dur = round(ma["dur_sum"] / ma["dur_count"]) if ma["dur_count"] > 0 else 0
            m_tps = (
                round(ma["tps_comp_sum"] / (ma["tps_dur_sum"] / 1000.0), 1)
                if ma["tps_dur_sum"] > 0
                else 0.0
            )
            models_list.append(
                {
                    "model": ma["model"],
                    "total_calls": m_real,
                    "ok_calls": ma["ok_calls"],
                    "error_calls": ma["error_calls"],
                    "cache_hits": ma["cache_hits"],
                    "success_rate": m_success,
                    "retry_calls": ma["retry_calls"],
                    "retry_rate": m_retry,
                    "avg_ttft_ms": m_ttft,
                    "avg_duration_ms": m_dur,
                    "tokens_per_sec": m_tps,
                    "prompt_tokens": ma["prompt_tokens"],
                    "completion_tokens": ma["completion_tokens"],
                    "total_tokens": ma["total_tokens"],
                    "last_used_at": ma["last_used_at"],
                }
            )
        models_list.sort(key=lambda x: (-x["total_tokens"], -x["total_calls"], x["model"]))

        error_breakdown = []
        for err_key, cnt in sorted(err_agg.items(), key=lambda kv: (-kv[1], kv[0])):
            label, suggestion = get_error_diagnosis(err_key)
            error_breakdown.append(
                {
                    "error_type": err_key,
                    "label": label,
                    "count": cnt,
                    "suggestion": suggestion,
                }
            )

        cache_summary = self._cache().list_entries(limit=1)
        facets = self.db.tokens.get_filter_facets()

        return {
            "days": window_days,
            "timezone": tz_name,
            "kpi": {
                "total_tokens": total_tokens,
                "prompt_tokens": total_prompt,
                "completion_tokens": total_completion,
                "total_calls": real_calls,
                "ok_calls": ok_calls,
                "error_calls": error_calls,
                "cache_hits": cache_hits,
                "success_rate": success_rate,
                "retry_calls": retry_calls,
                "retry_rate": retry_rate,
                "cache_hit_rate": cache_hit_rate,
                "avg_ttft_ms": avg_ttft_ms,
                "avg_duration_ms": avg_duration_ms,
                "avg_tokens_per_sec": avg_tps,
                "cache_files": cache_summary["total_files"],
                "cache_mb": cache_summary["total_mb"],
            },
            "daily_trend": [day_buckets[k] for k in ordered_dates],
            "by_task_type": by_task_type,
            "by_group": by_group,
            "models": models_list,
            "error_breakdown": error_breakdown,
            "facets": facets,
        }

    def list_call_logs(
        self,
        *,
        status: Optional[str] = None,
        model: Optional[str] = None,
        task_type: Optional[str] = None,
        group_id: Optional[str] = None,
        error_type: Optional[str] = None,
        date: Optional[str] = None,
        days: int = 30,
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        tz_name = self.config_manager.config.timezone
        tz = resolve_tz(tz_name)
        since_ts: Optional[int] = None
        until_ts: Optional[int] = None

        if date:
            try:
                day_dt = datetime.strptime(date.strip(), "%Y-%m-%d").replace(tzinfo=tz)
                since_ts = int(day_dt.timestamp())
                until_ts = int((day_dt + timedelta(days=1)).timestamp()) - 1
            except ValueError:
                pass
        elif days and days > 0:
            now = now_in_tz(tz_name)
            start_dt = (now - timedelta(days=max(1, int(days)) - 1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            since_ts = int(start_dt.timestamp())

        total, rows = self.db.tokens.query_call_logs(
            status=status,
            model=model,
            task_type=task_type,
            group_id=group_id,
            error_type=error_type,
            since_ts=since_ts,
            until_ts=until_ts,
            limit=limit,
            offset=offset,
        )
        group_map = self._group_name_map()

        items: List[Dict[str, Any]] = []
        for r in rows:
            cat_key, cat_label, detail_label = get_task_meta(str(r.get("task_type") or ""))
            err_type = str(r.get("error_type") or "")
            err_label, suggestion = get_error_diagnosis(err_type)
            dur = int(r.get("duration_ms") or 0)
            comp = int(r.get("completion_tokens") or 0)
            tps = round(comp / (dur / 1000.0), 1) if (dur > 0 and comp > 0) else 0.0
            items.append(
                {
                    "id": int(r["id"]),
                    "created_at": int(r["created_at"]),
                    "task_type": str(r.get("task_type") or ""),
                    "task_category": cat_key,
                    "task_category_label": cat_label,
                    "task_label": detail_label,
                    "group_id": str(r.get("group_id") or ""),
                    "group_name": self._resolve_group_name(str(r.get("group_id") or ""), group_map),
                    "model": str(r.get("model") or "未知模型"),
                    "status": str(r.get("status") or "ok"),
                    "prompt_tokens": int(r.get("prompt_tokens") or 0),
                    "completion_tokens": comp,
                    "total_tokens": int(r.get("total_tokens") or 0),
                    "duration_ms": dur,
                    "ttft_ms": int(r.get("ttft_ms") or 0),
                    "retries": int(r.get("retries") or 0),
                    "tokens_per_sec": tps,
                    "error_type": err_type,
                    "error_label": err_label,
                    "error_message": str(r.get("error_message") or ""),
                    "suggestion": suggestion,
                    "cache_hit": bool(r.get("cache_hit")),
                }
            )

        return {
            "total": total,
            "limit": max(1, min(200, int(limit))),
            "offset": max(0, int(offset)),
            "items": items,
        }

    def get_cache_overview(self, limit: int = 100, expired_days: int = 3) -> Dict[str, Any]:
        return self._cache().list_entries(limit=limit, expired_days=expired_days)

    def delete_cache_entry(self, key: str) -> bool:
        return self._cache().delete_entry(key)

    def cleanup_cache(self, *, mode: str = "expired", days: int = 3) -> Dict[str, Any]:
        cache = self._cache()
        if mode == "all":
            removed = cache.clear_all()
        else:
            removed = cache.cleanup_older_than(days=max(1, int(days)))
        return {
            "ok": True,
            "mode": mode,
            "removed": removed,
            "cache": cache.list_entries(limit=100, expired_days=max(1, int(days))),
        }

    def _compute_storage_breakdown(self) -> Dict[str, Any]:
        db_bytes = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(self.paths.db_path) + suffix)
            if p.is_file():
                try:
                    db_bytes += p.stat().st_size
                except OSError:
                    pass
        archive_files, archive_bytes = _dir_stats(self.paths.archives_dir, "*.md")
        cache_files, cache_bytes = _dir_stats(self.paths.cache_dir, "*.txt")
        avatar_files, avatar_bytes = _dir_stats(self.paths.avatars_dir)
        media_files, media_bytes = _dir_stats(self.paths.media_dir)
        media_stats = self.db.media.get_stats()
        image_bytes = int(media_stats.get("image_bytes") or 0)
        audio_bytes = int(media_stats.get("audio_bytes") or 0)
        total_bytes = db_bytes + archive_bytes + cache_bytes + avatar_bytes + media_bytes
        return {
            "db_bytes": db_bytes,
            "db_mb": round(db_bytes / (1024 * 1024), 2),
            "archive_files": archive_files,
            "archive_bytes": archive_bytes,
            "archive_mb": round(archive_bytes / (1024 * 1024), 2),
            "cache_files": cache_files,
            "cache_bytes": cache_bytes,
            "cache_mb": round(cache_bytes / (1024 * 1024), 2),
            "avatar_files": avatar_files,
            "avatar_bytes": avatar_bytes,
            "avatar_mb": round(avatar_bytes / (1024 * 1024), 2),
            "media_files": media_files,
            "media_bytes": media_bytes,
            "media_mb": round(media_bytes / (1024 * 1024), 2),
            "image_files": int(media_stats.get("image_count") or 0),
            "image_bytes": image_bytes,
            "image_mb": round(image_bytes / (1024 * 1024), 2),
            "audio_files": int(media_stats.get("audio_count") or 0),
            "audio_bytes": audio_bytes,
            "audio_mb": round(audio_bytes / (1024 * 1024), 2),
            "total_bytes": total_bytes,
            "total_mb": round(total_bytes / (1024 * 1024), 2),
        }

    async def run_health_check(self, *, probe_llm: bool = False) -> Dict[str, Any]:
        cfg = self.config_manager.config
        checks: List[Dict[str, Any]] = []

        # 1) SQLite 完整性与外键
        with self.db.conn_mgr.read() as conn:
            schema_version = get_schema_version(conn)
            integrity_row = conn.execute("PRAGMA integrity_check").fetchone()
            integrity_ok = bool(integrity_row and str(integrity_row[0]).lower() == "ok")
            fk_issues = conn.execute("PRAGMA foreign_key_check").fetchall()
            archive_issues = scan_archives(conn, self.paths, cfg.timezone, repair=False)
            summary_count = int(conn.execute("SELECT COUNT(*) FROM summaries").fetchone()[0])
            synthesis_count = int(conn.execute("SELECT COUNT(*) FROM syntheses").fetchone()[0])
            cross_count = conn.execute("SELECT COUNT(*) FROM cross_group_profiles").fetchone()[0]
            profile_count = int(conn.execute("SELECT COUNT(*) FROM member_profiles").fetchone()[0])
            msg_count = int(conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0])

        db_ok = integrity_ok and len(fk_issues) == 0 and schema_version == LATEST_SCHEMA_VERSION
        checks.append(
            {
                "key": "sqlite",
                "title": "SQLite 数据库完整性",
                "status": "ok" if db_ok else "error",
                "summary": f"Schema v{schema_version} · 完整性 {'正常' if integrity_ok else '异常'} · 外键冲突 {len(fk_issues)} 处",
                "detail": f"共索引 {msg_count} 条原始消息、{summary_count} 份日报归档、{synthesis_count} 份知识整合、{profile_count} 份群友画像、{cross_count} 份跨群总档案。",
                "action": None,
            }
        )

        # 2) Markdown 归档文件一致性
        issue_count = len(archive_issues)
        sample_issues = [f"#{k}: {v}" for k, v in list(archive_issues.items())[:5]]
        checks.append(
            {
                "key": "archives",
                "title": "Markdown 归档文件一致性",
                "status": "ok" if issue_count == 0 else "warn",
                "summary": "全部归档与数据库完全一致" if issue_count == 0 else f"发现 {issue_count} 处归档路径或内容漂移",
                "detail": "；".join(sample_issues) if sample_issues else f"已校验 {summary_count} 份日报、{synthesis_count} 份知识整合与 {profile_count} 份群友画像、{cross_count} 份跨群总档案。",
                "action": "repair_archives" if issue_count > 0 else None,
            }
        )

        # 3) 近 24 小时模型调用稳定性
        recent = self.db.tokens.get_recent_health_summary(hours=24)
        if recent["real_calls"] == 0:
            llm_stability_status = "ok"
            llm_stability_summary = "近 24 小时暂无模型调用"
        elif recent["error_calls"] == 0:
            llm_stability_status = "ok"
            llm_stability_summary = f"近 24 小时 {recent['ok_calls']} 次调用 100% 成功"
        elif recent["success_rate"] >= 85.0:
            llm_stability_status = "warn"
            llm_stability_summary = (
                f"近 24 小时成功率 {recent['success_rate']}%（成功 {recent['ok_calls']} / 失败 {recent['error_calls']}）"
            )
        else:
            llm_stability_status = "error"
            llm_stability_summary = (
                f"近 24 小时失败偏高：成功率仅 {recent['success_rate']}%（失败 {recent['error_calls']} 次）"
            )
        checks.append(
            {
                "key": "llm_stability",
                "title": "近 24 小时调用稳定性",
                "status": llm_stability_status,
                "summary": llm_stability_summary,
                "detail": f"重试 {recent['retried_calls']} 次 · 分段缓存命中 {recent['cache_hits']} 次。",
                "action": "view_errors" if recent["error_calls"] > 0 else None,
            }
        )

        # 4) 模型网关配置与可选实时探测
        llm_probe_info: Optional[Dict[str, Any]] = None
        if probe_llm:
            t0 = time.perf_counter()
            try:
                models = await self.llm_client.list_models(cfg.llm)
                latency_ms = int((time.perf_counter() - t0) * 1000)
                llm_probe_info = {
                    "ok": True,
                    "latency_ms": latency_ms,
                    "model_count": len(models),
                    "configured_model_available": (cfg.llm.model in models) if models else True,
                }
                model_warn = bool(models and cfg.llm.model not in models)
                checks.append(
                    {
                        "key": "llm_gateway",
                        "title": "模型网关实时连通性",
                        "status": "warn" if model_warn else "ok",
                        "summary": (
                            f"网关连通正常（{latency_ms} ms · {len(models)} 个可用模型）"
                            + ("，但当前主模型未在列表中" if model_warn else "")
                        ),
                        "detail": f"Base URL: {cfg.llm.base_url} · 主模型: {cfg.llm.model} · 超时: {cfg.llm.timeout_seconds}s",
                        "action": "open_settings" if model_warn else None,
                    }
                )
            except Exception as exc:
                latency_ms = int((time.perf_counter() - t0) * 1000)
                llm_probe_info = {"ok": False, "latency_ms": latency_ms, "error": str(exc)[:300]}
                checks.append(
                    {
                        "key": "llm_gateway",
                        "title": "模型网关实时连通性",
                        "status": "error",
                        "summary": f"网关探测失败（{latency_ms} ms）",
                        "detail": f"{cfg.llm.base_url} -> {str(exc)[:260]}",
                        "action": "open_settings",
                    }
                )
        else:
            checks.append(
                {
                    "key": "llm_gateway",
                    "title": "模型网关配置",
                    "status": "ok" if (cfg.llm.base_url and cfg.llm.model) else "warn",
                    "summary": f"主模型 {cfg.llm.model}" + (f" · Map: {cfg.llm.map_model}" if cfg.llm.map_model else ""),
                    "detail": f"Base URL: {cfg.llm.base_url} · 单次超时 {cfg.llm.timeout_seconds}s · 最大重试 {cfg.llm.max_retries} 次（可点击「含网关探测」实时测速）。",
                    "action": None,
                }
            )

        # 5) OneBot 与定时调度器
        ob = self.onebot_hub.get_status()
        sched_running = bool(getattr(self.scheduler, "_started", False))
        checks.append(
            {
                "key": "runtime",
                "title": "协议端与定时调度状态",
                "status": "ok" if ob.get("connected") else "info",
                "summary": (
                    f"OneBot 已连接（{ob.get('mode')}）· 定时调度{'运行中' if sched_running else '未启动'}"
                    if ob.get("connected")
                    else f"OneBot 未连接（{ob.get('configured_mode')}，可随时使用手动导入）· 定时调度{'运行中' if sched_running else '未启动'}"
                ),
                "detail": (
                    "大号只读保护已开启（禁止外发群消息）"
                    if ob.get("safe_readonly_mode", True)
                    else "注意：私聊自动回复已开启"
                ),
                "action": None,
            }
        )

        # 6) 分段缓存与磁盘占用
        storage = self._compute_storage_breakdown()
        cache_info = self._cache().list_entries(limit=1)
        cache_warn = cache_info["expired_files"] > 0 or cache_info["total_mb"] >= 20.0
        checks.append(
            {
                "key": "cache",
                "title": "分段断点缓存状态",
                "status": "warn" if cache_warn else "ok",
                "summary": f"{cache_info['total_files']} 个缓存片段（{cache_info['total_mb']} MB）· 过期 {cache_info['expired_files']} 个",
                "detail": f"本地总数据占用 {storage['total_mb']} MB（数据库 {storage['db_mb']} MB · 归档 {storage['archive_mb']} MB · 图片 {storage['media_mb']} MB · 缓存 {storage['cache_mb']} MB）。",
                "action": "cleanup_cache" if cache_warn else None,
            }
        )

        # 7) 本地聊天图片与语音收纳状态
        media_stats = self.db.media.get_stats()
        media_queue = (
            self.onebot_hub.media_service.get_queue_status()
            if getattr(self.onebot_hub, "media_service", None) is not None
            else {"pending_total": int(media_stats["pending_count"]), "in_flight": 0}
        )
        pillow_ok = MediaService.pillow_available()
        ffmpeg_ok = MediaService.ffmpeg_available()
        pilk_ok = MediaService.pilk_available()
        img_cnt = int(media_stats["image_count"])
        aud_cnt = int(media_stats["audio_count"])
        tx_cnt = int(media_stats.get("audio_transcribed_count") or 0)
        ready_cnt = int(media_stats.get("ready_count") or 0)
        pending_cnt = int(media_stats.get("pending_count") or 0)
        failed_cnt = int(media_stats.get("failed_count") or 0)
        queue_pending = int(media_queue.get("pending_total") or 0)
        if img_cnt > 0 or aud_cnt > 0 or storage["media_files"] > 0:
            media_summary = (
                f"已收纳 {img_cnt} 张图片（{storage['image_mb']} MB）· {aud_cnt} 条语音（{storage['audio_mb']} MB，已转文字 {tx_cnt} 条）"
                f" · 永久收藏 {media_stats['kept_count']} 项"
            )
        else:
            media_summary = f"暂未收纳聊天图片与语音（{storage['media_mb']} MB）"
        detail_parts = [
            f"状态分布：就绪(ready) {ready_cnt} · 队列待处理(pending) {pending_cnt} · 失败(failed) {failed_cnt}",
            "WebP 压缩已就绪" if pillow_ok else "未检测到 Pillow（原图降级保存）",
            f"语音转文字：{cfg.asr.mode}"
            + (f" ({cfg.asr.local_engine}/{cfg.asr.local_model})" if cfg.asr.mode == "local" else "")
            + (f" ({cfg.asr.api_model})" if cfg.asr.mode == "openai_api" else ""),
            f"转码工具：ffmpeg {'可用' if ffmpeg_ok else '未装'} / pilk {'可用' if pilk_ok else '未装'}",
        ]
        if queue_pending > 0:
            detail_parts.append(f"后台队列正在下载 {queue_pending} 项媒体")
        elif failed_cnt > 0:
            detail_parts.append(f"有 {failed_cnt} 项历史下载失败，可使用「补拉缺失图片/语音」重试")
        checks.append(
            {
                "key": "media",
                "title": "本地图片与语音收纳状态",
                "status": "ok",
                "summary": media_summary,
                "detail": " · ".join(detail_parts),
                "action": "backfill_media" if ob.get("connected") else None,
                "metrics": {
                    "ready_count": ready_cnt,
                    "pending_count": pending_cnt,
                    "failed_count": failed_cnt,
                    "queue_pending": queue_pending,
                },
            }
        )

        statuses = {c["status"] for c in checks}
        if "error" in statuses:
            overall = "error"
        elif "warn" in statuses:
            overall = "warn"
        else:
            overall = "healthy"

        return {
            "checked_at": int(time.time()),
            "overall": overall,
            "schema_version": schema_version,
            "archive_issue_count": issue_count,
            "probe_llm": llm_probe_info,
            "storage": storage,
            "media": {
                **media_stats,
                "queue_pending": queue_pending,
                "in_flight": int(media_queue.get("in_flight") or 0),
            },
            "recent_24h": recent,
            "checks": checks,
        }

    def repair_archives(self) -> Dict[str, Any]:
        tz = self.config_manager.config.timezone
        with self.db.conn_mgr.write() as conn:
            repaired = scan_archives(conn, self.paths, tz, repair=True)
            remaining = scan_archives(conn, self.paths, tz, repair=False)
        return {
            "ok": len(remaining) == 0,
            "repaired_count": len(repaired),
            "remaining_count": len(remaining),
            "repaired": {str(k): v for k, v in repaired.items()},
        }
