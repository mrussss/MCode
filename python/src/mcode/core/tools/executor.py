"""执行已经通过校验和授权的工具。"""

import asyncio
import inspect
import logging
import math
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from pydantic import BaseModel

from ..cancellation import RunCancelled
from ..events import ToolStatus
from .catalog import ToolExecutionContext, ToolResult, ToolSpec

logger = logging.getLogger(__name__)
type Execution = tuple[ToolStatus, ToolResult]


def failure(status: ToolStatus, message: str) -> Execution:
    return status, ToolResult(message, is_error=True, error_code=status)


class ToolExecutor:
    def __init__(self, default_timeout_s: float | None = None) -> None:
        if default_timeout_s is not None and (
            not math.isfinite(default_timeout_s) or default_timeout_s <= 0
        ):
            raise ValueError("Default tool timeout must be finite and positive")
        self.default_timeout_s = default_timeout_s

    async def execute(
        self, tool: ToolSpec[Any], args: BaseModel, context: ToolExecutionContext
    ) -> Execution:
        completed: ToolResult | None = None

        async def invoke() -> ToolResult:
            nonlocal completed
            handler = tool.handler
            if inspect.iscoroutinefunction(handler) or inspect.iscoroutinefunction(getattr(handler, "__call__", None)):
                result = handler(args, context)
            else:
                result = await asyncio.to_thread(handler, args, context)
            if inspect.isawaitable(result):
                result = await result
            if not isinstance(result, ToolResult):
                raise TypeError("Tool handler must return ToolResult")
            completed = result
            return result

        timeout = asyncio.timeout(tool.timeout_s if tool.timeout_s is not None else self.default_timeout_s)
        try:
            async with timeout:
                result = await context.cancellation_token.run(invoke)
            return result.interrupted or ("error" if result.is_error else "success"), result
        except RunCancelled:
            if completed is not None and completed.interrupted == "cancelled":
                return "cancelled", completed
            return failure("cancelled", "Tool execution interrupted")
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling():
                raise
            return failure("cancelled", "Tool cancelled itself")
        except TimeoutError:
            return failure("timed_out", "Tool execution timed out")
        except Exception:
            if timeout.expired():
                return failure("timed_out", "Tool execution timed out")
            logger.exception("Tool %s failed", tool.name)
            return failure("error", "Tool execution failed")

    async def execute_batch[T](
        self, calls: Sequence[Callable[[], Awaitable[T]]], *, parallel_safe: bool
    ) -> list[T]:
        if not parallel_safe:
            return [await call() for call in calls]

        async def run(call: Callable[[], Awaitable[T]]) -> T:
            return await call()

        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(run(call)) for call in calls]
        return [task.result() for task in tasks]
