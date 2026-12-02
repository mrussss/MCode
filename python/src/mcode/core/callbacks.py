"""Injection points for durable commits and model request preparation."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from my_agent_llm import Message


class MessageCommit(Protocol):
    async def __call__(self, message: Message, *, sequence: int) -> None: ...


@dataclass(frozen=True, slots=True)
class RequestInfo:
    tools: list[dict]
    iteration: int


type ContextPreparation = Callable[[list[Message], RequestInfo], Awaitable[list[Message]]]
