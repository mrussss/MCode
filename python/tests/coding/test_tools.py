import asyncio
import json
import os
import stat
from pathlib import Path
from threading import Event
from time import monotonic

import pytest

from mcode.coding.agent import CodingAgent
from mcode.coding.tools import files
from mcode.coding.workspace import Workspace
from mcode.core.cancellation import CancellationToken
from mcode.core.hooks import HookRegistry
from mcode.core.tools.dispatcher import PermissionDecision, ToolDispatcher
from mcode.core.tools.executor import ToolExecutor
from mcode.harness.permissions import PermissionPrompt
from my_agent_llm import ToolCall


class Gate:
    def __init__(self, policy, approve=None):
        self.policy = policy
        self.approve = approve
        self.prompts = []

    async def authorize(self, tool, args, context, *, on_waiting):
        decision = self.policy.authorize(tool, args, context)
        if isinstance(decision, PermissionPrompt):
            on_waiting()
            self.prompts.append(decision)
            if self.approve:
                self.approve()
            return PermissionDecision("allow")
        return decision


@pytest.fixture
def runtime(tmp_path):
    project = tmp_path / "project with spaces"
    project.mkdir()
    agent = CodingAgent(Workspace(project), "autonomous", user_skills=tmp_path / "skills")
    gate = Gate(agent.policy)
    dispatcher = ToolDispatcher(agent.tools, ToolExecutor(), gate, HookRegistry())

    async def run(name, *, token=None, emit=lambda event: None, **kwargs):
        result, = await dispatcher.dispatch(
            [ToolCall(id="single", name=name, args=kwargs)], token or CancellationToken(), emit,
        )
        return result.result

    return project, gate, run


def test_workspace_and_approval_targets(tmp_path, runtime):
    project, gate, run = runtime
    external = tmp_path / "outside.txt"
    external.write_text("outside")
    alias = project / "alias"
    alias.symlink_to(external)
    workspace = gate.policy.workspace
    assert workspace.resolve("../outside.txt") == external
    assert workspace.resolve(str(external)) == external
    assert not workspace.contains("alias")
    assert workspace.contains(".")
    with pytest.raises(ValueError, match="Invalid workspace"):
        Workspace(external)
    with pytest.raises(ValueError, match="Invalid workspace"):
        Workspace(tmp_path / "missing")
    assert not asyncio.run(run("read", path="alias")).is_error
    assert gate.prompts[-1].target == str(external)

    def redirect():
        alias.unlink()
        alias.symlink_to(project / "different.txt")

    gate.approve = redirect
    result = asyncio.run(run("write", path="alias", content="replacement"))
    assert result.is_error and "changed after authorization" in result.content
    assert external.read_text() == "outside"
    assert not (project / "different.txt").exists()


def test_read_list_and_special_files(runtime):
    project, _, run = runtime
    (project / "notes").write_bytes(b"\xef\xbb\xbfone\ntwo\nthree\n")
    (project / "binary").write_bytes(b"word\0data")
    (project / "huge").write_bytes(b"x" * 500_000 + b"\nlast\n")
    (project / "sub").mkdir()
    os.mkfifo(project / "pipe")

    async def exercise():
        page = await run("read", path="notes", limit=1)
        assert not page.is_error and page.content.endswith("\none\n")
        assert "next offset 2" in page.content
        assert (await run("read", path="notes", offset=2)).content.endswith("\ntwo\nthree\n")
        assert (await run("read", path="notes", offset=4)).is_error
        assert (await run("read", path="notes", offset=0)).error_code == "invalid"
        assert (await run("read", path="binary")).is_error
        assert (await run("read", path="pipe")).error_code == "rejected"
        big = await run("read", path="huge")
        assert "line 1 partially shown" in big.content and len(big.content.encode()) < 50 * 1024
        assert (await run("read", path="huge", offset=2)).content.endswith("\nlast\n")
        directory = await run("ls", limit=2)
        assert directory.content.splitlines()[1:] == ["file 'binary'", "file 'huge'", "[results truncated]"]
        assert "dir 'sub'" in (await run("ls")).content
        assert "special 'pipe'" in (await run("ls")).content

    asyncio.run(exercise())


