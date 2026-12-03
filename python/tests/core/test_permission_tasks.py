import asyncio
import json
from io import StringIO

import pytest
from pydantic import BaseModel

import mcode.harness.rpc as rpc
from mcode.core.tools.catalog import ToolRegistry, ToolResult, ToolSpec
from mcode.harness.tasks import TaskInput, TaskStore
from mcode.session import SessionStore
from my_agent_llm import Response, ToolCall

from .test_harness_session import Provider, response


class RpcClient:
    def __init__(self, kernel, output):
        self.kernel, self.output = kernel, output
        self.sequence = 0

    async def call(self, method, **params):
        self.sequence += 1
        key = self.sequence
        await self.kernel.handle(json.dumps({"request_id": key, "method": method, "params": params}))
        return self.result(key)

    def result(self, key):
        return next((record.get("result") for record in self.records() if record.get("id") == key), None)

    def records(self):
        return [json.loads(line) for line in self.output.getvalue().splitlines()]

    async def requests(self, count):
        async with asyncio.timeout(2):
            while True:
                notifications = [
                    row["params"] for row in self.records() if row.get("params", {}).get("type") == "permission_requested"
                ]
                if len(notifications) >= count:
                    return notifications[-count:]
                await asyncio.sleep(0.001)


def test_parallel_approvals_are_bound_to_run_and_call(tmp_path, monkeypatch):
    async def exercise():
        class Args(BaseModel):
            value: str

        executed = []

        async def handle(args, context):
            executed.append((context.tool_call_id, args.value))
            return ToolResult("ok")

        tools = ToolRegistry()
        tools.register(ToolSpec("sample", "Sample", Args, handle, parallel_safe=True))
        calls = [ToolCall(id=key, name="sample", args={"value": "private data"}) for key in ("a", "b")]
        provider = Provider(*(item for _ in range(2) for item in (
            Response(content="", model="fake", tool_calls=calls), response("done"),
        )))
        monkeypatch.setattr(rpc, "LLM", lambda config: provider)
        output = StringIO()
        kernel = rpc.RpcKernel(
            output, store=SessionStore(tmp_path), tools=tools,
            permission_policy=lambda tool, args: rpc.PermissionPrompt("Run sample"),
        )
        client = RpcClient(kernel, output)
        await client.call("initialize", model="test")
        await client.call("prompt", text="execute")
        first, second = await client.requests(2)
        assert not executed
        assert "private data" not in json.dumps([first, second])
        assert first["run_id"] == second["run_id"]
        assert {first["tool_call_id"], second["tool_call_id"]} == {"a", "b"}

        async def decide(request, decision, *, run_id=None):
            return await client.call(
                "permission_reply", run_id=run_id or request["run_id"],
                tool_call_id=request["tool_call_id"], decision=decision,
            )

        assert await decide(first, "allow", run_id="outdated") == {"accepted": False}
        assert await decide(second, "deny") == {"accepted": True}
        assert await decide(first, "allow") == {"accepted": True}
        assert await decide(first, "allow") == {"accepted": False}
        await kernel._prompt_task
        assert executed == [(first["tool_call_id"], "private data")]
        assert not kernel._approvals

        await client.call("prompt", text="execute again")
        latest = (await client.requests(4))[-2:]
        assert latest[0]["run_id"] != first["run_id"]
        assert await decide(first, "allow") == {"accepted": False}
        assert await client.call("abort") == {"aborted": True}
        assert await decide(latest[0], "allow") == {"accepted": False}
        await kernel._prompt_task
        assert len(executed) == 1
        assert not kernel._approvals
        await client.call("shutdown")

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["timeout", "channel"])
def test_approval_failure_closes_without_executing(tmp_path, monkeypatch, failure, verify):
    executed = []
    async def exercise():
        class Args(BaseModel):
            pass

        async def forbidden(args, context):
            executed.append(context.tool_call_id)
            return ToolResult("unexpected execution")

        tools = ToolRegistry()
        tools.register(ToolSpec("sample", "Sample", Args, forbidden))
        call = ToolCall(id="a", name="sample", args={})
        provider = Provider(Response(content="", model="fake", tool_calls=[call]), response("done"))
        monkeypatch.setattr(rpc, "LLM", lambda config: provider)
        output = StringIO()
        kernel = rpc.RpcKernel(
            output, tools=tools, store=SessionStore(tmp_path), approval_timeout_s=0.01,
            permission_policy=lambda tool, args: rpc.PermissionPrompt("Run sample"),
        )
        publish = kernel._publish

        def send(name, *args, **kwargs):
            if failure == "channel" and name == "permission_requested":
                raise OSError("Approval channel failed")
            publish(name, *args, **kwargs)

        monkeypatch.setattr(kernel, "_publish", send)
        client = RpcClient(kernel, output)
        await client.call("initialize", model="test")
        await client.call("prompt", text="execute")
        await asyncio.wait_for(kernel._prompt_task, 2)
        result = provider.requests[-1][-1]
        verify("unauthorized_execution", [bool(executed)])
        assert result.metadata["error_code"] == "rejected"
        assert not kernel._approvals
        await client.call("shutdown")

    asyncio.run(exercise())


