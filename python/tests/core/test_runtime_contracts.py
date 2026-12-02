from mcode.session.models import RECORD, CompactionEntry, MessageEntry, SessionCreated


def test_versioned_records_round_trip():
    session = SessionCreated(session_id="test", title="Test", branch_id="main")
    message = MessageEntry(
        session_id=session.session_id, branch_id=session.branch_id, parent_id=None,
        message={"role": "assistant", "content": "", "metadata": {"tool_calls": [{"id": "a"}]}},
        commit_id="run:0", sequence=0,
    )
    compaction = CompactionEntry(
        session_id=session.session_id, branch_id=session.branch_id, parent_id=message.entry_id,
        source_head_entry_id=message.entry_id, covered_through_entry_id=message.entry_id,
        retained_tail_entry_ids=(), summary={"goal": "Test"}, model=None,
        prompt_version="1", estimator_version="1", input_tokens_before=100, input_tokens_after=50,
    )
    for record in (session, message, compaction):
        assert RECORD.validate_json(record.model_dump_json()) == record
