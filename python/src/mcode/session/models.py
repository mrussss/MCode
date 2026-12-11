"""会话日志的版本化记录和对外快照。"""

from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator


def now() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return str(uuid4())


class SessionModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SessionInfo(SessionModel):
    session_id: str
    title: str
    created_at: datetime
    updated_at: datetime
    active_branch_id: str
    schema_version: int = 1
    metadata: dict = Field(default_factory=dict)


class BranchInfo(SessionModel):
    branch_id: str
    name: str
    parent_branch_id: str | None = None
    forked_from_entry_id: str | None = None
    head_entry_id: str | None = None
    created_at: datetime
    updated_at: datetime


class Record(SessionModel):
    record_id: str = Field(default_factory=new_id)
    schema_version: Literal[1] = 1
    timestamp: datetime = Field(default_factory=now)
    session_id: str


class SessionCreated(Record):
    record_type: Literal["SessionCreated"] = "SessionCreated"
    title: str
    branch_id: str
    metadata: dict = Field(default_factory=dict)


class BranchCreated(Record):
    record_type: Literal["BranchCreated"] = "BranchCreated"
    branch_id: str
    name: str
    parent_branch_id: str
    from_entry_id: str
    activate: bool = False


class BranchHeadMoved(Record):
    record_type: Literal["BranchHeadMoved"] = "BranchHeadMoved"
    branch_id: str
    head_entry_id: str | None


class ActiveBranchChanged(Record):
    record_type: Literal["ActiveBranchChanged"] = "ActiveBranchChanged"
    branch_id: str


class RunStarted(Record):
    record_type: Literal["RunStarted"] = "RunStarted"
    run_id: str
    branch_id: str


class RunFinished(Record):
    record_type: Literal["RunFinished"] = "RunFinished"
    run_id: str
    status: Literal["completed", "failed", "cancelled", "blocked"]
    reason: str


class RunInterrupted(Record):
    record_type: Literal["RunInterrupted"] = "RunInterrupted"
    run_id: str
    branch_id: str
    last_entry_id: str | None


class TailRecovered(Record):
    record_type: Literal["TailRecovered"] = "TailRecovered"
    reason: str
    offset: int
    quarantine: str


class Entry(Record):
    entry_id: str = Field(default_factory=new_id)
    branch_id: str
    parent_id: str | None

    @property
    def created_at(self) -> datetime:
        return self.timestamp

    @property
    def entry_type(self) -> str:
        return self.record_type


class MessageEntry(Entry):
    record_type: Literal["MessageEntry"] = "MessageEntry"
    message: dict
    run_id: str | None = None
    commit_id: str = Field(min_length=1)
    sequence: int = Field(ge=0)

    @field_validator("message")
    @classmethod
    def validate_message(cls, message: dict) -> dict:
        if message.get("role") not in ("user", "assistant", "tool", "system", "developer"):
            raise ValueError("Invalid message role")
        content = message.get("content")
        if not isinstance(content, str) and (
            not isinstance(content, list) or not all(isinstance(block, dict) for block in content)
        ):
            raise ValueError("Message content must contain text or structured blocks")
        if message.get("metadata") is not None and not isinstance(message["metadata"], dict):
            raise ValueError("Message metadata must be an object")
        return message


class CompactionData(SessionModel):
    source_head_entry_id: str
    covered_through_entry_id: str
    retained_tail_entry_ids: tuple[str, ...]
    summary: dict[str, str]
    model: str | None
    prompt_version: str
    estimator_version: str
    input_tokens_before: int = Field(ge=0)
    input_tokens_after: int = Field(ge=0)


class CompactionEntry(Entry, CompactionData):
    record_type: Literal["CompactionEntry"] = "CompactionEntry"


type HistoryEntry = MessageEntry | CompactionEntry
type SessionRecord = (
    SessionCreated
    | BranchCreated
    | BranchHeadMoved
    | ActiveBranchChanged
    | RunStarted
    | RunFinished
    | RunInterrupted
    | TailRecovered
    | HistoryEntry
)
RECORD = TypeAdapter(
    Annotated[
        SessionCreated
        | BranchCreated
        | BranchHeadMoved
        | ActiveBranchChanged
        | RunStarted
        | RunFinished
        | RunInterrupted
        | TailRecovered
        | MessageEntry
        | CompactionEntry,
        Field(discriminator="record_type"),
    ]
)


class SessionSnapshot(SessionModel):
    info: SessionInfo
    branch: BranchInfo
    entries: tuple[HistoryEntry, ...]
    interrupted_runs: tuple[RunInterrupted, ...] = ()

    @property
    def messages(self) -> tuple[MessageEntry, ...]:
        return tuple(entry for entry in self.entries if isinstance(entry, MessageEntry))


class SessionTreeSnapshot(SessionModel):
    info: SessionInfo
    branches: tuple[BranchInfo, ...]
    entries: tuple[HistoryEntry, ...]
