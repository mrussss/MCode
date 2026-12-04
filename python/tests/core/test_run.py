import asyncio
import json
import os
import signal
import sys
from dataclasses import FrozenInstanceError
from textwrap import dedent
from threading import get_ident
from itertools import zip_longest

import pytest
from pydantic import BaseModel

from mcode.core.cancellation import CancellationToken
from mcode.core.events import (
    AgentEnd,
    AgentStart,
    AutoRetryEnd,
    AutoRetryStart,
    MessageEnd,
    MessageStart,
    ToolCallEnd,
    ToolCallStart,
    ToolCallUpdate,
)
from mcode.core.hooks import (
    AgentStartHook, BeforeModelCallHook, HookRegistry, HookResult, ToolCallHook, ToolResultHook, UserInputHook,
)
from mcode.core.message_queue import MessageQueue
from mcode.core.retry import AutoRetryPolicy
from mcode.core.tools.catalog import ToolRegistry, ToolResult, ToolSpec
from mcode.core.tools.dispatcher import PermissionDecision
from mcode.harness.run import Harness, RunStatus
from mcode.session import SessionStore
from my_agent_llm import Message, ProviderError, Response, StreamDoneEvent, TextDeltaEvent, ToolCall, ToolCallDoneEvent


@pytest.fixture
def anyio_backend():
    return "asyncio"


pytestmark = pytest.mark.anyio


class Args(BaseModel):
    value: int


class Gate:
    def __init__(self, decide=None):
        self.checked = []
        self.decide = decide

    async def authorize(self, tool, args, context, *, on_waiting):
        self.checked.append((context.tool_call_id, args.value))
        if self.decide is not None:
            return await self.decide(tool, args, context, on_waiting)
        return PermissionDecision("allow")


class Provider:
    def __init__(self, *turns):
        self.turns = iter(turns)
        self.requests = []

    async def astream_events(self, messages, *, tools=None, signal=None):
        self.requests.append((list(messages), tools))
        turn = next(self.turns)
        if callable(turn):
            async for event in turn():
                yield event
        else:
            for event in turn:
                yield event


def done(text="", *calls, reason=None):
    response = Response(content=text, model="test", tool_calls=list(calls), finish_reason=reason)
    return StreamDoneEvent(response.to_message(), usage={"total_tokens": 3})


def call(identifier, value=1, name="tool"):
    return ToolCall(id=identifier, name=name, args={"value": value})


def setup(provider, handler=None, *, gate=None, events=None, parallel_safe=False, **kwargs):
    registry = ToolRegistry()
    if handler is not None:
        registry.register(ToolSpec("tool", "Test tool", Args, handler, parallel_safe=parallel_safe))
    return Harness(
        provider, permission_gate=gate if gate is not None else Gate(), tools=registry,
        observers=() if events is None else (events.append,), **kwargs,
    )


async def test_stream_retry_discards_text_and_provisional_tools():
    stale = ToolCall(id="interrupted", name="tool", args={"value": 2})
    closed = []

    async def failed(label):
        partial = Message(role="assistant", content=label)
        try:
            yield TextDeltaEvent(label, partial)
            yield ToolCallDoneEvent(0, stale, partial)
            raise ConnectionResetError("connection reset")
        finally:
            closed.append(label)

    def tool(args, context):
        pytest.fail("A provisional call reached a handler")

    events = []
    provider = Provider(
        lambda: failed("first"), lambda: failed("second"),
        [TextDeltaEvent("third", Message(role="assistant", content="third")), done("third")],
    )
    harness = setup(provider, tool, events=events, retry_policy=AutoRetryPolicy(base_delay_ms=0))
    result = await harness.run("initial")
    assert result.state.status == RunStatus.COMPLETED
    assert result.state.created_at <= result.state.started_at <= result.state.finished_at
    assert result.final_text == "third"
    assert [message.text_content for message in result.messages] == ["initial", "third"]
    assert closed == ["first", "second"]
    assert [event.attempt_id for event in events if isinstance(event, MessageStart)] == [1, 2, 3]
    ends = [event for event in events if isinstance(event, MessageEnd)]
    assert [(event.attempt_id, event.status, event.text) for event in ends] == [
        (1, "discarded", ""), (2, "discarded", ""), (3, "committed", "third"),
    ]
    assert ends[-1].usage == (("total_tokens", 3),)
    failures = [event.failure for event in ends if event.failure is not None]
    assert [(failure.error_type, failure.retryable) for failure in failures] == [
        ("ConnectionResetError", True), ("ConnectionResetError", True),
    ]
    assert [event.attempt for event in events if isinstance(event, AutoRetryStart)] == [1]
    assert [event.attempt for event in events if isinstance(event, AutoRetryEnd) and event.success] == [2]
    assert not any(isinstance(event, ToolCallStart) for event in events)
    assert isinstance(events[0], AgentStart) and isinstance(events[-1], AgentEnd)
    with pytest.raises(FrozenInstanceError):
        events[0].user_input = "mutated"
    assert len(provider.requests) == 3
    assert all([message.text_content for message in messages] == ["initial"] for messages, _ in provider.requests)


