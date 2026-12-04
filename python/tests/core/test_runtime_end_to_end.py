import asyncio
import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import BaseModel

import httpx
import openai

from mcode.context import ContextManager
from mcode.context.compaction import SUMMARY_FIELDS
from mcode.core.events import CompactionRequest, ContextCompacted, ContextWarning, MessageEnd
from mcode.core.hooks import BeforeModelCallHook, HookRegistry, HookResult, ToolCallHook
from mcode.core.tools.catalog import ToolRegistry, ToolResult, ToolSpec
from mcode.harness.run import Harness, RunStatus
from mcode.session import SessionStore
from my_agent_llm import LLM, Config, Message, Response, ToolCall

from .test_harness_session import Allow, Provider, response
from .test_provider_integration import sse


_TORN_RECORD = b'{"record_type":"MessageEntry","message":'
_CRASH_CODES = {"before_execute": 71, "after_effect": 72, "after_result": 73, "tail": 74}


class LedgerArgs(BaseModel):
    operation_id: str


def _append_and_sync(path, data):
    with path.open("ab") as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())


def _ledger_tools(path, *, crash_after_effect=False):
    async def append(args, context):
        entry = {"operation_id": args.operation_id, "call_id": context.tool_call_id}
        _append_and_sync(path, json.dumps(entry).encode() + b"\n")
        if crash_after_effect:
            os._exit(_CRASH_CODES["after_effect"])
        return ToolResult(f"recorded {args.operation_id}")

    tools = ToolRegistry()
    tools.register(ToolSpec("append_ledger", "Append a local operation record", LedgerArgs, append))
    return tools


def _rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()] if path.exists() else []


async def _crash_worker(root, session_id, phase, operation_id):
    hooks = HookRegistry()
    log = root / f"{session_id}.jsonl"
    if phase == "before_execute":
        hooks.register(ToolCallHook, lambda _: os._exit(_CRASH_CODES[phase]))
    elif phase in {"after_result", "tail"}:
        def after_result(hook):
            if hook.iteration == 2:
                if phase == "tail":
                    _append_and_sync(log, _TORN_RECORD)
                os._exit(_CRASH_CODES[phase])

        hooks.register(BeforeModelCallHook, after_result)

    tools = _ledger_tools(root / "ledger.jsonl", crash_after_effect=phase == "after_effect")
    call = ToolCall(id=operation_id, name="append_ledger", args={"operation_id": operation_id})
    provider = Provider(Response(content="", model="offline", tool_calls=[call]))
    async with await SessionStore(root).open(session_id) as session:
        await Harness(provider, permission_gate=Allow(), tools=tools, hooks=hooks).run(session=session, prompt="execute")


def _crash(root, phase):
    async def seed():
        async with await SessionStore(root).create() as session:
            return session.session_id

    session_id = asyncio.run(seed())
    operation_id = f"op-{uuid4()}"
    worker = "import runpy; runpy.run_module('tests.core.test_runtime_end_to_end', run_name='__main__')"
    process = subprocess.run(
        [sys.executable, "-c", worker, str(root), session_id, phase, operation_id],
        capture_output=True, text=True, env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}, timeout=15,
    )
    assert process.returncode == _CRASH_CODES[phase], (process.returncode, process.stdout, process.stderr)
    return session_id, operation_id


