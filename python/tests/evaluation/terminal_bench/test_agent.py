import asyncio
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import openai
import pytest

pytest.importorskip("harbor")
from harbor.agents.base import BaseAgent
from harbor.environments.base import ExecResult
from harbor.environments.docker.docker import DockerEnvironment
from harbor.models.agent.context import AgentContext
from mcode.evaluation.terminal_bench import agent as adapter
from mcode.context import ContextManager

_TASK = "schemelike-metacircular-eval"
_INSTRUCTION = "Check a synthetic local workspace."


@pytest.fixture
def isolated(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("MCODE_BASE_URL", raising=False)
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    monkeypatch.delenv("MCODE_CONTEXT_WINDOW", raising=False)
    monkeypatch.setenv("MCODE_API_KEY", "mock-host-key")
    monkeypatch.setitem(adapter._SMOKE_INSTRUCTIONS, _TASK, hashlib.sha256(_INSTRUCTION.encode()).hexdigest())
    environment = Mock(spec=DockerEnvironment)
    environment.environment_name = _TASK
    environment.task_env_config = SimpleNamespace(docker_image=f"alexgshaw/{_TASK}:20251031")
    environment.exec = AsyncMock(return_value=ExecResult(stdout="/app\n", return_code=0))
    return environment


@pytest.mark.parametrize("with_summary", [False, True])
def test_harness_request_and_trace_round_trip(tmp_path, monkeypatch, isolated, with_summary):
    requests = []
    summary_requests = []
    if with_summary:
        prepare = ContextManager.prepare
        async def inject_summary(self, request, *, summarizer=None, **kwargs):
            if not summary_requests:
                assert await summarizer([{"role": "user", "content": "Summarize fixture"}], 1200) == "summary"
            return await prepare(self, request, summarizer=summarizer, **kwargs)
        monkeypatch.setattr(ContextManager, "prepare", inject_summary)

    async def respond(request):
        assert request.extensions["timeout"]["read"] == 120
        body = json.loads(request.content)
        if not body.get("stream"):
            summary_requests.append(body)
            return httpx.Response(200, json={
                "id": "summary", "created": 1, "model": "deepseek-flash", "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": "summary"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 7, "prompt_cache_hit_tokens": 3, "completion_tokens": 2, "total_tokens": 9},
            })
        requests.append(body)
        first = len(requests) == 1
        delta = {"tool_calls": [{"index": 0, "id": "call_pwd", "type": "function", "function": {
            "name": "bash", "arguments": '{"command":"pwd"}',
        }}]} if first else {"content": "Done"}
        chunks = [
            ({"reasoning_content": "inspect fixture"}, None, None),
            (delta, None, None),
            ({}, "tool_calls" if first else "stop", {
                "prompt_tokens": 12, "prompt_cache_hit_tokens": 2, "completion_tokens": 4, "total_tokens": 16,
            }),
        ]
        events = []
        for item, finish_reason, usage in chunks:
            event = {"id": "mock", "created": 1, "model": "deepseek-flash", "object": "chat.completion.chunk",
                     "choices": [{"index": 0, "delta": item, "finish_reason": finish_reason}]}
            if usage:
                event["usage"] = usage
            events.append(f"data: {json.dumps(event)}\n\n")
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="".join(events) + "data: [DONE]\n\n")

    client_class = openai.AsyncOpenAI
    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kwargs: client_class(http_client=client, **kwargs))
    isolated.exec.side_effect = [
        ExecResult(stdout="/app\n", return_code=0),
        ExecResult(stdout='[0,"L2FwcAo=",""]', return_code=0),
    ]
    agent = adapter.MCodeHarborAgent(logs_dir=tmp_path, model_name="deepseek/deepseek-flash",
                                     extra_env={"MCODE_API_KEY": "mock-host-key"})
    context = AgentContext()

    async def run():
        async with client:
            await agent.run(_INSTRUCTION, isolated, context)
    asyncio.run(run())
    agent.populate_context_post_run(context)
    assert isinstance(agent, BaseAgent) and not agent.extra_env
    assert len(requests) == 2
    for body in requests:
        assert body["model"] == "deepseek-flash" and body["reasoning_effort"] == "high"
        assert body["max_tokens"] == 65536 and body["stream"] is True
    history = requests[1]["messages"]
    assert history[-2]["reasoning_content"] == "inspect fixture"
    assert history[-2]["tool_calls"][0]["id"] == history[-1]["tool_call_id"] == "call_pwd"
    assert "/app" in history[-1]["content"]
    assert "mock-host-key" not in repr(isolated.exec.call_args_list)
    root = tmp_path / "mcode"
    metrics = json.loads((root / "metrics.json").read_text())
    trace = root / metrics["trace"]["path"]
    assert metrics["run_id"] == trace.stem
    assert [json.loads(line)["event"] for line in trace.read_text().splitlines()][-2:] == [
        "run_finished", "run_summary",
    ]
    assert (root / "sessions" / f"{metrics['session_id']}.jsonl").exists()
    assert metrics["tools"] == {"tool_calls": 1, "tool_statuses": {"success": 1}}
    assert metrics["model_attempts"] == 2 and metrics["trace_complete"] and metrics["usage_complete"]
    assert metrics["main_agent_usage"]["requests"] == 2
    assert metrics["compaction_usage"]["requests"] == int(with_summary)
    assert metrics["total_usage"]["requests"] == 2 + int(with_summary)
    assert metrics["total_usage"]["usage_missing_attempts"] == 0
    assert metrics["total_usage"]["retries"] == 0
    expected = (31, 7, 10) if with_summary else (24, 4, 8)
    assert (context.n_input_tokens, context.n_cache_tokens, context.n_output_tokens) == expected
    assert context.cost_usd is None and (root / "final_output.txt").read_text() == "Done"


def test_missing_key_and_mismatched_instruction_fail_before_exec(tmp_path, monkeypatch, isolated):
    agent = adapter.MCodeHarborAgent(logs_dir=tmp_path)
    with pytest.raises(ValueError, match="pinned"):
        asyncio.run(agent.run("other content", isolated, AgentContext()))
    monkeypatch.delenv("MCODE_API_KEY")
    with pytest.raises(ValueError, match="MCODE_API_KEY"):
        asyncio.run(agent.run(_INSTRUCTION, isolated, AgentContext()))
    isolated.exec.assert_not_called()
    metrics = json.loads((tmp_path / "mcode/metrics.json").read_text())
    assert metrics["adapter_error"] == "ValueError" and metrics["run_id"] is None
    assert not metrics["trace_complete"] and metrics["usage_missing_attempts"] is None


def test_cancel_closes_session_and_trace(tmp_path, monkeypatch, isolated):
    async def run():
        entered = asyncio.Event()
        async def respond(_request):
            entered.set()
            await asyncio.Future()
        client_class = openai.AsyncOpenAI
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kwargs: client_class(http_client=client, **kwargs))
            agent = adapter.MCodeHarborAgent(logs_dir=tmp_path)
            task = asyncio.create_task(agent.run(_INSTRUCTION, isolated, AgentContext()))
            async with asyncio.timeout(3):
                await entered.wait()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
    asyncio.run(run())
    root = tmp_path / "mcode"
    metrics = json.loads((root / "metrics.json").read_text())
    assert metrics["adapter_error"] == "CancelledError" and metrics["usage_missing_attempts"] == 1
    assert metrics["run_status"] == "cancelled" and metrics["trace_complete"]
    assert metrics["main_agent_usage"]["input_tokens_total"] is None
    assert json.loads((root / metrics["trace"]["path"]).read_text().splitlines()[-1])["event"] == "run_summary"
