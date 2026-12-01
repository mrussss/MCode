"""模型边界层高阶流式事件模型（对标 Tau provider_events）。

提供供应商中立的高阶流式生命周期事件，携带实时累积的 partial: Message 快照。
"""

from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

import httpx

from my_agent_llm.models import Message, ToolCall

__all__ = [
    "ProviderError",
    "StreamDoneEvent",
    "StreamErrorEvent",
    "StreamEvent",
    "StreamStartEvent",
    "TextDeltaEvent",
    "ThinkingDeltaEvent",
    "ToolCallDeltaEvent",
    "ToolCallDoneEvent",
]


@dataclass(frozen=True)
class StreamEvent:
    """高阶流式事件基类。"""


@dataclass(frozen=True)
class StreamStartEvent(StreamEvent):
    """首个 Token 生成时发射，携带初始 partial Message 快照。"""

    partial: Message


@dataclass(frozen=True)
class TextDeltaEvent(StreamEvent):
    """正文文本增量事件。"""

    delta: str
    partial: Message


@dataclass(frozen=True)
class ThinkingDeltaEvent(StreamEvent):
    """思维链推理增量事件（对标 DeepSeek-R1 / Claude 3.7 Thinking）。"""

    delta: str
    partial: Message


@dataclass(frozen=True)
class ToolCallDeltaEvent(StreamEvent):
    """工具参数增量事件。"""

    index: int
    delta: str
    partial: Message


@dataclass(frozen=True)
class ToolCallDoneEvent(StreamEvent):
    """单个工具调用参数组装完毕事件。"""

    index: int
    tool_call: ToolCall
    partial: Message


@dataclass(frozen=True)
class StreamDoneEvent(StreamEvent):
    """流式正常结束事件，携带完整完型的 Message 实体与 Usage。"""

    message: Message
    usage: dict[str, int] | None = None


@dataclass(frozen=True)
class StreamErrorEvent(StreamEvent):
    """流式异常或中途取消事件（Never-Throw 保证）。"""

    error: Message
    stop_reason: str = "error"  # "error" | "cancelled"
    exc: Exception | None = None

    @property
    def failure(self) -> ProviderError:
        if self.exc is not None:
            return ProviderError.from_exception(self.exc)
        return ProviderError(self.error.text_content)


class ProviderError(Exception):
    """Vendor-neutral failure details consumed by the agent retry policy."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        transient: bool = False,
        permanent: bool = False,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.transient = transient
        self.permanent = permanent
        self.retry_after = self._retry_seconds(retry_after)

    @staticmethod
    def _retry_seconds(value: object, divisor: float = 1) -> float | None:
        try:
            delay = float(value) / divisor
        except (TypeError, ValueError, OverflowError):
            return None
        return delay if isfinite(delay) and delay >= 0 else None

    @classmethod
    def from_exception(cls, error: Exception) -> ProviderError:
        if isinstance(error, cls):
            return error

        response = getattr(error, "response", None)
        status = getattr(error, "status_code", None)
        if not isinstance(status, int):
            status = getattr(response, "status_code", None)
        headers = getattr(response, "headers", None) or {}
        headers = {str(key).lower(): value for key, value in headers.items()}
        retry_after = cls._retry_seconds(headers.get("retry-after-ms"), 1000)
        if retry_after is None:
            retry_after = cls._retry_seconds(headers.get("retry-after"))
        code = getattr(error, "code", None)
        body = getattr(error, "body", None)
        if not code and isinstance(body, dict):
            details = body.get("error", body)
            if isinstance(details, dict):
                code = details.get("code")
        transient = isinstance(
            error, (ConnectionError, TimeoutError, httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError)
        )
        if not transient:
            transient = any(
                base.__name__ in {"APIConnectionError", "APITimeoutError"}
                for base in type(error).__mro__
            )
        return cls(
            str(error),
            status_code=status if isinstance(status, int) else None,
            transient=transient,
            permanent=isinstance(error, (TypeError, ValueError)) or code in (
                "insufficient_quota", "billing_hard_limit_reached", "invalid_api_key",
            ),
            retry_after=retry_after,
        )
