"""创建、关闭和回收 POSIX 子进程组。"""

import asyncio
import os
import signal
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field

from mcode.core.cancellation import CancellationToken, RunCancelled
from mcode.core.tools.catalog import ToolExecutionContext

_STREAM_BYTES = 7 * 1024


@dataclass(slots=True)
class OutputTail:
    max_bytes: int = _STREAM_BYTES
    data: bytearray = field(default_factory=bytearray)
    truncated: bool = False

    def append(self, chunk: bytes) -> None:
        self.data.extend(chunk)
        if len(self.data) > self.max_bytes:
            self.truncated = True
            del self.data[:-self.max_bytes]

    def text(self) -> str:
        return self.data.decode("utf-8", errors="replace")

    async def drain(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(8192):
            self.append(chunk)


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


async def _close(
    process: asyncio.subprocess.Process, readers: tuple[asyncio.Task[None], ...],
) -> None:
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
    readers = readers or (asyncio.create_task(discard(process.stdout)), asyncio.create_task(discard(process.stderr)))
    _, pending = await asyncio.wait(readers, timeout=0.5)
    if pending:
        for fd in (1, 2):
            pipe = process._transport.get_pipe_transport(fd)
            if pipe is not None:
                pipe.close()
        for reader in pending:
            reader.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
    await process.wait()
    for reader in readers:
        if not reader.cancelled():
            reader.result()


async def close_process(
    process: asyncio.subprocess.Process, readers: tuple[asyncio.Task[None], ...] = (),
) -> None:
    cleanup = asyncio.create_task(_close(process, readers))
    try:
        await asyncio.shield(cleanup)
    except asyncio.CancelledError:
        await _settle(cleanup)
        raise


async def start_process(
    argv: list[str], cwd: str, token: CancellationToken,
) -> asyncio.subprocess.Process:
    if os.name != "posix":
        raise OSError("Process groups require POSIX")
    if token.is_cancelled():
        raise RunCancelled(token.reason)
    start = asyncio.create_task(asyncio.create_subprocess_exec(
        *argv, cwd=cwd, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, start_new_session=True, limit=16 * 1024,
    ))
    try:
        process = await asyncio.shield(start)
    except asyncio.CancelledError:
        with suppress(OSError):
            process = await _settle(start)
            await _settle(asyncio.create_task(close_process(process)))
        raise
    if token.is_cancelled():
        await close_process(process)
        raise RunCancelled(token.reason)
    return process


@asynccontextmanager
async def foreground(
    argv: list[str], cwd: str, context: ToolExecutionContext,
) -> AsyncIterator[asyncio.subprocess.Process]:
    process = await start_process(argv, cwd, context.cancellation_token)
    try:
        yield process
    finally:
        await close_process(process)
