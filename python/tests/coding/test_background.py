import asyncio
import os
import signal

import pytest

from mcode.coding import background
from mcode.coding.background import BackgroundRunner
from mcode.core.cancellation import CancellationToken

from .test_tools import alive

pytestmark = pytest.mark.skipif(os.name != "posix", reason="requires POSIX process groups")


async def wait_for_result(runner, job_id):
    async with asyncio.timeout(4):
        while (result := runner.status(job_id))["status"] == "running":
            await asyncio.sleep(.01)
        return result


@pytest.mark.skipif(not os.path.exists("/proc/self/stat"), reason="checks Linux process state")
@pytest.mark.parametrize("exit_code", [0, 7])
@pytest.mark.parametrize("cancel_during_exit", [False, True])
def test_background_reaps_children_without_changing_leader_exit(tmp_path, monkeypatch, exit_code, cancel_during_exit, verify):
    async def exercise():
        runner = BackgroundRunner()
        closing = asyncio.Event()
        close_process = background.close_process

        async def close_after_natural_exit(process, readers):
            # Hold the cleanup boundary open until the real leader exits.
            closing.set()
            while process.returncode is None:
                await asyncio.sleep(.01)
            await close_process(process, readers)

        if cancel_during_exit:
            monkeypatch.setattr(background, "close_process", close_after_natural_exit)

        release = tmp_path / "release"
        pid_path = tmp_path / "child.pid"
        ready = tmp_path / "child.ready"
        command = (
            "(trap '' TERM; : > child.ready; exec sleep 30) & "
            "echo $! > child.pid; printf out; printf err >&2; "
            f"while [ ! -e release ]; do sleep .02; done; exit {exit_code}"
        )
        job_id = await runner.start(["bash", "-c", command], str(tmp_path), CancellationToken())
        try:
            async with asyncio.timeout(4):
                while not ready.exists() or not pid_path.exists() or not (raw_pid := pid_path.read_text()).strip():
                    await asyncio.sleep(.01)
                child = int(raw_pid)
                assert alive(child)
                assert all(os.readlink(f"/proc/{child}/fd/{fd}").startswith("pipe:") for fd in (1, 2))
                if cancel_during_exit:
                    cancelling = asyncio.create_task(runner.cancel(job_id))
                    await closing.wait()
                release.touch()
                result = await cancelling if cancel_during_exit else await wait_for_result(runner, job_id)
                assert result["status"] == ("completed" if exit_code == 0 else "failed")
                assert result["exit_code"] == exit_code
                assert (result["stdout"], result["stderr"]) == ("out", "err")
                verify("process_residue", [alive(child)])
        finally:
            release.touch()
            await runner.close()

    asyncio.run(exercise())


def test_background_enforces_active_limit_and_reuses_freed_slot(tmp_path):
    async def exercise():
        runner = BackgroundRunner()
        token = CancellationToken()
        command = ["sh", "-c", "exec sleep 30"]
        try:
            outcomes = await asyncio.gather(
                *(runner.start(command, str(tmp_path), token) for _ in range(17)), return_exceptions=True,
            )
            ids = [outcome for outcome in outcomes if isinstance(outcome, str)]
            assert len(ids) == len(set(ids)) == 16
            rejected, = [outcome for outcome in outcomes if not isinstance(outcome, str)]
            assert isinstance(rejected, OSError) and "At most 16" in str(rejected)
            assert all(runner.status(job_id)["status"] == "running" for job_id in ids)
            stopped = await runner.cancel(ids[0])
            assert stopped["status"] == "cancelled"
            assert stopped["exit_code"] in (-signal.SIGTERM, -signal.SIGKILL)
            replacement_token = CancellationToken()
            replacement = await runner.start(command, str(tmp_path), replacement_token)
            replacement_token.cancel()
            assert (await wait_for_result(runner, replacement))["status"] == "cancelled"
        finally:
            await runner.close()
        assert all(runner.status(job_id)["status"] == "cancelled" for job_id in ids)

    asyncio.run(exercise())


def test_background_evicts_oldest_finished_records_before_active_jobs(tmp_path):
    async def exercise():
        runner = BackgroundRunner()
        token = CancellationToken()
        active = await runner.start(["sh", "-c", "exec sleep 30"], str(tmp_path), token)
        completed = []
        try:
            for size in (15,) * 8 + (7,):
                batch = await asyncio.gather(
                    *(runner.start(["sh", "-c", "exit 0"], str(tmp_path), token) for _ in range(size)),
                )
                completed.extend(batch)
                await asyncio.gather(*(wait_for_result(runner, job_id) for job_id in batch))
            assert len(completed) == 127
            assert all(runner.status(job_id)["status"] == "completed" for job_id in completed)

            retained = []
            for evicted in (1, 2):
                new_job = await runner.start(["sh", "-c", "exit 0"], str(tmp_path), token)
                await wait_for_result(runner, new_job)
                retained.append(new_job)
                assert runner.status(active)["status"] == "running"
                assert all(runner.status(job_id) is None for job_id in completed[:evicted])
                assert all(runner.status(job_id) is not None for job_id in completed[evicted:])
                assert all(runner.status(job_id)["status"] == "completed" for job_id in retained)
        finally:
            await runner.close()

    asyncio.run(exercise())
