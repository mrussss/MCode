"""管理单次活动运行的生命周期和事件转发。"""

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from functools import partial
from uuid import uuid4

from my_agent_llm import LLM, Message, MessageContent

from mcode.core.cancellation import CancellationToken
from mcode.core.events import AgentEnd, AgentStart, Event
from mcode.core.hooks import HookRegistry
from mcode.core.loop import ModelProvider, run_agent_loop
from mcode.core.message_queue import MessageQueue, QueueMode
from mcode.core.retry import AutoRetryPolicy
from mcode.core.tools.catalog import ToolRegistry
from mcode.core.tools.dispatcher import PermissionGate, ToolDispatcher
from mcode.core.tools.executor import ToolExecutor

logger = logging.getLogger(__name__)
type Observer = Callable[[Event], None | Awaitable[None]]


class RunStatus(StrEnum):
    CREATED = "created"
    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    FAILED = "failed"
    BLOCKED = "blocked"


@dataclass(frozen=True, slots=True)
class RunState:
    run_id: str
    status: RunStatus
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None
    stop_reason: str | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class RunResult:
    state: RunState
    messages: tuple[Message, ...]
    final_text: str


class Harness:
    def __init__(
        self,
        provider: ModelProvider,
        *,
        permission_gate: PermissionGate,
        tools: ToolRegistry | None = None,
        hooks: HookRegistry | None = None,
        retry_policy: AutoRetryPolicy | None = None,
        observers: Sequence[Observer] = (),
        steering_mode: QueueMode = "all",
        followup_mode: QueueMode = "one-at-a-time",
        tool_timeout_s: float | None = None,
        max_tool_text_output_bytes: int = 50 * 1024,
    ) -> None:
        self._provider = provider.without_sdk_retries() if isinstance(provider, LLM) else provider
        self.hooks = hooks if hooks is not None else HookRegistry()
        self.tools = tools if tools is not None else ToolRegistry()
        self._dispatcher = ToolDispatcher(
            self.tools, ToolExecutor(tool_timeout_s), permission_gate, self.hooks,
            max_text_output_bytes=max_tool_text_output_bytes,
        )
        self._policy = retry_policy or AutoRetryPolicy()
        self._observers = tuple(observers)
        self._queue_modes = steering_mode, followup_mode
        self._state: RunState | None = None
        self._active: tuple[asyncio.AbstractEventLoop, CancellationToken, MessageQueue] | None = None

    @property
    def state(self) -> RunState | None:
        return self._state

    def abort(self, reason: str = "user") -> bool:
        """请求取消仍在执行的 Core，返回请求是否已接受或提交。

        跨线程提交后，Core 仍可能先于取消回调结束。
        """
        active = self._active
        if active is None:
            return False
        loop, token, queue = active
        if queue.is_closed:
            return False

        def cancel_if_active() -> None:
            # 跨线程提交后，回调执行前 Core 可能已封口。
            if not queue.is_closed:
                token.cancel(reason)

        try:
            owner = asyncio.get_running_loop() is loop
        except RuntimeError:
            owner = False
        if owner:
            cancel_if_active()
        else:
            try:
                loop.call_soon_threadsafe(cancel_if_active)
            except RuntimeError:
                return False
        return True

    def _message_queue(self) -> MessageQueue | None:
        active = self._active
        if active is None:
            return None
        loop, token, queue = active
        try:
            if asyncio.get_running_loop() is loop and not token.is_cancelled():
                return queue
        except RuntimeError:
            pass
        return None

    def steer(self, content: MessageContent) -> bool:
        queue = self._message_queue()
        return queue is not None and queue.add_steering(content)

    def followup(self, content: MessageContent) -> bool:
        queue = self._message_queue()
        return queue is not None and queue.add_followup(content)

    def clear_queue(self) -> None:
        queue = self._message_queue()
        if queue is not None:
            queue.clear()

    async def run(
        self, user_input: MessageContent, *, messages: Sequence[Message] = (), system_prompt: str = "",
        on_event: Observer | None = None,
    ) -> RunResult:
        if self._active is not None:
            raise RuntimeError("Harness already has an active run")
        history = [message.model_copy(deep=True) for message in messages]
        token = CancellationToken()
        queue = MessageQueue(*self._queue_modes)
        self._active = asyncio.get_running_loop(), token, queue
        self._state = RunState(uuid4().hex, RunStatus.CREATED, datetime.now(UTC))
        observers = self._observers if on_event is None else (*self._observers, on_event)
        consume = partial(self._consume, token, queue, history, user_input, system_prompt, observers)
        runner = asyncio.create_task(consume())
        try:
            return await asyncio.shield(runner)
        except asyncio.CancelledError:
            token.cancel("external")
            while not runner.done():
                try:
                    await asyncio.shield(runner)
                except asyncio.CancelledError:
                    continue
            raise
        finally:
            self._active = None

    async def _consume(
        self,
        token: CancellationToken,
        queue: MessageQueue,
        history: list[Message],
        user_input: MessageContent,
        system_prompt: str,
        observers: tuple[Observer, ...],
    ) -> RunResult:
        assert self._state is not None
        ending = AgentEnd("error", 0, "", "Core ended without a terminal event")
        try:
            async for event in run_agent_loop(
                self._provider, self._dispatcher, self.hooks, queue,
                token, self._policy, history, user_input, system_prompt,
            ):
                if isinstance(event, AgentStart):
                    self._set_running()
                if isinstance(event, AgentEnd):
                    ending = event
                for observer in observers:
                    try:
                        result = observer(event)
                        if inspect.isawaitable(result):
                            await result
                    except asyncio.CancelledError:
                        if asyncio.current_task().cancelling():
                            raise
                        logger.exception("Run observer cancelled itself")
                    except Exception:
                        logger.exception("Run observer failed")
        except Exception as error:
            ending = AgentEnd("error", 0, "", str(error) or type(error).__name__)
            logger.exception("Run failed")

        if not ending.blocked_at_start:
            self._set_running()
        status = {
            "cancelled": RunStatus.CANCELLED,
            "error": RunStatus.FAILED,
            "blocked": RunStatus.BLOCKED,
        }.get(ending.stop_reason, RunStatus.COMPLETED)
        self._state = replace(
            self._state, status=status, finished_at=datetime.now(UTC),
            stop_reason=ending.stop_reason, error=ending.error,
        )
        return RunResult(self._state, tuple(history), ending.final_text)

    def _set_running(self) -> None:
        assert self._state is not None
        if self._state.status == RunStatus.CREATED:
            self._state = replace(self._state, status=RunStatus.RUNNING, started_at=datetime.now(UTC))
