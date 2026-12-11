"""在单个 asyncio 事件循环内协调取消。"""

import asyncio
import logging
from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)
RUN_DEADLINE = "deadline_exceeded"


class RunCancelled(Exception):
    """本次运行的取消令牌已触发。"""


class CancellationToken:
    def __init__(self, deadline_at: float | None = None) -> None:
        self._event = asyncio.Event()
        self._callbacks: list[Callable[[], None]] = []
        self._reason: str | None = None
        self._deadline_at = deadline_at

    def remaining_seconds(self) -> float | None:
        if self._deadline_at is None:
            return None
        return max(0, self._deadline_at - asyncio.get_running_loop().time())

    @property
    def reason(self) -> str | None:
        return self._reason

    def cancel(self, reason: str | None = None) -> None:
        if self._event.is_set():
            return
        self._reason = reason
        self._event.set()
        callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            self._notify(callback)

    def is_cancelled(self) -> bool:
        if not self._event.is_set() and self.remaining_seconds() == 0:
            self.cancel(RUN_DEADLINE)
        return self._event.is_set()

    async def wait(self) -> None:
        try:
            async with asyncio.timeout_at(self._deadline_at):
                await self._event.wait()
        except TimeoutError:
            self.cancel(RUN_DEADLINE)

    def add_callback(self, callback: Callable[[], None]) -> None:
        if self.is_cancelled():
            self._notify(callback)
        else:
            self._callbacks.append(callback)

    @staticmethod
    def _notify(callback: Callable[[], None]) -> None:
        try:
            callback()
        except (Exception, asyncio.CancelledError):
            logger.exception("Cancellation callback failed")

    async def run[T](self, operation: Callable[[], Awaitable[T]]) -> T:
        """等待操作完成或令牌触发，并回收尚未完成的任务。"""
        if self.is_cancelled():
            raise RunCancelled(self.reason)

        async def start() -> T:
            if self.is_cancelled():
                raise RunCancelled(self.reason)
            return await operation()

        task = asyncio.create_task(start())
        waiter = asyncio.create_task(self.wait())
        interrupted = True
        try:
            await asyncio.wait((task, waiter), return_when=asyncio.FIRST_COMPLETED)
            if task.done():
                interrupted = False
                return task.result()
            raise RunCancelled(self.reason)
        finally:
            waiter.cancel()
            if not task.done():
                task.cancel()
            outcomes = await asyncio.gather(task, waiter, return_exceptions=True)
            if isinstance(outcomes[0], BaseException) and not task.cancelled() and interrupted:
                error = outcomes[0]
                if not isinstance(error, RunCancelled):
                    logger.error("Operation failed during cancellation", exc_info=error)
