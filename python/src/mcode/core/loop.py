"""参考 My-Pi-Agent 实现的通用 ReAct 循环。"""

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from copy import deepcopy
from typing import Protocol

from my_agent_llm import LLM
from my_agent_llm.events import (
    ProviderError,
    StreamDoneEvent,
    StreamErrorEvent,
    StreamEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
)
from my_agent_llm.models import Message, MessageContent, ToolCall, TurnOutcome
from my_agent_llm.stream import closing_stream

from .callbacks import ContextPreparation, MessageCommit, RequestInfo
from .cancellation import RUN_DEADLINE, CancellationToken, RunCancelled
from .events import (
    AgentEnd,
    AgentStart,
    AutoRetryEnd,
    AutoRetryStart,
    Event,
    MessageEnd,
    MessageStart,
    MessageUpdate,
    ToolCallUpdate,
)
from .hooks import AgentStartHook, BeforeModelCallHook, HookRegistry, UserInputHook
from .message_queue import MessageQueue
from .retry import AutoRetryPolicy
from .tools.catalog import ToolCallResult
from .tools.dispatcher import ToolDispatcher

logger = logging.getLogger(__name__)


class ModelProvider(Protocol):
    def astream_events(
        self,
        messages: list[Message],
        *,
        tools: list[dict] | None = None,
        signal: CancellationToken | None = None,
    ) -> AsyncIterator[StreamEvent]: ...


