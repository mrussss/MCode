"""运行前台 Bash 或将进程交给 Coding Runtime 的后台管理器。"""

import asyncio
import json
import shutil
from pathlib import Path
from time import monotonic

from mcode.core.tools.catalog import ToolExecutionContext, ToolResult

from ..background import BackgroundRunner
from ..workspace import Workspace
from .inputs import BACKGROUND_START_SECONDS, BackgroundJobArgs, BackgroundStatusArgs, BashArgs
from .logs import ProcessLogs
from .process import LOG_BYTES, OutputCapture, clean_output, close_process, start_process


async def run_bash(
    args: BashArgs,
    context: ToolExecutionContext,
    workspace: Workspace,
    *,
    background: BackgroundRunner | None = None,
    logs: ProcessLogs | None = None,
) -> ToolResult:
    executable = shutil.which("bash")
    if executable is None:
        return ToolResult("Bash executable was not found", True, "bash_unavailable")
    began = last_update = monotonic()

    try:
        if workspace.root.resolve(strict=True) != workspace.root:
            return ToolResult("Workspace path changed. Initialize the workspace again.", True, "workspace_changed")
        argv = [executable, "-c", args.command]
        cwd = str(workspace.root)
        if args.run_in_background:
            if background is None:
                return ToolResult("Background jobs are unavailable.", True, "background_unavailable")
            async with asyncio.timeout(BACKGROUND_START_SECONDS):
                job_id = await background.start(argv, cwd, context.cancellation_token)
            return _job_result({"job_id": job_id, "status": "running"})
    except TimeoutError:
        return ToolResult("Bash background launch timed out", True, "timed_out", interrupted="timed_out")
    except OSError as error:
        return ToolResult(f"Could not run Bash: {error}", True, "bash_failed")

    def progress(label: str, chunk: bytes) -> None:
        nonlocal last_update
        now = monotonic()
        if now - last_update >= 0.2 or last_update == began:
            last_update = now
            context.report_progress(f"{label}: {clean_output(chunk[-900:])}")

    streams = {name: OutputCapture(log_bytes=LOG_BYTES if logs is not None else 0) for name in ("stdout", "stderr")}
    process = None
    readers = ()
    interruption = None
    timeout = asyncio.timeout(args.timeout)
    try:
        async with timeout:
            process = await start_process(argv, cwd, context.cancellation_token)
            readers = tuple(
                asyncio.create_task(
                    capture.drain(
                        getattr(process, name),
                        lambda chunk, label=name: progress(label, chunk),
                    )
                )
                for name, capture in streams.items()
            )
            # Bash 退出后可能还有后代持有管道，由进程回收阶段有界收尾。
            while process.returncode is None:
                now = monotonic()
                if now - last_update >= 15:
                    context.report_progress(f"Bash still running ({now - began:.0f}s elapsed)")
                    last_update = now
                await asyncio.sleep(0.02)
    except TimeoutError:
        if not timeout.expired():
            raise
        interruption = "timed_out"
    except asyncio.CancelledError:
        if not context.cancellation_token.is_cancelled():
            raise
        interruption = "cancelled"
    except OSError as error:
        return ToolResult(f"Could not run Bash: {error}", True, "bash_failed")
    finally:
        if process is not None:
            await close_process(process, readers)

    code = process.returncode if process is not None else None
    if interruption == "timed_out":
        heading = f"Bash timed out after {args.timeout} seconds"
    elif interruption == "cancelled":
        heading = "Bash cancelled"
    else:
        heading = f"Exit code: {code}"
    parts = [heading]
    diagnostics = [
        ("timeout_seconds", args.timeout),
        ("cwd", "."),
        ("exit_code", code),
        ("signal", -code if code is not None and code < 0 else None),
        ("elapsed_ms", round((monotonic() - began) * 1000, 2)),
    ]
    for name, capture in streams.items():
        parts.append(f"{name}:\n{capture.text()}")
        diagnostics.extend(((f"{name}_bytes", capture.total_bytes), (f"{name}_truncated", capture.truncated)))
        if logs is not None and (path := await logs.save(capture, persistent=True)):
            partial = len(capture.raw) < capture.total_bytes or capture.incomplete
            parts.append(f"{name} log ({len(capture.raw)} captured bytes{', partial' if partial else ''}): {path}")
            diagnostics.extend(((f"{name}_log_id", Path(path).name), (f"{name}_log_truncated", partial)))
    error = interruption or ("command_failed" if code else None)
    return ToolResult("\n".join(parts), error is not None, error, interruption, tuple(diagnostics))


def _job_result(snapshot: dict | None) -> ToolResult:
    if snapshot is None:
        return ToolResult("Background job not found in this workspace.", True, "job_not_found")
    fields = (
        "job_id",
        "status",
        "exit_code",
        "signal",
        "elapsed_seconds",
        "idle_seconds",
        "stdout_bytes",
        "stderr_bytes",
        "stdout_truncated",
        "stderr_truncated",
    )
    return ToolResult(
        json.dumps(snapshot, ensure_ascii=False),
        diagnostics=tuple((key, snapshot[key]) for key in fields if key in snapshot),
    )


async def background_status(
    args: BackgroundStatusArgs,
    _context: ToolExecutionContext,
    *,
    background: BackgroundRunner,
) -> ToolResult:
    return _job_result(await background.wait(args.job_id, args.wait_seconds))


async def background_kill(
    args: BackgroundJobArgs,
    _context: ToolExecutionContext,
    *,
    background: BackgroundRunner,
) -> ToolResult:
    return _job_result(await background.cancel(args.job_id))
