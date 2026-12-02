"""Injection points for durable commits and model request preparation."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from my_agent_llm import Message

from .events import Event


class MessageCommit(Protocol):
    async def __call__(self, message: Message, *, sequence: int) -> None: ...


@dataclass(frozen=True, slots=True)
class RequestInfo:
    tools: list[dict]
    iteration: int
    history_overridden: bool = False


@dataclass(frozen=True, slots=True)
class PreparedRequest:
    messages: list[Message]
    events: tuple[Event, ...] = ()


type ContextPreparation = Callable[[list[Message], RequestInfo], Awaitable[PreparedRequest]]