@pytest.mark.parametrize("fast", ["a", "b"])
async def test_parallel_execution_and_ordered_results_with_isolated_failure(tmp_path, verify, fast):
    both_started = asyncio.Event()
    fast_ended = asyncio.Event()
    ran = []
    events = []

    async def tool(args, context):
        identifier = context.tool_call_id
        ran.append(identifier)
        if len(ran) == 2:
            both_started.set()
        await both_started.wait()
        if identifier != fast:
            await fast_ended.wait()
        if identifier == "a":
            raise ValueError("handler failed")
        context.report_progress("second finished")
        return ToolResult("second")

    def observe(event):
        events.append(event)
        if isinstance(event, ToolCallEnd) and event.tool_call_id == fast:
            fast_ended.set()

    provider = Provider([done("", call("a"), call("b", 2))], [done("finished")])
    harness = setup(provider, tool, parallel_safe=True)
    async with await SessionStore(tmp_path).create() as session:
        async with asyncio.timeout(3):
            result = await harness.run("go", session=session, on_event=observe)
    records = [json.loads(line) for line in (tmp_path / f"{session.session_id}.jsonl").read_text().splitlines()]
    persisted = [row["message"] for row in records if row.get("message", {}).get("role") == "tool"]
    sent = [message for message in provider.requests[1][0] if message.role == "tool"]
    expected = [("a", True), ("b", False)]
    for messages in (persisted, [message.model_dump() for message in sent]):
        actual = [(message["metadata"]["tool_call_id"], message["metadata"]["is_error"]) for message in messages]
        verify("tool_result_mismatch", (want != got for want, got in zip_longest(expected, actual)))
    assert result.state.status == RunStatus.COMPLETED
    assert sorted(ran) == ["a", "b"]
    assert [event.tool_call_id for event in events if isinstance(event, ToolCallEnd)] == [
        fast, "b" if fast == "a" else "a",
    ]
    assert [(event.tool_call_id, event.progress) for event in events
            if isinstance(event, ToolCallUpdate) and event.phase == "progress"] == [("b", "second finished")]
    assert provider.requests[0][1][0]["function"]["parameters"]["properties"]["value"]["type"] == "integer"


async def test_mixed_batch_is_serial_and_async_timeout_joins_cleanup(verify):
    order = []

    async def slow(args, context):
        try:
            order.append("slow")
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            order.append("cleanup")

    def sync(args, context):
        order.append("sync")
        context.report_progress("reported from worker")
        return ToolResult("ok")

    provider = Provider([done("", call("slow"), call("sync", name="sync"))], [done("finished")])
    events = []
    harness = setup(provider, slow, events=events, parallel_safe=True, tool_timeout_s=0.03)
    harness.tools.register(ToolSpec("sync", "Sync tool", Args, sync))
    result = await harness.run("go")
    assert result.state.status == RunStatus.COMPLETED
    assert order == ["slow", "cleanup", "sync"]
    actual = [(message.metadata["tool_call_id"], message.metadata["error_code"])
              for message in provider.requests[1][0] if message.role == "tool"]
    verify("tool_result_mismatch", (want != got for want, got in zip_longest(
        [("slow", "timed_out"), ("sync", None)], actual,
    )))
    assert [(event.tool_call_id, event.status) for event in events if isinstance(event, ToolCallEnd)] == [
        ("slow", "timed_out"), ("sync", "success"),
    ]
    assert any(isinstance(event, ToolCallUpdate) and event.progress == "reported from worker" for event in events)


