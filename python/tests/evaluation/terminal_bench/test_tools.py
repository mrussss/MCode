import asyncio
import os
import shlex
from pathlib import Path
from uuid import uuid4

import pytest

pytest.importorskip("harbor")
from harbor.environments.base import ExecResult
from mcode.evaluation.terminal_bench import container_files
from mcode.evaluation.terminal_bench.tools import HarborToolRegistry


class FakeEnvironment:
    def __init__(self, cwd):
        self.cwd = str(cwd)
        self.commands = []
        self.on_exec = lambda command: None
        self.path = os.environ["PATH"]

    async def exec(self, command, cwd=None, timeout_sec=None):
        self.commands.append((command, cwd))
        assert cwd == self.cwd
        self.on_exec(command)
        # Exercise the exact shell and Perl payload using a temporary fixture directory.
        process = await asyncio.create_subprocess_exec(
            "/bin/bash", "-c", command, cwd=cwd, env={"PATH": self.path},
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout_sec)
        return ExecResult(stdout=stdout.decode(errors="replace"), stderr=stderr.decode(errors="replace"),
                          return_code=process.returncode)


async def call(registry, name, **kwargs):
    tool = registry.get(name)
    return await tool.handler(tool.input_model.model_validate(kwargs), None)


def test_read_write_and_path_quoting(tmp_path):
    async def run():
        env = FakeEnvironment(tmp_path)
        registry = HarborToolRegistry(env, str(tmp_path))
        assert registry._path("./nested/../tree") == str(tmp_path / "tree")
        assert registry._path("/tmp/x") == "/tmp/x"
        with pytest.raises(ValueError):
            registry._path("")
        name = "nested/a quote '\"\n;$.txt"
        body = "é第一行\nsecond\nthird"
        write = await call(registry, "write", path=name, content=body)
        assert not write.is_error, write
        assert (tmp_path / name).read_bytes() == body.encode()
        assert all(body not in command for command, _ in env.commands)
        read = await call(registry, "read", path=name, offset=2, limit=1)
        assert not read.is_error and "second" in read.content and "next offset 3" in read.content
        assert "third" not in read.content
        assert (await call(registry, "read", path=name, offset=4)).is_error
        assert (await call(registry, "read", path="nested")).is_error
        assert (await call(registry, "write", path=name, content="x\x00y")).is_error
        (tmp_path / "empty").touch()
        assert "[empty file]" in (await call(registry, "read", path="empty")).content
        (tmp_path / "binary").write_bytes(b"binary\x00")
        assert (await call(registry, "read", path="binary")).is_error
        os.mkfifo(tmp_path / "fifo")
        assert (await call(registry, "read", path="fifo")).is_error
        (tmp_path / "long").write_text("é" * 30000)
        page = await call(registry, "read", path="long", limit=1)
        assert not page.is_error and len(page.content.encode()) <= 44 * 1024
    asyncio.run(run())


def test_edit_atomicity_and_bounds(tmp_path):
    async def run():
        env = FakeEnvironment(tmp_path)
        registry = HarborToolRegistry(env, str(tmp_path))
        path = tmp_path / "file"
        path.write_bytes(b"\xef\xbb\xbfabc\r\ndef\r\n")
        path.chmod(0o640)
        def repl(old, new):
            return {"old_text": old, "new_text": new}
        assert not (await call(registry, "edit", path="file", edits=[repl("abc", "xyz"), repl("def", "DEF")])).is_error
        assert path.read_bytes() == b"\xef\xbb\xbfxyz\r\nDEF\r\n"
        assert path.stat().st_mode & 0o777 == 0o640
        inode = path.stat().st_ino
        assert not (await call(registry, "edit", path="file", edits=[repl("xyz", "xyz")])).is_error
        assert path.stat().st_ino == inode
        assert (await call(registry, "edit", path="file", edits=[repl("missing", "x")])).is_error
        assert (await call(registry, "edit", path="file", edits=[repl("xyz", "a"), repl("yz", "b")])).is_error
        path.write_text("aa aa")
        assert (await call(registry, "edit", path="file", edits=[repl("aa", "x")])).is_error
        path.write_text("before")
        def mutate(command):
            if container_files.INSTALL in shlex.split(command)[2]:
                path.write_text("concurrent")
        env.on_exec = mutate
        failed = await call(registry, "edit", path="file", edits=[repl("before", "after")])
        assert failed.is_error and "changed" in failed.content
        assert path.read_text() == "concurrent"
        assert not list(tmp_path.glob(".mcode-*.tmp"))
        env.on_exec = lambda command: None
        assert (await call(registry, "write", path="file", content="é" * 524289)).is_error
        assert not (await call(registry, "write", path="file", content="x" * 1048576)).is_error
        assert path.stat().st_size == 1048576
    asyncio.run(run())