@pytest.mark.parametrize("phase", ["before_execute", "after_effect", "after_result"])
def test_process_exits_in_real_tool_and_recovers_without_replay(tmp_path, phase, verify, record_property):
    session_id, operation_id = _crash(tmp_path, phase)
    log = tmp_path / f"{session_id}.jsonl"
    ledger = tmp_path / "ledger.jsonl"
    before = _rows(log)
    before_ledger = _rows(ledger)
    completed = phase == "after_result"
    started, = [row for row in before if row["record_type"] == "RunStarted"]
    assert not any(row["record_type"] in {"RunFinished", "RunInterrupted"} for row in before)
    messages = [row for row in before if row["record_type"] == "MessageEntry"]
    assert [row["message"]["role"] for row in messages] == ["user", "assistant"] + (["tool"] if completed else [])
    requested, = messages[1]["message"]["metadata"]["tool_calls"]
    assert (requested["id"], requested["args"]["operation_id"]) == (operation_id, operation_id)
    expected_ledger = [] if phase == "before_execute" else [{"operation_id": operation_id, "call_id": operation_id}]
    if phase == "after_effect":
        verify("duplicate_external_effect", [Counter(row["operation_id"] for row in before_ledger)[operation_id] > 1])
    assert before_ledger == expected_ledger
    if completed:
        tool = messages[-1]["message"]
        verify("tool_result_mismatch", [
            (tool["metadata"]["tool_call_id"], tool["content"]) != (operation_id, f"recorded {operation_id}"),
        ])

    async def resume():
        store = SessionStore(tmp_path)
        tools = _ledger_tools(ledger)
        provider = Provider(response("resumed"))
        async with await store.open(session_id) as session:
            assert _rows(ledger) == before_ledger
            result = await Harness(provider, permission_gate=Allow(), tools=tools).run(session=session, prompt="inspect")
            assert result.state.status == RunStatus.COMPLETED and result.final_text == "resumed"
        async with await store.open(session_id) as again:
            assert len((await again.get_history()).interrupted_runs) == 1
        return provider.requests[0]

    sent = asyncio.run(resume())
    after_ledger = _rows(ledger)
    verify("unknown_auto_replay", [len(after_ledger) > len(before_ledger)] if not completed else [])
    if phase == "after_effect":
        # Count one distinct operation at the end of recovery, including any repeated handler calls.
        duplicate = Counter(row["operation_id"] for row in after_ledger)[operation_id] > 1
        verify("duplicate_external_effect", [duplicate])
    assert after_ledger == expected_ledger
    observed = [(m.metadata["tool_call_id"], m.content) for m in sent if m.role == "tool"]
    if completed:
        verify("tool_result_mismatch", [observed != [(operation_id, f"recorded {operation_id}")]])
    else:
        verify("unknown_placeholder_mismatch", [
            len(observed) != 1 or observed[0][0] != operation_id or not observed[0][1].startswith("UNKNOWN:"),
        ])
    after = _rows(log)
    assert after[:len(before)] == before
    interrupted, = [row for row in after if row["record_type"] == "RunInterrupted"]
    assert (interrupted["run_id"], interrupted["last_entry_id"]) == (started["run_id"], messages[-1]["entry_id"])
    terminal, = [row for row in after if row["record_type"] == "RunFinished"]
    assert terminal["status"] == "completed" and terminal["run_id"] != started["run_id"]
    assert [row for row in after if row.get("message", {}).get("role") == "tool"] == (
        [messages[-1]] if completed else []
    )
    record_property("crash_checkpoint", json.dumps({
        "phase": phase, "operation_id": operation_id, "worker_exit": _CRASH_CODES[phase],
        "ledger_before": len(before_ledger), "ledger_after": len(after_ledger),
        "real_results_before": int(completed), "unknown_in_model_view": sum(text.startswith("UNKNOWN:") for _, text in observed),
    }))


def test_restarts_after_torn_tail_and_recovers_once(tmp_path):
    session_id, operation_id = _crash(tmp_path, "tail")
    log = tmp_path / f"{session_id}.jsonl"
    damaged = log.read_bytes()
    assert damaged.endswith(_TORN_RECORD)
    prefix = damaged[:-len(_TORN_RECORD)]
    old_records = [json.loads(line) for line in prefix.splitlines()]
    assert old_records[-1]["message"]["metadata"]["tool_call_id"] == operation_id
    started, = [row for row in old_records if row["record_type"] == "RunStarted"]

    async def reopen_twice():
        store = SessionStore(tmp_path)
        async with await store.open(session_id) as recovered:
            snapshot = await recovered.get_history()
            assert [entry.message["role"] for entry in snapshot.messages] == ["user", "assistant", "tool"]
        recovered_bytes = log.read_bytes()
        assert recovered_bytes.startswith(prefix)
        recovery, interrupted = _rows(log)[len(old_records):]
        assert recovery["record_type"] == "TailRecovered" and recovery["offset"] == len(prefix)
        assert (tmp_path / recovery["quarantine"]).read_bytes() == _TORN_RECORD
        assert interrupted["record_type"] == "RunInterrupted" and interrupted["run_id"] == started["run_id"]
        async with await store.open(session_id) as again:
            assert await again.get_history() == snapshot
        assert log.read_bytes() == recovered_bytes
        assert len(list(tmp_path.glob("*.corrupt"))) == 1

    asyncio.run(reopen_twice())


def test_summary_reopens_and_branches_keep_separate_records(tmp_path):
    async def exercise():
        summaries = iter(("first branch", "second branch"))
        events = []

        async def summarize(messages):
            return json.dumps({key: next_label for key in SUMMARY_FIELDS})

        context = ContextManager(summarizer=summarize)
        store = SessionStore(tmp_path)
        async with await store.create() as session:
            await session.append_message({"role": "user", "content": "a " * 800}, commit_id="a")
            anchor = await session.append_message({"role": "assistant", "content": "b " * 350}, commit_id="b")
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


