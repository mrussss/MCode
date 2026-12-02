"""管理前台子进程及其 POSIX 进程组。"""

import asyncio
import os
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from mcode.core.cancellation import RunCancelled
from mcode.core.tools.catalog import ToolExecutionContext


async def _settle[T](task: asyncio.Task[T]) -> T:
    """Wait for ownership of a spawned process or completion of its cleanup."""
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
    return task.result()


def _signal_group(pid: int, sig: signal.Signals | int) -> bool:
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        return False
    return True


async def _close(process: asyncio.subprocess.Process) -> None:
    if _signal_group(process.pid, signal.SIGTERM):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 0.15
        while _signal_group(process.pid, 0):
            if loop.time() >= deadline:
                _signal_group(process.pid, signal.SIGKILL)
                break
            await asyncio.sleep(0.01)

    async def discard(stream: asyncio.StreamReader) -> None:
        while await stream.read(8192):
            pass

    # A process that left the group can keep its pipe open. Close our end even then.
    try:
        async with asyncio.timeout(0.5):
            await asyncio.gather(discard(process.stdout), discard(process.stderr))
    except TimeoutError:
        for fd in (1, 2):
            pipe = process._transport.get_pipe_transport(fd)
            if pipe is not None:
                pipe.close()
    await process.wait()


@asynccontextmanager
async def foreground(
    argv: list[str], cwd: str, context: ToolExecutionContext,
) -> AsyncIterator[asyncio.subprocess.Process]:
    if os.name != "posix":
        raise OSError("Foreground process groups require POSIX")
    if context.cancellation_token.is_cancelled():
        raise RunCancelled()
    start = asyncio.create_task(asyncio.create_subprocess_exec(
        *argv, cwd=cwd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, start_new_session=True, limit=16 * 1024,
    ))
    try:
        process = await asyncio.shield(start)
    except asyncio.CancelledError:
        with suppress(OSError):
            process = await _settle(start)
            await _settle(asyncio.create_task(_close(process)))
        raise
    try:
        yield process
    finally:
        cleanup = asyncio.create_task(_close(process))
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await _settle(cleanup)
            raise
