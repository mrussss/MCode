"""一次前台 Bash 调用，返回真实退出状态和有界输出。"""

import asyncio
import shutil
from time import monotonic

from mcode.core.tools.catalog import ToolExecutionContext, ToolResult

from ..workspace import Workspace
from .inputs import BASH_SECONDS, BashArgs
from .process import foreground

_STREAM_BYTES = 7 * 1024


async def run_bash(args: BashArgs, context: ToolExecutionContext, workspace: Workspace) -> ToolResult:
    executable = shutil.which("bash")
    if executable is None:
        return ToolResult("Bash executable was not found", True, "bash_unavailable")
    stdout, stderr = bytearray(), bytearray()
    truncated = [False, False]
    last_update = float("-inf")

    async def consume(stream: asyncio.StreamReader, tail: bytearray, index: int, label: str) -> None:
        nonlocal last_update
        while chunk := await stream.read(8192):
            tail.extend(chunk)
            if len(tail) > _STREAM_BYTES:
                truncated[index] = True
                del tail[:-_STREAM_BYTES]
            now = monotonic()
            if now - last_update >= 0.2:
                last_update = now
                context.report_progress(f"{label}: {chunk[-900:].decode('utf-8', errors='replace')}")

    try:
        if workspace.root.resolve(strict=True) != workspace.root:
            return ToolResult("Workspace path changed. Initialize the workspace again.", True, "workspace_changed")
        async with asyncio.timeout(args.timeout if args.timeout < BASH_SECONDS else None):
            async with foreground([executable, "-c", args.command], str(workspace.root), context) as process:
                async with asyncio.TaskGroup() as group:
                    readers = (
                        group.create_task(consume(process.stdout, stdout, 0, "stdout")),
                        group.create_task(consume(process.stderr, stderr, 1, "stderr")),
                    )
                    # Process.wait() can wait for inherited pipes even after the leader exits.
                    while process.returncode is None:
                        await asyncio.sleep(0.02)
                    if not all(reader.done() for reader in readers):
                        _, pending = await asyncio.wait(readers, timeout=0.1)
                        for reader in pending:
                            reader.cancel()
                            truncated[readers.index(reader)] = True
                code = process.returncode
    except TimeoutError:
        raise
    except OSError as error:
        return ToolResult(f"Could not run Bash: {error}", True, "bash_failed")

    def output(label: str, tail: bytearray, cut: bool) -> str:
        suffix = " (tail, truncated)" if cut else ""
        return f"{label}{suffix}:\n{tail.decode('utf-8', errors='replace')}"

    return ToolResult(
        "\n".join((f"Exit code: {code}", output("stdout", stdout, truncated[0]), output("stderr", stderr, truncated[1]))),
        code != 0, "command_failed" if code != 0 else None,
    )
