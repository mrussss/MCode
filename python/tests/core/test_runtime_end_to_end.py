import asyncio
import json
import os
import subprocess
import sys

import httpx
import openai

from mcode.context import ContextManager
from mcode.context.compaction import SUMMARY_FIELDS
from mcode.core.events import ContextCompacted, MessageEnd
from mcode.core.hooks import BeforeModelCallHook, HookRegistry, HookResult
from mcode.harness.run import Harness, RunStatus
from mcode.session import SessionStore
from my_agent_llm import LLM, Config, Message

from .test_harness_session import Allow, Provider, response
from .test_provider_integration import sse


def test_process_exits_in_real_tool_and_recovers_without_replay(tmp_path):
    async def seed():
        async with await SessionStore(tmp_path).create() as session:
            return session.session_id

    session_id = asyncio.run(seed())
    worker = r"""
import asyncio
import os
import sys

from pydantic import BaseModel
from mcode.core.tools.catalog import ToolRegistry, ToolSpec
from mcode.core.tools.dispatcher import PermissionDecision
from mcode.harness.run import Harness
from mcode.session import SessionStore
from my_agent_llm import Response, StreamDoneEvent, ToolCall

class Allow:
    async def authorize(self, tool, args, context, *, on_waiting):
        return PermissionDecision("allow")

class Args(BaseModel):
    pass

class Provider:
    async def astream_events(self, messages, *, tools=None, signal=None):
        calls = [ToolCall(id=key, name="sample", args={}) for key in ("completed", "side-effect")]
        yield StreamDoneEvent(Response(content="", model="test", tool_calls=calls).to_message())

async def main():
    async with await SessionStore(sys.argv[1]).open(sys.argv[2]) as session:
        async def sample(args, context):
            from mcode.core.tools.catalog import ToolResult
            last = (await session.get_history()).messages[-1]
            if context.tool_call_id == "completed":
                assert last.message["metadata"]["tool_calls"][1]["id"] == "side-effect"
                return ToolResult("real result")
            async with asyncio.timeout(4):
                while last.message["role"] != "tool":
                    await asyncio.sleep(0.001)
                    last = (await session.get_history()).messages[-1]
            assert last.message["metadata"]["tool_call_id"] == "completed"
            os._exit(73)
        tools = ToolRegistry()
        tools.register(ToolSpec("sample", "Sample", Args, sample, parallel_safe=True))
        await Harness(Provider(), permission_gate=Allow(), tools=tools).run(session=session, prompt="start")

asyncio.run(main())
"""
    process = subprocess.run(
        [sys.executable, "-c", worker, str(tmp_path), session_id], capture_output=True, text=True,
        env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}, timeout=15,
    )
    assert process.returncode == 73, (process.stdout, process.stderr)

    async def resume():
        async with await SessionStore(tmp_path).open(session_id) as session:
            snapshot = await session.get_history()
            assert snapshot.interrupted_runs[0].last_entry_id == snapshot.messages[-1].entry_id
            assert [entry.message["role"] for entry in snapshot.messages] == ["user", "assistant", "tool"]
            provider = Provider(response("resumed"))
            result = await Harness(provider, permission_gate=Allow()).run(session=session, prompt="continue")
            assert result.state.status == RunStatus.COMPLETED
            messages = provider.requests[0]
            assert [message.role for message in messages] == ["user", "assistant", "tool", "tool", "user"]
            assert messages[2].metadata["tool_call_id"] == "completed"
            assert messages[2].content == "real result"
            assert messages[3].metadata["tool_call_id"] == "side-effect"
            assert "UNKNOWN" in messages[3].content
            assert len((await session.get_history()).messages) == 5
            log = tmp_path / f"{session_id}.jsonl"
            assert "UNKNOWN" not in log.read_text()

        async with await SessionStore(tmp_path).open(session_id) as again:
            snapshot = await again.get_history()
            assert len(snapshot.interrupted_runs) == 1

    asyncio.run(resume())