async def test_gate_checks_revalidated_parameters_and_fails_closed(verify):
    executed = []
    async def authorize(tool, args, context, on_waiting):
        if args.value == 7:
            on_waiting()
            return PermissionDecision("deny", "denied")
        raise RuntimeError("gate is unavailable")

    def forbid_execution(args, context):
        executed.append(context.tool_call_id)
        return ToolResult("unexpected execution")

    def broken_hook(payload):
        raise RuntimeError("ordinary hook failure")

    async def rewrite(payload):
        return HookResult(updated_args={"value": {"denied": 7, "exception": 8}.get(payload.tool_call_id, "bad")})

    registry = HookRegistry()
    registry.register(ToolCallHook, broken_hook)
    registry.register(ToolCallHook, rewrite)
    registry.register(ToolCallHook, broken_hook)
    registry.register(ToolResultHook, lambda payload: HookResult(updated_result="rewritten"))
    gate = Gate(authorize)
    events = []
    invalid = ToolCall(id="malformed", name="tool", error="malformed JSON")
    calls = [call("denied"), call("exception"), call("revalidate"), call("unknown", name="missing"), invalid]
    harness = setup(
        Provider([done("", *calls)], [done("ok")]), forbid_execution,
        events=events, gate=gate, hooks=registry,
    )
    result = await harness.run("go")
    assert result.state.status == RunStatus.COMPLETED
    verify("unauthorized_execution", (item.id in executed for item in calls))
    assert gate.checked == [("denied", 7), ("exception", 8)]
    starts = [event.tool_call_id for event in events if isinstance(event, ToolCallStart)]
    ends = [event for event in events if isinstance(event, ToolCallEnd)]
    assert starts == [event.tool_call_id for event in ends] == [item.id for item in calls]
    assert [event.status for event in ends] == ["rejected", "rejected", "invalid", "invalid", "invalid"]
    assert all(message.content == "rewritten" and message.metadata["is_error"]
               for message in result.messages if message.role == "tool")
    assert [event.phase for event in events if isinstance(event, ToolCallUpdate)] == ["awaiting_permission"]


