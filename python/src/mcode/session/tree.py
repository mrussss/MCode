"""独立于存储层回放和校验会话状态。"""

from collections.abc import Iterable

from .errors import DuplicateEntryError, EntryNotFoundError, InvalidBranchOperationError, SessionCorruptionError
from .models import (
    ActiveBranchChanged,
    BranchCreated,
    BranchHeadMoved,
    BranchInfo,
    Entry,
    HistoryEntry,
    MessageEntry,
    RunFinished,
    RunInterrupted,
    RunStarted,
    SessionCreated,
    SessionInfo,
    SessionRecord,
)


class SessionTree:
    def __init__(self, session_id: str, records: Iterable[SessionRecord] = ()) -> None:
        self.session_id = session_id
        self.info: SessionInfo | None = None
        self.entries: dict[str, HistoryEntry] = {}
        self.branches: dict[str, BranchInfo] = {}
        self.commits: dict[str, MessageEntry] = {}
        self.record_ids: set[str] = set()
        self.run_ids: set[str] = set()
        self.running: RunStarted | None = None
        self.next_sequence = 0
        self.interrupted: list[RunInterrupted] = []
        for record in records:
            self.check(record)
            self.apply(record)

    def branch(self, branch_id: str | None = None) -> BranchInfo:
        key = branch_id if branch_id is not None else self.info.active_branch_id
        try:
            return self.branches[key]
        except KeyError:
            raise InvalidBranchOperationError("Unknown branch") from None

    def path(self, head: str | None) -> tuple[HistoryEntry, ...]:
        history = []
        while head is not None:
            try:
                entry = self.entries[head]
            except KeyError:
                raise EntryNotFoundError("Unknown history entry") from None
            history.append(entry)
            head = entry.parent_id
        return tuple(reversed(history))

    def check(self, record: SessionRecord) -> None:
        def require(condition: bool, message: str) -> None:
            if not condition:
                raise SessionCorruptionError(message)

        require(record.session_id == self.session_id, "Record belongs to a different session")
        if record.record_id in self.record_ids:
            raise DuplicateEntryError("Duplicate record ID")
        if isinstance(record, SessionCreated):
            require(self.info is None, "Duplicate session header")
            return
        require(self.info is not None, "Missing session header")

        match record:
            case Entry():
                if record.entry_id in self.entries:
                    raise DuplicateEntryError("Duplicate entry ID")
                branch = self.branches.get(record.branch_id)
                require(
                    branch is not None
                    and record.branch_id == self.info.active_branch_id
                    and record.parent_id == branch.head_entry_id,
                    "Invalid entry parent or branch",
                )
                if isinstance(record, MessageEntry):
                    require(record.commit_id not in self.commits, "Duplicate committed message")
                    active_id = self.running.run_id if self.running else None
                    require(record.run_id == active_id, "Message belongs to a different run")
                    require(
                        record.run_id is None or record.sequence == self.next_sequence, "Invalid run message sequence"
                    )
                else:
                    require(record.source_head_entry_id == record.parent_id, "Invalid compaction source head")
                    ids = [entry.entry_id for entry in self.path(record.parent_id) if isinstance(entry, MessageEntry)]
                    require(record.covered_through_entry_id in ids, "Invalid compaction coverage")
                    cut = ids.index(record.covered_through_entry_id) + 1
                    require(tuple(ids[cut:]) == record.retained_tail_entry_ids, "Invalid compaction tail")
            case BranchCreated():
                require(self.running is None, "Branch created during a run")
                require(record.branch_id not in self.branches, "Duplicate branch ID")
                parent = self.branches.get(record.parent_branch_id)
                source = self.entries.get(record.from_entry_id)
                require(
                    parent is not None
                    and source is not None
                    and (source.branch_id == parent.branch_id or source in self.path(parent.head_entry_id)),
                    "Invalid fork origin",
                )
            case BranchHeadMoved() | ActiveBranchChanged():
                require(self.running is None and record.branch_id in self.branches, "Invalid branch change")
                if isinstance(record, BranchHeadMoved):
                    require(record.head_entry_id is None or record.head_entry_id in self.entries, "Missing branch head")
            case RunStarted():
                require(self.running is None and record.run_id not in self.run_ids, "Invalid run start")
                require(record.branch_id == self.info.active_branch_id, "Run started on an inactive branch")
            case RunFinished() | RunInterrupted():
                require(
                    self.running is not None and record.run_id == self.running.run_id,
                    "Terminal record for an inactive run",
                )
                if isinstance(record, RunInterrupted):
                    require(
                        record.branch_id == self.running.branch_id
                        and record.last_entry_id == self.branch(record.branch_id).head_entry_id,
                        "Invalid interrupted run position",
                    )

    def apply(self, record: SessionRecord) -> None:
        self.record_ids.add(record.record_id)
        timestamp = record.timestamp
        match record:
            case SessionCreated():
                self.info = SessionInfo(
                    session_id=self.session_id,
                    title=record.title,
                    created_at=timestamp,
                    updated_at=timestamp,
                    active_branch_id=record.branch_id,
                    metadata=record.metadata,
                )
                self.branches[record.branch_id] = BranchInfo(
                    branch_id=record.branch_id,
                    name="main",
                    created_at=timestamp,
                    updated_at=timestamp,
                )
                return
            case BranchCreated():
                self.branches[record.branch_id] = BranchInfo(
                    branch_id=record.branch_id,
                    name=record.name,
                    parent_branch_id=record.parent_branch_id,
                    forked_from_entry_id=record.from_entry_id,
                    head_entry_id=record.from_entry_id,
                    created_at=timestamp,
                    updated_at=timestamp,
                )
            case Entry() | BranchHeadMoved():
                if isinstance(record, Entry):
                    self.entries[record.entry_id] = record
                    head = record.entry_id
                else:
                    head = record.head_entry_id
                branch = self.branches[record.branch_id]
                self.branches[record.branch_id] = branch.model_copy(
                    update={"head_entry_id": head, "updated_at": timestamp},
                )
                if isinstance(record, MessageEntry):
                    self.commits[record.commit_id] = record
                    self.next_sequence += record.run_id is not None
            case RunStarted():
                self.running = record
                self.run_ids.add(record.run_id)
                self.next_sequence = 0
            case RunFinished() | RunInterrupted():
                self.running = None
                if isinstance(record, RunInterrupted):
                    self.interrupted.append(record)

        active = self.info.active_branch_id
        if isinstance(record, ActiveBranchChanged) or isinstance(record, BranchCreated) and record.activate:
            active = record.branch_id
        self.info = self.info.model_copy(update={"active_branch_id": active, "updated_at": timestamp})
