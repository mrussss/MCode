"""由 Coding Runtime 持有的后台进程和有界输出。"""

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Literal
from uuid import uuid4

from mcode.core.cancellation import CancellationToken

from .tools.process import OutputTail, close_process, start_process

logger = logging.getLogger(__name__)
_MAX_RUNNING = 16
_MAX_RECORDS = 128
_TAIL_BYTES = 4 * 1024  # Bound the JSON response even when control bytes require escaping.


@dataclass(slots=True)
class BackgroundJob:
    id: str
    owner: CancellationToken | None
    status: Literal["running", "completed", "failed", "cancelled"] = "running"
    exit_code: int | None = None
    stdout: OutputTail = field(default_factory=lambda: OutputTail(_TAIL_BYTES))
    stderr: OutputTail = field(default_factory=lambda: OutputTail(_TAIL_BYTES))
    task: asyncio.Task[None] | None = None
    stop_requested: bool = False

    def snapshot(self) -> dict:
        return {
            "job_id": self.id, "status": self.status, "exit_code": self.exit_code,
            "stdout": self.stdout.text(), "stdout_truncated": self.stdout.truncated,
            "stderr": self.stderr.text(), "stderr_truncated": self.stderr.truncated,
        }


class BackgroundRunner:
    def __init__(self) -> None:
        self._jobs: dict[str, BackgroundJob] = {}
        self._lock = asyncio.Lock()
        self._closed = False

    async def start(self, argv: list[str], cwd: str, token: CancellationToken) -> str:
        async with self._lock:
            if self._closed:
                raise OSError("Background runner is closed")
            if sum(job.task is not None for job in self._jobs.values()) >= _MAX_RUNNING:
                raise OSError(f"At most {_MAX_RUNNING} background jobs can run at once")
            process = await start_process(argv, cwd, token)
            if len(self._jobs) >= _MAX_RECORDS:
                oldest_finished = next(job_id for job_id, job in self._jobs.items() if job.task is None)
                del self._jobs[oldest_finished]
            job = BackgroundJob(f"bg_{uuid4().hex}", token)
            self._jobs[job.id] = job
            job.task = asyncio.create_task(self._monitor(job, process))
            token.add_callback(lambda: self._cancel_owned(job, token))
            return job.id

    @staticmethod
    def _cancel_owned(job: BackgroundJob, token: CancellationToken) -> None:
        if job.owner is token:
            job.stop_requested = True

    async def _monitor(self, job: BackgroundJob, process: asyncio.subprocess.Process) -> None:
        readers = (
            asyncio.create_task(job.stdout.drain(process.stdout)),
            asyncio.create_task(job.stderr.drain(process.stderr)),
        )
        try:
            # Process.wait() may wait for pipes inherited by descendants after Bash exits.
            while process.returncode is None and not job.stop_requested:
                await asyncio.sleep(0.02)
        finally:
            interrupted = process.returncode is None
            try:
                await close_process(process, readers)
                if interrupted:
                    job.status = "cancelled"
                else:
                    job.status = "completed" if process.returncode == 0 else "failed"
            except asyncio.CancelledError:
                job.status = "cancelled"
                raise
            except Exception:
                job.status = "failed"
                logger.exception("Failed to reap background job %s", job.id)
            finally:
                job.exit_code = process.returncode
                job.owner = None
                job.task = None

    def status(self, job_id: str) -> dict | None:
        job = self._jobs.get(job_id)
        return job.snapshot() if job is not None else None

    async def cancel(self, job_id: str) -> dict | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        if job.task is not None:
            job.stop_requested = True
            await asyncio.shield(job.task)
        return job.snapshot()

    async def finish_run(self) -> None:
        cancelled = []
        for job in self._jobs.values():
            if job.owner is None:
                continue
            # Follow-ups share the same token. Disarm jobs when their own run ends.
            if job.owner.is_cancelled() and job.task is not None:
                cancelled.append(asyncio.shield(job.task))
            job.owner = None
        if cancelled:
            await asyncio.gather(*cancelled)

    async def close(self) -> None:
        async with self._lock:
            self._closed = True
            pending = []
            for job in self._jobs.values():
                if job.task is not None:
                    job.stop_requested = True
                    pending.append(asyncio.shield(job.task))
        if pending:
            await asyncio.gather(*pending)
