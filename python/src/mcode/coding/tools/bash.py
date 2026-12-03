"""运行前台 Bash 或将进程交给 Coding Runtime 的后台管理器。"""

import asyncio
import json
import shutil
from time import monotonic

from mcode.core.tools.catalog import ToolExecutionContext, ToolResult

from ..background import BackgroundRunner
from ..workspace import Workspace
from .inputs import BASH_SECONDS, BackgroundJobArgs, BashArgs
from .process import OutputTail, foreground


async def run_bash(
    args: BashArgs, context: ToolExecutionContext, workspace: Workspace, *,
    background: BackgroundRunner | None = None,
) -> ToolResult:
    executable = shutil.which("bash")
    if executable is None:
        return ToolResult("Bash executable was not found", True, "bash_unavailable")
    stdout, stderr = OutputTail(), OutputTail()
    last_update = float("-inf")

    async def consume(stream: asyncio.StreamReader, tail: OutputTail, label: str) -> None:
        nonlocal last_update
        while chunk := await stream.read(8192):
            tail.append(chunk)
            now = monotonic()
            if now - last_update >= 0.2:
                last_update = now
                context.report_progress(f"{label}: {chunk[-900:].decode('utf-8', errors='replace')}")

    try:
        if workspace.root.resolve(strict=True) != workspace.root:
            return ToolResult("Workspace path changed. Initialize the workspace again.", True, "workspace_changed")
        argv = [executable, "-c", args.command]
        cwd = str(workspace.root)
        if args.run_in_background:
            if background is None:
                return ToolResult("Background jobs are unavailable.", True, "background_unavailable")
            job_id = await background.start(argv, cwd, context.cancellation_token)
            return ToolResult(json.dumps({"job_id": job_id, "status": "running"}))
        async with asyncio.timeout(args.timeout if args.timeout < BASH_SECONDS else None):
            async with foreground(argv, cwd, context) as process:
                async with asyncio.TaskGroup() as group:
                    readers = (
                        group.create_task(consume(process.stdout, stdout, "stdout")),
                        group.create_task(consume(process.stderr, stderr, "stderr")),
                    )
                    # Process.wait() can wait for inherited pipes even after the leader exits.
                    while process.returncode is None:
                        await asyncio.sleep(0.02)
                    if not all(reader.done() for reader in readers):
                        _, pending = await asyncio.wait(readers, timeout=0.1)
                        for reader in pending:
                            reader.cancel()
                            (stdout, stderr)[readers.index(reader)].truncated = True
                code = process.returncode
    except TimeoutError:
        raise
    except OSError as error:
        return ToolResult(f"Could not run Bash: {error}", True, "bash_failed")

    def output(label: str, tail: OutputTail) -> str:
        suffix = " (tail, truncated)" if tail.truncated else ""
        return f"{label}{suffix}:\n{tail.text()}"

    return ToolResult(
        "\n".join((f"Exit code: {code}", output("stdout", stdout), output("stderr", stderr))),
        code != 0, "command_failed" if code != 0 else None,
    )


def _job_result(snapshot: dict | None) -> ToolResult:
    if snapshot is None:
        return ToolResult("Background job not found in this workspace.", True, "job_not_found")
    return ToolResult(json.dumps(snapshot, ensure_ascii=False))


async def background_status(
    args: BackgroundJobArgs, _context: ToolExecutionContext, *, background: BackgroundRunner,
) -> ToolResult:
    return _job_result(background.status(args.job_id))


async def background_kill(
    args: BackgroundJobArgs, _context: ToolExecutionContext, *, background: BackgroundRunner,
) -> ToolResult:
    return _job_result(await background.cancel(args.job_id))
