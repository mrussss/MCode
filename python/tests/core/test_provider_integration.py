import json

import httpx
import openai
import pytest
from pydantic import BaseModel

from mcode.core.tools.catalog import ToolRegistry, ToolResult, ToolSpec
from mcode.core.tools.dispatcher import PermissionDecision
from mcode.harness.run import Harness, RunStatus
from my_agent_llm import LLM, Config


@pytest.mark.parametrize("limit", ["request", "retry", "run"])
def test_model_deadline_closes_stream_and_delivers_partial_usage(monkeypatch, limit):
    import asyncio

    from mcode.core.events import AgentEnd, MessageEnd
    from mcode.core.retry import AutoRetryPolicy
    from my_agent_llm.models import StreamChunk
    from my_agent_llm.providers.openai import OpenAIProvider

    closed = []
    events = []

    async def stream(self, *args, **kwargs):
        try:
            yield StreamChunk(content="partial", usage={"prompt_tokens": 12})
            await asyncio.sleep(10)
        finally:
            closed.append(True)

    monkeypatch.setattr(OpenAIProvider, "achat_stream", stream)
    sdk = LLM(Config(
        model="test", api_key="fixture", max_retries=0, request_deadline_s=0.05 if limit == "request" else 10,
    ))
    harness = Harness(
        sdk, permission_gate=object(), observers=(events.append,),
        retry_policy=AutoRetryPolicy(max_retries=0, budget_s=0.05 if limit == "retry" else 10),
        run_deadline_s=0.05 if limit == "run" else None,
    )
    result = asyncio.run(harness.run("start"))
    [ended] = [event for event in events if isinstance(event, MessageEnd)]
    assert ended.status == "discarded" and ended.usage == (("prompt_tokens", 12),) and ended.usage_partial
    assert len([event for event in events if isinstance(event, AgentEnd)]) == 1
    assert closed == [True] and [message.role for message in result.messages] == ["user"]
    if limit == "run":
        assert result.state.status == RunStatus.CANCELLED and result.state.stop_reason == "deadline_exceeded"
    else:
        assert result.state.status == RunStatus.FAILED
        assert ended.failure.error_type == ("RequestDeadline" if limit == "request" else "RetryBudget")


