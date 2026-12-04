import asyncio
import json
from io import StringIO
from pathlib import Path
from uuid import uuid4

import pytest

import mcode.harness.rpc as rpc
from mcode.core.events import (
    AgentEnd, AgentStart, AutoRetryEnd, AutoRetryStart, ContextCompacted, MessageEnd, MessageStart,
    MessageUpdate, ToolCallEnd, ToolCallStart, ToolCallUpdate,
)
from mcode.harness.trace import RunTracer
from mcode.session import SessionStore
from my_agent_llm import ProviderError

from .test_harness_session import Provider, response


def records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def test_trace_records_only_selected_fields_and_observation_timings(tmp_path, monkeypatch):
    times = iter(range(20))
    monkeypatch.setattr("mcode.harness.trace.perf_counter", lambda: next(times) / 1000)
    run_id, session_id, branch_id = (str(uuid4()) for _ in range(3))
    tracer = RunTracer(tmp_path)
    events = (
        AgentStart("PRIVATE_SYSTEM", "PRIVATE_INPUT"),
        MessageStart(1),
        MessageUpdate(1, "PRIVATE_DELTA", "PRIVATE_THINKING"),
        MessageEnd(1, "discarded", "error", "PRIVATE_BODY", "PRIVATE_REASONING"),
        AutoRetryStart(1, 3, 50.0, "temporary failure"),
        MessageStart(2),
        MessageEnd(2, "committed", "tool_calls", "PRIVATE_BODY", "PRIVATE_REASONING",
                   (("prompt_tokens", 30), ("provider_cache_hit", 3), ("invalid_usage", True))),
        AutoRetryEnd(True, 1, "temporary failure"),
        ToolCallStart("call-1", "sample"),
        ToolCallUpdate("call-1", "sample", "awaiting_permission"),
        ToolCallUpdate("call-1", "sample", "progress", "PRIVATE_PROGRESS"),
        ToolCallUpdate("call-1", "sample", "running"),
        ToolCallEnd("call-1", "sample", "success"),
        ContextCompacted("compaction-1", 100, 60, 120, "PRIVATE_SUMMARY"),
        AgentEnd("completed", 2, "PRIVATE_OUTPUT"),
    )
    for event in events:
        tracer.observe(event, run_id=run_id, session_id=session_id, branch_id=branch_id)

    path = tmp_path / f"{run_id}.jsonl"
    result = records(path)
    assert "PRIVATE_" not in path.read_text()
    assert tracer._run is None
    assert [entry["seq"] for entry in result] == list(range(1, len(result) + 1))
    assert all((entry["run_id"], entry["session_id"], entry["branch_id"]) == (run_id, session_id, branch_id)
               and entry["timestamp"].endswith("+00:00") for entry in result)
    assert [entry["attempt_elapsed_ms"] for entry in result if entry["event"] == "model_attempt_ended"] == [1, 1]
    by_name = {entry["event"]: entry for entry in result}
    assert by_name["tool_approval_ended"]["approval_wait_ms"] == 1
    assert by_name["tool_call_ended"]["tool_call_elapsed_ms"] == 3
    assert by_name["context_compacted"]["tokens_after"] == 60
    assert by_name["run_finished"]["duration_ms"] == 12
    assert by_name["run_summary"]["attempt_statuses"] == {"discarded": 1, "committed": 1}
    assert by_name["run_summary"]["usage"] == {"prompt_tokens": 30, "provider_cache_hit": 3}
    assert by_name["run_summary"]["tool_statuses"] == {"success": 1}
    assert by_name["run_summary"]["retries"] == 1
    assert by_name["run_summary"]["compaction_token_delta"] == -40
    assert by_name["retry_started"]["error_message"] == "temporary failure"

    another = str(uuid4())
    tracer.observe(AgentEnd("blocked", 0, ""), run_id=another)
    assert records(tmp_path / f"{another}.jsonl")[0]["duration_ms"] is None