async def _request_model(
    provider: ModelProvider,
    tools: list[dict],
    token: CancellationToken,
    policy: AutoRetryPolicy,
    next_attempt: Callable[[], int],
    emit: Callable[[Event], None],
    publish_delta: Callable[[MessageUpdate], Awaitable[None]],
    used_ids: set[str],
    prepare: Callable[[], Awaitable[list[Message]]],
    commit: Callable[[Message], Awaitable[None]],
    max_output_tokens: int | None,
) -> tuple[Message, list[ToolCall]]:
    def record_usage(usage: object) -> None:
        nonlocal usage_pairs
        if isinstance(usage, dict):
            reported = tuple(
                (key, value) for key, value in usage.items() if isinstance(key, str) and type(value) is int
            )
            if reported:
                usage_pairs = reported

    async def consume(attempt_id: int, view: list[Message]) -> tuple[Message, list[ToolCall]]:
        nonlocal usage_final, attempt_started, retries_dispatched
        options = {}
        if max_output_tokens is not None:
            options["max_tokens"] = max_output_tokens
        if isinstance(provider, LLM):
            options["on_usage"] = record_usage
        attempt_started = True
        retries_dispatched += int(retry > 0)
        emit(MessageStart(attempt_id))
        async with closing_stream(provider.astream_events(view, tools=tools, signal=token, **options)) as stream:
            async for event in stream:
                match event:
                    case TextDeltaEvent(delta=delta):
                        await publish_delta(MessageUpdate(attempt_id, delta=delta))
                    case ThinkingDeltaEvent(delta=delta):
                        await publish_delta(MessageUpdate(attempt_id, reasoning_delta=delta))
                    case StreamErrorEvent() as failure:
                        record_usage((failure.error.metadata or {}).get("usage"))
                        usage_final = failure.usage_final
                        if failure.stop_reason == "cancelled":
                            token.cancel("external")
                            raise RunCancelled(token.reason)
                        raise failure.failure
                    case StreamDoneEvent(message=message, usage=usage):
                        usage_final = True
                        metadata = message.metadata or {}
                        reported_usage = usage if usage is not None else metadata.get("usage")
                        record_usage(reported_usage)
                        reason = metadata.get("stop_reason")
                        if reason in (TurnOutcome.ABORTED, "cancelled"):
                            token.cancel("external")
                            raise RunCancelled(token.reason)
                        if reason in (TurnOutcome.PROVIDER_ERROR, "error"):
                            raise ProviderError(message.text_content)
                        calls = [ToolCall.model_validate(call) for call in metadata.get("tool_calls") or ()]
                        ids = {call.id for call in calls}
                        if len(ids) != len(calls) or "" in ids or used_ids.intersection(ids):
                            raise ProviderError("Provider returned missing or duplicate tool call IDs", permanent=True)
                        if message.role != "assistant":
                            raise ProviderError("Provider did not return an assistant message", permanent=True)
                        if usage is not None and usage != metadata.get("usage"):
                            message = message.model_copy(update={"metadata": {**metadata, "usage": usage}})
                        return message, calls
        raise ProviderError("Model stream ended without a terminal event", transient=True)

    retry = 0
    retries_dispatched = 0
    retry_started = False
    success = False
    final_error = None
    clock = asyncio.get_running_loop().time
    deadline = None
    try:
        while not token.is_cancelled():
            preparation_budget = asyncio.timeout_at(deadline)
            try:
                async with preparation_budget:
                    view = await token.run(prepare)
            except TimeoutError as error:
                if not preparation_budget.expired():
                    raise
                raise ProviderError(
                    "Model retry budget exhausted",
                    permanent=True,
                    error_type="RetryBudget",
                ) from error
            if deadline is None:
                deadline = clock() + policy.budget_s
            if clock() >= deadline:
                raise ProviderError("Model retry budget exhausted", permanent=True, error_type="RetryBudget")
            attempt_id = next_attempt()
            attempt_started = False
            usage_pairs = ()
            usage_final = False
            try:
                budget = asyncio.timeout_at(deadline)
                async with budget:
                    message, calls = await token.run(lambda: consume(attempt_id, view))
                metadata = message.metadata or {}
                committed = MessageEnd(
                    attempt_id,
                    "committed",
                    str(metadata.get("stop_reason") or "completed"),
                    message.text_content,
                    str(metadata.get("reasoning_content") or ""),
                    usage_pairs,
                )
            except RunCancelled:
                if attempt_started:
                    emit(
                        MessageEnd(
                            attempt_id,
                            "discarded",
                            RUN_DEADLINE if token.reason == RUN_DEADLINE else "cancelled",
                            usage=usage_pairs,
                            usage_partial=bool(usage_pairs) and not usage_final,
                        )
                    )
                raise
            except asyncio.CancelledError:
                if attempt_started:
                    emit(
                        MessageEnd(
                            attempt_id,
                            "discarded",
                            "cancelled",
                            usage=usage_pairs,
                            usage_partial=bool(usage_pairs) and not usage_final,
                        )
                    )
                if asyncio.current_task().cancelling():
                    raise
                token.cancel("external")
                raise RunCancelled(token.reason) from None
            except Exception as cause:
                if token.is_cancelled():
                    if attempt_started:
                        emit(
                            MessageEnd(
                                attempt_id,
                                "discarded",
                                RUN_DEADLINE if token.reason == RUN_DEADLINE else "cancelled",
                                usage=usage_pairs,
                                usage_partial=bool(usage_pairs) and not usage_final,
                            )
                        )
                    raise RunCancelled(token.reason) from cause
                error = (
                    ProviderError("Model retry budget exhausted", permanent=True, error_type="RetryBudget")
                    if budget.expired()
                    else ProviderError.from_exception(cause)
                )
                delay = policy.delay_ms(retry + 1, error)
                if delay is not None and clock() + delay / 1000 >= deadline:
                    delay = None
                final_error = str(error)
                if attempt_started:
                    emit(
                        MessageEnd(
                            attempt_id,
                            "discarded",
                            "error",
                            usage=usage_pairs,
                            failure=error.diagnostic(retryable=policy.is_retryable(error)),
                            retry_delay_ms=delay,
                            usage_partial=bool(usage_pairs) and not usage_final,
                        )
                    )
                if delay is None:
                    raise error
                retry += 1
                if not retry_started:
                    retry_started = True
                    emit(AutoRetryStart(retry, policy.max_retries, delay, final_error))
                try:
                    async with asyncio.timeout_at(deadline):
                        await policy.wait(delay, token)
                except TimeoutError as cause:
                    if token.is_cancelled():
                        raise RunCancelled(token.reason) from cause
                    raise ProviderError(
                        "Model retry budget exhausted",
                        permanent=True,
                        error_type="RetryBudget",
                    ) from cause
            else:
                try:
                    await commit(message)
                except Exception as cause:
                    error = ProviderError.from_exception(cause)
                    emit(
                        MessageEnd(
                            attempt_id,
                            "discarded",
                            "error",
                            usage=usage_pairs,
                            failure=error.diagnostic(retryable=False, stage="message_commit"),
                        )
                    )
                    raise
                emit(committed)
                success = True
                return message, calls
        raise RunCancelled(token.reason)
    except RunCancelled:
        final_error = token.reason or "cancelled"
        raise
    except Exception as error:
        final_error = str(error)
        raise
    finally:
        if retry_started:
            emit(AutoRetryEnd(success, retries_dispatched, None if success else final_error))


