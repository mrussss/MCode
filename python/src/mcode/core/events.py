"""每次运行的事件流使用的只读事件。"""

from dataclasses import dataclass
from typing import Literal

from my_agent_llm.events import ProviderFailure

type ToolStatus = Literal["success", "error", "invalid", "rejected", "cancelled", "timed_out"]


@dataclass(frozen=True, slots=True)
class AgentStart:
    system_prompt: str
    user_input: str


@dataclass(frozen=True, slots=True)
class AgentEnd:
    stop_reason: str
    iterations: int
    final_text: str
    error: str | None = None
    blocked_at_start: bool = False
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class MessageStart:
    attempt_id: int


@dataclass(frozen=True, slots=True)
class MessageUpdate:
    attempt_id: int
    delta: str = ""
    reasoning_delta: str = ""


@dataclass(frozen=True, slots=True)
class MessageEnd:
    attempt_id: int
    status: Literal["committed", "discarded"]
    stop_reason: str
    text: str = ""
    reasoning: str = ""
    usage: tuple[tuple[str, int], ...] = ()
    failure: ProviderFailure | None = None
    retry_delay_ms: float | None = None
    usage_partial: bool = False


@dataclass(frozen=True, slots=True)
class ToolCallStart:
    tool_call_id: str
    tool_name: str


@dataclass(frozen=True, slots=True)
class ToolCallUpdate:
    tool_call_id: str
    tool_name: str
    phase: Literal["awaiting_permission", "running", "progress"]
    progress: str | None = None


@dataclass(frozen=True, slots=True)
class ToolCallEnd:
    tool_call_id: str
    tool_name: str
    status: ToolStatus
    error_code: str | None = None
    approval_ms: float | None = None
    execution_ms: float | None = None
    diagnostics: tuple[tuple[str, str | int | float | bool | None], ...] = ()


@dataclass(frozen=True, slots=True)
class AutoRetryStart:
    attempt: int
    max_attempts: int
    delay_ms: float
    error_message: str


@dataclass(frozen=True, slots=True)
class AutoRetryEnd:
    success: bool
    attempt: int
    final_error: str | None = None


@dataclass(frozen=True, slots=True)
class ContextCompacted:
    entry_id: str
    tokens_before: int
    tokens_after: int
    input_budget: int
    summary: str


@dataclass(frozen=True, slots=True)
class CompactionRequest:
    attempt_id: int
    status: Literal["started", "completed", "failed", "cancelled"]
    usage: tuple[tuple[str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class ContextWarning:
    message: str


type Event = (
    AgentStart
    | AgentEnd
    | MessageStart
    | MessageUpdate
    | MessageEnd
    | ToolCallStart
    | ToolCallUpdate
    | ToolCallEnd
    | AutoRetryStart
    | AutoRetryEnd
    | ContextCompacted
    | CompactionRequest
    | ContextWarning
)
