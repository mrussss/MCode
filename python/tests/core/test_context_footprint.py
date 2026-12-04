import asyncio
import json

from mcode.context import ContextManager, ContextRequest
from mcode.context.builder import ContextMessage
from mcode.context.compaction import SUMMARY_FIELDS
from mcode.context.footprint import extract_file_operations
from mcode.session import SessionStore


def message(value):
    return ContextMessage(value)


def call(name, call_id, **args):
    return {"role": "assistant", "content": "", "metadata": {"tool_calls": [
        {"id": call_id, "name": name, "args": args},
    ]}}


def result(call_id, text="ok"):
    return {"role": "tool", "content": text, "metadata": {"tool_call_id": call_id, "tool_name": "read"}}


def request(snapshot, *, window=4000):
    return ContextRequest(
        model="fake", session_id=snapshot.info.session_id, branch_id=snapshot.branch.branch_id,
        head_entry_id=snapshot.branch.head_entry_id, context_window=window, max_output_tokens=100,
        messages=[entry.message for entry in snapshot.messages],
    )


def summarizer():
    async def summarize(messages):
        return json.dumps({key: "fact" for key in SUMMARY_FIELDS})
    return summarize


def test_extracts_read_and_modified_paths_with_deduplication():
    operations = extract_file_operations([
        message(call("read", "r1", path="src/a.py")),
        message(call("read", "r2", file_path="./src/a.py")),
        message(call("view", "r3", path="src/b.py")),
        message(call("write", "w1", path="src/c.py")),
        message(call("edit", "w2", path="src/c.py")),
        message(call("bash", "b1", command="cat src/secret.py")),
        message(call("read", "r4", path="")),
    ])
    assert operations.read == ("src/a.py", "src/b.py")
    assert operations.modified == ("src/c.py",)


def test_extraction_accepts_json_arguments_and_function_shape():
    operations = extract_file_operations([
        message({"role": "assistant", "content": "", "metadata": {"tool_calls": [{
            "id": "one", "function": {"name": "read", "arguments": '{"file": "docs/readme.md"}'},
        }]}}),
        message({"role": "assistant", "content": "", "metadata": {"tool_calls": [{
            "id": "two", "name": "write", "args": {"filename": "out.txt"},
        }]}}),
    ])
    assert operations.read == ("docs/readme.md",)
    assert operations.modified == ("out.txt",)


def test_extraction_inherits_previous_summary_blocks():
    previous = {"critical_context": "<read-files>\nold.py\n</read-files>\n<modified-files>\nout.py\n</modified-files>"}
    operations = extract_file_operations([message(call("read", "r", path="new.py"))], previous)
    assert operations.read == ("old.py", "new.py")
    assert operations.modified == ("out.py",)


def test_footprint_is_persisted_in_critical_context_and_survives_restart(tmp_path):
    async def exercise():
        store = SessionStore(tmp_path)
        manager = ContextManager(summarizer=summarizer())
        async with await store.create() as session:
            await session.append_message({"role": "user", "content": "inspect " * 120}, commit_id="u1")
            await session.append_message({
                "role": "assistant", "content": "", "metadata": {"tool_calls": [
                    {"id": "r", "name": "read", "args": {"path": "src/a.py"}},
                    {"id": "w", "name": "edit", "args": {"path": "src/b.py"}},
                ]},
            }, commit_id="a1")
            await session.append_message(result("r"), commit_id="t1")
            await session.append_message(result("w"), commit_id="t2")
            await session.append_message({"role": "assistant", "content": "done " * 100}, commit_id="a2")
            for index in range(3):
                await session.append_message({"role": "user", "content": "later " * 80}, commit_id=f"u{index + 2}")
                await session.append_message({"role": "assistant", "content": "ok " * 80}, commit_id=f"a{index + 3}")
            snapshot = await session.get_history()
            view = await manager.compact(request(snapshot), session=session)
            assert view.compacted
            record = (await session.get_history()).entries[-1]
            critical = record.summary["critical_context"]
            assert "<read-files>\nsrc/a.py\n</read-files>" in critical
            assert "<modified-files>\nsrc/b.py\n</modified-files>" in critical
            session_id = session.session_id

        async with await store.open(session_id) as reopened:
            snapshot = await reopened.get_history()
            restored = await manager.prepare(request(snapshot, window=20_000), session=reopened)
            assert restored.compaction_entry_id is not None
            summary_text = restored.messages[0]["content"]
            assert "src/a.py" in summary_text and "src/b.py" in summary_text

    asyncio.run(exercise())


