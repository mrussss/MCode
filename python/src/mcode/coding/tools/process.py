"""创建、关闭和回收 POSIX 子进程组。"""

import asyncio
import os
import re
import signal
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field
from time import monotonic

from mcode.core.cancellation import CancellationToken, RunCancelled
from mcode.core.tools.catalog import ToolExecutionContext

_STREAM_BYTES = 6 * 1024
LOG_BYTES = 128 * 1024
_DIAGNOSTIC = re.compile(rb"error|failed|traceback|exception|fatal|not found|denied", re.I)
_CONTROL = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))|[\x00-\x08\x0b-\x1f\x7f]")


@dataclass(slots=True)
class OutputCapture:
    max_bytes: int = _STREAM_BYTES
    log_bytes: int = 0
    head: bytearray = field(default_factory=bytearray)
    tail: bytearray = field(default_factory=bytearray)
    raw: bytearray = field(default_factory=bytearray)
    diagnostics: dict[bytes, int] = field(default_factory=dict)
    total_bytes: int = 0
    last_output_at: float | None = None
    incomplete: bool = False
    _line: bytes = b""

    @property
    def omitted(self) -> int:
        return self.total_bytes - len(self.head) - len(self.tail)

    @property
    def truncated(self) -> bool:
        return self.omitted > 0 or self.incomplete

    def append(self, chunk: bytes) -> None:
        self.total_bytes += len(chunk)
        self.last_output_at = monotonic()
        remaining = self.max_bytes // 2 - len(self.head)
        self.head.extend(chunk[:remaining])
        self.tail.extend(chunk[remaining:])
        del self.tail[: max(0, len(self.tail) - (self.max_bytes - self.max_bytes // 2))]
        self.raw.extend(chunk[: max(0, self.log_bytes - len(self.raw))])
        lines = (self._line + chunk).split(b"\n")
        self._line = lines.pop()[-192:]
        for line in lines:
            if match := _DIAGNOSTIC.search(line):
                excerpt = line[max(0, match.start() - 48) :][:192]
                if len(self.diagnostics) < 3 or excerpt in self.diagnostics:
                    self.diagnostics[excerpt] = self.diagnostics.get(excerpt, 0) + 1

    def text(self) -> str:
        if not self.truncated:
            return clean_output(self.head + self.tail)
        head, tail = clean_output(self.head), clean_output(self.tail)
        selected = self.diagnostics.copy()
        if len(selected) < 3 and _DIAGNOSTIC.search(self._line):
            selected.setdefault(self._line, 1)
        excerpts = [
            f"{text} (×{count})" if count > 1 else text
            for raw, count in selected.items()
            if (text := clean_output(raw)) and text not in head and text not in tail
        ]
        notice = f"[output truncated: {self.omitted} bytes omitted]"
        if self.incomplete:
            notice += " [capture ended before EOF]"
        return "\n".join((head, notice, *excerpts, tail))

    async def drain(self, stream: asyncio.StreamReader, progress: Callable[[bytes], None] | None = None) -> None:
        try:
            while chunk := await stream.read(8192):
                self.append(chunk)
                if progress is not None:
                    progress(chunk)
        except asyncio.CancelledError:
            self.incomplete = True
            raise


def clean_output(data: bytes | bytearray) -> str:
    return _CONTROL.sub("", data.decode("utf-8", errors="replace"))


async def _settle[T](task: asyncio.Task[T]) -> T:
    """等待取得已启动进程的所有权，或等待回收完成。"""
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
    process: asyncio.subprocess.Process,
    readers: tuple[asyncio.Task[None], ...],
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

    # 脱离进程组的进程仍可能占用管道，必要时主动关闭本端。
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
    process: asyncio.subprocess.Process,
    readers: tuple[asyncio.Task[None], ...] = (),
) -> None:
    cleanup = asyncio.create_task(_close(process, readers))
    try:
        await asyncio.shield(cleanup)
    except asyncio.CancelledError:
        await _settle(cleanup)
        raise


async def start_process(
    argv: list[str],
    cwd: str,
    token: CancellationToken,
) -> asyncio.subprocess.Process:
    if os.name != "posix":
        raise OSError("Process groups require POSIX")
    if token.is_cancelled():
        raise RunCancelled(token.reason)
    start = asyncio.create_task(
        asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
            limit=16 * 1024,
        )
    )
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
    argv: list[str],
    cwd: str,
    context: ToolExecutionContext,
) -> AsyncIterator[asyncio.subprocess.Process]:
    process = await start_process(argv, cwd, context.cancellation_token)
    try:
        yield process
    finally:
        await close_process(process)