async def test_approval_wait_is_cancelled_and_joined(verify):
    executed = []
    waiting = asyncio.Event()
    cleaned = asyncio.Event()

    async def authorize(tool, args, context, on_waiting):
        try:
            on_waiting()
            waiting.set()
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)
            cleaned.set()

    def forbidden(args, context):
        executed.append(context.tool_call_id)
        return ToolResult("unexpected execution")

    events = []
    harness = setup(Provider([done("", call("a"))]), forbidden, gate=Gate(authorize), events=events)
    async with asyncio.timeout(2):
        running = asyncio.create_task(harness.run("go"))
        await waiting.wait()
        assert await asyncio.to_thread(harness.abort)
        result = await running
    verify("unauthorized_execution", [bool(executed)])
    assert cleaned.is_set()
    assert result.state.status == RunStatus.CANCELLED
    actual = [m.metadata["tool_call_id"] for m in result.messages if m.role == "tool"]
    verify("tool_result_mismatch", (want != got for want, got in zip_longest(["a"], actual)))
    assert [event.status for event in events if isinstance(event, ToolCallEnd)] == ["cancelled"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group test")
async def test_abort_joins_runtime_process_and_preserves_all_tool_results(verify):
    started = asyncio.Event()
    cleanup_started = asyncio.Event()
    allow_cleanup = asyncio.Event()
    process: asyncio.subprocess.Process | None = None
    descendant_pid = None
    executed = []

    async def tool(args, context):
        nonlocal process, descendant_pid
        executed.append(context.tool_call_id)
        if context.tool_call_id == "completed":
            return ToolResult("first completed")
        script = dedent("""
            import signal, subprocess, sys

            signal.signal(signal.SIGTERM, lambda *_: None)
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
            print(child.pid, flush=True)
            child.wait()
        """)
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", script, start_new_session=True, stdout=asyncio.subprocess.PIPE,
        )
        try:
            descendant_pid = int(await process.stdout.readline())
            started.set()
            await process.wait()
        finally:
            cleanup_started.set()
            await allow_cleanup.wait()
            os.killpg(process.pid, signal.SIGTERM)
            await process.wait()

    events = []
    provider = Provider([done("", call("completed"), call("interrupted"), call("unstarted"))])
    harness = setup(provider, tool, events=events)
    tasks_before = asyncio.all_tasks()
    async with asyncio.timeout(3):
        running = asyncio.create_task(harness.run("go"))
        try:
            await started.wait()
            assert harness.steer("discard steering")
            assert harness.followup("discard follow-up")
            with pytest.raises(RuntimeError, match="active run"):
                await harness.run("overlap")
            assert harness.abort()
            await cleanup_started.wait()
            assert harness.state.status == RunStatus.RUNNING
            assert harness.state.finished_at is None
        finally:
            allow_cleanup.set()
            harness.abort()
            result = await running
    assert asyncio.all_tasks() == tasks_before
    assert result.state.status == RunStatus.CANCELLED
    assert executed == ["completed", "interrupted"]
    assert process.returncode == 0
    def present(send_signal, pid):
        try:
            send_signal(pid, 0)
        except ProcessLookupError:
            return False
        return True

    verify("process_residue", [present(os.killpg, process.pid), present(os.kill, descendant_pid)])
    tool_messages = [message for message in result.messages if message.role == "tool"]
    verify("tool_result_mismatch", (want != got for want, got in zip_longest(
        ["completed", "interrupted", "unstarted"], [message.metadata["tool_call_id"] for message in tool_messages],
    )))
    assert tool_messages[0].content == "first completed"
    assert [event.status for event in events if isinstance(event, ToolCallEnd)] == [
        "success", "cancelled", "cancelled",
    ]
    provider.turns = iter([[done("fresh")]])
    next_run = await harness.run("new")
    assert result.state.run_id != next_run.state.run_id
    assert [message.content for message in next_run.messages] == ["new", "fresh"]
    assert len(provider.requests) == 2


async def test_provider_close_on_abort_and_retry_wait_cancellation():
    started = asyncio.Event()
    closed = asyncio.Event()

    partial_observed = asyncio.Event()

    async def stall():
        try:
            yield TextDeltaEvent("private partial", Message(role="assistant", content="private partial"))
            started.set()
            await asyncio.Event().wait()
            yield done("unreachable")
        finally:
            await asyncio.sleep(0)
            closed.set()

    events = []
    def observe_partial(event):
        if getattr(event, "delta", None) == "private partial":
            partial_observed.set()

    tasks_before = asyncio.all_tasks()
    harness = setup(Provider(stall), events=events)
    async with asyncio.timeout(2):
        running = asyncio.create_task(harness.run("go", on_event=observe_partial))
        await started.wait()
        await partial_observed.wait()
        assert harness.abort()
        result = await running
    assert asyncio.all_tasks() == tasks_before
    assert [message.content for message in result.messages] == ["go"]
    assert closed.is_set() and result.state.status == RunStatus.CANCELLED
    assert [(event.status, event.stop_reason) for event in events if isinstance(event, MessageEnd)] == [
        ("discarded", "cancelled"),
    ]

    async def transient():
        raise ProviderError("unavailable", status_code=503)
        yield  # 保留异步生成器接口。

    retrying = asyncio.Event()
    provider = Provider(transient)
    harness = setup(provider)
    events = []

    def observe(event):
        events.append(event)
        if isinstance(event, AutoRetryStart):
            retrying.set()

    async with asyncio.timeout(2):
        running = asyncio.create_task(harness.run("go", on_event=observe))
        await retrying.wait()
        harness.abort()
        result = await running
    assert result.state.status == RunStatus.CANCELLED
    assert len(provider.requests) == 1
    assert [(event.attempt, event.final_error) for event in events if isinstance(event, AutoRetryEnd)] == [(0, "user")]
    assert asyncio.all_tasks() == tasks_before


