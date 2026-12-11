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
from my_agent_llm import ProviderError

_TASK = "schemelike-metacircular-eval"
_INSTRUCTION = "Check a synthetic local workspace."


@pytest.fixture
def isolated(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("MCODE_BASE_URL", raising=False)
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    monkeypatch.delenv("MCODE_CONTEXT_WINDOW", raising=False)
    monkeypatch.delenv("MCODE_WIRE_MODEL", raising=False)
    monkeypatch.setenv("MCODE_API_KEY", "mock-host-key")
    image = f"alexgshaw/{_TASK}:20260430"
    monkeypatch.setitem(adapter._TASK_SCOPE, _TASK, {
        "instruction_sha256": hashlib.sha256(_INSTRUCTION.encode()).hexdigest(), "image": image,
    })
    environment = Mock(spec=DockerEnvironment)
    environment.environment_name = _TASK
    environment.task_env_config = SimpleNamespace(docker_image=image)
    environment.exec = AsyncMock(return_value=ExecResult(stdout="/app\n", return_code=0))
    return environment


@pytest.mark.parametrize(("with_summary", "wire_model"), [
    (False, "deepseek-flash"), (True, "deepseek-flash"), (False, "account/exact-flash"),
])
def test_harness_request_and_trace_round_trip(tmp_path, monkeypatch, isolated, with_summary, wire_model):
    if wire_model != "deepseek-flash":
        monkeypatch.setenv("MCODE_WIRE_MODEL", wire_model)
        monkeypatch.setenv("MCODE_BASE_URL", "https://provider.example.test/compatible-mode/v1")
    requests = []
    summary_requests = []
    if with_summary:
        prepare = ContextManager.prepare
        async def inject_summary(self, request, *, summarizer=None, **kwargs):
            if not summary_requests:
                assert await summarizer([{"role": "user", "content": "Summarize fixture"}]) == "summary"
            return await prepare(self, request, summarizer=summarizer, **kwargs)
        monkeypatch.setattr(ContextManager, "prepare", inject_summary)

    async def respond(request):
        assert request.extensions["timeout"]["read"] == 120
        if wire_model != "deepseek-flash":
            assert str(request.url) == "https://provider.example.test/compatible-mode/v1/chat/completions"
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
        ExecResult(stdout='[0,[5,0,0,1,"L2FwcAo=","",[]],null,0]', return_code=0),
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
        assert body["model"] == wire_model and body["reasoning_effort"] == "high"
        assert body["max_tokens"] == 65536 and body["stream"] is True
    history = requests[1]["messages"]
    assert history[-2]["reasoning_content"] == "inspect fixture"
    assert history[-2]["tool_calls"][0]["id"] == history[-1]["tool_call_id"] == "call_pwd"
    assert "/app" in history[-1]["content"]
    assert "mock-host-key" not in repr(isolated.exec.call_args_list)
    root = tmp_path / "mcode"
    metrics = json.loads((root / "metrics.json").read_text())
    assert metrics["model"] == f"deepseek/{wire_model}"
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


@pytest.mark.parametrize(("partial_tool", "recover"), [(False, True), (True, True), (True, False)])
def test_resource_exhaustion_discard_and_usage(tmp_path, monkeypatch, isolated, partial_tool, recover):
    requests = []
    policy = adapter._RETRY_POLICY
    assert (policy.max_retries, policy.base_delay_ms, policy.max_delay_ms, policy.jitter) == (3, 2000, 60000, 0.2)
    for seconds, delay in [(60, 60000), (60.001, None)]:
        assert policy.delay_ms(1, ProviderError("slow down", status_code=429, retry_after=seconds)) == delay

    monkeypatch.setattr(type(policy), "wait", AsyncMock())

    def respond(request):
        requests.append(json.loads(request.content))
        failed = len(requests) == 1 or not recover
        delta = {"content": "discard me" if failed else "Done"}
        if failed and partial_tool:
            delta["tool_calls"] = [{"index": 0, "id": "unfinished", "type": "function",
                                    "function": {"name": "bash", "arguments": '{"command":'}}]
        reason = "insufficient_system_resource" if failed else "stop"
        usage = {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16, "prompt_cache_hit_tokens": 2}
        chunks = [
            {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]},
            {"choices": [], "usage": usage},
        ]
        common = {"id": "mock", "created": 1, "model": "deepseek-flash", "object": "chat.completion.chunk"}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="".join(f"data: {json.dumps(common | chunk)}\n\n" for chunk in chunks)
                              + "data: [DONE]\n\n")

    client_class = openai.AsyncOpenAI

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            monkeypatch.setattr(openai, "AsyncOpenAI", lambda **kwargs: client_class(http_client=client, **kwargs))
            agent = adapter.MCodeHarborAgent(logs_dir=tmp_path)
            await agent.run(_INSTRUCTION, isolated, AgentContext())

    asyncio.run(run())
    attempts = 2 if recover else 4
    failures = 1 if recover else 4
    assert len(requests) == attempts
    assert all(body["messages"] == requests[0]["messages"] for body in requests)
    isolated.exec.assert_awaited_once_with("pwd", timeout_sec=8)
    root = tmp_path / "mcode"
    assert (root / "final_output.txt").read_text() == ("Done" if recover else "")
    metrics = json.loads((root / "metrics.json").read_text())
    assert metrics["adapter_error"] is None
    assert metrics["model_attempts"] == attempts
    assert metrics["total_usage"]["retries"] == attempts - 1
    assert metrics["total_usage"]["input_tokens_total"] == 12 * attempts
    assert metrics["trace_complete"] and metrics["usage_complete"]
    assert metrics["tools"]["tool_calls"] == 0
    assert metrics["provider_failures"]["by_provider_code"] == {"insufficient_system_resource": failures}
    assert metrics["provider_failures"]["retryable"] == failures
    rows = [json.loads(line) for line in (root / metrics["trace"]["path"]).read_text().splitlines()]
    failed = [row for row in rows if row.get("provider_code") == "insufficient_system_resource"]
    assert len(failed) == failures
    assert all(row["status"] == "discarded" and row["failure_stage"] == "provider_request" for row in failed)
    assert metrics["run_status"] == ("completed" if recover else "failed")
    session = root / "sessions" / f"{metrics['session_id']}.jsonl"
    entries = [json.loads(line) for line in session.read_text().splitlines()]
    messages = [entry["message"] for entry in entries if entry["record_type"] == "MessageEntry"]
    assert [(message["role"], message["content"]) for message in messages] == (
        [("user", _INSTRUCTION), ("assistant", "Done")] if recover else [("user", _INSTRUCTION)]
    )


