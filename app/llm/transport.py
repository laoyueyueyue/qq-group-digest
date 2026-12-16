from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Tuple

import httpx

from app.config import LLMConfig
from app.llm.types import CallEventCallback, LLMResult, LLMStreamEvent, UsageCallback

logger = logging.getLogger("qq_digest.llm.transport")

_HTTP_CODE_RE = re.compile(r"(?:HTTP\s*|\[)(\d{3})(?:\]|\))?")


def normalize_base_url(base_url: str) -> str:
    url = base_url.strip().rstrip("/")
    return url or "http://127.0.0.1:3425/v1"


def build_headers(api_key: str) -> Dict[str, str]:
    headers = {"Content-Type": "application/json"}
    key = (api_key or "").strip()
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return headers


def _extract_stream_error(payload: Any, *, is_error_event: bool = False) -> Tuple[Optional[str], bool]:
    """
    检查 SSE / JSON 响应体中的错误字段。
    返回 (error_message, retryable)。无错误时返回 (None, False)。
    """
    if not isinstance(payload, dict):
        if is_error_event and payload:
            return str(payload)[:400], True
        return None, False

    err = payload.get("error")
    if not err and not is_error_event:
        return None, False

    target = err if err else payload
    code: Any = None
    err_type = ""
    if isinstance(target, dict):
        code = target.get("code") or target.get("status") or target.get("status_code")
        err_type = str(target.get("type") or "").strip()
        msg = str(
            target.get("message")
            or target.get("detail")
            or target.get("error")
            or json.dumps(target, ensure_ascii=False)
        ).strip()
    else:
        msg = str(target).strip()

    if not msg:
        msg = "未知上游错误"
    if code is not None and str(code) not in msg:
        msg = f"[{code}] {msg}"

    non_retryable_codes = {400, 401, 403, 404, 422}
    retryable = True
    try:
        if code is not None and int(code) in non_retryable_codes:
            retryable = False
    except (TypeError, ValueError):
        pass
    if err_type.lower() in {"invalid_request_error", "authentication_error", "permission_error"}:
        retryable = False

    return msg[:400], retryable


def format_request_error(exc: Exception, timeout_seconds: int, base_url: str) -> str:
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
    if isinstance(exc, (httpx.RemoteProtocolError, httpx.ReadError)):
        detail = str(exc).strip()
        if detail.startswith(("上游流式响应中断", "上游返回 finish_reason=error", "SSE 流式响应", "模型返回内容为空")):
            return detail
        return f"上游连接被中途断开 ({detail or type(exc).__name__})"
    detail = str(exc).strip()
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


def classify_request_error(
    exc: Optional[Exception] = None,
    error_text: str = "",
    *,
    aborted_midstream: bool = False,
) -> str:
    """将 LLM 请求异常归类为稳定的诊断错误码，供监控聚合与排障建议引擎使用。"""
    text = str(error_text or (str(exc) if exc else "")).strip()
    low = text.lower()

    if isinstance(exc, httpx.ReadTimeout) or "响应超时" in text or "readtimeout" in low:
        return "timeout"
    if isinstance(exc, (httpx.ConnectTimeout, httpx.ConnectError)) or "无法连接" in text or "连接 magpie 超时" in low:
        return "connect"
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code if exc.response is not None else 0
        if code == 429:
            return "rate_limit"
        if code in (401, 403):
            return "auth_error"
        if code in (400, 404, 422):
            return "bad_request"
        if code >= 500:
            return "server_error"

    if "模型返回内容为空" in text or "未返回有效内容" in text:
        return "empty_response"

    m = _HTTP_CODE_RE.search(text)
    if m:
        code = int(m.group(1))
        if code == 429:
            return "rate_limit"
        if code in (401, 403):
            return "auth_error"
        if code in (400, 404, 422):
            return "bad_request"
        if code >= 500:
            return "server_error"

    if any(k in low for k in ("rate limit", "too many requests", "quota", "rpm", "tpm")):
        return "rate_limit"
    if any(k in low for k in ("authentication_error", "permission_error", "invalid api key", "unauthorized")):
        return "auth_error"
    if any(k in low for k in ("invalid_request_error", "context_length", "model_not_found")):
        return "bad_request"
    if aborted_midstream or isinstance(exc, (httpx.RemoteProtocolError, httpx.ReadError)):
        return "stream_abort"
    if any(k in text for k in ("中途中断", "流式响应中断", "意外断开", "finish_reason=error")):
        return "stream_abort"
    return "unknown"