def sse(delta, finish):
    data = {
        "id": "example", "object": "chat.completion.chunk", "created": 1, "model": "local",
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    return httpx.Response(
        200, headers={"Content-Type": "text/event-stream"},
        content=f"data: {json.dumps(data)}\n\ndata: [DONE]\n\n",
    )


def test_openai_sdk_round_trips_ordered_tool_messages_and_disables_nested_retries(monkeypatch):
    import asyncio

    class Args(BaseModel):
        value: int

    class Gate:
        async def authorize(self, tool, args, context, *, on_waiting):
            return PermissionDecision("allow")

    requests = []

    def reply(request):
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            calls = [
                {
                    "index": index, "id": call_id, "type": "function",
                    "function": {"name": "echo", "arguments": json.dumps({"value": value})},
                }
                for index, (call_id, value) in enumerate([("call-a", 10), ("call-b", 20)])
            ]
            return sse({"role": "assistant", "tool_calls": calls}, "tool_calls")
        return sse({"role": "assistant", "content": "finished"}, "stop")

    client_config = []
    client_type = openai.AsyncOpenAI

    def client(**kwargs):
        client_config.append(kwargs["max_retries"])
        return client_type(http_client=httpx.AsyncClient(transport=httpx.MockTransport(reply)), **kwargs)

    monkeypatch.setattr(openai, "AsyncOpenAI", client)
    registry = ToolRegistry()
    registry.register(ToolSpec("echo", "Echo value", Args, lambda args, ctx: ToolResult(str(args.value))))
    llm = LLM(Config(provider="openai", model="local", api_key="test"))
    harness = Harness(llm, permission_gate=Gate(), tools=registry)
    result = asyncio.run(harness.run("go"))
    assert client_config == [3, 0]
    assert llm.config.max_retries == 3
    assert result.state.status == RunStatus.COMPLETED
    assert requests[0]["tools"][0]["function"]["name"] == "echo"
    assert requests[1]["messages"][-2:] == [
        {"role": "tool", "content": "10", "tool_call_id": "call-a"},
        {"role": "tool", "content": "20", "tool_call_id": "call-b"},
    ]
    assert [item["id"] for item in requests[1]["messages"][-3]["tool_calls"]] == ["call-a", "call-b"]
    assert result.final_text == "finished"


@pytest.mark.parametrize(
    ("provider", "model"),
    [("openai", "local"), ("deepseek", "local"), ("anthropic", "local")],
)
def test_existing_provider_client_retry_config_is_zero_in_harness(provider, model):
    class Gate:
        async def authorize(self, tool, args, context, *, on_waiting):
            return PermissionDecision("deny")

    llm = LLM(Config(provider=provider, model=model, api_key="test"))
    harness = Harness(llm, permission_gate=Gate())
    assert harness._provider.config.max_retries == 0
    assert harness._provider._provider.async_client.max_retries == 0
    assert llm.config.max_retries == 3


def test_antigravity_uses_one_endpoint_and_preserves_structured_quota_error(monkeypatch):
    import asyncio

    from mcode.core.retry import AutoRetryPolicy
    from my_agent_llm import Message, StreamErrorEvent
    from my_agent_llm.auth.antigravity import AntigravityAuthResolver, DEFAULT_ANTIGRAVITY_ENDPOINT
    from my_agent_llm.providers.antigravity import AntigravityProvider

    monkeypatch.setattr(AntigravityAuthResolver, "resolve_credentials", lambda self: None)
    requests = []

    def reply(request):
        requests.append(request)
        return httpx.Response(429, headers={"Retry-After-Ms": "1500"}, text="Quota exhausted")

    client_type = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client_type(
        transport=httpx.MockTransport(reply), **kwargs,
    ))
    provider = AntigravityProvider(Config(
        provider="antigravity", model="local", api_key="test",
        base_url=DEFAULT_ANTIGRAVITY_ENDPOINT, max_retries=0,
    ))

    async def collect():
        return [event async for event in provider.astream_events(
            [Message(role="user", content="hello")], model="local",
        )]

    events = asyncio.run(collect())
    assert len(requests) == 1
    assert str(requests[0].url).startswith(DEFAULT_ANTIGRAVITY_ENDPOINT)
    assert isinstance(events[-1], StreamErrorEvent)
    error = events[-1].failure
    assert error.status_code == 429 and error.retry_after == 1.5
    assert not AutoRetryPolicy().is_retryable(error)


def test_antigravity_abort_joins_in_flight_oauth_refresh(monkeypatch):
    import asyncio

    from my_agent_llm.auth.antigravity import (
        AntigravityAuthResolver, AntigravityCredentials, GOOGLE_OAUTH_TOKEN_URL,
    )

    class Gate:
        async def authorize(self, tool, args, context, *, on_waiting):
            return PermissionDecision("deny")

    async def run():
        refreshing = asyncio.Event()
        disconnected = asyncio.Event()

        async def reply(request):
            assert str(request.url) == GOOGLE_OAUTH_TOKEN_URL
            refreshing.set()
            try:
                await asyncio.Event().wait()
            finally:
                disconnected.set()

        client_type = httpx.AsyncClient
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client_type(
            transport=httpx.MockTransport(reply), **kwargs,
        ))
        monkeypatch.setattr(AntigravityAuthResolver, "resolve_credentials", lambda self: AntigravityCredentials(
            access_token="expired", expires_at=1, refresh_token="refresh", client_id="client", client_secret="secret",
        ))
        llm = LLM(Config(provider="antigravity", model="local", max_retries=0))
        harness = Harness(llm, permission_gate=Gate())
        async with asyncio.timeout(2):
            running = asyncio.create_task(harness.run("go"))
            await refreshing.wait()
            harness.abort()
            assert (await running).state.status == RunStatus.CANCELLED
        assert disconnected.is_set()

    asyncio.run(run())
