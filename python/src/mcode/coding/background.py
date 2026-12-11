"""由 Coding Runtime 持有的后台进程和有界输出。"""

import asyncio
import logging
import signal
from dataclasses import dataclass, field
from time import monotonic
from typing import Literal
from uuid import uuid4

from mcode.core.cancellation import CancellationToken

from .tools.logs import ProcessLogs
from .tools.process import LOG_BYTES, OutputCapture, close_process, start_process

logger = logging.getLogger(__name__)
_MAX_RUNNING = 16
_MAX_RECORDS = 128
_TAIL_BYTES = 4 * 1024  # 每路预览原始字节预算，供本地与 Harbor 使用。


@dataclass(slots=True)
class BackgroundJob:
    id: str
    owner: CancellationToken | None
    status: Literal["running", "completed", "failed", "cancelled"] = "running"
    exit_code: int | None = None
    stdout: OutputCapture = field(default_factory=lambda: OutputCapture(_TAIL_BYTES, LOG_BYTES))
    stderr: OutputCapture = field(default_factory=lambda: OutputCapture(_TAIL_BYTES, LOG_BYTES))
    task: asyncio.Task[None] | None = None
    stop_requested: bool = False
    started_at: float = field(default_factory=monotonic)
    finished_at: float | None = None
    logs: dict[str, tuple[str, int, bool]] = field(default_factory=dict)

    def snapshot(self) -> dict:
        now = self.finished_at if self.finished_at is not None else monotonic()
        last_output = max(
            (capture.last_output_at or self.started_at for capture in (self.stdout, self.stderr)),
        )
        result = {
            "job_id": self.id,
            "status": self.status,
            "exit_code": self.exit_code,
            "signal": -self.exit_code if self.exit_code is not None and self.exit_code < 0 else None,
            "elapsed_seconds": round(now - self.started_at, 3),
            "idle_seconds": round(now - last_output, 3),
            "stdout": self.stdout.text(),
            "stdout_truncated": self.stdout.truncated,
            "stderr": self.stderr.text(),
            "stderr_truncated": self.stderr.truncated,
            "stdout_bytes": self.stdout.total_bytes,
            "stderr_bytes": self.stderr.total_bytes,
        }
        for name, (path, size, truncated) in self.logs.items():
            result[f"{name}_log"] = path
            result[f"{name}_log_bytes"] = size
            result[f"{name}_log_truncated"] = truncated
        return result


class BackgroundRunner:
    def __init__(self, logs: ProcessLogs | None = None) -> None:
        self._jobs: dict[str, BackgroundJob] = {}
        self._lock = asyncio.Lock()
        self._closed = False
        self._logs = logs
        self._waiting = 0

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
            return job.id

    async def _monitor(self, job: BackgroundJob, process: asyncio.subprocess.Process) -> None:
        readers = (
            asyncio.create_task(job.stdout.drain(process.stdout)),
            asyncio.create_task(job.stderr.drain(process.stderr)),
        )
        try:
            # Bash 退出后，继承了管道的子进程仍可能阻塞 Process.wait()。
            while process.returncode is None and not job.stop_requested:
                if job.owner is not None and job.owner.is_cancelled():
                    break
                await asyncio.sleep(0.02)
        finally:
            stopping = process.returncode is None
            try:
                await close_process(process, readers)
                if self._logs is not None:
                    for name, capture in (("stdout", job.stdout), ("stderr", job.stderr)):
                        if path := await self._logs.save(capture):
                            size = len(capture.raw)
                            job.logs[name] = path, size, size < capture.total_bytes or capture.incomplete
            except Exception:
                job.status = "failed"
                logger.exception("Failed to reap background job %s", job.id)
            finally:
                job.exit_code = process.returncode
                if job.status == "running":
                    # 正常退出可能先于清理信号发生。
                    if stopping and job.exit_code in (-signal.SIGTERM, -signal.SIGKILL):
                        job.status = "cancelled"
                    else:
                        job.status = "completed" if job.exit_code == 0 else "failed"
                job.owner = None
                job.task = None
                job.finished_at = monotonic()
                job.stdout.raw.clear()
                job.stderr.raw.clear()

    def status(self, job_id: str) -> dict | None:
        job = self._jobs.get(job_id)
        return job.snapshot() if job is not None else None

    async def wait(self, job_id: str, seconds: int) -> dict | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        if seconds and job.task is not None and self._waiting < _MAX_RUNNING:
            # 等待查询的取消只解除等待，不取消 Runtime 持有的任务。
            self._waiting += 1
            try:
                await asyncio.wait((job.task,), timeout=seconds)
            finally:
                self._waiting -= 1
        return job.snapshot()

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
            # Follow-up 共用同一 Run 令牌，Run 结束时解除已启动任务的绑定。
            if job.owner.is_cancelled() and job.task is not None:
                job.stop_requested = True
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