async def test_fifo_steering_and_followups_at_loop_boundaries():
    first_request = asyncio.Event()
    reply = asyncio.Event()

    async def first():
        first_request.set()
        await reply.wait()
        yield done("initial answer")

    provider = Provider(first, [done("steering answer")], [done("follow-up one")], [done("follow-up two")])
    harness = setup(provider)
    async with asyncio.timeout(2):
        running = asyncio.create_task(harness.run("initial"))
        await first_request.wait()
        assert harness.followup("follow 1")
        assert harness.steer("steer 1")
        assert harness.followup("follow 2")
        assert harness.steer("steer 2")
        reply.set()
        result = await running
    assert [message.text_content for message in result.messages] == [
        "initial", "initial answer", "steer 1", "steer 2", "steering answer",
        "follow 1", "follow-up one", "follow 2", "follow-up two",
    ]
    assert [[message.content for message in messages if message.role == "user"]
            for messages, _ in provider.requests] == [
        ["initial"], ["initial", "steer 1", "steer 2"],
        ["initial", "steer 1", "steer 2", "follow 1"], ["initial", "steer 1", "steer 2", "follow 1", "follow 2"],
    ]

    queue = MessageQueue(steering_mode="one-at-a-time", followup_mode="all")
    queue.add_steering("a")
    queue.add_followup("f1")
    queue.add_steering("b")
    queue.add_followup("f2")
    assert queue.get_steering_messages() == ["a"]
    assert queue.get_followup_messages() == ["f1", "f2"]
    queue.add_followup("later")
    assert queue.get_steering_messages() == ["b"]
    assert queue.get_followup_messages() == ["later"]


async def test_hooks_preserve_history_and_limit_multimodal_results():
    registry = HookRegistry()
    registry.register(UserInputHook, lambda payload: HookResult(updated_input="rewritten"))
    registry.register(AgentStartHook, lambda payload: HookResult(updated_system_prompt="new system"))

    async def view(payload):
        payload.messages[-1].content = "temporarily edited"
        return HookResult(updated_messages=payload.messages) if payload.iteration == 1 else None

    registry.register(BeforeModelCallHook, view)
    image = {"type": "image", "mime_type": "image/png", "data": "aW1hZ2U="}
    registry.register(ToolResultHook, lambda payload: HookResult(
        updated_result=[{"type": "text", "text": "文" * 100}, image, {"type": "text", "text": "tail"}],
        terminate=True,
    ))

    def broken_observer(event):
        raise RuntimeError("observer failure")

    provider = Provider([done("answer", call("a"))])
    harness = setup(
        provider, lambda args, context: ToolResult("original"), hooks=registry,
        max_tool_text_output_bytes=28,
    )
    result = await harness.run("input", system_prompt="old system", on_event=broken_observer)
    assert result.state.status == RunStatus.COMPLETED and result.state.stop_reason == "tool_terminated"
    assert [message.content for message in provider.requests[0][0]] == ["new system", "temporarily edited"]
    assert result.messages[0].content == "rewritten"
    assert result.messages[-1].content == [{"type": "text", "text": "文文文\n[output truncated]"}, image]
    assert len(result.messages[-1].text_content.encode("utf-8")) <= 28


