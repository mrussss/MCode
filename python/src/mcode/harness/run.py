"""管理单次活动运行的生命周期和事件转发。"""

import asyncio
import inspect
import logging
import math
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from uuid import uuid4

from mcode.context import ContextManager, ContextRequest
from mcode.context.bridge import instruction
from mcode.context.errors import CompactionValidationError
from mcode.core.callbacks import PreparedRequest, RequestInfo
from mcode.core.cancellation import RUN_DEADLINE, CancellationToken, RunCancelled
from mcode.core.events import AgentEnd, AgentStart, CompactionRequest, ContextCompacted, ContextWarning, Event
from mcode.core.hooks import HookRegistry
from mcode.core.loop import ModelProvider, run_agent_loop
from mcode.core.message_queue import MessageQueue, QueueMode
from mcode.core.retry import AutoRetryPolicy
from mcode.core.tools.catalog import ToolRegistry
from mcode.core.tools.dispatcher import PermissionGate, ToolDispatcher
from mcode.core.tools.executor import ToolExecutor
from mcode.session import Session
from my_agent_llm import LLM, Message, MessageContent, TurnOutcome

from .errors import MessageCommitError, RunAlreadyActiveError

logger = logging.getLogger(__name__)
type Observer = Callable[[Event], None | Awaitable[None]]
type SystemPrompt = str | Callable[[], str]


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
    error_code: str | None = None
    session_id: str | None = None
    branch_id: str | None = None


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
        context: ContextManager | None = None,
        context_window: int | None = None,
        model: str | None = None,
        provider_name: str | None = None,
        max_output_tokens: int | None = None,
        run_deadline_s: float | None = None,
    ) -> None:
        if run_deadline_s is not None and (not math.isfinite(run_deadline_s) or run_deadline_s <= 0):
            raise ValueError("Run deadline must be finite and positive")
        self._run_deadline_s = run_deadline_s
        self._provider = provider.without_sdk_retries() if isinstance(provider, LLM) else provider
        config = provider.config if isinstance(provider, LLM) else None
        self._model = model or (config.model if config else None) or "unknown"
        self._provider_name = provider_name or (config.provider if config else type(provider).__name__)
        self._context_window = context_window
        self._max_output_tokens = (
            max_output_tokens if max_output_tokens is not None else (config.max_tokens if config else None)
        )
        if self._max_output_tokens is None:
            self._max_output_tokens = 4096
        self.context = context if context is not None else ContextManager()
        self.hooks = hooks if hooks is not None else HookRegistry()
        self.tools = tools if tools is not None else ToolRegistry()
        self._dispatcher = ToolDispatcher(
            self.tools,
            ToolExecutor(tool_timeout_s),
            permission_gate,
            self.hooks,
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
        if queue.is_closed or token.reason is not None:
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
            if token.is_cancelled():
                return False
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
        self,
        user_input: MessageContent | None = None,
        *,
        session: Session | None = None,
        prompt: MessageContent | None = None,
        messages: Sequence[Message] = (),
        system_prompt: SystemPrompt = "",
        on_event: Observer | None = None,
    ) -> RunResult:
        if self._active is not None:
            raise RunAlreadyActiveError("Harness already has an active run")
        if (user_input is None) == (prompt is None):
            raise ValueError("Supply one prompt")
        if session is not None and messages:
            raise ValueError("History is loaded from the supplied session")
        content = user_input if user_input is not None else prompt
        assert content is not None
        history = [message.model_copy(deep=True) for message in messages]
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._run_deadline_s if self._run_deadline_s is not None else None
        token = CancellationToken(deadline)
        delivery = CancellationToken()
        queue = MessageQueue(*self._queue_modes)
        self._active = loop, token, queue
        observers = self._observers if on_event is None else (*self._observers, on_event)
        runner = asyncio.create_task(
            self._execute(
                token,
                queue,
                history,
                content,
                system_prompt,
                observers,
                delivery,
                session,
            )
        )
        try:
            return await asyncio.shield(runner)
        except asyncio.CancelledError:
            delivery.cancel("consumer closed")
            token.cancel("external")
            while not runner.done():
                try:
                    await asyncio.shield(runner)
                except asyncio.CancelledError:
                    continue
            if not runner.cancelled():
                runner.exception()  # 调用方取消后，取出后台任务可能留下的异常。
            raise
        finally:
            self._active = None

    async def stream(
        self,
        user_input: MessageContent | None = None,
        *,
        session: Session | None = None,
        prompt: MessageContent | None = None,
        messages: Sequence[Message] = (),
        system_prompt: SystemPrompt = "",
        on_event: Observer | None = None,
    ) -> AsyncGenerator[Event]:
        """按顺序提供运行事件。关闭生成器会取消尚未完成的运行，并等待其结束。"""
        events: asyncio.Queue[Event | None] = asyncio.Queue(maxsize=128)

        async def observe(event: Event) -> None:
            await events.put(event)
            if on_event is not None:
                outcome = on_event(event)
                if inspect.isawaitable(outcome):
                    await outcome

        async def execute() -> RunResult:
            try:
                return await self.run(
                    user_input,
                    session=session,
                    prompt=prompt,
                    messages=messages,
                    system_prompt=system_prompt,
                    on_event=observe,
                )
            finally:
                if not asyncio.current_task().cancelling():
                    await events.put(None)

        task = asyncio.create_task(execute())
        try:
            while (event := await events.get()) is not None:
                yield event
            await task
        finally:
            if not task.done():
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    async def _execute(
        self,
        token: CancellationToken,
        queue: MessageQueue,
        history: list[Message],
        content: MessageContent,
        system_prompt: SystemPrompt,
        observers: tuple[Observer, ...],
        delivery: CancellationToken,
        session: Session | None,
    ) -> RunResult:
        inputs = [content]
        while True:
            run_id = str(uuid4())
            self._state = RunState(
                run_id,
                RunStatus.CREATED,
                datetime.now(UTC),
                session_id=session.session_id if session else None,
            )
            if session is not None:
                try:
                    snapshot = await session.start_run(run_id)
                except Exception as error:
                    queue.close()
                    queue.clear()
                    return await self._fail(error, history, None, observers, delivery)
                self._state = replace(self._state, branch_id=snapshot.branch.branch_id)
            try:
                if session is not None:
                    history = [Message.model_validate(entry.message) for entry in snapshot.messages]
                instructions = system_prompt() if callable(system_prompt) else system_prompt
                result = await self._consume(
                    token,
                    queue,
                    history,
                    inputs,
                    instructions,
                    observers,
                    delivery,
                    session,
                )
            except Exception as error:
                queue.close()
                queue.clear()
                return await self._fail(error, history, session, observers, delivery)

            if session is None or result.state.status != RunStatus.COMPLETED or token.is_cancelled():
                return result
            inputs = queue.get_followup_messages()
            if not inputs:
                return result
            next_queue = MessageQueue(*self._queue_modes)
            for item in queue.take_followups():
                next_queue.add_followup(item)
            queue = next_queue
            self._active = asyncio.get_running_loop(), token, queue

    async def _consume(
        self,
        token: CancellationToken,
        queue: MessageQueue,
        history: list[Message],
        inputs: list[MessageContent],
        system_prompt: str,
        observers: tuple[Observer, ...],
        delivery: CancellationToken,
        session: Session | None,
    ) -> RunResult:
        assert self._state is not None
        run_id = self._state.run_id
        last_estimate: tuple[ContextRequest, int] | None = None
        warnings_seen: set[str] = set()

        async def commit(message: Message, *, sequence: int) -> None:
            nonlocal last_estimate
            if session is not None:
                try:
                    await session.append_message(
                        message.model_dump(mode="json"),
                        run_id=run_id,
                        sequence=sequence,
                        commit_id=f"{run_id}:{sequence}",
                    )
                except Exception as error:
                    raise MessageCommitError("Could not commit the message to the session") from error
            usage = (message.metadata or {}).get("usage")
            if message.role == "assistant" and last_estimate is not None:
                request, chars = last_estimate
                last_estimate = None
                self.context.estimator.calibrate(request, usage, chars)

        summary_attempt = 0

        async def summarize(messages: list[dict]) -> str:
            nonlocal summary_attempt
            assert isinstance(self._provider, LLM)
            inputs = [Message.model_validate(message) for message in messages]
            request = ContextRequest(
                model=self._provider.model, provider=self._provider.config.provider, messages=messages
            )
            chars = self.context.estimator.count_chars(request, messages)
            summary_attempt += 1
            attempt_id = summary_attempt
            await self._notify(CompactionRequest(attempt_id, "started"), observers, delivery)
            try:
                response = await self._provider.achat(inputs, tools=[], max_tokens=None)
            except asyncio.CancelledError, RunCancelled:
                await self._notify(CompactionRequest(attempt_id, "cancelled"), observers, delivery)
                raise
            except Exception:
                await self._notify(CompactionRequest(attempt_id, "failed"), observers, delivery)
                raise
            usage = tuple((response.usage or {}).items())
            outcome = response.outcome
            if outcome != TurnOutcome.COMPLETED:
                await self._notify(CompactionRequest(attempt_id, "failed", usage), observers, delivery)
                if outcome == TurnOutcome.LENGTH:
                    raise CompactionValidationError("The summary model output was truncated")
                raise CompactionValidationError(f"The summary model stopped with {outcome.value}")
            self.context.estimator.calibrate(request, response.usage, chars)
            await self._notify(CompactionRequest(attempt_id, "completed", usage), observers, delivery)
            return response.content

        async def prepare(messages: list[Message], info: RequestInfo) -> PreparedRequest:
            nonlocal last_estimate
            bound_session = session if not info.history_overridden else None
            snapshot = await bound_session.get_history() if bound_session else None
            request = ContextRequest(
                model=self._provider.model if isinstance(self._provider, LLM) else self._model,
                provider=self._provider.config.provider if isinstance(self._provider, LLM) else self._provider_name,
                context_window=self._context_window,
                max_output_tokens=self._max_output_tokens,
                tool_schemas=info.tools,
                messages=[message.model_dump(mode="json") for message in messages],
                session_id=snapshot.info.session_id if snapshot else None,
                branch_id=snapshot.branch.branch_id if snapshot else None,
                head_entry_id=snapshot.branch.head_entry_id if snapshot else None,
            )
            view = await self.context.prepare(
                request,
                session=bound_session,
                snapshot=snapshot,
                run_id=run_id,
                summarizer=summarize if isinstance(self._provider, LLM) and self.context.summarizer is None else None,
            )
            chars = view.request_chars
            last_estimate = (
                request,
                chars if chars is not None else self.context.estimator.count_chars(request, view.messages),
            )
            events: list[Event] = []
            remaining = token.remaining_seconds()
            if remaining is not None and remaining <= 60 and RUN_DEADLINE not in warnings_seen:
                events.append(ContextWarning("The run has less than one minute remaining."))
                warnings_seen.add(RUN_DEADLINE)
            for warning in view.warnings:
                if warning not in warnings_seen:
                    events.append(ContextWarning(warning))
                    warnings_seen.add(warning)
            if view.compacted:
                assert view.compaction_entry_id is not None and view.tokens_before_compaction is not None
                summary = next(message["content"] for message in view.messages if not instruction(message))
                events.append(
                    ContextCompacted(
                        view.compaction_entry_id,
                        view.tokens_before_compaction,
                        view.estimated_tokens,
                        view.budget.input_budget,
                        summary,
                    )
                )
            return PreparedRequest([Message.model_validate(message) for message in view.messages], tuple(events))

        async def finish(event: AgentEnd) -> AgentEnd:
            return await self._record_terminal(event, session)

        ending = None
        async for event in run_agent_loop(
            self._provider,
            self._dispatcher,
            self.hooks,
            queue,
            token,
            self._policy,
            history,
            inputs[0],
            system_prompt,
            on_message_committed=commit,
            prepare_context=prepare,
            defer_followups=session is not None,
            additional_inputs=inputs[1:],
            max_output_tokens=self._max_output_tokens if isinstance(self._provider, LLM) else None,
            on_execution_finished=finish,
        ):
            if isinstance(event, AgentEnd):
                ending = event
                continue
            if isinstance(event, AgentStart):
                self._set_running()
            await self._notify(event, observers, delivery)
        if ending is None:
            raise RuntimeError("Core ended without a terminal event")
        return await self._deliver_terminal(ending, history, observers, delivery)

    async def _fail(
        self,
        error: Exception,
        history: list[Message],
        session: Session | None,
        observers: tuple[Observer, ...],
        delivery: CancellationToken,
    ) -> RunResult:
        code = type(error).__name__
        ending = await self._record_terminal(AgentEnd("error", 0, "", str(error) or code, error_code=code), session)
        return await self._deliver_terminal(ending, history, observers, delivery)

    async def _record_terminal(self, ending: AgentEnd, session: Session | None) -> AgentEnd:
        assert self._state is not None
        if session is not None:
            try:
                await session.finish_run(self._state.run_id, self._status(ending), ending.stop_reason)
            except Exception as error:
                logger.exception("Could not record the terminal run status")
                return replace(
                    ending,
                    stop_reason="error",
                    error="Could not persist the terminal run status",
                    error_code=type(error).__name__,
                )
        return ending

    @staticmethod
    def _status(ending: AgentEnd) -> RunStatus:
        return {
            "cancelled": RunStatus.CANCELLED,
            RUN_DEADLINE: RunStatus.CANCELLED,
            "error": RunStatus.FAILED,
            "blocked": RunStatus.BLOCKED,
        }.get(ending.stop_reason, RunStatus.COMPLETED)

    async def _deliver_terminal(
        self,
        ending: AgentEnd,
        history: list[Message],
        observers: tuple[Observer, ...],
        delivery: CancellationToken,
    ) -> RunResult:
        assert self._state is not None
        if not ending.blocked_at_start:
            self._set_running()
        await self._notify(ending, observers, delivery)
        self._state = replace(
            self._state,
            status=self._status(ending),
            finished_at=datetime.now(UTC),
            stop_reason=ending.stop_reason,
            error=ending.error,
            error_code=ending.error_code,
        )
        return RunResult(self._state, tuple(history), ending.final_text)

    @staticmethod
    async def _notify(event: Event, observers: tuple[Observer, ...], delivery: CancellationToken) -> None:
        for observer in observers:
            # 取消消费者的等待时仍向同步 Trace 等观察者交付已产生的事件。
            if delivery.is_cancelled() and inspect.iscoroutinefunction(observer):
                continue
            try:
                outcome = observer(event)
                if inspect.isawaitable(outcome):
                    if delivery.is_cancelled():
                        if inspect.iscoroutine(outcome):
                            outcome.close()
                        continue
                    await delivery.run(lambda: outcome)
            except RunCancelled:
                continue
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                logger.exception("Run observer cancelled itself")
            except Exception:
                logger.exception("Run observer failed")

    def _set_running(self) -> None:
        assert self._state is not None
        if self._state.status == RunStatus.CREATED:
            self._state = replace(self._state, status=RunStatus.RUNNING, started_at=datetime.now(UTC))
