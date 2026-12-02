import asyncio
import json
import os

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


def test_complete_invalid_tail_is_quarantined_and_duplicate_entry_rejected(tmp_path):
    from mcode.session.errors import DuplicateEntryError

    async def exercise():
        store = SessionStore(tmp_path)
        async with await store.create() as session:
            entry = await session.append_message({"role": "user", "content": "hi"}, commit_id="a")
        path = tmp_path / f"{session.session_id}.jsonl"
        prefix = path.read_bytes()
        with path.open("ab") as log:
            log.write(b"{bad record}\n")
        async with await store.open(session.session_id) as opened:
            assert len((await opened.get_history()).messages) == 1
        assert path.read_bytes().startswith(prefix)
        marker = json.loads(path.read_bytes().splitlines()[-1])
        assert marker["record_type"] == "TailRecovered"
        assert marker["offset"] == len(prefix)
        assert (tmp_path / marker["quarantine"]).read_bytes() == b"{bad record}\n"

        with path.open("ab") as log:
            log.write(entry.model_dump_json().encode() + b"\n")
        with pytest.raises(DuplicateEntryError):
            await store.open(session.session_id)

    asyncio.run(exercise())


def test_writer_lease_is_exclusive_across_processes(tmp_path):
    import os
    import subprocess
    import sys

    worker = """
import asyncio
import sys

from mcode.session import SessionStore
from mcode.session.errors import SessionBusyError

async def main():
    store = SessionStore(sys.argv[1])
    async with await store.open(sys.argv[2], read_only=True) as snapshot:
        assert (await snapshot.get_history()).info.session_id == sys.argv[2]
    try:
        async with await store.open(sys.argv[2]):
            pass
    except SessionBusyError:
        raise SystemExit(73)

asyncio.run(main())
"""

    async def exercise():
        store = SessionStore(tmp_path)
        async with await store.create() as held:
            env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
            cmd = [sys.executable, "-c", worker, str(tmp_path), held.session_id]
            child = subprocess.run(cmd, env=env, capture_output=True, timeout=15)
            assert child.returncode == 73, child.stderr.decode()
            async with await store.create() as independent:
                assert independent.session_id != held.session_id
        child = subprocess.run(cmd, env=env, capture_output=True, timeout=15)
        assert child.returncode == 0, child.stderr.decode()

    asyncio.run(exercise())


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission modes")
def test_private_session_paths_do_not_change_custom_root(tmp_path, monkeypatch):
    import stat
    from pathlib import Path

    def mode(path):
        return stat.S_IMODE(path.stat().st_mode)

    async def exercise():
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        store = SessionStore()
        previous = os.umask(0)
        try:
            async with await store.create() as session:
                path = store.root / f"{session.session_id}.jsonl"
                assert mode(store.root) == mode(store.root / "locks") == 0o700
                assert mode(path) == 0o600
            path.chmod(0o644)
            (store.root / "locks").chmod(0o755)
            store.root.chmod(0o755)
            with path.open("ab") as log:
                log.write(b"torn tail")
            async with await store.open(session.session_id):
                assert mode(store.root) == mode(store.root / "locks") == 0o700
                assert mode(path) == 0o600
                backup, = store.root.glob("*.corrupt")
                assert backup.read_bytes() == b"torn tail"
                assert mode(backup) == 0o600

            other = tmp_path / "workspace"
            other.mkdir(mode=0o755)
            shared_locks = other / "locks"
            shared_locks.mkdir(mode=0o755)
            unrelated = other / "shared.txt"
            unrelated.write_text("workspace data")
            unrelated.chmod(0o644)
            custom = SessionStore(other)
            async with await custom.create() as selected:
                assert mode(other / f"{selected.session_id}.jsonl") == 0o600
            assert mode(other) == 0o755 and mode(unrelated) == 0o644
            assert mode(shared_locks) == 0o755
        finally:
            os.umask(previous)

    asyncio.run(exercise())