def test_ls_search_and_serial_registration(tmp_path):
    async def run():
        env = FakeEnvironment(tmp_path)
        registry = HarborToolRegistry(env, str(tmp_path))
        assert {tool.name for tool in registry.list()} == {
            "bash", "read", "write", "edit", "ls", "search", "background_status", "background_kill",
        }
        assert {tool.name for tool in registry.list() if tool.parallel_safe} == {"read", "ls", "search", "background_status"}
        assert "[empty directory]" in (await call(registry, "ls")).content
        (tmp_path / ".git").mkdir()
        (tmp_path / ".git" / "secret.txt").write_text("needle")
        (tmp_path / "a.txt").write_text("line\nneedle\n")
        (tmp_path / "b.py").write_text("needle")
        (tmp_path / "copy").symlink_to("a.txt")
        with (tmp_path / "large.txt").open("wb") as file:
            file.write(b"needle")
            file.truncate(16 * 1024 * 1024 + 1)
        listing = await call(registry, "ls", limit=4)
        assert "directory\t.git" in listing.content and "symlink\tcopy" in listing.content
        assert "large.txt" not in listing.content
        matches = await call(registry, "search", pattern="needle", glob="*.txt")
        assert not matches.is_error and "a.txt:2:needle" in matches.content
        assert "secret" not in matches.content and "large" not in matches.content and "b.py" not in matches.content
        if not any((Path(directory) / "rg").is_file() for directory in env.path.split(":")):
            assert (await call(registry, "search", pattern="need.*", regex=True)).is_error
    asyncio.run(run())


def test_bash_exit_truncation_timeout_and_cancellation(tmp_path):
    async def run():
        registry = HarborToolRegistry(FakeEnvironment(tmp_path), str(tmp_path))
        response = await call(registry, "bash", command="printf '\033[32mhello\033[0m\r'; printf error >&2; exit 124")
        assert response.error_code == "nonzero_exit", response
        assert "Exit code: 124\nstdout:\nhello\nstderr:\nerror" in response.content
        bounded = await call(registry, "bash", command="printf '%08000dlast' 0")
        assert "truncated" in bounded.content and "last" in bounded.content
        assert len(bounded.content.encode()) < 7300
        log_path = next(line.rsplit(": ", 1)[-1] for line in bounded.content.splitlines() if line.startswith("stdout log"))
        assert "last" in (await call(registry, "read", path=log_path)).content
        timed = await call(registry, "bash", command="echo BEFORE_TIMEOUT; sleep 10", timeout=1)
        assert timed.interrupted == "timed_out"
        assert "BEFORE_TIMEOUT" in timed.content
        task = asyncio.create_task(call(registry, "bash", command="printf ready > ready; sleep 3; touch survived"))
        async with asyncio.timeout(3):
            while not (tmp_path / "ready").exists():
                await asyncio.sleep(.02)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert not (tmp_path / "survived").exists()
        changed = await call(registry, "bash", command="cd / && pwd")
        assert "stdout:\n/\n" in changed.content
        assert str(tmp_path) in (await call(registry, "bash", command="pwd")).content
    asyncio.run(run())


def test_background_isolation_output_and_abort(tmp_path):
    import json

    async def run():
        environment = FakeEnvironment(tmp_path)
        registry = HarborToolRegistry(environment, str(tmp_path))
        registry.background.root = str(tmp_path / "jobs")
        other_registry = HarborToolRegistry(environment, str(tmp_path))

        async def wait_for_status(job_id, predicate):
            async with asyncio.timeout(4):
                while True:
                    snapshot = json.loads((await call(registry, "background_status", job_id=job_id)).content)
                    if predicate(snapshot):
                        return snapshot
                    await asyncio.sleep(.02)

        try:
            completed = json.loads((await call(
                registry, "bash", command="printf '%05000dlast' 0; printf failure >&2; exit 7", run_in_background=True,
            )).content)["job_id"]
            status = await wait_for_status(completed, lambda row: row["status"] != "running")
            assert status["status"] == "failed" and status["exit_code"] == 7
            assert status["stdout"].endswith("last") and status["stdout_truncated"]
            assert len(status["stdout"]) < 5 * 1024 and status["stderr"] == "failure"
            assert status["stdout_bytes"] == 5004

            running = json.loads((await call(
                registry, "bash", command="echo ready; sleep 20", run_in_background=True,
            )).content)["job_id"]
            assert (await call(other_registry, "background_status", job_id=running)).error_code == "job_not_found"
            await wait_for_status(running, lambda row: row["stdout"] == "ready\n")
            await registry.background.abort()
            status = await wait_for_status(running, lambda row: row["status"] != "running")
            assert status["status"] == "cancelled"
        finally:
            await registry.background.abort()

    asyncio.run(run())
