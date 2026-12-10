from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional

import httpx

from app.config import CACHE_DIR, LLMConfig
from app.database import Database

logger = logging.getLogger("qq_digest.llm")

ProgressCallback = Callable[[str, int, int, str], None]


@dataclass
class LLMResult:
    content: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    duration_ms: int = 0


def _normalize_base_url(base_url: str) -> str:
    url = base_url.strip().rstrip("/")
    if not url:
        return "http://127.0.0.1:3425/v1"
    return url


def _build_headers(api_key: str) -> Dict[str, str]:
    headers = {"Content-Type": "application/json"}
    key = (api_key or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


class LLMClient:
    """面向 Magpie / OpenAI 兼容接口的异步调用客户端，带指数退避重试、断点缓存与 Token 统计。"""

    def __init__(self, db: Database):
        self.db = db

    async def list_models(self, cfg: LLMConfig) -> List[str]:
        base = _normalize_base_url(cfg.base_url)
        url = f"{base}/models"
        async with httpx.AsyncClient(timeout=20.0, trust_env=False) as client:
            resp = await client.get(url, headers=_build_headers(cfg.api_key))
            resp.raise_for_status()
            payload = resp.json()

        raw_list = payload.get("data") if isinstance(payload, dict) else payload
        models: List[str] = []
        if isinstance(raw_list, list):
            for item in raw_list:
                if isinstance(item, dict) and item.get("id"):
                    models.append(str(item["id"]))
                elif isinstance(item, str):
                    models.append(item)
        return sorted(set(models))

    async def test_connection(self, cfg: LLMConfig) -> Dict[str, Any]:
        res = await self.chat_completion(
            cfg=cfg,
            messages=[
                {"role": "system", "content": "你是一个连接测试助手。"},
                {"role": "user", "content": "请只回复 OK 两个字母。"},
            ],
            task_type="test",
            group_id="",
            max_tokens_override=32,
        )
        return {
            "ok": True,
            "model": res.model,
            "reply": res.content.strip()[:100],
            "duration_ms": res.duration_ms,
            "total_tokens": res.total_tokens,
        }

    async def chat_completion(
        self,
        cfg: LLMConfig,
        messages: List[Dict[str, str]],
        task_type: str = "summary",
        group_id: str = "",
        max_tokens_override: Optional[int] = None,
    ) -> LLMResult:
        base = _normalize_base_url(cfg.base_url)
        url = f"{base}/chat/completions"
        headers = _build_headers(cfg.api_key)

        body: Dict[str, Any] = {
            "model": cfg.model,
            "messages": messages,
            "temperature": cfg.temperature,
            "max_tokens": max_tokens_override or cfg.max_tokens,
            "stream": False,
        }

        last_err: Optional[Exception] = None
        for attempt in range(1, cfg.max_retries + 1):
            t0 = time.perf_counter()
            try:
                async with httpx.AsyncClient(timeout=float(cfg.timeout_seconds), trust_env=False) as client:
                    resp = await client.post(url, headers=headers, json=body)
                duration_ms = int((time.perf_counter() - t0) * 1000)

                if resp.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError(
                        f"上游返回状态码 {resp.status_code}: {resp.text[:300]}",
                        request=resp.request,
                        response=resp,
                    )
                if resp.status_code >= 400:
                    raise RuntimeError(f"模型接口请求失败 (HTTP {resp.status_code}): {resp.text[:400]}")

                data = resp.json()
                choices = data.get("choices") or []
                if not choices:
                    raise RuntimeError(f"模型未返回有效内容: {str(data)[:300]}")

                msg = choices[0].get("message") or {}
                content = str(msg.get("content") or "").strip()
                if not content and msg.get("reasoning_content"):
                    content = str(msg.get("reasoning_content")).strip()

                usage = data.get("usage") or {}
                prompt_tokens = int(usage.get("prompt_tokens") or 0)
                completion_tokens = int(usage.get("completion_tokens") or 0)
                total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
                used_model = str(data.get("model") or cfg.model)

                self.db.record_token_usage(
                    task_type=task_type,
                    group_id=group_id,
                    model=used_model,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                    duration_ms=duration_ms,
                )

                return LLMResult(
                    content=content,
                    model=used_model,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                    duration_ms=duration_ms,
                )
            except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_err = exc
                wait_sec = min(16, 2 ** attempt)
                logger.warning(
                    "LLM 请求失败 (第 %d/%d 次): %s，%ds 后重试",
                    attempt,
                    cfg.max_retries,
                    exc,
                    wait_sec,
                )
                if attempt < cfg.max_retries:
                    await asyncio.sleep(wait_sec)
            except Exception:
                raise

        raise RuntimeError(f"连续 {cfg.max_retries} 次调用模型失败，请检查 Magpie 代理或网络状态：{last_err}")

    async def summarize_chunks(
        self,
        cfg: LLMConfig,
        group_id: str,
        group_name: str,
        time_range_label: str,
        chunks: List[str],
        summary_prompt: str,
        map_prompt: str,
        custom_focus: str = "",
        on_progress: Optional[ProgressCallback] = None,
    ) -> LLMResult:
        """
        对清洗并分段后的聊天记录进行总结：
        - 1 个片段：直接一次生成完整结构化日报
        - 多个片段：采用带本地断点缓存的 Map-Reduce 提炼再合并去重
        """
        focus_note = f"\n\n### 本群专属关注重点\n{custom_focus.strip()}" if custom_focus.strip() else ""
        total_prompt = 0
        total_completion = 0
        total_tokens = 0
        total_duration = 0
        used_model = cfg.model

        # 单段直接总结
        if len(chunks) == 1:
            if on_progress:
                on_progress("summarizing", 1, 1, "正在调用 DeepSeek 生成结构化总结...")
            user_content = (
                f"群聊名称：{group_name}\n"
                f"时间范围：{time_range_label}\n"
                f"以下是清洗后的群聊记录：\n\n"
                f"```text\n{chunks[0]}\n```"
            )
            res = await self.chat_completion(
                cfg=cfg,
                messages=[
                    {"role": "system", "content": summary_prompt + focus_note},
                    {"role": "user", "content": user_content},
                ],
                task_type="summary_direct",
                group_id=group_id,
            )
            return res

        # 多段 Map-Reduce（带分段磁盘缓存，避免中途代理超时重跑浪费额度）
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        partials: List[str] = []
        total_steps = len(chunks) + 1

        for idx, chunk in enumerate(chunks, start=1):
            cache_key = hashlib.sha1(
                f"{cfg.model}|{map_prompt}|{custom_focus}|{chunk}".encode("utf-8")
            ).hexdigest()
            cache_file = CACHE_DIR / f"{cache_key}.txt"

            if cache_file.exists():
                if on_progress:
                    on_progress("map_cache", idx, total_steps, f"分段 {idx}/{len(chunks)} 命中缓存，跳过重复消费...")
                partials.append(cache_file.read_text(encoding="utf-8"))
                continue

            if on_progress:
                on_progress("map", idx, total_steps, f"正在提炼第 {idx}/{len(chunks)} 段群聊干货...")

            user_content = (
                f"群聊名称：{group_name}\n"
                f"当前片段：第 {idx}/{len(chunks)} 段（总时间范围：{time_range_label}）\n\n"
                f"```text\n{chunk}\n```"
            )
            res = await self.chat_completion(
                cfg=cfg,
                messages=[
                    {"role": "system", "content": map_prompt + focus_note},
                    {"role": "user", "content": user_content},
                ],
                task_type="summary_map",
                group_id=group_id,
            )
            partials.append(res.content)
            cache_file.write_text(res.content, encoding="utf-8")

            total_prompt += res.prompt_tokens
            total_completion += res.completion_tokens
            total_tokens += res.total_tokens
            total_duration += res.duration_ms
            used_model = res.model

        # Reduce 阶段：按主题聚类去重
        if on_progress:
            on_progress("reduce", total_steps, total_steps, "正在合并全部片段，按主题聚类生成最终日报...")

        combined_notes = "\n\n---\n\n".join(
            f"### 【片段 {i} 提炼笔记】\n{note}" for i, note in enumerate(partials, start=1)
        )
        reduce_user = (
            f"群聊名称：{group_name}\n"
            f"时间范围：{time_range_label}\n"
            f"说明：当天聊天记录较长，已拆分为 {len(chunks)} 个片段并预先提炼成以下笔记。\n"
            f"请你**按主题合并去重**（跨片段的同一话题请整合在一起，不要按时间片段机械罗列），"
            f"保留最精华的观点、工具链接和群友原话引用，输出最终的完整日报：\n\n"
            f"{combined_notes}"
        )
        final_res = await self.chat_completion(
            cfg=cfg,
            messages=[
                {"role": "system", "content": summary_prompt + focus_note},
                {"role": "user", "content": reduce_user},
            ],
            task_type="summary_reduce",
            group_id=group_id,
        )

        return LLMResult(
            content=final_res.content,
            model=final_res.model or used_model,
            prompt_tokens=total_prompt + final_res.prompt_tokens,
            completion_tokens=total_completion + final_res.completion_tokens,
            total_tokens=total_tokens + final_res.total_tokens,
            duration_ms=total_duration + final_res.duration_ms,
        )

    async def answer_question(
        self,
        cfg: LLMConfig,
        group_id: str,
        group_name: str,
        question: str,
        context_text: str,
    ) -> LLMResult:
        system_prompt = (
            "你是一个专业的 QQ 群聊记录检索问答助手。\n"
            "请严格基于提供的近 7 天群聊原始记录回答用户的问题：\n"
            "1. 直接给出清晰、准确的结论，涉及工具/链接/步骤/参数时完整列出。\n"
            "2. 用 `>` 引用相关的群友原话并注明昵称和时间。\n"
            "3. 如果记录里确实没有相关信息，请诚实说明“在最近 7 天的群聊记录中未找到相关讨论”，严禁胡编。"
        )
        user_content = (
            f"群聊名称：{group_name}\n"
            f"用户问题：{question}\n\n"
            f"以下是检索到的相关群聊记录：\n```text\n{context_text}\n```"
        )
        return await self.chat_completion(
            cfg=cfg,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            task_type="qa",
            group_id=group_id,
        )
