from __future__ import annotations

from pathlib import Path
from typing import Any, AsyncIterator, Callable, Dict, List, Optional

from app.config import CACHE_DIR, LLMConfig
from app.database import Database
from app.llm.cache import ChunkCache
from app.llm.pipeline import SummarizationPipeline, build_extra_instructions
from app.llm.transport import LLMTransport
from app.llm.types import LLMResult, LLMStreamEvent, ProgressCallback
from app.prompts.defaults import build_qa_system_prompt


class LLMClient:
    """
    面向业务层的 LLM 门面：
    组合纯传输层 LLMTransport + 分段缓存 ChunkCache + Map-Reduce 管线 SummarizationPipeline，
    同时对外暴露同步汇总与实时 SSE 流式生成器接口。
    """

    def __init__(self, db: Optional[Database] = None, cache_dir: Optional[Path] = None):
        self.db = db
        self.cache_dir = cache_dir
        on_call_event = self._record_call_event if db is not None else None
        self.transport = LLMTransport(on_call_event=on_call_event)

    def _record_call_event(self, event: Dict[str, Any]) -> None:
        if self.db is None:
            return
        self.db.record_token_usage(
            task_type=event["task_type"],
            group_id=event["group_id"],
            model=event["model"],
            prompt_tokens=event["prompt_tokens"],
            completion_tokens=event["completion_tokens"],
            total_tokens=event["total_tokens"],
            duration_ms=event["duration_ms"],
            status=event.get("status", "ok"),
            ttft_ms=event.get("ttft_ms", 0),
            retries=event.get("retries", 0),
            error_type=event.get("error_type", ""),
            error_message=event.get("error_message", ""),
            cache_hit=bool(event.get("cache_hit", False)),
        )

    def _record_cache_hit(self, task_type: str, group_id: str, model: str) -> None:
        if self.db is None:
            return
        self.db.record_token_usage(
            task_type=task_type,
            group_id=group_id,
            model=model,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            duration_ms=0,
            status="cache_hit",
            cache_hit=True,
        )

    def _effective_cache(self) -> ChunkCache:
        return ChunkCache(self.cache_dir if self.cache_dir is not None else CACHE_DIR)

    async def list_models(self, cfg: LLMConfig) -> List[str]:
        return await self.transport.list_models(cfg)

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

    async def stream_chat_completion(
        self,
        cfg: LLMConfig,
        messages: List[Dict[str, str]],
        task_type: str = "summary",
        group_id: str = "",
        max_tokens_override: Optional[int] = None,
    ) -> AsyncIterator[LLMStreamEvent]:
        async for ev in self.transport.stream_chat_completion(
            cfg=cfg,
            messages=messages,
            task_type=task_type,
            group_id=group_id,
            max_tokens_override=max_tokens_override,
        ):
            yield ev

    async def chat_completion(
        self,
        cfg: LLMConfig,
        messages: List[Dict[str, str]],
        task_type: str = "summary",
        group_id: str = "",
        max_tokens_override: Optional[int] = None,
    ) -> LLMResult:
        return await self.transport.chat_completion(
            cfg=cfg,
            messages=messages,
            task_type=task_type,
            group_id=group_id,
            max_tokens_override=max_tokens_override,
        )

    @staticmethod
    def build_extra_instructions(
        custom_focus: str = "",
        summary_style: str = "auto",
        allowed_senders_count: int = 0,
    ) -> str:
        return build_extra_instructions(
            custom_focus=custom_focus,
            summary_style=summary_style,
            allowed_senders_count=allowed_senders_count,
        )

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
        append_citation_instruction: bool = True,
        task_type_prefix: str = "summary",
        map_concurrency: int = 1,
        on_progress: Optional[ProgressCallback] = None,
        should_cancel: Optional[Callable[[], bool]] = None,
    ) -> LLMResult:
        pipeline = SummarizationPipeline(
            chat_completion_fn=self.chat_completion,
            cache=self._effective_cache(),
            on_cache_hit=self._record_cache_hit if self.db is not None else None,
        )
        return await pipeline.summarize_chunks(
            cfg=cfg,
            group_id=group_id,
            group_name=group_name,
            time_range_label=time_range_label,
            chunks=chunks,
            summary_prompt=summary_prompt,
            map_prompt=map_prompt,
            custom_focus=custom_focus,
            summary_style=summary_style,
            allowed_senders_count=allowed_senders_count,
            append_citation_instruction=append_citation_instruction,
            task_type_prefix=task_type_prefix,
            map_concurrency=map_concurrency,
            on_progress=on_progress,
            should_cancel=should_cancel,
        )

    async def answer_question(
        self,
        cfg: LLMConfig,
        group_id: str,
        group_name: str,
        question: str,
        context_text: str,
        retention_days: int = 15,
        context_mode: str = "chat_strict",
    ) -> LLMResult:
        system_prompt = build_qa_system_prompt(
            context_mode=context_mode, retention_days=retention_days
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
