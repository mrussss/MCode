"""Identify runs with durable starts and no durable terminal marker."""

from .models import RunInterrupted
from .tree import SessionTree


def interrupted_run(tree: SessionTree) -> RunInterrupted | None:
    started = tree.running
    if started is None:
        return None
    return RunInterrupted(
        session_id=started.session_id, run_id=started.run_id, branch_id=started.branch_id,
        last_entry_id=tree.branch(started.branch_id).head_entry_id,
    )
