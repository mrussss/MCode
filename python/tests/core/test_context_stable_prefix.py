import asyncio
import json

import pytest

from mcode.context import ContextManager, ContextRequest
from mcode.context.compaction import SUMMARY_FIELDS
from mcode.session import SessionStore


def request(snapshot, *, window=1000):
    return ContextRequest(
        model="fake", session_id=snapshot.info.session_id, branch_id=snapshot.branch.branch_id,
        head_entry_id=snapshot.branch.head_entry_id, context_window=window, max_output_tokens=100,
        messages=[entry.message for entry in snapshot.messages],
    )


def summarizer(calls):
    async def summarize(messages):
        calls.append(json.loads(messages[1]["content"]))
        return json.dumps({key: f"summary {len(calls)}" for key in SUMMARY_FIELDS})
    return summarize


def assert_prefix(prefix, current):
    assert current[:len(prefix)] == prefix


@pytest.mark.parametrize("turns", [30, 100])
def test_long_conversations_keep_an_append_only_prefix(tmp_path, turns):
    async def exercise():
        manager = ContextManager()
        async with await SessionStore(tmp_path).create() as session:
            previous = None
            for index in range(turns):
                await session.append_message(
                    {"role": "user", "content": f"turn {index}: please continue"}, commit_id=f"u{index}",
                )
                view = await manager.prepare(request(await session.get_history(), window=1_000_000), session=session)
                if previous is not None:
                    assert_prefix(previous.messages, view.messages)
                assert not view.compacted
                previous = view

                await session.append_message(
                    {"role": "assistant", "content": f"answer {index}"}, commit_id=f"a{index}",
                )
                view = await manager.prepare(request(await session.get_history(), window=1_000_000), session=session)
                assert_prefix(previous.messages, view.messages)
                previous = view

            assert len((await session.get_history()).messages) == turns * 2
            assert previous is not None and previous.messages[-1]["content"] == f"answer {turns - 1}"

    asyncio.run(exercise())


def test_multiple_compactions_form_stable_epochs(tmp_path):
    async def exercise():
        calls = []
        manager = ContextManager(summarizer=summarizer(calls))
        async with await SessionStore(tmp_path).create() as session:
            epoch = None
            epochs = 0
            previous = None
            for index in range(15):
                await session.append_message(
                    {"role": "user", "content": f"step {index} " + "a " * 220}, commit_id=f"u{index}",
                )
                view = await manager.prepare(request(await session.get_history()), session=session)
                if view.compacted:
                    epochs += 1
                    epoch = view.messages
                    assert view.messages[0]["role"] == "user"
                    assert view.messages[0]["content"].startswith("Summary of earlier committed conversation")
                elif epoch is not None:
                    assert_prefix(epoch, view.messages)
                elif previous is not None:
                    assert_prefix(previous.messages, view.messages)
                previous = view
                await session.append_message(
                    {"role": "assistant", "content": "done " * 20}, commit_id=f"a{index}",
                )
                view = await manager.prepare(request(await session.get_history()), session=session)
                if view.compacted:
                    epochs += 1
                    epoch = view.messages
                elif epoch is not None:
                    assert_prefix(epoch, view.messages)
                previous = view
            assert epochs >= 2
            assert len(calls) >= epochs

    asyncio.run(exercise())


def test_compacted_epoch_is_identical_after_restart(tmp_path):
    async def exercise():
        calls = []
        manager = ContextManager(summarizer=summarizer(calls))
        store = SessionStore(tmp_path)
        async with await store.create() as session:
            for index in range(4):
                await session.append_message({"role": "user", "content": f"q{index} " + "x " * 300}, commit_id=f"u{index}")
                await session.append_message({"role": "assistant", "content": "ok " * 40}, commit_id=f"a{index}")
            snapshot = await session.get_history()
            compacted = await manager.prepare(request(snapshot), session=session)
            assert compacted.compacted
            session_id = session.session_id
        async with await store.open(session_id) as reopened:
            restored = await manager.prepare(request(await reopened.get_history()), session=reopened)
            assert restored.compaction_entry_id == compacted.compaction_entry_id
            assert not restored.compacted
            assert restored.messages == compacted.messages
            assert_prefix(compacted.messages, restored.messages)
            await reopened.append_message({"role": "user", "content": "after restart"}, commit_id="next")
            following = await manager.prepare(request(await reopened.get_history()), session=reopened)
            assert_prefix(compacted.messages, following.messages)

    asyncio.run(exercise())


def test_fork_and_rewind_preserve_prefixes(tmp_path):
    async def exercise():
        calls = []
        manager = ContextManager(summarizer=summarizer(calls))
        async with await SessionStore(tmp_path).create() as session:
            checkpoints = []
            for index in range(4):
                await session.append_message({"role": "user", "content": f"q{index} " + "x " * 300}, commit_id=f"u{index}")
                await session.append_message({"role": "assistant", "content": "ok " * 40}, commit_id=f"a{index}")
                checkpoints.append(await manager.prepare(
                    request(await session.get_history(), window=1_000_000), session=session,
                ))
            compacted = await manager.prepare(request(await session.get_history()), session=session)
            assert compacted.compacted
            forked = await session.fork((await session.get_history()).branch.head_entry_id, "copy")
            await session.switch_branch(forked.branch_id)
            inherited = await manager.prepare(
                request(await session.get_history(), window=1_000_000), session=session,
            )
            assert inherited.messages == compacted.messages
            await session.append_message({"role": "user", "content": "fork only"}, commit_id="fork-u")
            branch_view = await manager.prepare(request(await session.get_history(), window=1_000_000), session=session)
            assert_prefix(inherited.messages, branch_view.messages)

            await session.rewind(checkpoints[1].source_entry_ids[-1])
            rewound = await manager.prepare(request(await session.get_history(), window=1_000_000), session=session)
            assert rewound.compaction_entry_id is None
            assert rewound.messages == checkpoints[1].messages
            await session.append_message({"role": "user", "content": "rewound branch"}, commit_id="rewind-u")
            rewritten = await manager.prepare(request(await session.get_history(), window=1_000_000), session=session)
            assert_prefix(rewound.messages, rewritten.messages)

    asyncio.run(exercise())


def test_branch_without_compaction_does_not_inherit_another_branch_epoch(tmp_path):
    async def exercise():
        calls = []
        manager = ContextManager(summarizer=summarizer(calls))
        async with await SessionStore(tmp_path).create() as session:
            await session.append_message({"role": "user", "content": "base " * 200}, commit_id="u1")
            await session.append_message({"role": "assistant", "content": "ok " * 40}, commit_id="a1")
            base = (await session.get_history()).branch.head_entry_id
            await session.append_message({"role": "user", "content": "main " * 220}, commit_id="u2")
            await session.append_message({"role": "assistant", "content": "ok " * 40}, commit_id="a2")
            compacted = await manager.prepare(request(await session.get_history()), session=session)
            assert compacted.compacted

            other = await session.fork(base, "other")
            await session.switch_branch(other.branch_id)
            view = await manager.prepare(request(await session.get_history(), window=1_000_000), session=session)
            assert view.compaction_entry_id is None
            assert not view.compacted
            assert view.messages[-1]["content"] == "ok " * 40
            await session.append_message({"role": "user", "content": "other branch"}, commit_id="u3")
            extended = await manager.prepare(request(await session.get_history(), window=1_000_000), session=session)
            assert_prefix(view.messages, extended.messages)

    asyncio.run(exercise())