@pytest.mark.parametrize("mode", ["disabled", "completed", "cancelled", "failed", "write_failure"])
def test_rpc_trace_lifecycle_and_failure_isolation(tmp_path, monkeypatch, mode, caplog):
    root = tmp_path / ".mcode" / "logs"
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("MCODE_TRACE", "0" if mode == "disabled" else "1")
    if mode == "write_failure":
        root.parent.mkdir()
        root.write_text("blocked log destination")

    async def exercise():
        entered = asyncio.Event()

        async def wait(messages):
            entered.set()
            await asyncio.Future()

        async def fail(messages):
            raise ProviderError("connection failed", permanent=True)

        provider = Provider(response("done"), check={"cancelled": wait, "failed": fail}.get(mode))
        monkeypatch.setattr(rpc, "LLM", lambda config: provider)
        output = StringIO()
        kernel = rpc.RpcKernel(output, store=SessionStore(tmp_path / "sessions"))
        await kernel.handle(json.dumps({"id": 1, "method": "initialize", "params": {"model": "test"}}))
        await kernel.handle(json.dumps({"id": 2, "method": "prompt", "params": {"text": "PRIVATE_PROMPT"}}))
        async with asyncio.timeout(2):
            if mode == "cancelled":
                await entered.wait()
                await kernel.handle('{"id": 3, "method": "abort"}')
            await kernel._prompt_task
        await kernel._shutdown()

        output_lines = [json.loads(line) for line in output.getvalue().splitlines()]
        result = next(line["result"] for line in output_lines if line.get("id") == 2)
        expected = mode if mode in ("cancelled", "failed") else "completed"
        assert result["status"] == expected
        assert all(line.get("method") == "event" or "id" in line for line in output_lines)
        assert "run_summary" not in output.getvalue()
        if mode == "disabled":
            assert not root.exists()
        elif mode == "write_failure":
            assert root.is_file()
            assert "Run trace disabled" in caplog.text
            assert kernel._tracer._run is None
        else:
            trace, = root.glob("*.jsonl")
            last = records(trace)
            assert last[-2]["stop_reason"] == result["stop_reason"]
            assert last[-1]["event"] == "run_summary"
            assert trace.stem == result["run_id"]
            assert "PRIVATE_" not in trace.read_text()
            if mode == "failed":
                assert last[-2]["error"] == "connection failed"
                assert last[-2]["error_type"] == "ProviderError"
            assert kernel._tracer._run is None

    asyncio.run(exercise())


def test_trace_records_sanitized_provider_failure(tmp_path):
    run_id = str(uuid4())
    tracer = RunTracer(tmp_path)
    error = ProviderError(
        "Authorization: Bearer sk-supersecret api_key=abc123\nsecond line",
        status_code=429, error_type="RateLimitError", cause_type="ReadTimeout",
        provider_code="rate_limit_exceeded", retryable=True,
    )
    events = (
        AgentStart("system", "input"),
        MessageStart(1),
        MessageEnd(1, "discarded", "error", failure=error.diagnostic()),
        AutoRetryStart(1, 3, 50.0, str(error)),
        AutoRetryEnd(False, 1, str(error)),
        AgentEnd("error", 1, "", str(error), error_code="ProviderError"),
    )
    for event in events:
        tracer.observe(event, run_id=run_id)

    result = records(tmp_path / f"{run_id}.jsonl")
    by_name = {entry["event"]: entry for entry in result}
    failure = by_name["model_attempt_ended"]
    assert (failure["error_type"], failure["cause_type"], failure["status_code"], failure["provider_code"]) == (
        "RateLimitError", "ReadTimeout", 429, "rate_limit_exceeded",
    )
    assert failure["retryable"] is True
    assert failure["failure_stage"] == "provider_request"
    assert by_name["retry_started"]["error_message"]
    assert by_name["retry_ended"]["final_error"]
    assert by_name["run_finished"]["error"] and by_name["run_finished"]["error_type"] == "ProviderError"
    text = (tmp_path / f"{run_id}.jsonl").read_text()
    assert "supersecret" not in text and "abc123" not in text
    assert "\n" not in failure["error_summary"]


def test_trace_limits_long_error_summary(tmp_path):
    run_id = str(uuid4())
    tracer = RunTracer(tmp_path)
    error = ProviderError("failure " + "x" * 2000, error_type="APITimeoutError")
    tracer.observe(MessageStart(1), run_id=run_id)
    tracer.observe(MessageEnd(1, "discarded", "error", failure=error.diagnostic()), run_id=run_id)
    tracer.observe(AgentEnd("error", 1, "", str(error)), run_id=run_id)
    result = records(tmp_path / f"{run_id}.jsonl")
    assert len(result[1]["error_summary"]) <= 512
    assert len(result[-2]["error"]) <= 512


def test_trace_write_error_closes_handle_and_stays_disabled(tmp_path, monkeypatch):
    class FailingFile(StringIO):
        def write(self, value):
            raise OSError("PRIVATE_DISK_ERROR")

    file = FailingFile()
    monkeypatch.setattr("mcode.harness.trace.open", lambda *args, **kwargs: file, raising=False)
    tracer = RunTracer(tmp_path)
    tracer.observe(AgentStart("", ""), run_id=str(uuid4()))
    assert file.closed
    assert tracer._run is None
    tracer.observe(AgentStart("", ""), run_id=str(uuid4()))
    assert tracer._run is None