async def test_start_wide_block_and_fatal_failure_are_terminal():
    registry = HookRegistry()
    registry.register(AgentStartHook, lambda payload: HookResult(block=True, reason="blocked"))
    provider = Provider()
    harness = setup(provider, hooks=registry)
    result = await harness.run("go")
    assert result.state.status == RunStatus.BLOCKED
    assert result.state.started_at is None and result.state.finished_at is not None
    assert result.state.error == "blocked" and not provider.requests

    async def invalid():
        raise ProviderError("authentication required", status_code=401)
        yield  # 保留异步生成器接口。

    provider = Provider(invalid, [done("recovered")])
    harness = setup(provider)
    result = await harness.run("go")
    assert result.state.status == RunStatus.FAILED
    assert len(provider.requests) == 1
    assert result.state.error == "authentication required"
    recovered = await harness.run("try again")
    assert recovered.state.status == RunStatus.COMPLETED
    assert recovered.state.run_id != result.state.run_id and recovered.final_text == "recovered"
    assert len(provider.requests) == 2


async def test_cancellation_keeps_first_reason_and_isolates_callbacks():
    def bad_callback():
        raise RuntimeError("callback failure")

    reasons = []
    token = CancellationToken()
    token.add_callback(bad_callback)
    token.add_callback(lambda: reasons.append(token.reason))
    wait = asyncio.create_task(token.wait())
    token.cancel("timeout")
    token.cancel("user")
    token.add_callback(lambda: reasons.append(token.reason))
    await wait
    assert token.is_cancelled() and reasons == ["timeout", "timeout"]


async def test_permission_approval_waits_before_execution_and_gate_is_mandatory():
    waiting = asyncio.Event()
    approve = asyncio.Event()
    executions = []

    async def decide(tool, args, context, on_waiting):
        on_waiting()
        waiting.set()
        await approve.wait()
        return PermissionDecision("allow")

    def tool(args, context):
        executions.append(args.value)
        return ToolResult("approved")

    events = []
    harness = setup(Provider([done("", call("a", 4))], [done("ok")]), tool, gate=Gate(decide), events=events)
    async with asyncio.timeout(2):
        running = asyncio.create_task(harness.run("go"))
        await waiting.wait()
        assert not executions
        with pytest.raises(RuntimeError, match="active run"):
            harness.tools.unregister("tool")
        approve.set()
        assert (await running).state.status == RunStatus.COMPLETED
    assert executions == [4]
    assert [event.phase for event in events if isinstance(event, ToolCallUpdate)] == ["awaiting_permission", "running"]

    with pytest.raises(TypeError):
        Harness(Provider())
    provider = Provider([done("", call("b", 5))], [done("ok")])
    no_gate = Harness(provider, tools=harness.tools, permission_gate=None)
    result = await no_gate.run("go")
    assert executions == [4]
    assert result.messages[-2].metadata["error_code"] == "rejected"

    async def mutate(tool, args, context, on_waiting):
        args.value = 99
        return PermissionDecision("allow")

    provider = Provider([done("", call("c", 5))], [done("ok")])
    altered = Harness(provider, tools=harness.tools, permission_gate=Gate(mutate))
    result = await altered.run("go")
    assert executions == [4]
    assert result.messages[-2].metadata["error_code"] == "rejected"


async def test_catalog_rejects_duplicates_and_hidden_schemas():
    tools = ToolRegistry()
    visible = ToolSpec("visible", "Visible tool", Args, lambda args, ctx: ToolResult("visible"))
    hidden = ToolSpec("hidden", "Hidden tool", Args, lambda args, ctx: ToolResult("hidden"), hidden=True)
    tools.register(visible)
    tools.register(hidden)
    with pytest.raises(ValueError, match="already registered"):
        tools.register(ToolSpec("visible", "", Args, hidden.handler))
    assert tools.get("visible") is visible
    assert tools.list() == (visible, hidden)
    assert [schema["function"]["name"] for schema in tools.get_schemas()] == ["visible"]


