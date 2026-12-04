"""上下文请求和临时模型视图的数据结构。"""

from dataclasses import dataclass, field

from .offload import OffloadedOutput


@dataclass(frozen=True, slots=True, kw_only=True)
class ContextRequest:
    model: str
    messages: list[dict]
    provider: str = ""
    session_id: str | None = None
    branch_id: str | None = None
    head_entry_id: str | None = None
    context_window: int | None = None
    max_output_tokens: int = 4096
    system_prompt: str = ""
    developer_prompt: str = ""
    tool_schemas: list[dict] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class ContextBudget:
    context_window: int
    reserved_output_tokens: int
    safety_margin_tokens: int
    input_budget: int
    soft_limit_tokens: int
    target_tokens_after_compaction: int


@dataclass(frozen=True, slots=True)
class ContextView:
    messages: list[dict]
    estimated_tokens: int
    budget: ContextBudget
    source_entry_ids: tuple[str, ...] = ()
    compaction_entry_id: str | None = None
    compacted: bool = False
    warnings: tuple[str, ...] = ()
    tokens_before_compaction: int | None = None
    request_chars: int | None = None
    raw_request_chars: int | None = None
    raw_estimated_tokens: int | None = None
    offloaded_outputs: tuple[OffloadedOutput, ...] = ()
    offloaded_chars_before: int = 0
    offloaded_chars_after: int = 0
    offloaded_estimated_tokens: int | None = None
