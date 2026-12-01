"""Prepare, authorize, and dispatch a batch while preserving model call order."""

import asyncio
import logging
from collections.abc import Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from functools import partial
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ValidationError

from my_agent_llm.models import Message, ToolCall

from ..cancellation import CancellationToken, RunCancelled
from ..events import Event, ToolCallEnd, ToolCallStart, ToolCallUpdate
from ..hooks import HookRegistry, ToolCallHook, ToolResultHook
from .catalog import ToolCallResult, ToolContent, ToolExecutionContext, ToolRegistry, ToolSpec
from .executor import Execution, ToolExecutor, failure

logger = logging.getLogger(__name__)
_TRUNCATION = b"\n[output truncated]"


@dataclass(frozen=True, slots=True)
class PermissionDecision:
    outcome: Literal["allow", "deny"]
    reason: str | None = None


class PermissionGate(Protocol):
    """Inspect read-only arguments and notify via on_waiting before awaiting approval."""

    async def authorize(
        self,
        tool: ToolSpec[Any],
        args: BaseModel,
        context: ToolExecutionContext,
        *,
        on_waiting: Callable[[], None],
    ) -> PermissionDecision: ...


class ToolDispatcher:
    def __init__(
        self,
        registry: ToolRegistry,
        executor: ToolExecutor,
        permission_gate: PermissionGate,
        hooks: HookRegistry,
        *,
        max_output_bytes: int = 50 * 1024,
    ) -> None:
        if max_output_bytes < len(_TRUNCATION):
            raise ValueError("Output limit must fit the truncation marker")
        self.registry = registry
        self.executor = executor
        self.permission_gate = permission_gate
        self.hooks = hooks
        self.max_output_bytes = max_output_bytes

    async def dispatch(
        self,
        calls: Sequence[ToolCall],
        token: CancellationToken,
        emit: Callable[[Event], None],
        *,
        incomplete: bool = False,
    ) -> list[ToolCallResult]:
        tools = [self.registry.get(call.name) for call in calls]
        return await self.executor.execute_batch(
            [partial(self._dispatch_one, call, tool, token, emit, incomplete)
             for call, tool in zip(calls, tools, strict=True)],
            parallel_safe=all(tool is not None and tool.parallel_safe for tool in tools),
        )

    async def _dispatch_one(
        self,
        call: ToolCall,
        tool: ToolSpec[Any] | None,
        token: CancellationToken,
        emit: Callable[[Event], None],
        incomplete: bool,
    ) -> ToolCallResult:
        event_loop = asyncio.get_running_loop()
        phase = "preparing"
        emit(ToolCallStart(call.id, call.name))

        def report_progress(progress: str) -> None:
            def publish() -> None:
                if phase == "running" and not token.is_cancelled():
                    emit(ToolCallUpdate(call.id, call.name, "progress", str(progress)[:1024]))

            try:
                if asyncio.get_running_loop() is event_loop:
                    publish()
                    return
            except RuntimeError:
                pass
            if not event_loop.is_closed():
                try:
                    event_loop.call_soon_threadsafe(publish)
                except RuntimeError:
                    pass  # A timed-out sync handler can outlive its event loop.

        def on_waiting() -> None:
            if phase == "authorizing" and not token.is_cancelled():
                emit(ToolCallUpdate(call.id, call.name, "awaiting_permission"))

        context = ToolExecutionContext(call.id, token, report_progress)

        async def process() -> Execution:
            nonlocal phase
            if token.is_cancelled():
                return failure("cancelled", "Tool cancelled before execution")
            if incomplete or call.error:
                return failure("invalid", call.error or "Incomplete model tool call")
            if tool is None:
                return failure("invalid", f"Unknown tool: {call.name}")
            try:
                args = tool.input_model.model_validate(deepcopy(call.args))
                hook = None
                if self.hooks.has_handlers(ToolCallHook):
                    hook = await token.run(
                        lambda: self.hooks.emit(ToolCallHook(call.id, call.name, args.model_dump(round_trip=True)))
                    )
                if hook is not None:
                    if hook.block:
                        return failure("rejected", hook.reason or "Tool call blocked by hook")
                    if hook.updated_args is not None:
                        args = tool.input_model.model_validate(deepcopy(hook.updated_args))
            except ValidationError as error:
                return failure("invalid", str(error))

            phase = "authorizing"
            try:
                approval_args = args.model_copy(deep=True)
                decision = await token.run(lambda: self.permission_gate.authorize(
                    tool, approval_args, context, on_waiting=on_waiting,
                ))
                if approval_args != args:
                    raise ValueError("Permission gate changed tool arguments")
                if not isinstance(decision, PermissionDecision):
                    raise TypeError("Permission gate must return PermissionDecision")
            except RunCancelled:
                raise
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                logger.exception("Permission gate cancelled itself for %s", call.name)
                return failure("rejected", "Permission check did not complete")
            except Exception:
                logger.exception("Permission gate failed for %s", call.name)
                return failure("rejected", "Permission check failed")
            if token.is_cancelled():
                return failure("cancelled", "Tool cancelled before execution")
            if decision.outcome != "allow":
                return failure("rejected", decision.reason or "Tool permission denied")

            phase = "running"
            emit(ToolCallUpdate(call.id, call.name, "running"))
            try:
                return await self.executor.execute(tool, args, context)
            finally:
                phase = "finishing"

        try:
            status, result = await process()
        except RunCancelled:
            status, result = failure("cancelled", "Tool cancelled before execution")
        except Exception:
            logger.exception("Tool dispatch failed for %s", call.name)
            status, result = failure("error", "Tool dispatch failed")
        phase = "finishing"

        terminate = False
        try:
            original = Message(role="tool", content=result.content).content
            content = self._limit(original)
        except (ValidationError, UnicodeError):
            logger.exception("Tool %s returned invalid content", call.name)
            status, result = failure("error", "Tool returned invalid content")
            original = result.content
            content = self._limit(original)
        if not token.is_cancelled() and self.hooks.has_handlers(ToolResultHook):
            try:
                hook = await token.run(lambda: self.hooks.emit(
                    ToolResultHook(call.id, call.name, deepcopy(original), result.is_error)
                ))
                if hook is not None:
                    if hook.updated_result is not None:
                        content = self._limit(Message(role="tool", content=hook.updated_result).content)
                    terminate = hook.terminate
            except (ValidationError, UnicodeError):
                logger.exception("Result hook for %s returned invalid content", call.name)
            except RunCancelled:
                pass  # Preserve the tool outcome obtained before cancellation.

        result = replace(result, content=content)
        emit(ToolCallEnd(call.id, call.name, status, result.error_code))
        return ToolCallResult(call.id, call.name, result, terminate)

    def _limit(self, content: ToolContent) -> ToolContent:
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        encoded = [
            block["text"][:self.max_output_bytes + 1].encode("utf-8")
            if block["type"] == "text" else None
            for block in blocks
        ]
        if sum(len(text) for text in encoded if text is not None) <= self.max_output_bytes:
            return content

        remaining = self.max_output_bytes - len(_TRUNCATION)
        limited = []
        truncated = False
        for block, text in zip(blocks, encoded, strict=True):
            if text is None:
                limited.append(block)
            elif not truncated and len(text) <= remaining:
                limited.append(block)
                remaining -= len(text)
            elif not truncated:
                prefix = text[:remaining].decode("utf-8", errors="ignore")
                limited.append({"type": "text", "text": prefix + _TRUNCATION.decode("ascii")})
                truncated = True
        return limited[0]["text"] if isinstance(content, str) else limited
