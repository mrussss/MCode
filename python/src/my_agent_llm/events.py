"""模型边界层高阶流式事件模型（对标 Tau provider_events）。

提供供应商中立的高阶流式生命周期事件，携带实时累积的 partial: Message 快照。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from math import isfinite

import httpx
import httpx2

from my_agent_llm.models import Message, ToolCall

__all__ = [
    "ProviderError",
    "ProviderFailure",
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
    stop_reason: str = "error"  # 终止原因取值为 "error" 或 "cancelled"。
    exc: Exception | None = None
    usage_final: bool = False

    @property
    def failure(self) -> ProviderError:
        if self.exc is not None:
            return ProviderError.from_exception(self.exc)
        return ProviderError(self.error.text_content)


_QUOTED_OR_TOKEN = r"""(?:"[^"\n]*"|'[^'\n]*'|[^\s,;}]+)"""
# 有限的关键字族：覆盖 snake_case / kebab-case / camelCase 常见凭据键。
_SECRET_KEY = (
    r"""["']?(?:(?:[A-Za-z0-9]+[_-])*(?:key|token|secret|password|credential)s?"""
    r"""|(?:access|refresh|id|auth|session|api|client|private)(?:key|token|secret|password|credential)s?"""
    r"""|authorization)["']?"""
)
_SECRET_PATTERNS = (
    (
        re.compile(
            r"(?i)\b[\"']?(authorization)[\"']?\s*[:=]\s*(?:basic|bearer|digest|token)?\s*"
            + _QUOTED_OR_TOKEN
        ),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]+"), r"\1 [REDACTED]"),
    (
        re.compile(r"(?i)\b(" + _SECRET_KEY + r")\s*[:=]\s*" + _QUOTED_OR_TOKEN),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"\bsk-[A-Za-z0-9._-]{4,}"), "[REDACTED]"),
)
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]+")
_PROVIDER_CODE_CHARS = re.compile(r"[^A-Za-z0-9._:/-]")
_MAX_SUMMARY_LENGTH = 512
_MAX_PROVIDER_CODE_LENGTH = 128


def _safe_provider_code(value: object) -> str | None:
    """限制外部 Provider 错误码的长度与字符集。"""
    if not isinstance(value, (str, int)):
        return None
    code = _PROVIDER_CODE_CHARS.sub("", str(value))[:_MAX_PROVIDER_CODE_LENGTH]
    return code or None