def test_deepseek_summarizer_uses_default_output_budget_and_rejects_truncation(tmp_path, monkeypatch):
    requests = []
    calibrations = []
    summary_reason = "stop"
    events = []
    context = ContextManager()
    calibrate = context.estimator.calibrate

    def record_calibration(request, usage, chars):
        calibrations.append((request.provider, request.model, usage["prompt_tokens"], chars))
        calibrate(request, usage, chars)

    monkeypatch.setattr(context.estimator, "calibrate", record_calibration)

    async def reply(request):
        body = json.loads(request.content)
        requests.append(body)
        if body.get("stream"):
            response = sse({"role": "assistant", "content": "continued"}, "stop")
            usage = {"id": "main", "object": "chat.completion.chunk", "created": 1, "model": "test",
                     "choices": [], "usage": {"prompt_tokens": 80, "completion_tokens": 1, "total_tokens": 81}}
            return httpx.Response(200, headers=response.headers,
                                  content=response.content.replace(b"data: [DONE]",
                                      f"data: {json.dumps(usage)}\n\ndata: [DONE]".encode()))
        assert body["model"] == "deepseek-flash"
        assert body["reasoning_effort"] == "high"
        assert "max_tokens" not in body and "max_completion_tokens" not in body
        assert body["tools"] == []
        assert body["messages"][0]["role"] == "system"
        return httpx.Response(200, json={
            "id": "summary", "object": "chat.completion", "created": 1, "model": "test",
            "usage": {"prompt_tokens": 100, "completion_tokens": 1, "total_tokens": 101},
            "choices": [{
                "index": 0, "finish_reason": summary_reason,
                "message": {
                    "role": "assistant",
                    "reasoning_content": "Think through the history",
                    "content": json.dumps({
                        key: "saved fact" if summary_reason == "stop" else "discarded fact" for key in SUMMARY_FIELDS
                    }),
                },
            }],
        })

    client = openai.AsyncOpenAI
    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **options: client(
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(reply)), **options,
    ))

    async def exercise():
        nonlocal summary_reason
        async with await SessionStore(tmp_path).create() as session:
            await session.append_message({"role": "user", "content": "a " * 800}, commit_id="a")
            await session.append_message({"role": "assistant", "content": "b " * 350}, commit_id="b")
            provider = LLM(Config(
                provider="deepseek", model="deepseek-flash", api_key="test", base_url="http://mock.local",
                reasoning_effort="high", max_tokens=2048, max_retries=0,
            ))
            harness = Harness(provider, permission_gate=Allow(), context=context, context_window=1000, max_output_tokens=90)
            result = await harness.run(session=session, prompt="next")
            assert result.final_text == "continued"
            assert [entry.entry_type for entry in (await session.get_history()).entries].count("CompactionEntry") == 1
        assert len(requests) >= 2
        assert all(body["max_tokens"] == 90 for body in requests if body.get("stream"))
        assert "saved fact" in requests[-1]["messages"][0]["content"]
        assert len(calibrations) == len(requests)
        for (provider_key, model, actual, chars), body in zip(calibrations, requests, strict=True):
            inputs = {"messages": body["messages"]}
            if body.get("tools"):
                inputs["tools"] = body["tools"]
            assert (provider_key, model) == ("deepseek", "deepseek-flash")
            assert actual == (80 if body.get("stream") else 100)
            assert chars == len(json.dumps(inputs, ensure_ascii=False, separators=(",", ":")))

        async with await SessionStore(tmp_path).open(session.session_id) as reopened:
            before = await reopened.get_history()
            existing = [entry for entry in before.entries if entry.entry_type == "CompactionEntry"]
            await reopened.append_message({"role": "user", "content": "c " * 600}, commit_id="c")
            await reopened.append_message({"role": "assistant", "content": "d " * 300}, commit_id="d")
            summary_reason = "length"
            result = await harness.run(session=reopened, prompt="retry compaction", on_event=events.append)
            assert result.final_text == "continued"
            after = await reopened.get_history()
            assert [entry for entry in after.entries if entry.entry_type == "CompactionEntry"] == existing
            attempts = [event for event in events if isinstance(event, CompactionRequest)]
            assert [event.status for event in attempts] == ["started", "failed"]
            assert dict(attempts[-1].usage)["completion_tokens"] == 1
            assert any(isinstance(event, ContextWarning) and "truncated" in event.message for event in events)
            assert "saved fact" in requests[-1]["messages"][0]["content"]
            assert "discarded fact" not in json.dumps(requests[-1]["messages"])

    asyncio.run(exercise())


if __name__ == "__main__":
    root, session_id, phase, operation_id = sys.argv[1:]
    asyncio.run(_crash_worker(Path(root), session_id, phase, operation_id))
