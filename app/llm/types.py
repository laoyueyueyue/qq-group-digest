from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, Literal, Optional

ProgressCallback = Callable[[str, int, int, str], None]
UsageCallback = Callable[[str, str, str, int, int, int, int], None]
CallEventCallback = Callable[[Dict[str, Any]], None]


@dataclass
class LLMResult:
    content: str
    model: str
    reasoning: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    duration_ms: int = 0
    ttft_ms: int = 0
    retries: int = 0


@dataclass
class LLMStreamEvent:
    """异步流式事件：逐字输出正文或深度思考过程，最终以 kind='done' 附带完整 LLMResult 收尾。"""

    kind: Literal["content", "reasoning", "done"]
    delta: str = ""
    result: Optional[LLMResult] = None
