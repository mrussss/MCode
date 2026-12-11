import asyncio
import os
from pathlib import Path

from mcode.context.builder import ContextMessage
from mcode.context.manager import ContextManager
from mcode.context.models import ContextRequest
from mcode.context.offload import OffloadPolicy, offload_tool_outputs
from mcode.session import SessionStore


def history(*items):
    return [ContextMessage(message) for message in items]


def tool_result(call_id, content):
    return {"role": "tool", "content": content, "metadata": {"tool_call_id": call_id, "tool_name": "read"}}


def test_small_result_stays_inline(tmp_path):
    result = offload_tool_outputs(history(tool_result("small", "short output")), tmp_path)
    assert result.outputs == ()
    assert result.history[0].message["content"] == "short output"
    assert not any(tmp_path.iterdir())


def test_large_result_is_persisted_with_bounded_preview(tmp_path):
    content = "0123456789" * 2500
    result = offload_tool_outputs(history(tool_result("call-1", content)), tmp_path)
    assert len(result.outputs) == 1
    output = result.outputs[0]
    path = Path(output.path)
    assert path.read_text(encoding="utf-8") == content
    replacement = result.history[0].message["content"]
    assert f"Path: {path}" in replacement
    assert content[:2000] in replacement
    assert content[2000:] not in replacement
    assert "End of preview" in replacement
    assert output.original_chars == len(content)
    assert output.preview_chars == len(replacement)


def test_failed_write_keeps_original_content(tmp_path):
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    content = "x" * 25_000
    result = offload_tool_outputs(history(tool_result("call-1", content)), blocked)
    assert result.outputs == ()
    assert result.history[0].message["content"] == content


def test_multiple_results_use_distinct_files_and_keep_pairing(tmp_path):
    first, second = "a" * 25_000, "b" * 25_000
    items = history(
        {"role": "assistant", "content": "", "metadata": {"tool_calls": [
            {"id": "one", "name": "read", "args": {"path": "one.txt"}},
            {"id": "two", "name": "read", "args": {"path": "two.txt"}},
        ]}},
        tool_result("one", first), tool_result("two", second),
    )
    result = offload_tool_outputs(items, tmp_path)
    assert [output.tool_call_id for output in result.outputs] == ["one", "two"]
    assert len({output.path for output in result.outputs}) == 2
    assert result.history[0].message["metadata"]["tool_calls"] == items[0].message["metadata"]["tool_calls"]
    assert [item.message["metadata"]["tool_call_id"] for item in result.history[1:]] == ["one", "two"]


def test_repeated_builds_do_not_duplicate_files(tmp_path):
    items = history(tool_result("call-1", "z" * 25_000))
    first = offload_tool_outputs(items, tmp_path)
    second = offload_tool_outputs(items, tmp_path)
    assert first.outputs[0].path == second.outputs[0].path
    assert len(list(tmp_path.iterdir())) == 1


def test_offload_recomputes_budget_and_avoids_summary(tmp_path):
    calls = []

    async def summarize(messages):
        calls.append(messages)
        raise AssertionError("summary should not be needed after offload")

    async def exercise():
        manager = ContextManager(summarizer=summarize)
        async with await SessionStore(tmp_path).create() as session:
            await session.append_message({"role": "user", "content": "inspect the build log"}, commit_id="u1")
            await session.append_message({
                "role": "assistant", "content": "", "metadata": {"tool_calls": [
                    {"id": "log", "name": "read", "args": {"path": "build.log"}},
                ]},
            }, commit_id="a1")
            await session.append_message(tool_result("log", "failure line\n" * 2000), commit_id="t1")
            await session.append_message({"role": "assistant", "content": "The log is large."}, commit_id="a2")
            await session.append_message({"role": "user", "content": "continue"}, commit_id="u2")
            await session.append_message({"role": "assistant", "content": "ready"}, commit_id="a3")
            snapshot = await session.get_history()
            request = ContextRequest(
                model="fake", session_id=session.session_id, branch_id=snapshot.branch.branch_id,
                head_entry_id=snapshot.branch.head_entry_id, context_window=5000, max_output_tokens=200,
                messages=[entry.message for entry in snapshot.messages],
            )
            before = (tmp_path / f"{session.session_id}.jsonl").read_bytes()
            view = await manager.prepare(request, session=session)
            assert not view.compacted
            assert len(view.offloaded_outputs) == 1
            assert view.raw_request_chars > view.request_chars
            assert view.estimated_tokens < view.budget.soft_limit_tokens
            assert (tmp_path / f"{session.session_id}.jsonl").read_bytes() == before
        assert calls == []

    asyncio.run(exercise())


def test_offloaded_result_survives_restart(tmp_path):
    async def exercise():
        if os.name == "posix":
            tmp_path.chmod(0o755)
        store = SessionStore(tmp_path)
        manager = ContextManager()
        async with await store.create() as session:
            await session.append_message({"role": "user", "content": "read it"}, commit_id="u")
            await session.append_message({
                "role": "assistant", "content": "", "metadata": {"tool_calls": [
                    {"id": "big", "name": "read", "args": {"path": "big.txt"}},
                ]},
            }, commit_id="a")
            await session.append_message(tool_result("big", "payload\n" * 4000), commit_id="t")
            snapshot = await session.get_history()
            request = ContextRequest(
                model="fake", session_id=session.session_id, branch_id=snapshot.branch.branch_id,
                head_entry_id=snapshot.branch.head_entry_id, context_window=20_000, max_output_tokens=200,
                messages=[entry.message for entry in snapshot.messages],
            )
            first = await manager.prepare(request, session=session)
            path = first.offloaded_outputs[0].path
            session_id = session.session_id
            if os.name == "posix":
                Path(path).chmod(0o644)
        async with await store.open(session_id) as reopened:
            snapshot = await reopened.get_history()
            request = ContextRequest(
                model="fake", session_id=reopened.session_id, branch_id=snapshot.branch.branch_id,
                head_entry_id=snapshot.branch.head_entry_id, context_window=20_000, max_output_tokens=200,
                messages=[entry.message for entry in snapshot.messages],
            )
            restored = await manager.prepare(request, session=reopened)
            assert restored.offloaded_outputs[0].path == path
            assert Path(path).read_text(encoding="utf-8") == "payload\n" * 4000
            assert "End of preview" in restored.messages[-1]["content"]
            if os.name == "posix":
                assert Path(path).stat().st_mode & 0o777 == 0o600
                assert Path(path).parent.stat().st_mode & 0o777 == 0o700
                assert tmp_path.stat().st_mode & 0o777 == 0o755

    asyncio.run(exercise())


def test_disabled_policy_keeps_everything_inline(tmp_path):
    content = "y" * 25_000
    result = offload_tool_outputs(
        history(tool_result("call", content)), tmp_path, OffloadPolicy(enabled=False),
    )
    assert result.outputs == ()
    assert result.history[0].message["content"] == content