async def run_agent_loop(
    provider: ModelProvider,
    dispatcher: ToolDispatcher,
    hooks: HookRegistry,
    queue: MessageQueue,
    token: CancellationToken,
    policy: AutoRetryPolicy,
    messages: list[Message],
    user_input: MessageContent,
    system_prompt: str = "",
    *,
    on_message_committed: MessageCommit | None = None,
    prepare_context: ContextPreparation | None = None,
    defer_followups: bool = False,
    additional_inputs: Sequence[MessageContent] = (),
    max_output_tokens: int | None = None,
    on_execution_finished: Callable[[AgentEnd], Awaitable[AgentEnd]] | None = None,
) -> AsyncGenerator[Event]:
    """输出单一事件流，并将已提交的消息写入本次运行历史。"""
    # 积压达到阈值后，模型增量等待，工具进度可丢弃，关键事件继续按序交付。
    backpressure_threshold = 128
    pending: asyncio.Queue[Event | None] = asyncio.Queue()
    space = asyncio.Event()
    space.set()

    def emit(event: Event) -> None:
        if (
            isinstance(event, ToolCallUpdate)
            and event.phase == "progress"
            and pending.qsize() >= backpressure_threshold
        ):
            return
        pending.put_nowait(event)
        if pending.qsize() >= backpressure_threshold:
            space.clear()

    async def publish_delta(event: MessageUpdate) -> None:
        await space.wait()
        emit(event)

    async def run() -> None:
        iteration = 0
        attempt_id = 0
        final_text = ""
        stop_reason = "completed"
        fatal = None
        blocked_at_start = False
        error_code = None
        sequence = 0

        async def commit(message: Message) -> None:
            nonlocal sequence
            if on_message_committed is not None:
                await on_message_committed(message.model_copy(deep=True), sequence=sequence)
            messages.append(message)
            sequence += 1

        async def commit_tool_result(result: ToolCallResult) -> None:
            await commit(result.to_message())

        def next_attempt() -> int:
            nonlocal attempt_id
            attempt_id += 1
            return attempt_id

        async def accept(content: MessageContent) -> tuple[Message | None, str | None]:
            hook = await token.run(lambda: hooks.emit(UserInputHook(deepcopy(content))))
            if hook is not None:
                if hook.block:
                    return None, hook.reason or "Input blocked by hook"
                if hook.updated_input is not None:
                    content = hook.updated_input
            return Message(role="user", content=content), None

        async def accept_all(contents: list[MessageContent]) -> list[Message]:
            accepted = []
            for content in contents:
                message, _ = await accept(content)
                if message is not None:
                    accepted.append(message)
            return accepted

        try:
            initial, blocked_reason = await accept(user_input)
            additional = await accept_all(list(additional_inputs))
            current = ([initial] if initial is not None else []) + additional
            if not current:
                stop_reason, fatal, blocked_at_start = "blocked", blocked_reason, True
                return
            start = await token.run(lambda: hooks.emit(AgentStartHook(system_prompt)))
            if start is not None and start.block:
                stop_reason, fatal, blocked_at_start = "blocked", start.reason or "Run blocked by hook", True
                return
            effective_system = (
                start.updated_system_prompt if start and start.updated_system_prompt is not None else system_prompt
            )
            emit(AgentStart(effective_system, current[0].text_content))
            used_ids: set[str] = set()
            schemas = dispatcher.registry.get_schemas()
            while current:  # 外层循环在收到 Follow-up 后执行下一项任务。
                need_model = True
                while need_model or current:  # 工具结果和 Steering 推动当前任务继续执行。
                    if token.is_cancelled():
                        raise RunCancelled(token.reason)
                    for entry in current:
                        await commit(entry)
                    current = []
                    iteration += 1
                    view = list(messages)
                    if effective_system or (start and start.updated_system_prompt is not None):
                        view = [message for message in view if message.role != "system"]
                    if effective_system:
                        view.insert(0, Message(role="system", content=effective_system))
                    # Hook 只能编辑本轮的模型请求视图，已提交的历史受副本保护。
                    hook = None
                    history_overridden = False
                    if hooks.has_handlers(BeforeModelCallHook):
                        hook = await token.run(
                            lambda: hooks.emit(
                                BeforeModelCallHook(
                                    [message.model_copy(deep=True) for message in view],
                                    iteration,
                                )
                            )
                        )
                    if hook is not None:
                        if hook.block:
                            stop_reason, fatal = "blocked", hook.reason or "Model call blocked by hook"
                            return
                        if hook.updated_messages is not None:
                            history_overridden = [
                                message for message in view if message.role not in ("system", "developer")
                            ] != [
                                message
                                for message in hook.updated_messages
                                if message.role not in ("system", "developer")
                            ]
                            view = hook.updated_messages

                    async def prepare() -> list[Message]:
                        if prepare_context is None:
                            return view
                        prepared = await prepare_context(view, RequestInfo(schemas, iteration, history_overridden))
                        for event in prepared.events:
                            emit(event)
                        return prepared.messages

                    message, calls = await _request_model(
                        provider,
                        schemas,
                        token,
                        policy,
                        next_attempt,
                        emit,
                        publish_delta,
                        used_ids,
                        prepare,
                        commit,
                        max_output_tokens,
                    )
                    used_ids.update(call.id for call in calls)
                    final_text = message.text_content
                    stop_reason = str((message.metadata or {}).get("stop_reason") or "completed")
                    results = (
                        await dispatcher.dispatch(
                            calls,
                            token,
                            emit,
                            incomplete=stop_reason in (TurnOutcome.LENGTH, TurnOutcome.CONTENT_FILTER),
                            on_result=commit_tool_result,
                        )
                        if calls
                        else []
                    )
                    if token.is_cancelled():
                        raise RunCancelled(token.reason)
                    if any(result.terminate for result in results):
                        stop_reason = "tool_terminated"
                        break
                    current = await accept_all(queue.get_steering_messages())
                    need_model = bool(calls)
                while not current:
                    if token.is_cancelled():
                        raise RunCancelled(token.reason)
                    queued = queue.get_steering_messages()
                    if not queued and not defer_followups:
                        queued = queue.get_followup_messages()
                    if not queued:
                        # 两类消息均为空，直接进入 finally 封口，中间不让出事件循环。
                        break
                    current = await accept_all(queued)
        except RunCancelled:
            stop_reason = "cancelled"
        except asyncio.CancelledError:
            token.cancel("external")
            stop_reason = "cancelled"
            if asyncio.current_task().cancelling():
                raise
        except Exception as error:
            logger.debug("Core execution failed", exc_info=error)
            error_code = type(error).__name__
            if isinstance(error, ProviderError) and error.error_type in {"RequestDeadline", "RetryBudget"}:
                error_code = error.error_type
            stop_reason, fatal = "error", str(error) or error_code
        finally:
            if token.is_cancelled() and error_code is None:
                stop_reason, fatal, blocked_at_start = "cancelled", None, False
                if token.reason == RUN_DEADLINE:
                    stop_reason, fatal, error_code = RUN_DEADLINE, "Run deadline exceeded", "RunDeadlineExceeded"
            queue.close()
            if not defer_followups or stop_reason in ("error", "cancelled", "blocked", RUN_DEADLINE):
                queue.clear()
            ending = AgentEnd(stop_reason, iteration, final_text, fatal, blocked_at_start, error_code)
            try:
                if on_execution_finished is not None:
                    ending = await on_execution_finished(ending)
                emit(ending)
            finally:
                pending.put_nowait(None)

    dispatcher.registry.begin_run()
    producer = asyncio.create_task(run())
    try:
        while (event := await pending.get()) is not None:
            if pending.qsize() < backpressure_threshold:
                space.set()
            yield event
    finally:
        if not producer.done():
            token.cancel("external")
        try:
            await producer
        finally:
            dispatcher.registry.end_run()