def test_edits_are_exact_atomic_and_preserve_format(runtime, monkeypatch):
    project, _, run = runtime
    path = project / "script"

    async def exercise():
        write = await run("write", path="nested/created.txt", content="created")
        assert not write.is_error
        assert (project / "nested/created.txt").read_text() == "created"
        original = b"\xef\xbb\xbfalpha\r\nbeta\r\nbeta\r\nomega\r\n"
        path.write_bytes(original)
        path.chmod(0o751)

        async def edit(*pairs):
            return await run("edit", path="script", edits=[
                {"old_text": old, "new_text": new} for old, new in pairs
            ])

        assert "more than once" in (await edit(("beta", "x"))).content
        assert "overlap" in (await edit(("alpha", "x"), ("alpha\nbeta", "y"))).content
        assert "not found" in (await edit(("alpha", "x"), ("missing", "y"))).content
        assert path.read_bytes() == original
        result = await edit(("alpha\n", "new\n"), ("omega", "last"))
        assert "line 1" in result.content and "line 4" in result.content
        assert path.read_bytes() == b"\xef\xbb\xbfnew\r\nbeta\r\nbeta\r\nlast\r\n"
        assert stat.S_IMODE(path.stat().st_mode) == 0o751

        stage = files._stage
        with monkeypatch.context() as patch:
            def concurrent_write(*args):
                staged = stage(*args)
                path.write_text("external change")
                return staged

            patch.setattr(files, "_stage", concurrent_write)
            result = await edit(("last", "end"))
            assert result.is_error and "changed" in result.content
            assert path.read_text() == "external change"
            assert sorted(p.name for p in project.iterdir()) == ["nested", "script"]

        with monkeypatch.context() as patch:
            def failed_replace(*args):
                raise OSError("injected replacement failure")

            patch.setattr(files.os, "replace", failed_replace)
            assert (await run("write", path="new/path", content="data")).is_error
            assert not (project / "new").exists()
        assert not (await run("write", path="script", content="overwritten")).is_error
        assert path.read_text() == "overwritten"
        assert stat.S_IMODE(path.stat().st_mode) == 0o751

    asyncio.run(exercise())


def test_cancelled_write_waits_for_staging_cleanup(runtime, monkeypatch):
    project, _, run = runtime
    stage = files._stage
    entered, proceed = Event(), Event()

    def slow_stage(*args):
        staged = stage(*args)
        entered.set()
        assert proceed.wait(3)
        return staged

    monkeypatch.setattr(files, "_stage", slow_stage)

    async def exercise():
        token = CancellationToken()
        task = asyncio.create_task(run("write", path="new/file", content="data", token=token))
        try:
            assert await asyncio.to_thread(entered.wait, 3)
            token.cancel()
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            proceed.set()
        assert (await task).error_code == "cancelled"
        assert not list(project.iterdir())

    asyncio.run(exercise())


@pytest.mark.parametrize("fallback", [False, True])
def test_search_filters_and_bounds(tmp_path, runtime, monkeypatch, fallback):
    project, _, run = runtime
    if fallback:
        monkeypatch.setattr("mcode.coding.tools.search.shutil.which", lambda _: None)
    (project / "code.py").write_text("first\nneedle 1\nneedle 2\n")
    (project / "other.txt").write_text("needle ignored by glob")
    (project / "binary.py").write_bytes(b"needle\nother\0data")
    (project / "node_modules").mkdir()
    (project / "node_modules/ignored.py").write_text("needle ignored directory")
    (project / ".git").mkdir()
    (project / ".git/hidden.py").write_text("needle ignored git")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "linked.py").write_text("needle outside")
    (project / "elsewhere").symlink_to(outside)
    os.mkfifo(project / "pipe.py")

    async def exercise():
        matches = await run("search", pattern="needle", glob="*.py", limit=1)
        assert not matches.is_error and "code.py:2:needle 1" in matches.content
        assert "truncated" in matches.content and "needle 2" not in matches.content
        matches = await run("search", pattern="needle", glob="*.py")
        assert "needle 2" in matches.content
        assert all(name not in matches.content for name in ("binary.py", "linked.py", "ignored.py", "hidden.py"))
        assert "No matches" in (await run("search", pattern="absent")).content
        assert "No matches" in (await run("search", pattern="needle", path="binary.py")).content
        assert "No matches" in (await run("search", pattern="needle", path="code.py", glob="*.txt")).content
        regex = await run("search", pattern=r"needle [12]$", path="code.py", regex=True)
        if fallback:
            assert regex.error_code == "regex_unavailable"
        else:
            assert not regex.is_error and "code.py:3:needle 2" in regex.content
            assert (await run("search", pattern="[", regex=True)).is_error

    asyncio.run(exercise())


def alive(pid):
    try:
        # A dead orphan can wait briefly for PID 1 to reap it.
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except (FileNotFoundError, ProcessLookupError):
        return False


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="checks Linux process state")
def test_bash_timeout_progress_exit_and_group_cleanup(runtime, verify):
    project, _, run = runtime

    async def exercise():
        seen = []
        result = await run(
            "bash", command="printf '%s\\n' \"$PWD\"; echo stderr >&2; exit 9", emit=seen.append,
        )
        assert result.error_code == "command_failed" and result.content.startswith("Exit code: 9")
        assert str(project) in result.content and "stderr:\nstderr" in result.content
        assert any(getattr(event, "phase", "") == "progress" for event in seen)
        result = await run("bash", timeout=600, command="echo FIRST; yes abc | head -c 1500000; printf END")
        assert "FIRST" in result.content and "END" in result.content
        assert "truncated" in result.content and len(result.content) < 15_000
        log = next(line.rsplit(": ", 1)[-1] for line in result.content.splitlines() if line.startswith("stdout log"))
        log_path = Path(log)
        assert log_path.is_absolute() and log_path.read_bytes().startswith(b"FIRST\n")
        assert log_path.stat().st_size == 128 * 1024 and stat.S_IMODE(log_path.stat().st_mode) == 0o600
        separate = "sleep 120 & printf '%s' $! > child.pid"
        assert not (await run("bash", command=separate)).is_error
        verify("process_residue", [alive(int((project / "child.pid").read_text()))])
        began = monotonic()
        result = await run("bash", command="echo BEFORE_TIMEOUT; " + separate + "; wait", timeout=1)
        assert result.error_code == "timed_out" and monotonic() - began < 3
        assert "BEFORE_TIMEOUT" in result.content
        verify("process_residue", [alive(int((project / "child.pid").read_text()))])
        assert (await run("bash", command="rm -rf /")).error_code == "rejected"

    asyncio.run(exercise())


