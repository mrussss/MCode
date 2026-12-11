"""参考 My-Pi-Agent 实现的工具契约与注册表。"""

import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from my_agent_llm.models import Message, MessageContent

from ..cancellation import CancellationToken

type ToolContent = MessageContent
type ToolDiagnostics = tuple[tuple[str, str | int | float | bool | None], ...]


@dataclass(frozen=True, slots=True)
class ToolResult:
    content: ToolContent
    is_error: bool = False
    error_code: str | None = None
    interrupted: Literal["timed_out", "cancelled"] | None = None
    diagnostics: ToolDiagnostics = ()


@dataclass(frozen=True, slots=True, weakref_slot=True)
class ToolExecutionContext:
    tool_call_id: str
    cancellation_token: CancellationToken
    report_progress: Callable[[str], None]


type ToolHandler[Args: BaseModel] = Callable[[Args, ToolExecutionContext], ToolResult | Awaitable[ToolResult]]


@dataclass(frozen=True, slots=True)
class ToolSpec[Args: BaseModel]:
    """同步处理器应短时且无副作用，异步处理器负责释放自身资源。"""

    name: str
    description: str
    input_model: type[Args]
    handler: ToolHandler[Args]
    timeout_s: float | None = None
    parallel_safe: bool = False
    hidden: bool = False

    def __post_init__(self) -> None:
        if not self.name or not issubclass(self.input_model, BaseModel):
            raise ValueError("Tool requires a name and a Pydantic input model")
        if self.timeout_s is not None and (not math.isfinite(self.timeout_s) or self.timeout_s <= 0):
            raise ValueError("Tool timeout must be finite and positive")


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec[Any]] = {}
        self._active_runs = 0

    def register(self, tool: ToolSpec[Any]) -> None:
        if self._active_runs:
            raise RuntimeError("Tools cannot change during an active run")
        if tool.name in self._tools:
            raise ValueError(f"Tool already registered: {tool.name}")
        self._tools[tool.name] = tool

    def unregister(self, name: str) -> None:
        if self._active_runs:
            raise RuntimeError("Tools cannot change during an active run")
        self._tools.pop(name, None)

    def get(self, name: str) -> ToolSpec[Any] | None:
        return self._tools.get(name)

    def list(self) -> tuple[ToolSpec[Any], ...]:
        return tuple(self._tools.values())

    def get_schemas(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.input_model.model_json_schema(),
                },
            }
            for tool in self.list()
            if not tool.hidden
        ]

    def begin_run(self) -> None:
        self._active_runs += 1

    def end_run(self) -> None:
        self._active_runs -= 1


@dataclass(frozen=True, slots=True)
class ToolCallResult:
    tool_call_id: str
    tool_name: str
    result: ToolResult
    terminate: bool = False

    def to_message(self) -> Message:
        return Message(
            role="tool",
            content=self.result.content,
            metadata={
                "tool_call_id": self.tool_call_id,
                "tool_name": self.tool_name,
                "is_error": self.result.is_error,
                "error_code": self.result.error_code,
            },
        )
