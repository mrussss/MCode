"""会话操作入口。可写实例持有独占写锁，直到调用 close()。"""

import asyncio
from copy import deepcopy
from pathlib import Path

from .errors import InvalidBranchOperationError, SessionBusyError, SessionPersistenceError
from .models import (
    ActiveBranchChanged,
    BranchCreated,
    BranchInfo,
    CompactionData,
    CompactionEntry,
    MessageEntry,
    RunFinished,
    RunStarted,
    SessionInfo,
    SessionRecord,
    SessionSnapshot,
    SessionTreeSnapshot,
    new_id,
)
from .storage import SessionStorage
from .tree import SessionTree


class Session:
    def __init__(self, storage: SessionStorage, tree: SessionTree) -> None:
        self._storage = storage
        self._tree = tree
        self._lock = asyncio.Lock()
        self._closed = False

    @property
    def session_id(self) -> str:
        return self._tree.session_id

    @property
    def tool_results_dir(self) -> Path:
        """保存本会话派生的工具输出文件，跟随会话生命周期。"""
        return self._storage.path.parent / "tool-results" / self.session_id

    def _ensure_open(self) -> None:
        if self._closed:
            raise SessionPersistenceError("Session is closed")

    async def _save(self, record: SessionRecord) -> None:
        self._tree.check(record)
        await self._storage.append(record.model_dump(mode="json"))
        self._tree.apply(record)

    def _require_run(self, run_id: str | None) -> None:
        active = self._tree.running
        if (active.run_id if active else None) != run_id:
            raise SessionBusyError("Session run does not match the requested operation")

    async def append_message(
        self,
        message: dict,
        *,
        run_id: str | None = None,
        commit_id: str,
        sequence: int | None = None,
    ) -> MessageEntry:
        async with self._lock:
            self._ensure_open()
            branch = self._tree.branch()
            previous = self._tree.commits.get(commit_id)
            if previous is not None:
                if (
                    previous.run_id != run_id
                    or previous.branch_id != branch.branch_id
                    or previous.message != message
                    or (sequence is not None and sequence != previous.sequence)
                ):
                    raise InvalidBranchOperationError("Commit ID already belongs to a different message")
                return previous.model_copy(deep=True)
            self._require_run(run_id)
            entry = MessageEntry(
                session_id=self.session_id,
                branch_id=branch.branch_id,
                parent_id=branch.head_entry_id,
                message=deepcopy(message),
                run_id=run_id,
                commit_id=commit_id,
                sequence=self._tree.next_sequence if sequence is None else sequence,
            )
            await self._save(entry)
            return entry.model_copy(deep=True)

    async def append_compaction(
        self,
        compaction: CompactionData,
        *,
        run_id: str | None = None,
        branch_id: str | None = None,
    ) -> CompactionEntry:
        async with self._lock:
            self._ensure_open()
            self._require_run(run_id)
            branch = self._tree.branch()
            if (
                branch_id is not None and branch.branch_id != branch_id
            ) or compaction.source_head_entry_id != branch.head_entry_id:
                raise InvalidBranchOperationError("Session changed during compaction")
            entry = CompactionEntry(
                session_id=self.session_id,
                branch_id=branch.branch_id,
                parent_id=branch.head_entry_id,
                **compaction.model_dump(),
            )
            await self._save(entry)
            return entry.model_copy(deep=True)

    async def get_history(self, branch_id: str | None = None) -> SessionSnapshot:
        async with self._lock:
            self._ensure_open()
            branch = self._tree.branch(branch_id)
            return SessionSnapshot(
                info=self._tree.info,
                branch=branch,
                entries=self._tree.path(branch.head_entry_id),
                interrupted_runs=tuple(run for run in self._tree.interrupted if run.branch_id == branch.branch_id),
            ).model_copy(deep=True)

    async def get_info(self) -> SessionInfo:
        async with self._lock:
            self._ensure_open()
            return self._tree.info.model_copy(deep=True)

    async def get_tree(self) -> SessionTreeSnapshot:
        async with self._lock:
            self._ensure_open()
            return SessionTreeSnapshot(
                info=self._tree.info,
                branches=tuple(self._tree.branches.values()),
                entries=tuple(self._tree.entries.values()),
            ).model_copy(deep=True)

    async def list_branches(self) -> list[BranchInfo]:
        async with self._lock:
            self._ensure_open()
            return list(self._tree.branches.values())

    async def _fork(self, entry_id: str, name: str | None, *, activate: bool) -> BranchInfo:
        async with self._lock:
            self._ensure_open()
            self._require_run(None)
            entry = self._tree.path(entry_id)[-1]
            active = self._tree.branch()
            parent = active.branch_id if entry in self._tree.path(active.head_entry_id) else entry.branch_id
            record = BranchCreated(
                session_id=self.session_id,
                branch_id=new_id(),
                parent_branch_id=parent,
                from_entry_id=entry_id,
                name=name or ("rewind" if activate else "fork"),
                activate=activate,
            )
            await self._save(record)
            return self._tree.branch(record.branch_id)

    async def fork(self, from_entry_id: str, name: str | None = None) -> BranchInfo:
        return await self._fork(from_entry_id, name, activate=False)

    async def rewind(self, to_entry_id: str) -> BranchInfo:
        return await self._fork(to_entry_id, None, activate=True)

    async def switch_branch(self, branch_id: str) -> None:
        async with self._lock:
            self._ensure_open()
            self._require_run(None)
            self._tree.branch(branch_id)
            if self._tree.info.active_branch_id != branch_id:
                await self._save(ActiveBranchChanged(session_id=self.session_id, branch_id=branch_id))

    async def start_run(self, run_id: str) -> SessionSnapshot:
        async with self._lock:
            self._ensure_open()
            self._require_run(None)
            branch = self._tree.branch()
            await self._save(RunStarted(session_id=self.session_id, run_id=run_id, branch_id=branch.branch_id))
            return SessionSnapshot(
                info=self._tree.info,
                branch=branch,
                entries=self._tree.path(branch.head_entry_id),
            ).model_copy(deep=True)

    async def finish_run(self, run_id: str, status: str, reason: str) -> None:
        async with self._lock:
            self._ensure_open()
            self._require_run(run_id)
            await self._save(RunFinished(session_id=self.session_id, run_id=run_id, status=status, reason=reason))

    async def close(self) -> None:
        async with self._lock:
            if not self._closed:
                await self._storage.close()
                self._closed = True

    async def __aenter__(self) -> Session:
        self._ensure_open()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()
