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


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission modes")
def test_managed_read_only_migrates_existing_permissions_without_recovery(tmp_path, monkeypatch):
    import stat
    from pathlib import Path

    from mcode.session.models import new_id

    def mode(path):
        return stat.S_IMODE(path.stat().st_mode)

    async def exercise():
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        store = SessionStore()
        assert await store.list() == []
        assert not store.root.exists()
        async with await store.create("active") as writer:
            await writer.start_run("held-run")
            log = store.root / f"{writer.session_id}.jsonl"
            backup = store.root / f"{writer.session_id}.{new_id()}.corrupt"
            backup.write_bytes(b"old tail")
            unrelated = store.root / f"{writer.session_id}.custom.corrupt"
            unrelated.write_bytes(b"outside the naming convention")
            locks = store.root / "locks"
            for path in (store.root, locks):
                path.chmod(0o755)
            for path in (log, backup, unrelated):
                path.chmod(0o644)
            original = log.read_bytes()
            assert [item.title for item in await store.list()] == ["active"]
            assert mode(store.root) == mode(locks) == 0o700
            assert mode(log) == mode(backup) == 0o600
            assert mode(unrelated) == 0o644

            second_backup = store.root / f"{writer.session_id}.{new_id()}.corrupt"
            second_backup.write_bytes(b"another old tail")
            second_backup.chmod(0o644)
            log.chmod(0o644)
            async with await store.open(writer.session_id, read_only=True) as snapshot:
                assert not (await snapshot.get_history()).interrupted_runs
            assert mode(log) == mode(second_backup) == 0o600
            assert log.read_bytes() == original
            assert backup.read_bytes() == b"old tail"
            assert second_backup.read_bytes() == b"another old tail"

            def reject_chmod(*args, **kwargs):
                pytest.fail("Incorrectly applied chmod to an already private path")

            with monkeypatch.context() as patch:
                patch.setattr("mcode.session.jsonl.os.fchmod", reject_chmod)
                patch.setattr(Path, "chmod", reject_chmod)
                assert len(await store.list()) == 1
            await writer.finish_run("held-run", "completed", "completed")

        custom = SessionStore(store.root)
        log.chmod(0o644)
        backup.chmod(0o644)
        assert len(await custom.list()) == 1
        assert mode(log) == mode(backup) == 0o644

    asyncio.run(exercise())


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission modes")
def test_read_only_migration_rejects_linked_backup(tmp_path, monkeypatch):
    from pathlib import Path

    from mcode.session.errors import SessionPersistenceError
    from mcode.session.models import new_id

    async def exercise():
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        store = SessionStore()
        async with await store.create() as session:
            session_id = session.session_id
        target = tmp_path / "unrelated"
        target.write_bytes(b"outside")
        target.chmod(0o644)
        alias = store.root / f"{session_id}.{new_id()}.corrupt"
        alias.hardlink_to(target)
        with pytest.raises(SessionPersistenceError, match="permissions"):
            await store.open(session_id, read_only=True)
        assert target.stat().st_mode & 0o777 == 0o644
        assert target.read_bytes() == b"outside"

    asyncio.run(exercise())


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission modes")
def test_read_only_open_secures_log_without_creating_locks(tmp_path, monkeypatch):
    from pathlib import Path

    from mcode.session.models import SessionCreated, new_id

    async def exercise():
        monkeypatch.setattr(Path, "home", lambda: tmp_path)
        store = SessionStore()
        store.root.mkdir(parents=True)
        header = SessionCreated(session_id=new_id(), branch_id=new_id(), title="Legacy")
        log = store.root / f"{header.session_id}.jsonl"
        original = header.model_dump_json().encode() + b"\n{torn"
        log.write_bytes(original)
        log.chmod(0o644)
        async with await store.open(header.session_id, read_only=True) as session:
            assert (await session.get_info()).title == "Legacy"
        assert log.stat().st_mode & 0o777 == 0o600
        assert log.read_bytes() == original
        assert list(store.root.iterdir()) == [log]

    asyncio.run(exercise())
