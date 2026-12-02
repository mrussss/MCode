"""Bind a model request to stable history IDs on one branch."""

from dataclasses import dataclass

from mcode.session import CompactionEntry, SessionSnapshot

from .builder import ContextMessage
from .errors import ContextHistoryError
from .models import ContextRequest


def instruction(message: dict) -> bool:
    return message.get("role") in ("system", "developer")


@dataclass(frozen=True, slots=True)
class ContextHistory:
    messages: list[ContextMessage]
    compaction: CompactionEntry | None = None


def bind_history(request: ContextRequest, snapshot: SessionSnapshot | None) -> ContextHistory:
    conversation = [message for message in request.messages if not instruction(message)]
    if snapshot is None:
        return ContextHistory([ContextMessage(message) for message in conversation])

    if (request.session_id, request.branch_id, request.head_entry_id) != (
        snapshot.info.session_id, snapshot.branch.branch_id, snapshot.branch.head_entry_id,
    ):
        raise ContextHistoryError("Context request refers to a stale session head")
    messages = snapshot.messages
    def normalized(message: dict) -> dict:
        return {**message, "metadata": message.get("metadata")}

    if [normalized(message) for message in conversation] != [
        normalized(entry.message) for entry in messages if not instruction(entry.message)
    ]:
        raise ContextHistoryError("Context request does not match the committed branch history")

    positions = {entry.entry_id: index for index, entry in enumerate(snapshot.entries)}
    for entry in reversed(snapshot.entries):
        if isinstance(entry, CompactionEntry):
            source = positions.get(entry.source_head_entry_id, -1)
            covered = positions.get(entry.covered_through_entry_id, -1)
            if not 0 <= covered <= source < positions[entry.entry_id]:
                raise ContextHistoryError("Invalid compaction range on this branch")
            tail = tuple(message.entry_id for message in messages if covered < positions[message.entry_id] <= source)
            if tail != entry.retained_tail_entry_ids:
                raise ContextHistoryError("Invalid compaction tail on this branch")
            visible = [
                ContextMessage(message.message, message.entry_id, message.run_id)
                for message in messages if positions[message.entry_id] > covered and not instruction(message.message)
            ]
            return ContextHistory(visible, entry)
    return ContextHistory([
        ContextMessage(entry.message, entry.entry_id, entry.run_id)
        for entry in messages if not instruction(entry.message)
    ])
