import asyncio
import json
import os
import shlex
import sys
from io import StringIO

import pytest

import mcode.harness.rpc as rpc
from mcode.core.hooks import HookResult, ToolCallHook
from mcode.session import SessionStore
from my_agent_llm import Response, ToolCall

from ..core.test_harness_session import Provider, response
from ..core.test_permission_tasks import RpcClient
from .test_tools import alive


def turn(*calls):
    return Response(content="", model="fake", tool_calls=[
        ToolCall(id=key, name=name, args=args) for key, name, args in calls
    ])


async def approve(client, count, name, *, decision="allow"):
    request = (await client.requests(count))[-1]
    assert request["tool_name"] == name
    reply = await client.call(
        "permission_reply", run_id=request["run_id"], tool_call_id=request["tool_call_id"], decision=decision,
    )
    assert reply == {"accepted": True}
    return request


def test_default_rpc_completes_failed_check_and_repair(tmp_path, monkeypatch):
    workspace = tmp_path / "coding project"
    workspace.mkdir()
    target = workspace / "calc.py"
    target.write_text("def add(a, b):\n    return a - b\n")
    (workspace / "verify.py").write_text("from calc import add\nassert add(5, 4) == 9, 'addition regression'\n")
    rules = workspace / "AGENTS.md"
    rules.write_text("ORIGINAL_PROJECT_RULE")
    monkeypatch.setenv("MCODE_USER_SKILLS_DIR", str(tmp_path / "skills"))
    monkeypatch.setenv("MCODE_SYSTEM_PROMPT", "HOST_GUIDANCE")
    command = f"{shlex.quote(sys.executable)} verify.py"
    provider = Provider(
        turn(("read", "read", {"path": "calc.py"}), ("find", "search", {"pattern": "return", "glob": "*.py"})),
        turn(("wrong", "edit", {"path": "calc.py", "edits": [{"old_text": "a - b", "new_text": "a * b + b"}]})),
        turn(("bad-check", "bash", {"command": command})),
        turn(("fix", "edit", {"path": "calc.py", "edits": [{"old_text": "a * b + b", "new_text": "a + b"}]})),
        turn(("good-check", "bash", {"command": command})),
        response("Fixed addition and verified that the check passed."),
        response("next run"),
    )
    monkeypatch.setattr(rpc, "LLM", lambda config: provider)

    async def exercise():
        output = StringIO()
        kernel = rpc.RpcKernel(output, store=SessionStore(tmp_path / "sessions"))
        client = RpcClient(kernel, output)
        initial = await client.call("initialize", workspace=str(workspace), model="test")
        assert initial["workspace"] == str(workspace) and initial["mode"] == "review"
        await client.call("prompt", text="Fix addition and test it.")
        first = (await client.requests(1))[-1]
        assert first["target"] == str(target)
        assert "a * b" not in json.dumps(first) and "a - b" in target.read_text()
        busy = await client.call("initialize", workspace=str(tmp_path))
        assert busy is None
        assert client.records()[-1]["error"]["data"]["kind"] == "RunAlreadyActiveError"
        await approve(client, 1, "edit")

        bash = (await client.requests(2))[-1]
        assert bash["target"] == command
        rules.write_text("UPDATED_PROJECT_RULE")
        await approve(client, 2, "bash")
        await approve(client, 3, "edit")
        await approve(client, 4, "bash")
        await asyncio.wait_for(kernel._prompt_task, 5)

        assert "return a + b" in target.read_text()
        assert client.result(2)["final_text"] == "Fixed addition and verified that the check passed."
        sections = [messages[0].content for messages in provider.requests]
        assert len(set(sections)) == 1 and "ORIGINAL_PROJECT_RULE" in sections[0] and "HOST_GUIDANCE" in sections[0]
        assert "UPDATED_PROJECT_RULE" not in sections[0]
        assert "calc.py (lines" in provider.requests[1][-2].content
        assert "calc.py:2:" in provider.requests[1][-1].content
        failed, passed = provider.requests[3][-1], provider.requests[5][-1]
        assert failed.metadata["error_code"] == "command_failed" and "addition regression" in failed.content
        assert passed.content.startswith("Exit code: 0")

        await client.call("prompt", text="Check current instructions.")
        await kernel._prompt_task
        assert "UPDATED_PROJECT_RULE" in provider.requests[-1][0].content
        await client.call("shutdown")

    asyncio.run(exercise())


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="checks Linux process state")
def test_background_jobs_survive_completion_and_are_reaped_on_abort_rebind_and_shutdown(tmp_path, monkeypatch, verify):
    second_workspace = tmp_path / "second"
    second_workspace.mkdir()

    def launch(label):
        return turn((label, "bash", {
            "command": f"sleep 120 & echo $! > {label}.pid; wait", "run_in_background": True,
        }))

    async def exercise():
        followup_active = asyncio.Event()
        wait_for_abort = asyncio.Event()

        async def check(messages):
            if messages[-1].role == "tool" and (messages[-1].metadata or {}).get("tool_call_id") == "second":
                followup_active.set()
                await wait_for_abort.wait()

        provider = Provider(
            launch("first"), response("first started"), launch("second"),
            launch("third"), response("third started"), check=check,
        )
        monkeypatch.setattr(rpc, "LLM", lambda config: provider)
        output = StringIO()
        kernel = rpc.RpcKernel(output, store=SessionStore(tmp_path / "sessions"))
        client = RpcClient(kernel, output)

        async def pid(path):
            while not path.exists() or not (value := path.read_text()).strip():
                await asyncio.sleep(.01)
            return int(value)

        try:
            async with asyncio.timeout(8):
                await client.call("initialize", workspace=str(tmp_path), model="test")
                await client.call("prompt", text="Start the first job.")
                first_approval = await approve(client, 1, "bash")
                assert "background" in first_approval["summary"]
                assert await client.call("followup", message="Start the second job.") == {"queued": True}
                second_approval = await approve(client, 2, "bash")
                assert second_approval["run_id"] != first_approval["run_id"]
                await followup_active.wait()
                first_pid = await pid(tmp_path / "first.pid")
                second_pid = await pid(tmp_path / "second.pid")
                runner = kernel._coding.background
                first_job, second_job = [
                    json.loads(message.content)["job_id"]
                    for messages, label in ((provider.requests[1], "first"), (provider.requests[-1], "second"))
                    for message in messages if (message.metadata or {}).get("tool_call_id") == label
                ]
                assert await client.call("abort") == {"aborted": True}
                await kernel._prompt_task
                assert runner.status(first_job)["status"] == "running" and alive(first_pid)
                verify("process_residue", [alive(second_pid)])
                assert runner.status(second_job)["status"] == "cancelled"

                await client.call("initialize", workspace=str(second_workspace))
                verify("process_residue", [alive(first_pid)])
                assert runner.status(first_job)["status"] == "cancelled"
                assert kernel._coding.background.status(first_job) is None
                await client.call("prompt", text="Start the final job.")
                await approve(client, 3, "bash")
                await kernel._prompt_task
                third_pid = await pid(second_workspace / "third.pid")
                assert alive(third_pid)
                await client.call("shutdown")
                verify("process_residue", [alive(third_pid)])
        finally:
            await kernel._shutdown()

    asyncio.run(exercise())