def _status_code(error: Exception) -> int | None:
    status = getattr(error, "status_code", None)
    if not isinstance(status, int):
        status = getattr(getattr(error, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def _provider_code(error: Exception) -> str | int | None:
    code = getattr(error, "code", None)
    body = getattr(error, "body", None)
    if not code and isinstance(body, dict):
        details = body.get("error", body)
        if isinstance(details, dict):
            code = details.get("code")
    return code if isinstance(code, (str, int)) else None


def sanitize_error_message(text: str, *, limit: int = _MAX_SUMMARY_LENGTH) -> str:
    """清理控制字符、脱敏常见凭据并限制错误摘要长度。"""
    summary = _CONTROL_CHARS.sub(" ", text)
    for pattern, replacement in _SECRET_PATTERNS:
        summary = pattern.sub(replacement, summary)
    return " ".join(summary.split())[:limit]


@dataclass(frozen=True)
class ProviderFailure:
    """可安全写入诊断 trace 的 Provider 失败快照。"""

    error_type: str | None = None
    cause_type: str | None = None
    status_code: int | None = None
    provider_code: str | None = None
    retryable: bool | None = None
    message: str = ""
    stage: str = "provider_request"


class ProviderError(Exception):
    """供 Agent 重试策略使用的供应商无关错误信息。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        transient: bool = False,
        permanent: bool = False,
        retry_after: float | None = None,
        error_type: str | None = None,
        cause_type: str | None = None,
        provider_code: str | int | None = None,
        retryable: bool | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.transient = transient
        self.permanent = permanent
        self.retry_after = self._retry_seconds(retry_after)
        self.error_type = error_type or type(self).__name__
        self.cause_type = cause_type
        self.provider_code = _safe_provider_code(provider_code)
        self.retryable = retryable

    def diagnostic(self, *, retryable: bool | None = None, stage: str = "provider_request") -> ProviderFailure:
        """构建脱敏后的结构化诊断快照，不修改用于重试判断的异常属性。"""
        error_type = self.error_type
        cause_type = self.cause_type
        status_code = self.status_code
        provider_code = self.provider_code
        cause = self.__cause__ or self.__context__
        if cause is not None and cause is not self:
            cause_type = cause_type or type(cause).__name__
            if error_type == "ProviderError":
                error_type = type(cause).__name__
            status_code = _status_code(cause) if status_code is None else status_code
            provider_code = _safe_provider_code(_provider_code(cause)) if provider_code is None else provider_code
        return ProviderFailure(
            error_type=error_type,
            cause_type=cause_type,
            status_code=status_code,
            provider_code=provider_code,
            retryable=self.retryable if retryable is None else retryable,
            message=sanitize_error_message(str(self)),
            stage=stage,
        )

    @staticmethod
    def _retry_seconds(value: object, divisor: float = 1) -> float | None:
        try:
            delay = float(value) / divisor
        except (TypeError, ValueError, OverflowError):
            return None
        return delay if isfinite(delay) and delay >= 0 else None

    @classmethod
    def from_exception(cls, error: Exception) -> ProviderError:
        # 外层明确标记优先，未标记的包装异常从底层补齐分类，不改动原异常。
        chain: list[Exception] = []
        current: BaseException | None = error
        while isinstance(current, Exception) and all(current is not item for item in chain):
            chain.append(current)
            current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)

        status = code = retry_after = None
        transient = permanent = False
        for item in chain:
            if isinstance(item, cls):
                transient |= item.transient
                permanent |= item.permanent
                status = item.status_code if status is None else status
                code = item.provider_code if code is None else code
                retry_after = item.retry_after if retry_after is None else retry_after
                if item.permanent or item.status_code is not None or item.transient:
                    break
            else:
                status = _status_code(item) if status is None else status
                code = _provider_code(item) if code is None else code
                if retry_after is None:
                    retry_after = cls._retry_after_header(item)
                permanent |= isinstance(item, (TypeError, ValueError))
                transient |= isinstance(item, (
                    ConnectionError, TimeoutError,
                    httpx.NetworkError, httpx.TimeoutException, httpx.RemoteProtocolError,
                    httpx2.NetworkError, httpx2.TimeoutException, httpx2.RemoteProtocolError,
                )) or any(base.__name__ in {"APIConnectionError", "APITimeoutError"} for base in type(item).__mro__)
                if permanent or status is not None:
                    break

        permanent |= code in {
            "insufficient_quota", "billing_hard_limit_reached", "invalid_api_key",
            "model_not_found", "context_length_exceeded", "content_filter",
        }
        if isinstance(error, cls) and (status, transient, permanent, retry_after, code) == (
            error.status_code, error.transient, error.permanent, error.retry_after, error.provider_code,
        ):
            return error
        cause = chain[1] if len(chain) > 1 else None
        error_type = error.error_type if isinstance(error, cls) else type(error).__name__
        if error_type == "ProviderError" and cause is not None:
            error_type = type(cause).__name__
        return cls(
            str(error),
            status_code=status,
            transient=transient,
            permanent=permanent,
            retry_after=retry_after,
            error_type=error_type,
            cause_type=type(cause).__name__ if cause is not None else None,
            provider_code=code,
        )

    @classmethod
    def _retry_after_header(cls, error: Exception) -> float | None:
        headers = getattr(getattr(error, "response", None), "headers", None) or {}
        headers = {str(key).lower(): value for key, value in headers.items()}
        delay = cls._retry_seconds(headers.get("retry-after-ms"), 1000)
        if delay is not None:
            return delay
        value = headers.get("retry-after")
        delay = cls._retry_seconds(value)
        if delay is not None or not isinstance(value, str):
            return delay
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=UTC)
            return max(0, (date - datetime.now(UTC)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None
