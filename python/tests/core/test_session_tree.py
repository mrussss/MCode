import pytest

from mcode.session.errors import DuplicateEntryError, SessionCorruptionError
from mcode.session.models import BranchCreated, MessageEntry, SessionCreated
from mcode.session.tree import SessionTree


def test_tree_replay_and_fork():
    header = SessionCreated(session_id="session", branch_id="main", title="Tree")
    first = MessageEntry(
        session_id="session", branch_id="main", parent_id=None, message={"role": "user", "content": "hello"},
        sequence=0, commit_id="first",
    )
    second = MessageEntry(
        session_id="session", branch_id="main", parent_id=first.entry_id,
        message={"role": "assistant", "content": "hi"}, sequence=1, commit_id="second",
    )
    fork = BranchCreated(
        session_id="session", branch_id="fork", name="Fork", parent_branch_id="main",
        from_entry_id=first.entry_id, activate=True,
    )
    tree = SessionTree("session", [header, first, second, fork])
    assert tree.path(tree.branch().head_entry_id) == (first,)
    assert tree.path(tree.branch("main").head_entry_id) == (first, second)
    with pytest.raises(DuplicateEntryError):
        tree.check(first)
    wrong_parent = first.model_copy(update={"entry_id": "different", "record_id": "different", "branch_id": "fork"})
    with pytest.raises(SessionCorruptionError, match="parent"):
        tree.check(wrong_parent)