class LLMTransport:
    """
    纯 OpenAI / Magpie 兼容 HTTP & SSE 流式传输层：
    - 与 SQLite 彻底解耦，支持向后兼容的 on_usage 回调及全链路遥测 on_call_event 回调
    - 原生提供异步流式生成器 stream_chat_completion()（同时输出 content 与 reasoning_content）
    - 带指数退避重试、TTFT 首字延迟统计与中文可读错误分类格式化
    """

    def __init__(
        self,
        on_usage: Optional[UsageCallback] = None,
        on_call_event: Optional[CallEventCallback] = None,
    ):
        self.on_usage = on_usage
        self.on_call_event = on_call_event

    def _report_event(
        self,
        *,
        task_type: str,
        group_id: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        duration_ms: int,
        status: str = "ok",
        ttft_ms: int = 0,
        retries: int = 0,
        error_type: str = "",
        error_message: str = "",
        cache_hit: bool = False,
    ) -> None:
        try:
            if self.on_call_event is not None:
                self.on_call_event(
                    {
                        "task_type": task_type,
                        "group_id": group_id,
                        "model": model,
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "total_tokens": total_tokens,
                        "duration_ms": duration_ms,
                        "status": status,
                        "ttft_ms": ttft_ms,
                        "retries": retries,
                        "error_type": error_type,
                        "error_message": error_message,
                        "cache_hit": cache_hit,
                    }
                )
            elif self.on_usage is not None and status == "ok":
                self.on_usage(
                    task_type,
                    group_id,
                    model,
                    prompt_tokens,
                    completion_tokens,
                    total_tokens,
                    duration_ms,
                )
        except Exception as exc:
            logger.debug("记录 LLM 调用遥测事件失败（已忽略，不影响主流程）: %s", exc)

    async def list_models(self, cfg: LLMConfig) -> List[str]:
        base = normalize_base_url(cfg.base_url)
        url = f"{base}/models"
        async with httpx.AsyncClient(timeout=20.0, trust_env=False) as client:
            resp = await client.get(url, headers=build_headers(cfg.api_key))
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

    async def stream_chat_completion(
        self,
        cfg: LLMConfig,
        messages: List[Dict[str, str]],
        *,
        task_type: str = "summary",
        group_id: str = "",
        max_tokens_override: Optional[int] = None,
        allow_midstream_retry: bool = False,
    ) -> AsyncIterator[LLMStreamEvent]:
        base = normalize_base_url(cfg.base_url)
        url = f"{base}/chat/completions"
        headers = build_headers(cfg.api_key)
        body: Dict[str, Any] = {
            "model": cfg.model,
            "messages": messages,
            "temperature": cfg.temperature,
            "max_tokens": max_tokens_override or cfg.max_tokens,
            "stream": True,
        }

        read_timeout = max(30.0, float(cfg.timeout_seconds))
        client_timeout = httpx.Timeout(connect=20.0, read=read_timeout, write=30.0, pool=20.0)

        overall_t0 = time.perf_counter()
        last_err_text = ""
        last_exc: Optional[Exception] = None
        last_ttft_ms = 0
        attempts_done = 0
        aborted_midstream = False
        used_model = cfg.model

        for attempt in range(1, cfg.max_retries + 1):
            attempts_done = attempt
            t0 = time.perf_counter()
            ttft_ms = 0
            emitted_any = False
            received_chars = 0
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
                            saw_done = False
                            finish_reason = ""
                            current_event = ""
                            async for raw_line in resp.aiter_lines():
                                line = raw_line.strip()
                                if not line:
                                    current_event = ""
                                    continue
                                if line.startswith("event:"):
                                    current_event = line[6:].strip().lower()
                                    continue
                                if not line.startswith("data:"):
                                    continue
                                data_str = line[5:].strip()
                                if data_str == "[DONE]":
                                    saw_done = True
                                    break
                                try:
                                    chunk_obj = json.loads(data_str)
                                except Exception:
                                    if current_event == "error" and data_str:
                                        raise httpx.RemoteProtocolError(f"上游流式响应中断: {data_str[:400]}")
                                    continue

                                err_msg, retryable = _extract_stream_error(
                                    chunk_obj, is_error_event=(current_event == "error")
                                )
                                if err_msg:
                                    if retryable:
                                        raise httpx.RemoteProtocolError(f"上游流式响应中断: {err_msg}")
                                    raise RuntimeError(f"模型接口报错: {err_msg}")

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
                                fr = choices[0].get("finish_reason")
                                if fr:
                                    finish_reason = str(fr).strip()
                                    if finish_reason.lower() == "error":
                                        raise httpx.RemoteProtocolError(
                                            "上游返回 finish_reason=error，响应被中途截断"
                                        )
                                delta = choices[0].get("delta") or choices[0].get("message") or {}
                                if delta.get("reasoning_content"):
                                    if ttft_ms == 0:
                                        ttft_ms = max(1, int((time.perf_counter() - t0) * 1000))
                                    piece = str(delta["reasoning_content"])
                                    reasoning_parts.append(piece)
                                    received_chars += len(piece)
                                    if not allow_midstream_retry:
                                        emitted_any = True
                                        yield LLMStreamEvent(kind="reasoning", delta=piece)
                                if delta.get("content"):
                                    if ttft_ms == 0:
                                        ttft_ms = max(1, int((time.perf_counter() - t0) * 1000))
                                    piece = str(delta["content"])
                                    content_parts.append(piece)
                                    received_chars += len(piece)
                                    if not allow_midstream_retry:
                                        emitted_any = True
                                        yield LLMStreamEvent(kind="content", delta=piece)

                            if not saw_done and not finish_reason:
                                raise httpx.RemoteProtocolError(
                                    "SSE 流式响应在未收到结束标记 ([DONE]/finish_reason) 前意外断开"
                                )
                        else:
                            raw_bytes = await resp.aread()
                            raw_text = raw_bytes.decode("utf-8", errors="ignore")
                            try:
                                data = json.loads(raw_text)
                            except Exception as exc:
                                raise httpx.RemoteProtocolError(
                                    f"上游返回了无法解析的响应体: {raw_text[:200]}"
                                ) from exc

                            err_msg, retryable = _extract_stream_error(data)
                            if err_msg:
                                if retryable:
                                    raise httpx.RemoteProtocolError(f"上游流式响应中断: {err_msg}")
                                raise RuntimeError(f"模型接口报错: {err_msg}")

                            choices = data.get("choices") or []
                            if not choices:
                                raise RuntimeError(f"模型未返回有效内容: {str(data)[:300]}")
                            fr = str(choices[0].get("finish_reason") or "").strip()
                            if fr.lower() == "error":
                                raise httpx.RemoteProtocolError("上游返回 finish_reason=error，响应被中途截断")
                            msg = choices[0].get("message") or {}
                            if ttft_ms == 0:
                                ttft_ms = max(1, int((time.perf_counter() - t0) * 1000))
                            if msg.get("reasoning_content"):
                                piece = str(msg["reasoning_content"])
                                reasoning_parts.append(piece)
                                received_chars += len(piece)
                                if not allow_midstream_retry:
                                    emitted_any = True
                                    yield LLMStreamEvent(kind="reasoning", delta=piece)
                            if msg.get("content"):
                                piece = str(msg["content"])
                                content_parts.append(piece)
                                received_chars += len(piece)
                                if not allow_midstream_retry:
                                    emitted_any = True
                                    yield LLMStreamEvent(kind="content", delta=piece)
                            usage = data.get("usage") or {}
                            prompt_tokens = int(usage.get("prompt_tokens") or 0)
                            completion_tokens = int(usage.get("completion_tokens") or 0)
                            total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
                            used_model = str(data.get("model") or cfg.model)

                duration_ms = int((time.perf_counter() - t0) * 1000)
                reasoning_text = "".join(reasoning_parts).strip()
                content = "".join(content_parts).strip()
                if not content and reasoning_text:
                    content = reasoning_text
                if not content:
                    raise httpx.RemoteProtocolError("模型返回内容为空（流式响应未包含有效正文）")

                if total_tokens <= 0 and (prompt_tokens > 0 or completion_tokens > 0):
                    total_tokens = prompt_tokens + completion_tokens

                retries_used = max(0, attempts_done - 1)
                self._report_event(
                    task_type=task_type,
                    group_id=group_id,
                    model=used_model,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                    duration_ms=duration_ms,
                    status="ok",
                    ttft_ms=ttft_ms,
                    retries=retries_used,
                )

                result = LLMResult(
                    content=content,
                    model=used_model,
                    reasoning=reasoning_text,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    total_tokens=total_tokens,
                    duration_ms=duration_ms,
                    ttft_ms=ttft_ms,
                    retries=retries_used,
                )
                yield LLMStreamEvent(kind="done", result=result)
                return
            except (httpx.TimeoutException, httpx.TransportError, httpx.HTTPStatusError) as exc:
                last_exc = exc
                last_ttft_ms = ttft_ms
                last_err_text = format_request_error(exc, int(read_timeout), base)
                if emitted_any:
                    aborted_midstream = True
                    break
                if attempt >= cfg.max_retries:
                    break
                wait_sec = min(16, 2 ** attempt)
                mid_note = f"，已接收 {received_chars} 字符后中断" if received_chars > 0 else ""
                logger.warning(
                    "LLM 请求失败 (第 %d/%d 次%s): %s，%ds 后重试",
                    attempt,
                    cfg.max_retries,
                    mid_note,
                    last_err_text,
                    wait_sec,
                )
                await asyncio.sleep(wait_sec)
            except Exception as exc:
                err_msg = str(exc).strip() or type(exc).__name__
                err_type = classify_request_error(exc, err_msg, aborted_midstream=emitted_any)
                self._report_event(
                    task_type=task_type,
                    group_id=group_id,
                    model=used_model or cfg.model,
                    prompt_tokens=0,
                    completion_tokens=0,
                    total_tokens=0,
                    duration_ms=int((time.perf_counter() - overall_t0) * 1000),
                    status="error",
                    ttft_ms=ttft_ms,
                    retries=max(0, attempts_done - 1),
                    error_type=err_type,
                    error_message=err_msg,
                )
                raise

        final_msg = (
            f"模型输出中途中断：{last_err_text}"
            if aborted_midstream
            else f"连续 {attempts_done} 次调用模型失败：{last_err_text}"
        )
        err_type = classify_request_error(last_exc, last_err_text, aborted_midstream=aborted_midstream)
        self._report_event(
            task_type=task_type,
            group_id=group_id,
            model=used_model or cfg.model,
            prompt_tokens=0,
            completion_tokens=0,
            total_tokens=0,
            duration_ms=int((time.perf_counter() - overall_t0) * 1000),
            status="error",
            ttft_ms=last_ttft_ms,
            retries=max(0, attempts_done - 1),
            error_type=err_type,
            error_message=final_msg,
        )
        raise RuntimeError(final_msg)

    async def chat_completion(
        self,
        cfg: LLMConfig,
        messages: List[Dict[str, str]],
        task_type: str = "summary",
        group_id: str = "",
        max_tokens_override: Optional[int] = None,
    ) -> LLMResult:
        final_result: Optional[LLMResult] = None
        async for ev in self.stream_chat_completion(
            cfg=cfg,
            messages=messages,
            task_type=task_type,
            group_id=group_id,
            max_tokens_override=max_tokens_override,
            allow_midstream_retry=True,
        ):
            if ev.kind == "done" and ev.result is not None:
                final_result = ev.result
        if final_result is None:
            raise RuntimeError("模型调用未产生最终结果")
        return final_result
