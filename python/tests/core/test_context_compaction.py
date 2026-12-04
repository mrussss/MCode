import asyncio
import json

import pytest

from mcode.context import ContextManager, ContextRequest
from mcode.context.compaction import SUMMARY_FIELDS
from mcode.context.errors import ContextBudgetExceeded
from mcode.session import SessionStore
from mcode.session.errors import SessionPersistenceError


def request(snapshot, *, window=1000):
    return ContextRequest(
        model="fake", session_id=snapshot.info.session_id, branch_id=snapshot.branch.branch_id,
        head_entry_id=snapshot.branch.head_entry_id, context_window=window, max_output_tokens=90,
        tool_schemas=[{"name": "read", "description": "file " * 65}],
        messages=[entry.message for entry in snapshot.messages],
    )


def test_compaction_follows_entry_paths_across_restarts(tmp_path):
    async def exercise():
        calls = []

        async def summarize(messages, output_tokens):
            calls.append(json.loads(messages[1]["content"]))
            assert output_tokens == 90
            return json.dumps({key: "earlier fact" for key in SUMMARY_FIELDS})

        manager = ContextManager(summarizer=summarize)
        store = SessionStore(tmp_path)
        async with await store.create() as session:
            begin = await session.append_message({"role": "user", "content": "a " * 1350}, commit_id="a")
            await session.append_message({"role": "assistant", "content": "b " * 400}, commit_id="b")
            main = (await session.get_history()).branch
            left = await session.fork(main.head_entry_id, "left")
            right = await session.fork(main.head_entry_id, "right")
            await session.switch_branch(left.branch_id)
            await session.append_message({"role": "user", "content": "left"}, commit_id="c")
            view = await manager.prepare(request(await session.get_history()), session=session)
            assert view.compacted
            assert view.messages[-1]["content"] == "left"
            assert view.estimated_tokens < view.budget.input_budget
            head = view.compaction_entry_id
            inherited = await session.fork(head, "after")
        async with await store.open(session.session_id) as session:
            restored = await manager.prepare(request(await session.get_history()), session=session)
            assert restored.compaction_entry_id == head and not restored.compacted
            assert len((await session.get_history()).messages) == 3
            await session.switch_branch(inherited.branch_id)
            assert (await manager.prepare(request(await session.get_history()), session=session)).compaction_entry_id == head
            await session.switch_branch(right.branch_id)
            right_view = await manager.prepare(request(await session.get_history(), window=2000), session=session)
            assert right_view.compaction_entry_id is None
            await session.rewind(begin.entry_id)
            rewind = await manager.prepare(request(await session.get_history(), window=2000), session=session)
            assert rewind.compaction_entry_id is None
            assert rewind.messages == [begin.message]
        assert len(calls) == 2
        assert calls[1]["previous_summary"]["goal"] == "earlier fact"
        assert calls[0]["history"][0]["content"] == begin.message["content"]

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["malformed", "provider_error"])
def test_bad_summary_never_persists(tmp_path, failure):
    async def exercise():
        async def summarize(messages, output_tokens):
            if failure == "provider_error":
                raise RuntimeError("Injected summary model failure")
            return "{}"

        async with await SessionStore(tmp_path).create() as session:
            for i in range(3):
                await session.append_message({"role": "user", "content": "a " * 650}, commit_id=f"user-{i}")
                await session.append_message({"role": "assistant", "content": "reply"}, commit_id=f"assistant-{i}")
            snapshot = await session.get_history()
            manager = ContextManager(summarizer=summarize)
            with pytest.raises(ContextBudgetExceeded):
                await manager.prepare(request(snapshot), session=session)
            assert (await session.get_history()).entries == snapshot.entries

    asyncio.run(exercise())


def test_persistence_failure_cannot_publish_a_compacted_view(tmp_path, monkeypatch):
    async def exercise():
        async def summarize(messages, output_tokens):
            return json.dumps({key: "earlier fact" for key in SUMMARY_FIELDS})

        async def fail(*args, **kwargs):
            raise SessionPersistenceError("Injected compaction write failure")

        async with await SessionStore(tmp_path).create() as session:
            await session.append_message({"role": "user", "content": "a " * 1350}, commit_id="a")
            await session.append_message({"role": "assistant", "content": "b " * 400}, commit_id="b")
            await session.append_message({"role": "user", "content": "continue"}, commit_id="c")
            snapshot = await session.get_history()
            monkeypatch.setattr(session, "append_compaction", fail)
            manager = ContextManager(summarizer=summarize)
            with pytest.raises(SessionPersistenceError):
                await manager.prepare(request(snapshot), session=session)
            assert (await session.get_history()).entries == snapshot.entries

    asyncio.run(exercise())


def test_unknown_tool_result_survives_compaction_and_reopen(tmp_path):
    from dataclasses import replace

    async def exercise():
        async def summarize(messages, output_tokens):
            return json.dumps({key: "summary intentionally omits tool outcomes" for key in SUMMARY_FIELDS})

        manager = ContextManager(summarizer=summarize)
        store = SessionStore(tmp_path)
        async with await store.create() as session:
            await session.append_message({"role": "user", "content": "task " * 300}, commit_id="user")
            assistant = await session.append_message({
                "role": "assistant", "content": "", "metadata": {"tool_calls": [
                    {"id": "done", "name": "check"}, {"id": "missing", "name": "check"},
                ]},
            }, commit_id="calls")
            result = await session.append_message({
                "role": "tool", "content": "confirmed", "metadata": {"tool_call_id": "done", "tool_name": "check"},
            }, commit_id="real")
            await session.append_message({"role": "user", "content": "continue"}, commit_id="next")
            history = await session.get_history()
            roomy = replace(request(history), context_window=6000)
            path = tmp_path / f"{session.session_id}.jsonl"
            raw = path.read_bytes()
            for _ in range(2):
                view = await manager.prepare(roomy, session=session)
                assert [m.get("metadata", {}).get("tool_call_id") for m in view.messages if m["role"] == "tool"] == [
                    "done", "missing",
                ]
                assert "UNKNOWN" in view.messages[-2]["content"]
                assert assistant.entry_id in view.source_entry_ids and result.entry_id in view.source_entry_ids
                assert path.read_bytes() == raw

            compacted = await manager.compact(roomy, session=session)
            assert compacted.compacted
            record = (await session.get_history()).entries[-1]
            assert record.covered_through_entry_id == result.entry_id
            assert '["check", "missing"]: UNKNOWN' in record.summary["critical_context"]
            assert "Inspect external state before retrying" in record.summary["critical_context"]

        async with await store.open(session.session_id) as reopened:
            history = await reopened.get_history()
            assert len(history.messages) == 4
            assert all("UNKNOWN" not in entry.message["content"] for entry in history.messages)
            view = await manager.prepare(replace(request(history), context_window=6000), session=reopened)
            assert '["check", "missing"]: UNKNOWN' in view.messages[0]["content"]
            await reopened.append_message({"role": "assistant", "content": "update " * 200}, commit_id="update")
            await reopened.append_message({"role": "user", "content": "next step"}, commit_id="latest")
            history = await reopened.get_history()
            view = await manager.compact(replace(request(history), context_window=6000), session=reopened)
            assert '["check", "missing"]: UNKNOWN' in view.messages[0]["content"]
            assert view.messages[0]["content"].count('["check", "missing"]: UNKNOWN') == 1

    asyncio.run(exercise())
