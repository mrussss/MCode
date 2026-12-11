"""将模型请求关联到同一分支上的稳定历史条目 ID。"""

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
        snapshot.info.session_id,
        snapshot.branch.branch_id,
        snapshot.branch.head_entry_id,
    ):
        raise ContextHistoryError("Context request refers to a stale session head")
    messages = snapshot.messages

    def normalized(message: dict) -> dict:
        return {**message, "metadata": message.get("metadata")}

    if [normalized(message) for message in conversation] != [
        normalized(entry.message) for entry in messages if not instruction(entry.message)
    ]:
        raise ContextHistoryError("Context request does not match the committed branch history")

    latest = next((entry for entry in reversed(snapshot.entries) if isinstance(entry, CompactionEntry)), None)
    if latest is not None:
        positions = {entry.entry_id: index for index, entry in enumerate(snapshot.entries)}
        source = positions.get(latest.source_head_entry_id, -1)
        covered = positions.get(latest.covered_through_entry_id, -1)
        if not 0 <= covered <= source < positions[latest.entry_id]:
            raise ContextHistoryError("Invalid compaction range on this branch")
        remaining = tuple(entry for entry in messages if positions[entry.entry_id] > covered)
        tail = tuple(entry.entry_id for entry in remaining if positions[entry.entry_id] <= source)
        if tail != latest.retained_tail_entry_ids:
            raise ContextHistoryError("Invalid compaction tail on this branch")
        messages = remaining

    return ContextHistory(
        [
            ContextMessage(entry.message, entry.entry_id, entry.run_id)
            for entry in messages
            if not instruction(entry.message)
        ],
        latest,
    )
