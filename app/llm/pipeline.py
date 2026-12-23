from __future__ import annotations

import asyncio
from typing import Callable, List, Optional, Tuple

from app.config import LLMConfig
from app.llm.cache import ChunkCache
from app.llm.types import LLMResult, ProgressCallback
from app.prompts.defaults import SUMMARY_STYLE_PRESETS
from app.services.task_manager import TaskCancelledError

MAX_MAP_CONCURRENCY = 6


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


class SummarizationPipeline:
    """单段直接总结与多段 Map-Reduce（带断点缓存与中途取消）编排管线。"""

    def __init__(self, chat_completion_fn, cache: ChunkCache, on_cache_hit: Optional[Callable[[str, str, str], None]] = None):
        self._chat_completion = chat_completion_fn
        self.cache = cache
        self._on_cache_hit = on_cache_hit

    async def summarize_chunks(
        self,
        *,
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
        if should_cancel and should_cancel():
            raise TaskCancelledError("已手动停止总结任务")

        focus_note = build_extra_instructions(
            custom_focus=custom_focus,
            summary_style=summary_style,
            allowed_senders_count=allowed_senders_count,
        )
        # 对已保存的自定义提示词同样生效，Map 提示词也参与分段缓存键。
        if append_citation_instruction:
            citation_instruction = (
                "\n\n关键结论如有明确依据，请在对应观点下方单独一行注明来源，格式严格为"
                " > 「连续逐字原文」 —— 昵称 (HH:MM)。保留原昵称和时间，原文取 8~160 字，"
                "不得改写、拼接或引用回复预览。缺少可靠原话就省略，禁止编造。"
            )
            summary_prompt += citation_instruction
            map_prompt += citation_instruction
        total_prompt = 0
        total_completion = 0
        total_tokens = 0
        total_duration = 0
        used_model = cfg.model

        # 单段直接总结
        if len(chunks) == 1:
            if on_progress:
                on_progress("summarizing", 1, 1, f"正在调用 {cfg.model} 生成结构化总结...")
            if task_type_prefix == "summary":
                material_label = "清洗后的群聊记录"
            elif task_type_prefix == "member_profile":
                material_label = "目标群友的清洗发言与互动上下文"
            else:
                material_label = "待整合的历史素材"
            user_content = (
                f"群聊名称：{group_name}\n"
                f"时间范围：{time_range_label}\n"
                f"以下是{material_label}：\n\n"
                f"```text\n{chunks[0]}\n```"
            )
            return await self._chat_completion(
                cfg=cfg,
                messages=[
                    {"role": "system", "content": summary_prompt + focus_note},
                    {"role": "user", "content": user_content},
                ],
                task_type=f"{task_type_prefix}_direct",
                group_id=group_id,
            )

        # 多段 Map-Reduce（支持双模型分工 + 断点缓存 + 可控分段并发 + 中途安全停止）
        partials: List[Optional[str]] = [None] * len(chunks)
        total_steps = len(chunks) + 1
        effective_map_model = (cfg.map_model or "").strip() or cfg.model
        map_cfg = cfg.model_copy(update={"model": effective_map_model})
        effective_map_conc = max(1, min(MAX_MAP_CONCURRENCY, int(map_concurrency or 1)))

        if effective_map_conc <= 1:
            for idx, chunk in enumerate(chunks, start=1):
                if should_cancel and should_cancel():
                    raise TaskCancelledError(
                        f"已手动停止总结（已完成 {idx - 1}/{len(chunks)} 段提炼并已写入缓存，下次重跑可秒过）"
                    )
                cache_key = self.cache.build_key(
                    model=map_cfg.model,
                    map_prompt=map_prompt,
                    summary_style=summary_style,
                    whitelist_active=allowed_senders_count > 0,
                    custom_focus=custom_focus,
                    chunk=chunk,
                )
                cached = self.cache.get(cache_key)
                if cached is not None:
                    if self._on_cache_hit is not None:
                        try:
                            self._on_cache_hit(f"{task_type_prefix}_map", group_id, map_cfg.model)
                        except Exception:
                            pass
                    if on_progress:
                        on_progress("map_cache", idx, total_steps, f"分段 {idx}/{len(chunks)} 命中缓存，跳过重复消费...")
                    partials[idx - 1] = cached
                    continue

                if on_progress:
                    on_progress("map", idx, total_steps, f"正在用 {map_cfg.model} 提炼第 {idx}/{len(chunks)} 段群聊干货...")

                user_content = (
                    f"群聊名称：{group_name}\n"
                    f"当前片段：第 {idx}/{len(chunks)} 段（总时间范围：{time_range_label}）\n\n"
                    f"```text\n{chunk}\n```"
                )
                res = await self._chat_completion(
                    cfg=map_cfg,
                    messages=[
                        {"role": "system", "content": map_prompt + focus_note},
                        {"role": "user", "content": user_content},
                    ],
                    task_type=f"{task_type_prefix}_map",
                    group_id=group_id,
                )
                partials[idx - 1] = res.content
                self.cache.set(cache_key, res.content)

                total_prompt += res.prompt_tokens
                total_completion += res.completion_tokens
                total_tokens += res.total_tokens
                total_duration += res.duration_ms
                used_model = res.model
        else:
            completed_chunks = 0
            uncached: List[Tuple[int, str, str]] = []
            for idx, chunk in enumerate(chunks, start=1):
                if should_cancel and should_cancel():
                    raise TaskCancelledError(
                        f"已手动停止总结（已完成 {completed_chunks}/{len(chunks)} 段提炼并已写入缓存，下次重跑可秒过）"
                    )
                cache_key = self.cache.build_key(
                    model=map_cfg.model,
                    map_prompt=map_prompt,
                    summary_style=summary_style,
                    whitelist_active=allowed_senders_count > 0,
                    custom_focus=custom_focus,
                    chunk=chunk,
                )
                cached = self.cache.get(cache_key)
                if cached is not None:
                    if self._on_cache_hit is not None:
                        try:
                            self._on_cache_hit(f"{task_type_prefix}_map", group_id, map_cfg.model)
                        except Exception:
                            pass
                    partials[idx - 1] = cached
                    completed_chunks += 1
                    if on_progress:
                        on_progress(
                            "map_cache",
                            completed_chunks,
                            total_steps,
                            f"分段 {idx}/{len(chunks)} 命中缓存，跳过重复消费...",
                        )
                else:
                    uncached.append((idx, chunk, cache_key))

            if uncached:
                sem = asyncio.Semaphore(effective_map_conc)
                active_indices: List[int] = []

                async def _process_chunk(idx: int, chunk: str, cache_key: str) -> None:
                    nonlocal total_prompt, total_completion, total_tokens, total_duration, used_model, completed_chunks
                    if should_cancel and should_cancel():
                        raise TaskCancelledError(
                            f"已手动停止总结（已完成 {completed_chunks}/{len(chunks)} 段提炼并已写入缓存，下次重跑可秒过）"
                        )
                    async with sem:
                        if should_cancel and should_cancel():
                            raise TaskCancelledError(
                                f"已手动停止总结（已完成 {completed_chunks}/{len(chunks)} 段提炼并已写入缓存，下次重跑可秒过）"
                            )
                        active_indices.append(idx)
                        try:
                            if on_progress:
                                active_label = "、".join(f"第{i}段" for i in sorted(active_indices)[:4])
                                on_progress(
                                    "map",
                                    completed_chunks,
                                    total_steps,
                                    f"正在用 {map_cfg.model} 并行提炼 {active_label}（已完成 {completed_chunks}/{len(chunks)} 段）...",
                                )
                            user_content = (
                                f"群聊名称：{group_name}\n"
                                f"当前片段：第 {idx}/{len(chunks)} 段（总时间范围：{time_range_label}）\n\n"
                                f"```text\n{chunk}\n```"
                            )
                            res = await self._chat_completion(
                                cfg=map_cfg,
                                messages=[
                                    {"role": "system", "content": map_prompt + focus_note},
                                    {"role": "user", "content": user_content},
                                ],
                                task_type=f"{task_type_prefix}_map",
                                group_id=group_id,
                            )
                            partials[idx - 1] = res.content
                            self.cache.set(cache_key, res.content)

                            total_prompt += res.prompt_tokens
                            total_completion += res.completion_tokens
                            total_tokens += res.total_tokens
                            total_duration += res.duration_ms
                            used_model = res.model
                            completed_chunks += 1

                            if should_cancel and should_cancel():
                                raise TaskCancelledError(
                                    f"已手动停止总结（已完成 {completed_chunks}/{len(chunks)} 段提炼并已写入缓存，下次重跑可秒过）"
                                )
                        finally:
                            if idx in active_indices:
                                active_indices.remove(idx)

                tasks = [asyncio.create_task(_process_chunk(idx, chunk, key)) for idx, chunk, key in uncached]
                pending = set(tasks)
                first_exc: Optional[BaseException] = None
                try:
                    while pending:
                        done, pending = await asyncio.wait(
                            pending,
                            timeout=0.15,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        for t in done:
                            if t.cancelled():
                                continue
                            exc = t.exception()
                            if exc is not None and first_exc is None:
                                first_exc = exc
                        if first_exc is not None or (should_cancel and should_cancel()):
                            for p in pending:
                                p.cancel()
                            if pending:
                                await asyncio.gather(*pending, return_exceptions=True)
                            if first_exc is not None:
                                raise first_exc
                            raise TaskCancelledError(
                                f"已手动停止总结（已完成 {completed_chunks}/{len(chunks)} 段提炼并已写入缓存，下次重跑可秒过）"
                            )
                except asyncio.CancelledError:
                    for t in tasks:
                        if not t.done():
                            t.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    raise

        if should_cancel and should_cancel():
            raise TaskCancelledError(
                f"已手动停止总结（全部 {len(chunks)} 段提炼已缓存，下次重跑可直接进入终稿合并）"
            )

        if on_progress:
            on_progress(
                "reduce",
                total_steps,
                total_steps,
                f"正在用 {cfg.model} 合并全部 {len(chunks)} 段素材，生成终稿日报...",
            )

        combined_notes = "\n\n---\n\n".join(
            f"### 【片段 {i} 提炼笔记】\n{note or ''}" for i, note in enumerate(partials, start=1)
        )
        if task_type_prefix == "member_profile":
            reduce_goal = (
                f"以下为按时间顺序预先提炼出的目标群友线索笔记（共 {len(chunks)} 段）。\n"
                f"请你按人物维度合并去重、保留原话出处与变更轨迹，"
                f"严格按系统提示的定界格式直接输出最终群友画像（**不要**提及“分段/笔记/精选1”等内部过程）：\n\n"
            )
        else:
            reduce_goal = (
                f"以下为按时间顺序预先整理出的群聊素材（共 {len(chunks)} 段）。\n"
                f"请你**按主题合并去重**（跨段同一话题请整合成一个主题，不要按时间片段机械罗列），"
                f"直接输出面向读者的最终精读简报（**不要**在正文中提及“分段/笔记/原始消息总数未提供”等内部整理过程，也不要输出 `#` 一级标题）：\n\n"
            )
        reduce_user = (
            f"群聊名称：{group_name}\n"
            f"时间范围：{time_range_label}\n"
            f"{reduce_goal}"
            f"{combined_notes}"
        )
        final_res = await self._chat_completion(
            cfg=cfg,
            messages=[
                {"role": "system", "content": summary_prompt + focus_note},
                {"role": "user", "content": reduce_user},
            ],
            task_type=f"{task_type_prefix}_reduce",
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
            reasoning=final_res.reasoning,
            prompt_tokens=total_prompt + final_res.prompt_tokens,
            completion_tokens=total_completion + final_res.completion_tokens,
            total_tokens=total_tokens + final_res.total_tokens,
            duration_ms=total_duration + final_res.duration_ms,
        )
