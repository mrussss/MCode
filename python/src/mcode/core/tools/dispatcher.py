"""准备、授权和派发工具批次，并按模型调用顺序返回结果。"""

import asyncio
import logging
import math
import re
from collections.abc import Awaitable, Callable, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ValidationError

from my_agent_llm.events import sanitize_error_message
from my_agent_llm.models import Message, ToolCall

from ..cancellation import CancellationToken, RunCancelled
from ..events import Event, ToolCallEnd, ToolCallStart, ToolCallUpdate
from ..hooks import HookRegistry, ToolCallHook, ToolResultHook
from .catalog import ToolCallResult, ToolContent, ToolDiagnostics, ToolExecutionContext, ToolRegistry, ToolSpec
from .executor import Execution, ToolExecutor, failure

logger = logging.getLogger(__name__)
_TRUNCATION = b"\n[output truncated]"
_DIAGNOSTIC_KEY = re.compile(r"[a-z][a-z0-9_]{0,47}")


def _safe_diagnostics(fields: ToolDiagnostics) -> ToolDiagnostics:
    # 诊断只允许受限的标量，避免把工具输出、任意对象或可变数据送给观察者。
    return tuple(
        (key, sanitize_error_message(value, limit=128) if isinstance(value, str) else value)
        for key, value in fields[:24]
        if isinstance(key, str)
        and _DIAGNOSTIC_KEY.fullmatch(key)
        and (value is None or type(value) in (str, int, bool) or type(value) is float and math.isfinite(value))
    )


@dataclass(frozen=True, slots=True)
class PermissionDecision:
    outcome: Literal["allow", "deny"]
    reason: str | None = None


class PermissionGate(Protocol):
    """以只读方式检查工具参数，需要等待审批时先调用 on_waiting。"""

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
        max_text_output_bytes: int = 50 * 1024,
    ) -> None:
        if max_text_output_bytes < len(_TRUNCATION):
            raise ValueError("Output limit must fit the truncation marker")
        self.registry = registry
        self.executor = executor
        self.permission_gate = permission_gate
        self.hooks = hooks
        self.max_text_output_bytes = max_text_output_bytes

    async def dispatch(
        self,
        calls: Sequence[ToolCall],
        token: CancellationToken,
        emit: Callable[[Event], None],
        *,
        incomplete: bool = False,
        on_result: Callable[[ToolCallResult], Awaitable[None]] | None = None,
    ) -> list[ToolCallResult]:
        tools = [self.registry.get(call.name) for call in calls]
        turns = [asyncio.Event() for _ in range(len(calls) + 1)]
        turns[0].set()

        async def dispatch_one(index: int) -> ToolCallResult:
            result = await self._dispatch_one(calls[index], tools[index], token, emit, incomplete)
            if on_result is not None:
                # 工具可以乱序完成，但结果按模型发起调用的顺序提交。
                await turns[index].wait()
                await on_result(result)
                turns[index + 1].set()
            return result

        try:
            return await self.executor.execute_batch(
                [lambda index=index: dispatch_one(index) for index in range(len(calls))],
                parallel_safe=all(tool is not None and tool.parallel_safe for tool in tools),
            )
        except ExceptionGroup as group:
            if len(group.exceptions) == 1:
                raise group.exceptions[0] from group
            raise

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
        waiting_since = approval_ms = execution_ms = None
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
                    pass  # 同步处理器可能在超时后继续运行，此时事件循环可能已关闭。

        def on_waiting() -> None:
            nonlocal waiting_since
            if phase == "authorizing" and not token.is_cancelled():
                if waiting_since is None:
                    waiting_since = event_loop.time()
                emit(ToolCallUpdate(call.id, call.name, "awaiting_permission"))

        context = ToolExecutionContext(call.id, token, report_progress)

        async def process() -> Execution:
            nonlocal phase, approval_ms, execution_ms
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
                decision = await token.run(
                    lambda: self.permission_gate.authorize(
                        tool,
                        approval_args,
                        context,
                        on_waiting=on_waiting,
                    )
                )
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
            finally:
                if waiting_since is not None:
                    approval_ms = (event_loop.time() - waiting_since) * 1000
            if token.is_cancelled():
                return failure("cancelled", "Tool cancelled before execution")
            if decision.outcome != "allow":
                return failure("rejected", decision.reason or "Tool permission denied")

            phase = "running"
            emit(ToolCallUpdate(call.id, call.name, "running"))
            started = event_loop.time()
            try:
                return await self.executor.execute(tool, args, context)
            finally:
                execution_ms = (event_loop.time() - started) * 1000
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
        except ValidationError, UnicodeError:
            logger.exception("Tool %s returned invalid content", call.name)
            status, result = failure("error", "Tool returned invalid content")
            original = result.content
            content = self._limit(original)
        if not token.is_cancelled() and self.hooks.has_handlers(ToolResultHook):
            try:
                hook = await token.run(
                    lambda: self.hooks.emit(ToolResultHook(call.id, call.name, deepcopy(original), result.is_error))
                )
                if hook is not None:
                    if hook.updated_result is not None:
                        content = self._limit(Message(role="tool", content=hook.updated_result).content)
                    terminate = hook.terminate
            except ValidationError, UnicodeError:
                logger.exception("Result hook for %s returned invalid content", call.name)
            except RunCancelled:
                pass  # 保留取消前已经取得的工具结果。

        result = replace(result, content=content)
        emit(
            ToolCallEnd(
                call.id,
                call.name,
                status,
                result.error_code,
                approval_ms,
                execution_ms,
                _safe_diagnostics(result.diagnostics),
            )
        )
        return ToolCallResult(call.id, call.name, result, terminate)

    def _limit(self, content: ToolContent) -> ToolContent:
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        encoded = [
            block["text"][: self.max_text_output_bytes + 1].encode("utf-8") if block["type"] == "text" else None
            for block in blocks
        ]
        if sum(len(text) for text in encoded if text is not None) <= self.max_text_output_bytes:
            return content

        remaining = self.max_text_output_bytes - len(_TRUNCATION)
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