@pytest.mark.parametrize("background", [False, True])
def test_bash_cancelled_during_spawn_is_reaped(runtime, monkeypatch, background):
    _, _, run = runtime
    spawn = asyncio.create_subprocess_exec

    async def exercise():
        entered, release = asyncio.Event(), asyncio.Event()
        processes = []

        async def slow_spawn(*args, **kwargs):
            entered.set()
            await release.wait()
            process = await spawn(*args, **kwargs)
            processes.append(process)
            return process

        monkeypatch.setattr(asyncio, "create_subprocess_exec", slow_spawn)
        token = CancellationToken()
        task = asyncio.create_task(run("bash", command="exec sleep 120", token=token, run_in_background=background))
        async with asyncio.timeout(4):
            await entered.wait()
            token.cancel()
            await asyncio.sleep(0)
            release.set()
            assert (await task).error_code == "cancelled"
        assert len(processes) == 1 and processes[0].returncode is not None

    asyncio.run(exercise())


def test_background_bash_returns_before_exit_and_caps_both_output_streams(runtime):
    project, gate, run = runtime
    gate.policy.mode = "review"

    async def exercise():
        result = await run(
            "bash", run_in_background=True, timeout=1,
            command="while [[ ! -e release ]]; do sleep .03; done; "
                    "yes stdout | head -c 100000; printf OUT; "
                    "(yes stderr | head -c 100000; printf ERR) >&2; exit 7",
        )
        job_id = json.loads(result.content)["job_id"]
        try:
            await asyncio.sleep(1.1)
            status = json.loads((await run("background_status", job_id=job_id)).content)
            assert status["status"] == "running" and status["exit_code"] is None
            assert len(gate.prompts) == 1 and "Start background Bash" in gate.prompts[0].summary
            (project / "release").touch()
            async with asyncio.timeout(3):
                status = json.loads((await run("background_status", job_id=job_id, wait_seconds=2)).content)
            assert status["status"] == "failed" and status["exit_code"] == 7
            for key, end in (("stdout", "OUT"), ("stderr", "ERR")):
                assert status[f"{key}_truncated"] and len(status[key].encode()) < 5 * 1024
                assert status[f"{key}_bytes"] == 100_003
                assert status[key].endswith(end)
            assert json.loads((await run("background_kill", job_id=job_id)).content) == status
        finally:
            await run("background_kill", job_id=job_id)

        launch = await run("bash", command="exec sleep 120", run_in_background=True)
        running_id = json.loads(launch.content)["job_id"]
        try:
            missing = await run("background_status", job_id="bg_" + "0" * 32)
            assert missing.error_code == "job_not_found"
            stopped = json.loads((await run("background_kill", job_id=running_id)).content)
            assert stopped["status"] == "cancelled" and stopped["exit_code"] < 0
            assert gate.prompts[-1].summary == "Stop background job" and gate.prompts[-1].target == running_id
        finally:
            await run("background_kill", job_id=running_id)

    asyncio.run(exercise())


def test_read_only_batches_overlap_and_mixed_batches_keep_order(runtime):
    project, gate, _ = runtime
    (project / "data").write_text("before")
    agent = CodingAgent(gate.policy.workspace, "autonomous", user_skills=project / "skills")

    async def exercise():
        release = asyncio.Event()

        class OrderedGate(Gate):
            async def authorize(self, tool, args, context, *, on_waiting):
                if context.tool_call_id == "first-read":
                    await release.wait()
                elif context.tool_call_id == "list":
                    release.set()
                return await super().authorize(tool, args, context, on_waiting=on_waiting)

        dispatcher = ToolDispatcher(agent.tools, ToolExecutor(), OrderedGate(agent.policy), HookRegistry())
        async with asyncio.timeout(2):
            first, second = await dispatcher.dispatch([
                ToolCall(id="first-read", name="read", args={"path": "data"}),
                ToolCall(id="list", name="ls", args={}),
            ], CancellationToken(), lambda _: None)
            assert [first.tool_call_id, second.tool_call_id] == ["first-read", "list"]
            first, second = await dispatcher.dispatch([
                ToolCall(id="write", name="write", args={"path": "data", "content": "after"}),
                ToolCall(id="read", name="read", args={"path": "data"}),
            ], CancellationToken(), lambda _: None)
        assert not first.result.is_error and second.result.content.endswith("after")

    asyncio.run(exercise())
