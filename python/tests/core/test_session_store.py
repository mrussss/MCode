import asyncio
import json

import pytest

from mcode.session import SessionStore
from mcode.session.errors import SessionBusyError, SessionCorruptionError, SessionSchemaVersionError


def test_append_recovery_and_branches(tmp_path):
    async def exercise():
        store = SessionStore(tmp_path)
        session = await store.create("Timeline")
        path = tmp_path / f"{session.session_id}.jsonl"
        prefix = path.read_bytes()
        await session.start_run("run")
        first = await session.append_message({"role": "user", "content": "hi"}, run_id="run", commit_id="a")
        assert first == await session.append_message(first.message, run_id="run", commit_id="a")
        await session.append_message({"role": "assistant", "content": "hello"}, run_id="run", commit_id="b")
        assert path.read_bytes().startswith(prefix)
        with pytest.raises(SessionBusyError):
            await store.open(session.session_id)
        async with await store.open(session.session_id, read_only=True) as snapshot:
            assert len((await snapshot.get_history()).messages) == 2
        await session.close()

        with path.open("ab") as log:
            log.write(b'{"record_type":"Message')
        async with await store.open(session.session_id) as reopened:
            history = await reopened.get_history()
            assert len(history.messages) == 2
            assert [run.run_id for run in history.interrupted_runs] == ["run"]
            assert len(list(tmp_path.glob("*.corrupt"))) == 1
            branch = await reopened.rewind(first.entry_id)
            assert (await reopened.get_history()).branch == branch
            assert len((await reopened.get_history()).messages) == 1
            await reopened.switch_branch(history.branch.branch_id)
            assert len((await reopened.get_history()).messages) == 2

        assert [info.title for info in await store.list()] == ["Timeline"]
        await store.delete(session.session_id)
        assert await store.list() == []

    asyncio.run(exercise())


def test_reject_middle_corruption_and_unknown_version(tmp_path):
    async def exercise():
        store = SessionStore(tmp_path)
        session = await store.create()
        await session.append_message({"role": "user", "content": "hi"}, commit_id="a")
        await session.close()
        path = tmp_path / f"{session.session_id}.jsonl"
        header, message = path.read_bytes().splitlines(keepends=True)
        path.write_bytes(header + b"damaged\n" + message)
        with pytest.raises(SessionCorruptionError, match="byte"):
            await store.open(session.session_id)
        raw = json.loads(message)
        path.write_bytes(header + json.dumps({**raw, "schema_version": 2}).encode() + b"\n")
        with pytest.raises(SessionSchemaVersionError):
            await store.open(session.session_id)

    asyncio.run(exercise())
