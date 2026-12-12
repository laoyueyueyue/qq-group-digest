from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional

import httpx

from app.config import CACHE_DIR, SUMMARY_STYLE_PRESETS, LLMConfig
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


def _format_request_error(exc: Exception, timeout_seconds: int, base_url: str) -> str:
    """将 httpx / 网络异常转为可读中文错误，避免 ReadTimeout('') 等空字符串报错。"""
    if isinstance(exc, httpx.ReadTimeout):
        return (
            f"等待模型响应超时（>{timeout_seconds} 秒无新数据返回，客户端已断开导致 Magpie 显示 499 已取消）；"
            f"若使用深度思考/慢速模型，请在设置中调大「单次请求超时」秒数"
        )
    if isinstance(exc, httpx.ConnectTimeout):
        return f"连接 Magpie 超时 ({base_url})，请确认 Magpie 服务已启动"
    if isinstance(exc, httpx.ConnectError):
        return f"无法连接到 Magpie ({base_url})，请确认 Magpie 已启动且端口正确"
    if isinstance(exc, httpx.RemoteProtocolError):
        detail = str(exc).strip()
        return f"上游连接被中途断开 ({detail or 'RemoteProtocolError'})"
    detail = str(exc).strip()
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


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

        # 使用流式 SSE 接收，避免深度思考模型（如 gpt-6.3-astra / deepseek-reasoner）
        # 生成耗时较长时因长时间无字节返回触发 ReadTimeout（Magpie 侧表现为 499 已取消）。
        body: Dict[str, Any] = {
            "model": cfg.model,
            "messages": messages,
            "temperature": cfg.temperature,
            "max_tokens": max_tokens_override or cfg.max_tokens,
            "stream": True,
        }

        read_timeout = max(30.0, float(cfg.timeout_seconds))
        client_timeout = httpx.Timeout(connect=20.0, read=read_timeout, write=30.0, pool=20.0)

        last_err_text = ""
        for attempt in range(1, cfg.max_retries + 1):
            t0 = time.perf_counter()
            try:
                content_parts: List[str] = []
                reasoning_parts: List[str] = []
                prompt_tokens = 0
                completion_tokens = 0
                total_tokens = 0
                used_model = cfg.model

                async with httpx.AsyncClient(timeout=client_timeout, trust_env=False) as client:
                    async with client.stream("POST", url, headers=headers, json=body) as resp:
                        if resp.status_code in (429, 500, 502, 503, 504):
                            raw_err = (await resp.aread()).decode("utf-8", errors="ignore")
                            raise httpx.HTTPStatusError(
                                f"上游返回状态码 {resp.status_code}: {raw_err[:300]}",
                                request=resp.request,
                                response=resp,
                            )
                        if resp.status_code >= 400:
                            raw_err = (await resp.aread()).decode("utf-8", errors="ignore")
                            raise RuntimeError(f"模型接口请求失败 (HTTP {resp.status_code}): {raw_err[:400]}")

                        ctype = (resp.headers.get("content-type") or "").lower()
                        if "text/event-stream" in ctype:
                            async for raw_line in resp.aiter_lines():
                                line = raw_line.strip()
                                if not line or not line.startswith("data:"):
                                    continue
                                data_str = line[5:].strip()
                                if data_str == "[DONE]":
                                    break
                                try:
                                    chunk_obj = json.loads(data_str)
                                except Exception:
                                    continue

                                if chunk_obj.get("model"):
                                    used_model = str(chunk_obj["model"])
                                usage = chunk_obj.get("usage")
                                if isinstance(usage, dict):
                                    if usage.get("prompt_tokens") is not None:
                                        prompt_tokens = int(usage.get("prompt_tokens") or 0)
                                    if usage.get("completion_tokens") is not None:
                                        completion_tokens = int(usage.get("completion_tokens") or 0)
                                    if usage.get("total_tokens") is not None:
                                        total_tokens = int(usage.get("total_tokens") or 0)

                                choices = chunk_obj.get("choices") or []
                                if not choices:
                                    continue
                                delta = choices[0].get("delta") or choices[0].get("message") or {}
                                if delta.get("content"):
                                    content_parts.append(str(delta["content"]))
                                if delta.get("reasoning_content"):
                                    reasoning_parts.append(str(delta["reasoning_content"]))
                        else:
                            # 兼容部分忽略 stream=True、直接返回标准 JSON 的代理
                            raw_bytes = await resp.aread()
                            data = json.loads(raw_bytes.decode("utf-8"))
                            choices = data.get("choices") or []
                            if not choices:
                                raise RuntimeError(f"模型未返回有效内容: {str(data)[:300]}")
                            msg = choices[0].get("message") or {}
                            if msg.get("content"):
                                content_parts.append(str(msg["content"]))
                            if msg.get("reasoning_content"):
                                reasoning_parts.append(str(msg["reasoning_content"]))
                            usage = data.get("usage") or {}
                            prompt_tokens = int(usage.get("prompt_tokens") or 0)
                            completion_tokens = int(usage.get("completion_tokens") or 0)
                            total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
                            used_model = str(data.get("model") or cfg.model)

                duration_ms = int((time.perf_counter() - t0) * 1000)
                content = "".join(content_parts).strip()
                if not content and reasoning_parts:
                    content = "".join(reasoning_parts).strip()
                if not content:
                    raise httpx.RemoteProtocolError("模型返回内容为空（流式响应未包含有效正文）")

                if total_tokens <= 0 and (prompt_tokens > 0 or completion_tokens > 0):
                    total_tokens = prompt_tokens + completion_tokens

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
                last_err_text = _format_request_error(exc, int(read_timeout), base)
                wait_sec = min(16, 2 ** attempt)
                logger.warning(
                    "LLM 请求失败 (第 %d/%d 次): %s，%ds 后重试",
                    attempt,
                    cfg.max_retries,
                    last_err_text,
                    wait_sec,
                )
                if attempt < cfg.max_retries:
                    await asyncio.sleep(wait_sec)
            except Exception:
                raise

        raise RuntimeError(f"连续 {cfg.max_retries} 次调用模型失败：{last_err_text}")

    @staticmethod
    def build_extra_instructions(
        custom_focus: str = "",
        summary_style: str = "auto",
        allowed_senders_count: int = 0,
    ) -> str:
        """组合群专属风格预设、成员白名单自动 Q&A 模式提示与专属关注点。"""
        blocks: List[str] = []
        style_key = (summary_style or "auto").strip().lower()
        preset = SUMMARY_STYLE_PRESETS.get(style_key)

        if preset and preset.get("prompt"):
            blocks.append(f"### 本群专属总结风格要求（{preset['label']}）\n{preset['prompt']}")

        if allowed_senders_count > 0:
            if style_key == "auto":
                # 开启成员白名单且处于自动适配模式时，自动切入「核心人物观点 / Q&A 语录」指导
                kol_prompt = (SUMMARY_STYLE_PRESETS.get("kol_qa") or {}).get("prompt", "")
                blocks.append(
                    f"### 成员白名单模式自动适配（仅聚焦 {allowed_senders_count} 位核心发言人）\n"
                    f"当前记录已按成员白名单过滤，并保留了核心发言人引用回复他人的原文摘要。\n{kol_prompt}"
                )
            elif style_key != "kol_qa":
                blocks.append(
                    f"### 成员白名单模式说明（仅聚焦 {allowed_senders_count} 位核心发言人）\n"
                    "当前记录已按成员白名单过滤，并保留了引用回复他人的原文摘要；"
                    "遇到 `(回复「某某: ...」)` 时请清晰还原 Q&A 因果，不要虚构多方群友辩论或硬凑闲聊板块。"
                )

        if custom_focus and custom_focus.strip():
            blocks.append(f"### 本群专属关注重点\n{custom_focus.strip()}")

        return ("\n\n" + "\n\n".join(blocks)) if blocks else ""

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
        summary_style: str = "auto",
        allowed_senders_count: int = 0,
        on_progress: Optional[ProgressCallback] = None,
    ) -> LLMResult:
        """
        对清洗并分段后的聊天记录进行总结：
        - 1 个片段：直接一次生成完整结构化日报
        - 多个片段：采用带本地断点缓存的 Map-Reduce 提炼再合并去重
        """
        focus_note = self.build_extra_instructions(
            custom_focus=custom_focus,
            summary_style=summary_style,
            allowed_senders_count=allowed_senders_count,
        )
        total_prompt = 0
        total_completion = 0
        total_tokens = 0
        total_duration = 0
        used_model = cfg.model

        # 单段直接总结
        if len(chunks) == 1:
            if on_progress:
                on_progress("summarizing", 1, 1, f"正在调用 {cfg.model} 生成结构化总结...")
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

        # 多段 Map-Reduce（支持双模型分工：Map 用便宜快模型干粗活，Reduce 用主模型写终稿）
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        partials: List[str] = []
        total_steps = len(chunks) + 1
        effective_map_model = (cfg.map_model or "").strip() or cfg.model
        map_cfg = cfg.model_copy(update={"model": effective_map_model})

        for idx, chunk in enumerate(chunks, start=1):
            cache_key = hashlib.sha1(
                f"{map_cfg.model}|{map_prompt}|{summary_style}|{int(allowed_senders_count > 0)}|{custom_focus}|{chunk}".encode("utf-8")
            ).hexdigest()
            cache_file = CACHE_DIR / f"{cache_key}.txt"

            if cache_file.exists():
                if on_progress:
                    on_progress("map_cache", idx, total_steps, f"分段 {idx}/{len(chunks)} 命中缓存，跳过重复消费...")
                partials.append(cache_file.read_text(encoding="utf-8"))
                continue

            if on_progress:
                on_progress("map", idx, total_steps, f"正在用 {map_cfg.model} 提炼第 {idx}/{len(chunks)} 段群聊干货...")

            user_content = (
                f"群聊名称：{group_name}\n"
                f"当前片段：第 {idx}/{len(chunks)} 段（总时间范围：{time_range_label}）\n\n"
                f"```text\n{chunk}\n```"
            )
            res = await self.chat_completion(
                cfg=map_cfg,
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

        # Reduce 阶段：按主题聚类去重（使用主模型写终稿）
        if on_progress:
            on_progress("reduce", total_steps, total_steps, f"正在用 {cfg.model} 合并全部 {len(chunks)} 段素材，生成终稿日报...")

        combined_notes = "\n\n---\n\n".join(
            f"### 【片段 {i} 提炼笔记】\n{note}" for i, note in enumerate(partials, start=1)
        )
        reduce_user = (
            f"群聊名称：{group_name}\n"
            f"时间范围：{time_range_label}\n"
            f"以下为按时间顺序预先整理出的群聊素材（共 {len(chunks)} 段）。\n"
            f"请你**按主题合并去重**（跨段同一话题请整合成一个主题，不要按时间片段机械罗列），"
            f"直接输出面向读者的最终精读简报（**不要**在正文中提及“分段/笔记/原始消息总数未提供”等内部整理过程，也不要输出 `#` 一级标题）：\n\n"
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

        reduce_model = final_res.model or used_model or cfg.model
        model_label = (
            f"{reduce_model} (Map: {effective_map_model})"
            if effective_map_model != cfg.model
            else reduce_model
        )
        return LLMResult(
            content=final_res.content,
            model=model_label,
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