def test_footprint_inherits_across_compactions_without_duplicates(tmp_path):
    async def exercise():
        manager = ContextManager(summarizer=summarizer())
        async with await SessionStore(tmp_path).create() as session:
            await session.append_message({"role": "user", "content": "start " * 100}, commit_id="u1")
            await session.append_message(call("read", "r1", path="src/first.py"), commit_id="a1")
            await session.append_message(result("r1"), commit_id="t1")
            await session.append_message({"role": "assistant", "content": "ok " * 80}, commit_id="a2")
            for index in range(3):
                await session.append_message({"role": "user", "content": "filler " * 90}, commit_id=f"u{index + 2}")
                await session.append_message({"role": "assistant", "content": "ok " * 80}, commit_id=f"a{index + 3}")
            first = await manager.compact(request(await session.get_history()), session=session)
            assert first.compacted

            await session.append_message(call("edit", "w1", path="src/second.py"), commit_id="a6")
            await session.append_message(result("w1"), commit_id="t2")
            await session.append_message({"role": "assistant", "content": "changed " * 80}, commit_id="a7")
            for index in range(3):
                await session.append_message({"role": "user", "content": "again " * 90}, commit_id=f"u{index + 5}")
                await session.append_message({"role": "assistant", "content": "ok " * 80}, commit_id=f"a{index + 8}")
            second = await manager.compact(request(await session.get_history()), session=session)
            assert second.compacted
            record = (await session.get_history()).entries[-1]
            critical = record.summary["critical_context"]
            assert critical.count("src/first.py") == 1
            assert critical.count("src/second.py") == 1
            assert "<read-files>\nsrc/first.py\n</read-files>" in critical
            assert "<modified-files>\nsrc/second.py\n</modified-files>" in critical

    asyncio.run(exercise())


def test_footprint_is_isolated_between_branches(tmp_path):
    async def exercise():
        manager = ContextManager(summarizer=summarizer())
        async with await SessionStore(tmp_path).create() as session:
            await session.append_message({"role": "user", "content": "base " * 100}, commit_id="u1")
            await session.append_message(call("read", "r0", path="shared.py"), commit_id="a0")
            await session.append_message(result("r0"), commit_id="t0")
            await session.append_message({"role": "assistant", "content": "base " * 100}, commit_id="a1")
            base = (await session.get_history()).branch.head_entry_id
            await session.append_message({"role": "user", "content": "main " * 120}, commit_id="u2")
            await session.append_message(call("write", "w1", path="main-only.py"), commit_id="a2")
            await session.append_message(result("w1"), commit_id="t1")
            await session.append_message({"role": "assistant", "content": "main " * 100}, commit_id="a3")
            for index in range(2):
                await session.append_message({"role": "user", "content": "tail " * 90}, commit_id=f"u{index + 3}")
                await session.append_message({"role": "assistant", "content": "ok " * 80}, commit_id=f"a{index + 4}")
            await manager.compact(request(await session.get_history(), window=2000), session=session)
            main_critical = (await session.get_history()).entries[-1].summary["critical_context"]
            assert "main-only.py" in main_critical

            other = await session.fork(base, "other")
            await session.switch_branch(other.branch_id)
            snapshot = await session.get_history()
            view = await manager.prepare(request(snapshot, window=20_000), session=session)
            assert view.compaction_entry_id is None
            await session.append_message({"role": "user", "content": "branch " * 120}, commit_id="u9")
            await session.append_message(call("edit", "w2", path="branch-only.py"), commit_id="a9")
            await session.append_message(result("w2"), commit_id="t9")
            await session.append_message({"role": "assistant", "content": "branch " * 100}, commit_id="a10")
            for index in range(2):
                await session.append_message({"role": "user", "content": "tail " * 90}, commit_id=f"u{index + 10}")
                await session.append_message({"role": "assistant", "content": "ok " * 80}, commit_id=f"a{index + 11}")
            await manager.compact(request(await session.get_history(), window=2000), session=session)
            branch_critical = (await session.get_history()).entries[-1].summary["critical_context"]
            assert "shared.py" in branch_critical
            assert "branch-only.py" in branch_critical
            assert "main-only.py" not in branch_critical

    asyncio.run(exercise())