def test_summary_reopens_and_branches_keep_separate_records(tmp_path):
    async def exercise():
        summaries = iter(("first branch", "second branch"))
        events = []

        async def summarize(messages, max_output_tokens):
            return json.dumps({key: next_label for key in SUMMARY_FIELDS})

        context = ContextManager(summarizer=summarize)
        store = SessionStore(tmp_path)
        async with await store.create() as session:
            await session.append_message({"role": "user", "content": "a " * 190}, commit_id="a")
            anchor = await session.append_message({"role": "assistant", "content": "b " * 120}, commit_id="b")
            main = (await session.get_history()).branch
            alternate = await session.fork(anchor.entry_id)
            for branch in (main, alternate):
                next_label = next(summaries)
                await session.switch_branch(branch.branch_id)
                provider = Provider(response("done"))
                runtime = Harness(
                    provider, permission_gate=Allow(), context=context, context_window=1000, max_output_tokens=90,
                )
                result = await runtime.run(session=session, prompt="next", on_event=events.append)
                assert result.state.status == RunStatus.COMPLETED
                assert next_label in provider.requests[0][0].content
        compacted = [event for event in events if isinstance(event, ContextCompacted)]
        assert len(compacted) == 2 and compacted[0].entry_id != compacted[1].entry_id

        async with await store.open(session.session_id) as reopened:
            for branch, label in ((main, "first branch"), (alternate, "second branch")):
                await reopened.switch_branch(branch.branch_id)
                provider = Provider(response("continued"))
                hooks = HookRegistry()
                hooks.register(BeforeModelCallHook, lambda hook: HookResult(
                    updated_messages=[Message(role="system", content="Hook instructions"), *hook.messages],
                ))
                harness = Harness(provider, permission_gate=Allow(), hooks=hooks, context_window=1000, max_output_tokens=90)
                result = await harness.run(session=reopened, prompt="continue")
                assert result.state.status == RunStatus.COMPLETED
                assert provider.requests[0][0].content == "Hook instructions"
                assert label in provider.requests[0][1].content
                assert len((await reopened.get_history()).messages) == 6

    asyncio.run(exercise())


def test_terminal_is_durable_before_blocking_message_observer(tmp_path):
    async def exercise():
        async with await SessionStore(tmp_path).create() as session:
            harness = Harness(Provider(response("done")), permission_gate=Allow())
            waiting = asyncio.Event()
            release = asyncio.Event()

            async def observer(event):
                if isinstance(event, MessageEnd):
                    waiting.set()
                    await release.wait()

            task = asyncio.create_task(harness.run(session=session, prompt="go", on_event=observer))
            async with asyncio.timeout(3):
                try:
                    await waiting.wait()
                    path = tmp_path / f"{session.session_id}.jsonl"
                    terminal = json.loads(path.read_text().splitlines()[-1])
                    assert terminal["record_type"] == "RunFinished"
                    assert terminal["status"] == "completed"
                    assert not harness.abort()
                finally:
                    release.set()
                result = await task
            assert result.state.status == RunStatus.COMPLETED

    asyncio.run(exercise())


def test_default_provider_summarizer_is_budgeted_and_tool_free(tmp_path, monkeypatch):
    requests = []

    def reply(request):
        body = json.loads(request.content)
        requests.append(body)
        if body.get("stream"):
            return sse({"role": "assistant", "content": "continued"}, "stop")
        assert body["tools"] == []
        assert body["messages"][0]["role"] == "system"
        return httpx.Response(200, json={
            "id": "summary", "object": "chat.completion", "created": 1, "model": "test",
            "choices": [{
                "index": 0, "finish_reason": "stop",
                "message": {
                    "role": "assistant",
                    "content": json.dumps({key: "saved fact" for key in SUMMARY_FIELDS}),
                },
            }],
        })

    client = openai.AsyncOpenAI
    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **options: client(
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(reply)), **options,
    ))

    async def exercise():
        async with await SessionStore(tmp_path).create() as session:
            await session.append_message({"role": "user", "content": "a " * 190}, commit_id="a")
            await session.append_message({"role": "assistant", "content": "b " * 120}, commit_id="b")
            provider = LLM(Config(model="test", api_key="test", max_retries=0))
            harness = Harness(provider, permission_gate=Allow(), context_window=1000, max_output_tokens=90)
            result = await harness.run(session=session, prompt="next")
            assert result.final_text == "continued"
            assert [entry.entry_type for entry in (await session.get_history()).entries].count("CompactionEntry") == 1
        assert len(requests) >= 2
        assert all(body["max_tokens"] == 90 for body in requests)
        assert "saved fact" in requests[-1]["messages"][0]["content"]

    asyncio.run(exercise())
