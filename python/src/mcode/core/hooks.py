"""Five ordinary hook points, adapted from My-Pi-Agent."""

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from my_agent_llm.models import Message, MessageContent

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class UserInputHook:
    input_content: MessageContent


@dataclass(frozen=True, slots=True)
class AgentStartHook:
    system_prompt: str


@dataclass(frozen=True, slots=True)
class BeforeModelCallHook:
    messages: list[Message]
    iteration: int


@dataclass(frozen=True, slots=True)
class ToolCallHook:
    tool_call_id: str
    tool_name: str
    args: dict[str, Any]


@dataclass(frozen=True, slots=True)
class ToolResultHook:
    tool_call_id: str
    tool_name: str
    result: MessageContent
    is_error: bool


@dataclass(frozen=True, slots=True)
class HookResult:
    block: bool = False
    reason: str | None = None
    updated_input: MessageContent | None = None
    updated_system_prompt: str | None = None
    updated_messages: list[Message] | None = None
    updated_args: dict[str, Any] | None = None
    updated_result: MessageContent | None = None
    terminate: bool = False


type Hook = UserInputHook | AgentStartHook | BeforeModelCallHook | ToolCallHook | ToolResultHook
type HookCallback[H] = Callable[[H], HookResult | None | Awaitable[HookResult | None]]


class HookRegistry:
    def __init__(self) -> None:
        self._handlers: dict[type[Hook], list[HookCallback[Any]]] = {}

    def register[H: Hook](self, hook_type: type[H], callback: HookCallback[H]) -> None:
        self._handlers.setdefault(hook_type, []).append(callback)

    def unregister[H: Hook](self, hook_type: type[H], callback: HookCallback[H]) -> None:
        with suppress(ValueError):
            self._handlers.get(hook_type, []).remove(callback)

    def has_handlers(self, hook_type: type[Hook]) -> bool:
        return bool(self._handlers.get(hook_type))

    async def emit(self, payload: Hook) -> HookResult | None:
        for callback in tuple(self._handlers.get(type(payload), ())):
            try:
                result = callback(payload)
                if inspect.isawaitable(result):
                    result = await result
                if result is not None:
                    if not isinstance(result, HookResult):
                        raise TypeError("Expected HookResult")
                    return result
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                logger.exception("Hook %s cancelled itself", type(payload).__name__)
            except Exception:
                logger.exception("Hook %s failed", type(payload).__name__)
        return None
