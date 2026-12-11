# pyright: reportArgumentType=false, reportCallIssue=false
"""Anthropic provider：block 双向翻译 + 原生 web_search 增强。"""

import json
from collections.abc import AsyncIterator, Iterator

import anthropic

from ..config import Config
from ..events import ProviderError
from ..models import Message, Response, StreamChunk, ToolCall
from ._base import Provider


class AnthropicProvider(Provider):
    """Anthropic (Claude) provider 实现。"""

    _captures_wire_usage = True

    def __init__(self, config: Config, client=None, async_client=None):
        """初始化。client/async_client 可注入（测试缝隙）。"""
        self.config = config
        if client is not None:
            self.client = client
            self.async_client = async_client
            return
        kwargs = {
            "api_key": config.api_key,
            "timeout": config.network_timeout(),
            "max_retries": config.max_retries,
        }
        if config.base_url:
            kwargs["base_url"] = config.base_url
        self.client = anthropic.Anthropic(**kwargs)
        self.async_client = anthropic.AsyncAnthropic(**kwargs)

    @classmethod
    def model_input(cls, messages: list[Message], tools: list[dict]) -> dict:
        system, contents = cls._convert_messages(messages)
        declarations = cls._convert_tools(tools)
        return {
            "messages": contents,
            **({"system": system} if system is not None else {}),
            **({"tools": declarations} if declarations else {}),
        }

    @staticmethod
    def _convert_messages(messages: list[Message]) -> tuple[str | None, list[dict]]:
        """Message → Anthropic 格式。返回 (system, messages)。"""
        system_message = None
        anthropic_messages = []
        for msg in messages:
            message_content = (
                msg.content
                if isinstance(msg.content, str)
                else [
                    part
                    if part["type"] == "text"
                    else {
                        "type": "image",
                        "source": {"type": "base64", "media_type": part["mime_type"], "data": part["data"]},
                    }
                    for part in msg.content
                    if part["type"] == "text" or part.get("data")
                ]
            )
            if msg.role == "system":
                system_message = msg.text_content
            elif msg.role == "assistant":
                # Claude API 契约：assistant 消息只能包含 text 和 tool_use 块，严禁包含 image 块
                content = []
                if msg.text_content:
                    content.append({"type": "text", "text": msg.text_content})
                if msg.metadata and "tool_calls" in msg.metadata:
                    for tc in msg.metadata["tool_calls"]:
                        if isinstance(tc, ToolCall):
                            tc_id = tc.id
                            tc_name = tc.name
                            tc_args = tc.args
                        elif isinstance(tc, dict):
                            tc_id = tc.get("id", "")
                            if "name" in tc and "args" in tc:
                                tc_name = tc["name"]
                                tc_args = tc["args"]
                            elif "function" in tc:
                                tc_name = tc["function"].get("name", "")
                                raw = tc["function"].get("arguments", "{}")
                                try:
                                    tc_args = (
                                        json.loads(raw)
                                        if isinstance(raw, str) and raw.strip()
                                        else (raw if isinstance(raw, dict) else {})
                                    )
                                except Exception:
                                    tc_args = {}
                            else:
                                tc_name = tc.get("name", "")
                                tc_args = tc.get("args", {})
                        else:
                            tc_id = getattr(tc, "id", "")
                            tc_name = getattr(tc, "name", "")
                            tc_args = getattr(tc, "args", {})
                        content.append(
                            {
                                "type": "tool_use",
                                "id": tc_id,
                                "name": tc_name,
                                "input": tc_args,
                            }
                        )
                anthropic_messages.append({"role": "assistant", "content": content or [{"type": "text", "text": ""}]})
            elif msg.role == "tool" and msg.metadata:
                tool_result_item = {
                    "type": "tool_result",
                    "tool_use_id": msg.metadata.get("tool_call_id"),
                    **({"is_error": True} if msg.metadata.get("is_error") else {}),
                    "content": message_content,
                }
                if anthropic_messages and anthropic_messages[-1]["role"] == "user":
                    last_content = anthropic_messages[-1]["content"]
                    if isinstance(last_content, list) and all(
                        isinstance(c, dict) and c.get("type") == "tool_result" for c in last_content
                    ):
                        last_content.append(tool_result_item)
                        continue
                anthropic_messages.append(
                    {
                        "role": "user",
                        "content": [tool_result_item],
                    }
                )
            else:
                anthropic_messages.append({"role": msg.role, "content": message_content})
        return system_message, anthropic_messages

    @staticmethod
    def _convert_tools(tools: list[dict] | None) -> list[dict] | None:
        """OpenAI 形状 tools → Anthropic 格式。"""
        if not tools:
            return None
        out = []
        for tool in tools:
            if tool.get("type") == "function":
                func = tool["function"]
                out.append(
                    {
                        "name": func["name"],
                        "description": func.get("description", ""),
                        "input_schema": func.get("parameters", {}),
                    }
                )
        return out or None

    def _resolve_tools(self, tools, kwargs) -> list[dict] | None:
        """function tools + 可选原生 web_search。"""
        enable_web = kwargs.pop("enable_web_search", False)
        max_uses = kwargs.pop("web_search_max_uses", 5)
        out = self._convert_tools(tools) or []
        if enable_web:
            out = list(out)
            out.append(
                {
                    "type": "web_search_20250305",
                    "name": "web_search",
                    "max_uses": max_uses,
                }
            )
        return out or None

    @staticmethod
    def _extract_content(blocks) -> str:
        """将文本块转换为 content。"""
        return "".join(b.text for b in blocks if getattr(b, "type", None) == "text")

    @staticmethod
    def _extract_reasoning(blocks) -> str | None:
        """将思考块转换为 reasoning_content。"""
        parts = [b.thinking for b in blocks if getattr(b, "type", None) == "thinking" and getattr(b, "thinking", None)]
        return "".join(parts) or None

    @staticmethod
    def _extract_tool_calls(blocks) -> list[ToolCall] | None:
        """tool_use blocks → 统一 ToolCall。原生使用 block.input (dict)，消灭冗余 dumps。"""
        out = []
        for block in blocks:
            if getattr(block, "type", None) == "tool_use":
                input_args = getattr(block, "input", None)
                args = input_args if isinstance(input_args, dict) else {}
                out.append(
                    ToolCall(
                        id=getattr(block, "id", ""),
                        name=getattr(block, "name", ""),
                        args=args,
                    )
                )
        return out or None

    @staticmethod
    def _extract_usage(response) -> dict[str, int] | None:
        """从 Anthropic 响应提取完整 usage（含 Prompt 缓存读取与写入）。"""
        u = getattr(response, "usage", None)
        if u is None:
            return None
        try:
            in_t = int(getattr(u, "input_tokens", 0) or 0)
            out_t = int(getattr(u, "output_tokens", 0) or 0)
            cache_read = int(getattr(u, "cache_read_input_tokens", 0) or 0)
            cache_write = int(getattr(u, "cache_creation_input_tokens", 0) or 0)
        except (TypeError, ValueError):
            in_t, out_t, cache_read, cache_write = 0, 0, 0, 0
        res = {
            "prompt_tokens": in_t,
            "completion_tokens": out_t,
            "total_tokens": in_t + out_t + cache_read,
        }
        if cache_read > 0:
            res["cache_read_tokens"] = cache_read
        if cache_write > 0:
            res["cache_write_tokens"] = cache_write
        return res

    def chat(self, messages, *, model, tools=None, **kwargs) -> Response:
        system, ant_messages = self._convert_messages(messages)
        ant_tools = self._resolve_tools(tools, kwargs)
        kwargs.pop("tools", None)
        response = self.client.messages.create(
            model=model,
            messages=ant_messages,
            system=system,
            max_tokens=kwargs.pop("max_tokens", 4096),
            **({"tools": ant_tools} if ant_tools else {}),
            **kwargs,
        )
        return Response(
            content=self._extract_content(response.content),
            model=response.model,
            reasoning_content=self._extract_reasoning(response.content),
            usage=self._extract_usage(response),
            finish_reason=response.stop_reason,
            tool_calls=self._extract_tool_calls(response.content),
        )

    def stream(self, messages, *, model, tools=None, **kwargs) -> Iterator[StreamChunk]:
        system, ant_messages = self._convert_messages(messages)
        ant_tools = self._resolve_tools(tools, kwargs)
        kwargs.pop("tools", None)
        with self.client.messages.stream(
            model=model,
            messages=ant_messages,
            system=system,
            max_tokens=kwargs.pop("max_tokens", 4096),
            **({"tools": ant_tools} if ant_tools else {}),
            **kwargs,
        ) as stream:
            for text in stream.text_stream:
                yield StreamChunk(content=text, finish_reason=None)
            final = stream.get_final_message()
            tool_calls = self._extract_tool_calls(final.content)
            reasoning = self._extract_reasoning(final.content)
            usage = self._extract_usage(final)
            final_response = Response(
                content=self._extract_content(final.content),
                model=final.model,
                reasoning_content=reasoning,
                usage=usage,
                finish_reason=final.stop_reason,
                tool_calls=tool_calls,
            )
            yield StreamChunk(
                content="",
                tool_calls=tool_calls,
                usage=usage,
                finish_reason=final.stop_reason,
                metadata={"reasoning_content": reasoning} if reasoning else None,
                response=final_response,
            )

    async def achat(self, messages, *, model, tools=None, **kwargs) -> Response:
        if self.async_client is None:
            raise RuntimeError("async_client not provided; cannot run async methods")
        system, ant_messages = self._convert_messages(messages)
        ant_tools = self._resolve_tools(tools, kwargs)
        kwargs.pop("tools", None)
        response = await self.async_client.messages.create(  # pyright: ignore[reportCallIssue, reportArgumentType]
            model=model,
            messages=ant_messages,
            system=system,
            max_tokens=kwargs.pop("max_tokens", 4096),
            **({"tools": ant_tools} if ant_tools else {}),
            **kwargs,
        )
        return Response(
            content=self._extract_content(response.content),
            model=response.model,
            reasoning_content=self._extract_reasoning(response.content),
            usage=self._extract_usage(response),
            finish_reason=response.stop_reason,
            tool_calls=self._extract_tool_calls(response.content),
        )

    async def achat_stream(self, messages, *, model, tools=None, **kwargs) -> AsyncIterator[StreamChunk]:
        if self.async_client is None:
            raise RuntimeError("async_client not provided; cannot run async methods")
        system, ant_messages = self._convert_messages(messages)
        ant_tools = self._resolve_tools(tools, kwargs)
        kwargs.pop("tools", None)
        on_usage = kwargs.pop("_on_usage", None)
        async with self.async_client.messages.stream(  # pyright: ignore[reportCallIssue, reportArgumentType]
            model=model,
            messages=ant_messages,
            system=system,
            max_tokens=kwargs.pop("max_tokens", 4096),
            **({"tools": ant_tools} if ant_tools else {}),
            **kwargs,
        ) as stream:
            if on_usage is None:
                async for text in stream.text_stream:
                    yield StreamChunk(content=text, finish_reason=None)
            else:
                async for event in stream:
                    if event.type in {"message_start", "message_delta"}:
                        snapshot = stream.current_message_snapshot
                        if usage := self._extract_usage(snapshot):
                            for source, field in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens")):
                                if getattr(snapshot.usage, source, None) is None:
                                    usage.pop(field, None)
                                    usage.pop("total_tokens", None)
                            on_usage(usage)
                    elif event.type == "text":
                        yield StreamChunk(content=event.text, finish_reason=None)
            final = await stream.get_final_message()
            if final.stop_reason is None:
                raise ProviderError("Anthropic stream ended without a stop reason", transient=True)
            tool_calls = self._extract_tool_calls(final.content)
            reasoning = self._extract_reasoning(final.content)
            usage = self._extract_usage(final)
            final_response = Response(
                content=self._extract_content(final.content),
                model=final.model,
                reasoning_content=reasoning,
                usage=usage,
                finish_reason=final.stop_reason,
                tool_calls=tool_calls,
            )
            yield StreamChunk(
                content="",
                tool_calls=tool_calls,
                usage=usage,
                finish_reason=final.stop_reason,
                metadata={"reasoning_content": reasoning} if reasoning else None,
                response=final_response,
            )
