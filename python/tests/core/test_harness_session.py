import asyncio
import json

import pytest
from pydantic import BaseModel

from mcode.core.events import AgentEnd
from mcode.core.tools.catalog import ToolRegistry, ToolSpec
from mcode.core.tools.dispatcher import PermissionDecision
from mcode.harness.run import Harness, RunStatus
from mcode.session import SessionStore
from mcode.session.errors import SessionPersistenceError
from my_agent_llm import Response, StreamDoneEvent, ToolCall


class Allow:
    async def authorize(self, tool, args, context, *, on_waiting):
        return PermissionDecision("allow")


class Args(BaseModel):
    pass


class Provider:
    def __init__(self, *replies, check=None):
        self.replies = iter(replies)
        self.requests = []
        self.check = check

    async def astream_events(self, messages, *, tools=None, signal=None):
        self.requests.append(messages)
        if self.check:
            await self.check(messages)
        response = next(self.replies)
        yield StreamDoneEvent(response.to_message())


def response(text, with_tool=False):
    calls = [ToolCall(id="call-a", name="echo", args={})] if with_tool else []
    return Response(content=text, model="test", tool_calls=calls)


@pytest.mark.parametrize("broken_role", [None, "user", "assistant", "tool"])
def test_durable_message_order_and_failed_commit(tmp_path, monkeypatch, broken_role):
    async def exercise():
        async with await SessionStore(tmp_path).create() as session:
            executed = []

            async def check(messages):
                committed = (await session.get_history()).messages
                assert [entry.message["role"] for entry in committed] == [message.role for message in messages]

            async def echo(args, context):
                from mcode.core.tools.catalog import ToolResult

                committed = (await session.get_history()).messages
                assert committed[-1].message["metadata"]["tool_calls"][0]["id"] == "call-a"
                executed.append(context.tool_call_id)
                return ToolResult("tool result")

            append = session.append_message

            async def inject(message, **kwargs):
                if message["role"] == broken_role:
                    raise SessionPersistenceError("injected")
                return await append(message, **kwargs)

            monkeypatch.setattr(session, "append_message", inject)
            tools = ToolRegistry()
            tools.register(ToolSpec("echo", "Echo", Args, echo))
            provider = Provider(response("", True), response("done"), check=check)
            harness = Harness(provider, permission_gate=Allow(), tools=tools)

            def observer(event):
                if isinstance(event, AgentEnd):
                    raise RuntimeError("broken observer")

            result = await harness.run(session=session, prompt="go", on_event=observer)
            if broken_role is None:
                assert result.state.status == RunStatus.COMPLETED
                assert result.final_text == "done"
                assert len(provider.requests) == 2
            else:
                assert result.state.status == RunStatus.FAILED
                assert result.state.error_code == "MessageCommitError"
                assert len(provider.requests) == int(broken_role != "user")
            assert executed == (["call-a"] if broken_role in (None, "tool") else [])
            records = [json.loads(line) for line in (tmp_path / f"{session.session_id}.jsonl").read_text().splitlines()]
            assert records[-1]["record_type"] == "RunFinished"
            assert records[-1]["status"] == result.state.status

    asyncio.run(exercise())


def test_followup_starts_a_new_durable_run(tmp_path):
    async def exercise():
        async with await SessionStore(tmp_path).create() as session:
            async def enqueue(messages):
                if len(messages) == 1:
                    assert harness.steer("adjust")
                    assert harness.followup("follow")

            provider = Provider(response("initial"), response("adjusted"), response("followed"), check=enqueue)
            harness = Harness(provider, permission_gate=Allow())
            result = await harness.run(session=session, prompt="begin")
            history = (await session.get_history()).messages
            assert [entry.message["content"] for entry in history] == [
                "begin", "initial", "adjust", "adjusted", "follow", "followed",
            ]
            assert [entry.run_id for entry in history] == [history[0].run_id] * 4 + [result.state.run_id] * 2
            assert history[0].run_id != result.state.run_id

    asyncio.run(exercise())


def test_early_stream_close_joins_and_records_cancel(tmp_path):
    async def exercise():
        entered = asyncio.Event()
        closed = asyncio.Event()

        class BlockingProvider:
            async def astream_events(self, messages, *, tools=None, signal=None):
                try:
                    entered.set()
                    await asyncio.Event().wait()
                    yield StreamDoneEvent(response("unused").to_message())
                finally:
                    closed.set()

        async with await SessionStore(tmp_path).create() as session:
            harness = Harness(BlockingProvider(), permission_gate=Allow())
            stream = harness.stream(session=session, prompt="go")
            async with asyncio.timeout(2):
                await anext(stream)
                await entered.wait()
                await stream.aclose()
            assert closed.is_set()
            assert harness.state.status == RunStatus.CANCELLED
            assert not harness.abort()
            assert [entry.message["content"] for entry in (await session.get_history()).messages] == ["go"]

    asyncio.run(exercise())