async def test_duplicate_ids_discard_whole_model_attempt():
    events = []
    run = setup(Provider([done("partial", call("same"), call("same", 2))]), events=events)
    result = await run.run("go")
    assert result.state.status == RunStatus.FAILED
    assert [message.role for message in result.messages] == ["user"]
    assert not any(isinstance(event, ToolCallStart) for event in events)
    assert [event.status for event in events if isinstance(event, MessageEnd)] == ["discarded"]
    failures = [event.failure for event in events if isinstance(event, MessageEnd) and event.failure]
    assert len(failures) == 1
    assert failures[0].error_type == "ProviderError" and failures[0].retryable is False


async def test_exhausted_retries_produce_one_closed_lifecycle():
    async def unavailable():
        raise ProviderError("unavailable", status_code=503)
        yield  # 保留异步生成器接口。

    provider = Provider(*([unavailable] * 4))
    events = []
    harness = setup(provider, events=events, retry_policy=AutoRetryPolicy(base_delay_ms=0))
    result = await harness.run("go")
    assert result.state.status == RunStatus.FAILED
    assert len(provider.requests) == 4
    assert [event.attempt_id for event in events if isinstance(event, MessageStart)] == [1, 2, 3, 4]
    assert len([event for event in events if isinstance(event, AutoRetryStart)]) == 1
    retry_ends = [event for event in events if isinstance(event, AutoRetryEnd)]
    assert len(retry_ends) == 1 and retry_ends[0] == AutoRetryEnd(False, 3, "unavailable")
    failures = [event.failure for event in events if isinstance(event, MessageEnd) and event.failure]
    assert len(failures) == 4
    assert all(
        (failure.error_type, failure.status_code, failure.retryable) == ("ProviderError", 503, True)
        for failure in failures
    )


@pytest.mark.parametrize("blocked_iteration", [1, 2])
async def test_model_hook_blocks_an_already_started_run(blocked_iteration):
    hooks = HookRegistry()
    hooks.register(BeforeModelCallHook, lambda payload: (
        HookResult(block=True, reason="model blocked") if payload.iteration == blocked_iteration else None
    ))
    provider = Provider([done("", call("a"))])
    events = []
    harness = setup(provider, lambda args, context: ToolResult("ok"), hooks=hooks, events=events)

    result = await harness.run("go")

    assert result.state.status == RunStatus.BLOCKED
    assert result.state.stop_reason == "blocked"
    assert result.state.error == "model blocked"
    assert result.state.created_at <= result.state.started_at <= result.state.finished_at
    assert len(provider.requests) == blocked_iteration - 1
    assert isinstance(events[0], AgentStart)
    assert isinstance(events[-1], AgentEnd) and not events[-1].blocked_at_start
    if blocked_iteration == 2:
        assert result.messages[-1].metadata["tool_call_id"] == "a"


async def test_core_closes_queue_before_observer_finishes_and_next_run_has_fresh_queue():
    last_message_observed = asyncio.Event()
    release_observer = asyncio.Event()

    async def observe(event):
        if isinstance(event, MessageEnd):
            # AgentEnd 此时尚未交付给 Harness。
            last_message_observed.set()
            await release_observer.wait()

    provider = Provider([done("first")], [done("second")], [done("follow-up answer")])
    harness = setup(provider)
    async with asyncio.timeout(2):
        running = asyncio.create_task(harness.run("first", on_event=observe))
        try:
            await last_message_observed.wait()
            assert harness.state.status == RunStatus.RUNNING
            assert not harness.steer("too late")
            assert not harness.followup("too late")
        finally:
            release_observer.set()
            assert (await running).state.status == RunStatus.COMPLETED

        def feed_followup(event):
            if isinstance(event, AgentStart):
                assert harness.followup("fresh follow-up")

        result = await harness.run("second", on_event=feed_followup)
    assert [message.content for message in result.messages] == [
        "second", "second", "fresh follow-up", "follow-up answer",
    ]