def test_denial_hook_reclassification_and_resume_in_selected_workspace(tmp_path, monkeypatch):
    projects = [tmp_path / name for name in ("first", "second")]
    for index, project in enumerate(projects):
        project.mkdir()
        (project / "data").write_text(f"project-{index}")
    (projects[0] / "AGENTS.md").write_bytes(b"x" * (12 * 1024 + 1))
    (projects[1] / "AGENTS.md").write_text("SECOND_PROJECT")
    external = tmp_path / "outside"
    external.write_text("protected")
    provider = Provider(
        turn(("hook", "read", {"path": "data"})), response("denied"),
        turn(("read", "read", {"path": "data"}), ("write", "write", {"path": "new", "content": "new"})),
        response("resumed"),
    )
    monkeypatch.setattr(rpc, "LLM", lambda config: provider)

    async def exercise():
        output = StringIO()
        kernel = rpc.RpcKernel(output, store=SessionStore(tmp_path / "sessions"))
        client = RpcClient(kernel, output)
        initial = await client.call("initialize", model="test", workspace=str(projects[0]))
        invalid = await client.call("initialize", workspace=str(external))
        assert invalid is None and "Invalid workspace" in client.records()[-1]["error"]["message"]
        harness = kernel._get_harness()
        harness.hooks.register(ToolCallHook, lambda _: HookResult(updated_args={"path": str(external)}))
        await client.call("prompt", text="Read the data.")
        request = await approve(client, 1, "read", decision="deny")
        assert request["target"] == str(external)
        await kernel._prompt_task
        assert provider.requests[-1][-1].metadata["error_code"] == "rejected"
        assert "exceeds 12 KiB" in provider.requests[-1][0].content

        selected = await client.call(
            "initialize", workspace=str(projects[1]), mode="autonomous", resume=initial["session_id"],
        )
        assert selected["session_id"] == initial["session_id"]
        assert "account permissions" in selected["permission_warning"]
        await client.call("prompt", text="Read the replacement project.")
        await kernel._prompt_task
        messages = provider.requests[-1]
        assert "SECOND_PROJECT" in messages[0].content
        assert str(projects[0]) not in messages[0].content
        assert messages[-2].content.endswith("project-1")
        assert (projects[1] / "new").read_text() == "new"
        assert not (projects[0] / "new").exists()
        assert external.read_text() == "protected"
        await client.call("shutdown")

    asyncio.run(exercise())


def test_denied_write_and_cancelled_shell_have_real_outcomes(tmp_path, monkeypatch):
    target = tmp_path / "existing"
    target.write_text("untouched")
    provider = Provider(
        turn(("write", "write", {"path": "existing", "content": "changed"})), response("denied"),
        turn(("bash", "bash", {"command": "sleep 120 & printf '%s' $! > pid; wait"})),
    )
    monkeypatch.setattr(rpc, "LLM", lambda config: provider)

    async def exercise():
        output = StringIO()
        kernel = rpc.RpcKernel(output)
        client = RpcClient(kernel, output)
        await client.call("initialize", model="test", workspace=str(tmp_path), no_session=True)
        await client.call("prompt", text="Change it.")
        await approve(client, 1, "write", decision="deny")
        await kernel._prompt_task
        assert target.read_text() == "untouched"
        assert provider.requests[-1][-1].metadata["error_code"] == "rejected"

        await client.call("prompt", text="Start a long check.")
        prompt_id = client.sequence
        await approve(client, 2, "bash")
        pid_path = tmp_path / "pid"
        async with asyncio.timeout(3):
            while not pid_path.exists() or not pid_path.stat().st_size:
                await asyncio.sleep(0.01)
        pid = int(pid_path.read_text())
        assert await client.call("abort") == {"aborted": True}
        await asyncio.wait_for(kernel._prompt_task, 3)
        assert client.result(prompt_id)["status"] == "cancelled"
        if os.path.exists("/proc/self/stat"):
            assert not alive(pid)
        await client.call("shutdown")

    asyncio.run(exercise())
