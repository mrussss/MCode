"""Provider-neutral ReAct loop adapted from My-Pi-Agent."""

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from copy import deepcopy
from typing import Protocol

from my_agent_llm.events import (
    ProviderError, StreamDoneEvent, StreamErrorEvent, StreamEvent, TextDeltaEvent, ThinkingDeltaEvent,
)
from my_agent_llm.models import Message, MessageContent, ToolCall, TurnOutcome
from my_agent_llm.stream import closing_stream

from .cancellation import CancellationToken, RunCancelled
from .events import (
    AgentEnd, AgentStart, AutoRetryEnd, AutoRetryStart, Event, MessageEnd, MessageStart, MessageUpdate,
    ToolCallUpdate,
)
from .hooks import AgentStartHook, BeforeModelCallHook, HookRegistry, UserInputHook
from .message_queue import MessageQueue
from .retry import AutoRetryPolicy
from .tools.dispatcher import ToolDispatcher


class ModelProvider(Protocol):
    def astream_events(
        self, messages: list[Message], *, tools: list[dict] | None = None,
        signal: CancellationToken | None = None,
    ) -> AsyncIterator[StreamEvent]: ...


async def _request_model(
    provider: ModelProvider,
    view: list[Message],
    tools: list[dict],
    token: CancellationToken,
    policy: AutoRetryPolicy,
    next_attempt: Callable[[], int],
    emit: Callable[[Event], None],
    publish_delta: Callable[[MessageUpdate], Awaitable[None]],
    used_ids: set[str],
) -> tuple[Message, list[ToolCall]]:
    async def consume(attempt_id: int) -> tuple[Message, list[ToolCall]]:
        async with closing_stream(provider.astream_events(view, tools=tools, signal=token)) as stream:
            async for event in stream:
                match event:
                    case TextDeltaEvent(delta=delta):
                        await publish_delta(MessageUpdate(attempt_id, delta=delta))
                    case ThinkingDeltaEvent(delta=delta):
                        await publish_delta(MessageUpdate(attempt_id, reasoning_delta=delta))
                    case StreamErrorEvent(stop_reason="cancelled"):
                        token.cancel("external")
                        raise RunCancelled(token.reason)
                    case StreamErrorEvent() as failure:
                        raise failure.failure
                    case StreamDoneEvent(message=message, usage=usage):
                        metadata = message.metadata or {}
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
                        if usage is not None and "usage" not in metadata:
                            message = message.model_copy(update={"metadata": {**metadata, "usage": usage}})
                        return message, calls
        raise ProviderError("Model stream ended without a terminal event", transient=True)

    retry = 0
    retry_started = False
    success = False
    final_error = None
    try:
        while not token.is_cancelled():
            attempt_id = next_attempt()
            emit(MessageStart(attempt_id))
            try:
                message, calls = await token.run(lambda: consume(attempt_id))
                metadata = message.metadata or {}
                usage = metadata.get("usage")
                usage_pairs = tuple(
                    (key, value) for key, value in usage.items()
                    if isinstance(key, str) and type(value) is int
                ) if isinstance(usage, dict) else ()
                committed = MessageEnd(
                    attempt_id, "committed", str(metadata.get("stop_reason") or "completed"),
                    message.text_content, str(metadata.get("reasoning_content") or ""), usage_pairs,
                )
            except RunCancelled:
                emit(MessageEnd(attempt_id, "discarded", "cancelled"))
                raise
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                token.cancel("external")
                emit(MessageEnd(attempt_id, "discarded", "cancelled"))
                raise RunCancelled(token.reason) from None
            except Exception as cause:
                if token.is_cancelled():
                    emit(MessageEnd(attempt_id, "discarded", "cancelled"))
                    raise RunCancelled(token.reason) from cause
                error = ProviderError.from_exception(cause)
                final_error = str(error)
                emit(MessageEnd(attempt_id, "discarded", "error"))
                delay = policy.delay_ms(retry + 1, error)
                if delay is None:
                    raise error
                retry += 1
                if not retry_started:
                    retry_started = True
                    emit(AutoRetryStart(retry, policy.max_retries, delay, final_error))
                await policy.wait(delay, token)
            else:
                emit(committed)
                success = True
                return message, calls
        raise RunCancelled(token.reason)
    except RunCancelled:
        final_error = token.reason or "cancelled"
        raise
    finally:
        if retry_started:
            emit(AutoRetryEnd(success, retry, None if success else final_error))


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
) -> AsyncGenerator[Event]:
    """Yield the sole event stream and append committed messages to the run history."""
    # Keep committed events in order. Only optional progress can drop under pressure.
    event_buffer_size = 128
    pending: asyncio.Queue[Event | None] = asyncio.Queue()
    space = asyncio.Event()
    space.set()

    def emit(event: Event) -> None:
        if isinstance(event, ToolCallUpdate) and event.phase == "progress" and pending.qsize() >= event_buffer_size:
            return
        pending.put_nowait(event)
        if pending.qsize() >= event_buffer_size:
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
            if initial is None:
                stop_reason, fatal, blocked_at_start = "blocked", blocked_reason, True
                return
            start = await token.run(lambda: hooks.emit(AgentStartHook(system_prompt)))
            if start is not None and start.block:
                stop_reason, fatal, blocked_at_start = "blocked", start.reason or "Run blocked by hook", True
                return
            effective_system = start.updated_system_prompt if start and start.updated_system_prompt is not None else system_prompt
            emit(AgentStart(effective_system, initial.text_content))
            current = [initial]
            used_ids: set[str] = set()
            schemas = dispatcher.registry.get_schemas()
            while current:  # A follow-up starts a new task.
                need_model = True
                while need_model or current:  # Tool results and steering keep the current task active.
                    if token.is_cancelled():
                        raise RunCancelled(token.reason)
                    messages.extend(current)
                    current = []
                    iteration += 1
                    view = list(messages)
                    if effective_system or (start and start.updated_system_prompt is not None):
                        view = [message for message in view if message.role != "system"]
                    if effective_system:
                        view.insert(0, Message(role="system", content=effective_system))
                    # Hooks edit the request view without gaining access to the committed history.
                    hook = None
                    if hooks.has_handlers(BeforeModelCallHook):
                        hook = await token.run(lambda: hooks.emit(BeforeModelCallHook(
                            [message.model_copy(deep=True) for message in view], iteration,
                        )))
                    if hook is not None:
                        if hook.block:
                            stop_reason, fatal = "blocked", hook.reason or "Model call blocked by hook"
                            return
                        if hook.updated_messages is not None:
                            view = hook.updated_messages
                    message, calls = await _request_model(
                        provider, view, schemas, token, policy, next_attempt, emit, publish_delta, used_ids,
                    )
                    messages.append(message)
                    used_ids.update(call.id for call in calls)
                    final_text = message.text_content
                    stop_reason = str((message.metadata or {}).get("stop_reason") or "completed")
                    results = await dispatcher.dispatch(
                        calls, token, emit,
                        incomplete=stop_reason in (TurnOutcome.LENGTH, TurnOutcome.CONTENT_FILTER),
                    ) if calls else []
                    messages.extend(result.to_message() for result in results)
                    if token.is_cancelled():
                        raise RunCancelled(token.reason)
                    if any(result.terminate for result in results):
                        stop_reason = "tool_terminated"
                        break
                    current = await accept_all(queue.get_steering_messages())
                    need_model = bool(calls)
                if token.is_cancelled():
                    raise RunCancelled(token.reason)
                current = []
                while queued := queue.get_followup_messages():
                    current = await accept_all(queued)
                    if current:
                        break
        except RunCancelled:
            stop_reason = "cancelled"
        except Exception as error:
            stop_reason, fatal = "error", str(error) or type(error).__name__
        finally:
            if token.is_cancelled():
                stop_reason, fatal, blocked_at_start = "cancelled", None, False
            queue.clear()
            emit(AgentEnd(stop_reason, iteration, final_text, fatal, blocked_at_start))
            pending.put_nowait(None)

    dispatcher.registry.begin_run()
    producer = asyncio.create_task(run())
    try:
        while (event := await pending.get()) is not None:
            if pending.qsize() < event_buffer_size:
                space.set()
            yield event
    finally:
        if not producer.done():
            token.cancel("external")
        try:
            await producer
        finally:
            dispatcher.registry.end_run()