async def test_abort_rejects_completed_core_while_terminal_observer_waits():
    agent_ended = asyncio.Event()
    release_observer = asyncio.Event()

    async def observe(event):
        if isinstance(event, AgentEnd):
            agent_ended.set()
            await release_observer.wait()

    harness = setup(Provider([done("finished")]))
    async with asyncio.timeout(2):
        running = asyncio.create_task(harness.run("go", on_event=observe))
        try:
            await agent_ended.wait()
            assert harness.state.status == RunStatus.RUNNING
            assert not harness.abort()
            assert not await asyncio.to_thread(harness.abort)
        finally:
            release_observer.set()
            result = await running
    assert result.state.status == RunStatus.COMPLETED


async def test_cross_thread_abort_rechecks_queue_before_cancelling(monkeypatch):
    model_started = asyncio.Event()
    release_model = asyncio.Event()
    agent_ended = asyncio.Event()
    release_observer = asyncio.Event()
    token = None

    class WaitingProvider:
        async def astream_events(self, messages, *, tools=None, signal=None):
            nonlocal token
            token = signal
            model_started.set()
            await release_model.wait()
            yield done("finished")

    async def observe(event):
        if isinstance(event, AgentEnd):
            agent_ended.set()
            await release_observer.wait()

    loop = asyncio.get_running_loop()
    submit = loop.call_soon_threadsafe
    abort_thread = None
    deferred = []

    def hold_abort_callback(callback, *args, context=None):
        if get_ident() == abort_thread:
            deferred.append((callback, args))
            return None
        return submit(callback, *args, context=context)

    def abort_from_worker():
        nonlocal abort_thread
        abort_thread = get_ident()
        try:
            return harness.abort()
        finally:
            abort_thread = None

    monkeypatch.setattr(loop, "call_soon_threadsafe", hold_abort_callback)
    harness = setup(WaitingProvider())
    async with asyncio.timeout(2):
        running = asyncio.create_task(harness.run("go", on_event=observe))
        try:
            await model_started.wait()
            assert await asyncio.to_thread(abort_from_worker)
            assert len(deferred) == 1
            release_model.set()
            await agent_ended.wait()
            callback, args = deferred.pop()
            callback(*args)
            assert not token.is_cancelled()
        finally:
            release_model.set()
            release_observer.set()
            result = await running
    assert result.state.status == RunStatus.COMPLETED


async def test_steering_arriving_during_the_last_rejected_followup_is_processed():
    first_request = asyncio.Event()
    release_model = asyncio.Event()
    checking_followup = asyncio.Event()
    reject_followup = asyncio.Event()
    hooks = HookRegistry()

    async def first():
        first_request.set()
        await release_model.wait()
        yield done("first answer")

    async def input_hook(payload):
        if payload.input_content == "blocked follow-up":
            checking_followup.set()
            await reject_followup.wait()
            return HookResult(block=True)
        return None

    hooks.register(UserInputHook, input_hook)
    provider = Provider(first, [done("steering answer")])
    harness = setup(provider, hooks=hooks)
    async with asyncio.timeout(2):
        running = asyncio.create_task(harness.run("initial"))
        try:
            await first_request.wait()
            assert harness.followup("blocked follow-up")
            release_model.set()
            await checking_followup.wait()
            assert harness.steer("late steering")
        finally:
            release_model.set()
            reject_followup.set()
            result = await running
    assert [message.content for message in result.messages] == [
        "initial", "first answer", "late steering", "steering answer",
    ]


@pytest.mark.parametrize("stop_reason", ["blocked", "error", "cancelled"])
async def test_forced_end_seals_message_queue_before_terminal_event(stop_reason):
    hooks = HookRegistry()
    if stop_reason == "blocked":
        hooks.register(AgentStartHook, lambda payload: HookResult(block=True))

    async def finish():
        if stop_reason == "cancelled":
            harness.abort()
            await asyncio.sleep(0)
        raise ProviderError("terminal error", permanent=True)
        yield  # 保留异步生成器接口。

    rejected = []

    def observe(event):
        if isinstance(event, AgentEnd):
            rejected.extend((harness.steer("late"), harness.followup("late")))

    harness = setup(Provider(finish), hooks=hooks)
    result = await harness.run("go", on_event=observe)
    assert result.state.stop_reason == stop_reason
    assert rejected == [False, False]
