# pyright: reportUnreachable=false
"""LLM 门面：按 provider 路由到对应实现，对外一套 API，只透传不碰 SDK。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

from .config import Config  # pyright: ignore[reportMissingImports]
from .events import ProviderError, StreamEvent  # pyright: ignore[reportMissingImports]
from .models import (  # pyright: ignore[reportMissingImports]
    Message,
    Response,
    StreamChunk,
)
from .stream import closing_stream, stream_until
from .providers import Provider  # pyright: ignore[reportMissingImports]
from .providers.registry import (
    PROVIDER_REGISTRY,  # pyright: ignore[reportMissingImports]
)


class LLM:
    """统一 LLM 客户端门面：严格接收强类型 Config 配置，多态路由至具体 Provider。"""

    def __init__(self, config: Config) -> None:
        """标准工程构造：严格接收 Config 实例。"""
        if not isinstance(config, Config):  # pyright: ignore[reportUnreachable]
            raise TypeError(f"LLM expects a Config instance, got {type(config).__name__}")  # pyright: ignore[reportUnreachable]
        if config.provider not in PROVIDER_REGISTRY:
            raise ValueError(f"Unknown provider '{config.provider}'. Available: {', '.join(sorted(PROVIDER_REGISTRY))}")
        if not config.api_key and config.provider != "antigravity":
            raise ValueError(f"No API key for provider: {config.provider}")
        provider_cls = PROVIDER_REGISTRY[config.provider]
        self._provider: Provider = provider_cls(config)
        self.config = config

    def without_sdk_retries(self) -> LLM:
        """由 Agent 统一管理自身的请求重试，保留原客户端供其他调用方使用。"""
        return self if self.config.max_retries == 0 else LLM(self.config.model_copy(update={"max_retries": 0}))

    @property
    def model(self) -> str:
        """当前配置的模型名。"""
        if not self.config.model:
            raise ValueError("No model specified. Pass model=... or set Config.model.")
        return self.config.model

    def _resolve_kwargs(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        """统一合并调用参数与全局 Config 中的默认采样配置。"""
        opts = dict(kwargs)
        if self.config.temperature is not None:
            opts.setdefault("temperature", self.config.temperature)
        if self.config.max_tokens is not None:
            opts.setdefault("max_tokens", self.config.max_tokens)
        # 显式传入 None 时使用 Provider 默认值，包括要求该字段的 Provider。
        if opts.get("max_tokens") is None:
            opts.pop("max_tokens", None)
        if self.config.provider == "deepseek" and self.config.reasoning_effort is not None:
            opts.setdefault("reasoning_effort", self.config.reasoning_effort)
        return opts

    def chat(
        self,
        messages: list[Message],
        *,
        tools: list[dict] | None = None,
        model: str | None = None,
        **kwargs: Any,
    ) -> Response:
        """同步对话：完整历史 + 可选工具。"""
        opts = self._resolve_kwargs(kwargs)
        return self._provider.chat(messages, model=model or self.model, tools=tools, **opts)

    def stream(
        self,
        messages: list[Message],
        *,
        tools: list[dict] | None = None,
        model: str | None = None,
        **kwargs: Any,
    ) -> Iterator[StreamChunk]:
        """同步流式。"""
        opts = self._resolve_kwargs(kwargs)
        return self._provider.stream(messages, model=model or self.model, tools=tools, **opts)

    async def achat(
        self,
        messages: list[Message],
        *,
        tools: list[dict] | None = None,
        model: str | None = None,
        **kwargs: Any,
    ) -> Response:
        """异步对话。"""
        opts = self._resolve_kwargs(kwargs)
        timeout = asyncio.timeout(self.config.request_deadline_s)
        try:
            async with timeout:
                return await self._provider.achat(messages, model=model or self.model, tools=tools, **opts)
        except TimeoutError as error:
            if not timeout.expired():
                raise
            raise ProviderError("Model request deadline exceeded", transient=True, error_type="RequestDeadline") from error

    async def achat_stream(
        self,
        messages: list[Message],
        *,
        tools: list[dict] | None = None,
        model: str | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamChunk]:
        """异步流式。调用方直接 `async for chunk in llm.achat_stream(...)` 迭代，不 await。"""
        opts = self._resolve_kwargs(kwargs)
        source = self._provider.achat_stream(messages, model=model or self.model, tools=tools, **opts)
        async with closing_stream(stream_until(source, self.config.request_deadline_s)) as stream:
            async for chunk in stream:
                yield chunk

    async def astream_events(
        self,
        messages: list[Message],
        *,
        tools: list[dict] | None = None,
        model: str | None = None,
        signal: Any | None = None,
        on_usage: Callable[[dict[str, int]], None] | None = None,
        **kwargs: Any,
    ) -> AsyncIterator[StreamEvent]:
        """异步高阶流式事件流：直接产出 StreamStartEvent/TextDeltaEvent/StreamDoneEvent/StreamErrorEvent。"""
        opts = self._resolve_kwargs(kwargs)
        if on_usage is not None:
            opts["on_usage"] = on_usage
        async with closing_stream(self._provider.astream_events(
            messages, model=model or self.model, tools=tools, signal=signal, **opts,
        )) as stream:
            async for event in stream:
                yield event
