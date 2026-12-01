"""Cooperative cancellation confined to a single asyncio event loop."""

import asyncio
import logging
from collections.abc import Awaitable, Callable

logger = logging.getLogger(__name__)


class RunCancelled(Exception):
    """The run's cancellation token was triggered."""


class CancellationToken:
    def __init__(self) -> None:
        self._event = asyncio.Event()
        self._callbacks: list[Callable[[], None]] = []
        self._reason: str | None = None

    @property
    def reason(self) -> str | None:
        return self._reason

    def cancel(self, reason: str | None = None) -> None:
        if self.is_cancelled():
            return
        self._reason = reason
        self._event.set()
        callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            self._notify(callback)

    def is_cancelled(self) -> bool:
        return self._event.is_set()

    async def wait(self) -> None:
        await self._event.wait()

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
        """Race an operation against the token and join the losing task."""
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