@pytest.mark.parametrize("excluded", [False, True])
def test_scope_rejects_wrong_image_or_excluded_task(tmp_path, monkeypatch, isolated, excluded):
    if excluded:
        monkeypatch.setitem(adapter._TASK_SCOPE[_TASK], "excluded", "fixture")
    else:
        isolated.task_env_config.docker_image = f"alexgshaw/{_TASK}:20251031"
    agent = adapter.MCodeHarborAgent(logs_dir=tmp_path)
    with pytest.raises(ValueError, match="reviewed|pinned"):
        asyncio.run(agent.run(_INSTRUCTION, isolated, AgentContext()))
    isolated.exec.assert_not_called()


def test_formal_scope_matches_all_pinned_tasks_and_harbor_filter():
    from pathlib import Path

    import yaml
    from harbor.models.job.config import JobConfig
    from harbor.models.task.id import PackageTaskId

    root = Path(__file__).resolve().parents[4]
    config = JobConfig.model_validate(yaml.safe_load((root / "python/terminal-bench-2.1.yaml").read_text()))
    dataset, = config.datasets
    evidence = root / "docs/archive/terminal-bench/evidence/05_terminal_bench_image_inventory.json"
    inventory = json.loads(evidence.read_text())
    assert inventory["dataset"] == f"{dataset.name}@{dataset.ref}, tasks=89"
    official = {
        row["task"].split("/")[1].split("@")[0]: (row["task"].split("@")[1], row["image"])
        for row in inventory["tasks"]
    }
    scope = adapter._TASK_SCOPE
    assert len(official) == 89
    assert {name: (entry["ref"], entry["image"]) for name, entry in scope.items()} == official
    ids = [PackageTaskId(org="terminal-bench", name=name, ref=ref) for name, (ref, _) in official.items()]
    allowed = {f"terminal-bench/{name}" for name, entry in scope.items() if "excluded" not in entry}
    assert len(allowed) == 89
    assert set(dataset.task_names) == allowed and len(dataset.task_names) == len(allowed)
    assert {task.get_name() for task in dataset._filter_task_ids(ids)} == allowed


def test_alternate_route_covers_all_reviewed_tasks(tmp_path, monkeypatch, isolated):
    task = "vulnerable-secret"
    instruction = "Exercise the alternate-route fixture."
    image = f"alexgshaw/{task}:20251031"
    monkeypatch.setitem(adapter._TASK_SCOPE, task, {
        "instruction_sha256": hashlib.sha256(instruction.encode()).hexdigest(), "image": image,
    })
    isolated.environment_name = task
    isolated.task_env_config = SimpleNamespace(docker_image=image)
    monkeypatch.setenv("MCODE_WIRE_MODEL", "deepseek-v4.1-flash-1017")
    monkeypatch.setenv("MCODE_BASE_URL", "https://provider.example.test/compatible-mode/v1")

    def fail_config(self):
        raise RuntimeError("config reached")

    monkeypatch.setattr(adapter.MCodeHarborAgent, "_config", fail_config)
    agent = adapter.MCodeHarborAgent(logs_dir=tmp_path)
    with pytest.raises(RuntimeError, match="config reached"):
        asyncio.run(agent.run(instruction, isolated, AgentContext()))
    isolated.exec.assert_not_called()


def test_alternate_route_requires_its_own_endpoint_and_host_key(tmp_path, monkeypatch, isolated):
    agent = adapter.MCodeHarborAgent(logs_dir=tmp_path)
    monkeypatch.setenv("MCODE_WIRE_MODEL", "workspace/model")
    with pytest.raises(ValueError, match="HTTPS MCODE_BASE_URL"):
        agent._config()
    monkeypatch.setenv("MCODE_BASE_URL", "https://provider.example.test/compatible-mode/v1")
    monkeypatch.delenv("MCODE_API_KEY")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "official-key")
    with pytest.raises(ValueError, match="host MCODE_API_KEY"):
        agent._config()
