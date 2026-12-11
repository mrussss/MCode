"""Provider 抽象基类：统一接口，翻译全在子类内部。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

from ..config import Config  # pyright: ignore[reportMissingImports]
from ..events import StreamEvent  # pyright: ignore[reportMissingImports]
from ..models import (  # pyright: ignore[reportMissingImports]
    Message,
    Response,
    StreamChunk,
)


class Provider(ABC):
    """各 provider 的统一接口。"""

    config: Config
    _captures_wire_usage = False

    @abstractmethod
    def __init__(self, config: Config):
        """统一构造契约：所有 provider 都收 Config。"""

    @classmethod
    def model_input(cls, messages: list[Message], tools: list[dict]) -> dict:
        """返回发送给模型的请求字段，省略传输配置。"""
        return {"messages": [message.model_dump(mode="json") for message in messages], "tools": tools}

    @abstractmethod
    def chat(
        self,
        messages: list[Message],
        *,
        model: str,
        tools: list[dict] | None = None,
        **kwargs,
    ) -> Response:
        """同步对话。"""

    @abstractmethod
    def stream(
        self,
        messages: list[Message],
        *,
        model: str,
        tools: list[dict] | None = None,
        **kwargs,
    ) -> Iterator[StreamChunk]:
        """同步流式。"""

    @abstractmethod
    async def achat(
        self,
        messages: list[Message],
        *,
        model: str,
        tools: list[dict] | None = None,
        **kwargs,
    ) -> Response:
        """异步对话。"""

    @abstractmethod
    async def achat_stream(
        self,
        messages: list[Message],
        *,
        model: str,
        tools: list[dict] | None = None,
        **kwargs,
    ) -> AsyncIterator[StreamChunk]:
        """异步流式。"""
        yield StreamChunk(content="")  # 抽象标记：子类必须实现为异步生成器（基类永不执行）

    async def astream_events(
        self,
        messages: list[Message],
        *,
        model: str,
        tools: list[dict] | None = None,
        signal: Any | None = None,
        on_usage: Callable[[dict[str, int]], None] | None = None,
        **kwargs,
    ) -> AsyncIterator[StreamEvent]:
        """异步高阶流式事件流（对标 Tau stream_response）。

        默认实现：使用 StreamAccumulator 包装底层 achat_stream 原始流。
        """
        from ..stream import (  # pyright: ignore[reportMissingImports]
            StreamAccumulator, closing_stream, stream_until,
        )

        acc = StreamAccumulator()
        if on_usage is not None and self._captures_wire_usage:
            kwargs["_on_usage"] = on_usage
        source = self.achat_stream(messages, model=model, tools=tools, **kwargs)
        async with closing_stream(acc.stream(
            stream_until(source, self.config.request_deadline_s),
            signal=signal, require_terminal=True, on_usage=on_usage,
        )) as stream:
            async for event in stream:
                yield event