def test_opt_in_todo_is_persistent_and_session_scoped(tmp_path, monkeypatch):
    async def exercise():
        def turn(action, **args):
            return Response(content="", model="fake", tool_calls=[
                ToolCall(id="todo-call", name="todo", args={"action": action, **args}),
            ])

        provider = Provider(
            turn("create", title="First task"), response("created"),
            turn("list"), response("listed"),
            turn("list"), response("empty"),
        )
        monkeypatch.setattr(rpc, "LLM", lambda config: provider)
        output = StringIO()
        store = SessionStore(tmp_path)
        kernel = rpc.RpcKernel(output, store=store)
        client = RpcClient(kernel, output)
        initial = await client.call("initialize", model="test", enable_tasks=True)
        await client.call("prompt", text="create")
        request, = await client.requests(1)
        assert "First task" not in json.dumps(request)
        assert await client.call(
            "permission_reply", run_id=request["run_id"], tool_call_id=request["tool_call_id"], decision="allow",
        ) == {"accepted": True}
        await kernel._prompt_task
        saved = json.loads(provider.requests[-1][-1].content)
        assert saved[0]["title"] == "First task"

        await client.call("session_resume", session_id=initial["session_id"])
        await client.call("prompt", text="list")
        await asyncio.wait_for(kernel._prompt_task, 2)
        assert json.loads(provider.requests[-1][-1].content) == saved
        await client.call("session_new")
        await client.call("prompt", text="list")
        await kernel._prompt_task
        assert json.loads(provider.requests[-1][-1].content) == []
        await client.call("session_delete", session_id=initial["session_id"])
        assert not store.task_path(initial["session_id"]).exists()
        await client.call("shutdown")

    asyncio.run(exercise())


@pytest.mark.parametrize(("action", "outcome", "reply"), [
    ("list", "deny", None),
    ("create", "deny", None),
    ("create", "allow", None),
    ("create", "prompt", "allow"),
    ("create", "prompt", "deny"),
])
def test_custom_todo_policy_takes_precedence_with_default_tools(tmp_path, monkeypatch, action, outcome, reply):
    async def exercise():
        args = {"action": action}
        if action == "create":
            args["title"] = "Review changes"
        call = ToolCall(id="custom-todo", name="todo", args=args)
        provider = Provider(Response(content="", model="fake", tool_calls=[call]), response("done"))
        monkeypatch.setattr(rpc, "LLM", lambda config: provider)
        seen = []

        def policy(tool, validated):
            assert tool.name == "todo" and isinstance(validated, TaskInput)
            seen.append(validated.action)
            if outcome == "prompt":
                return rpc.PermissionPrompt("Host approval", "Task list")
            return rpc.PermissionDecision(outcome, "Host denied task operation" if outcome == "deny" else None)

        output = StringIO()
        store = SessionStore(tmp_path)
        kernel = rpc.RpcKernel(output, store=store, permission_policy=policy)
        client = RpcClient(kernel, output)
        try:
            initial = await client.call("initialize", model="test", enable_tasks=True)
            path = store.task_path(initial["session_id"])
            await client.call("prompt", text=f"Run todo {action}")
            if reply is not None:
                request, = await client.requests(1)
                assert request["tool_name"] == "todo" and request["tool_call_id"] == call.id
                assert (request["summary"], request["target"]) == ("Host approval", "Task list")
                assert not path.exists()
                assert await client.call(
                    "permission_reply", run_id=request["run_id"], tool_call_id=call.id, decision=reply,
                ) == {"accepted": True}
            await asyncio.wait_for(kernel._prompt_task, 2)
            assert seen == [action]
            requests = [
                row for row in client.records() if row.get("params", {}).get("type") == "permission_requested"
            ]
            assert len(requests) == (1 if reply is not None else 0)
            result = provider.requests[-1][-1]
            if outcome == "allow" or reply == "allow":
                assert result.metadata["is_error"] is False
                [task] = json.loads(result.content)
                assert task["title"] == args["title"] and path.exists()
            else:
                assert result.metadata["error_code"] == "rejected"
                if outcome == "deny":
                    assert result.content == "Host denied task operation"
                assert not path.exists()
        finally:
            await client.call("shutdown")

    asyncio.run(exercise())


def test_task_updates_are_atomic_and_corruption_is_reported(tmp_path, monkeypatch):
    path = tmp_path / "tasks.json"
    store = TaskStore(path)

    def apply(action, **kwargs):
        return store.apply(TaskInput(action=action, **kwargs))

    task, = json.loads(apply("create", title="Write tests", description="keep").content)
    updated, = json.loads(apply("update", id=task["id"], status="in_progress", description=None).content)
    assert updated == {**task, "status": "in_progress", "description": None}
    original = path.read_bytes()

    def fail(*args):
        raise OSError("injected write failure")

    with monkeypatch.context() as patch:
        patch.setattr("mcode.harness.tasks.os.replace", fail)
        assert apply("delete", id=task["id"]).error_code == "task_write_error"
        assert path.read_bytes() == original
        assert list(tmp_path.iterdir()) == [path]
    assert json.loads(apply("delete", id=task["id"]).content) == []
    path.write_bytes(b"bad task snapshot")
    assert apply("create", title="never saved").error_code == "task_read_error"
    assert path.read_bytes() == b"bad task snapshot"
