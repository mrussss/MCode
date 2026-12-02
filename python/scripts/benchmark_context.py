"""分别测量 1 万与 5 万条消息压缩前后的上下文准备成本。"""

import argparse
import asyncio
import json
import math
import statistics
import tempfile
import tracemalloc
from copy import deepcopy
from pathlib import Path
from time import perf_counter

from mcode.context import ContextManager, ContextRequest
from mcode.context.bridge import bind_history
from mcode.context.builder import complete_exchanges
from mcode.context.compaction import SUMMARY_FIELDS, summary_message
from mcode.session import CompactionData, SessionStore
from mcode.session.jsonl import JsonlSessionStorage
from mcode.session.models import MessageEntry, SessionCreated, new_id
from my_agent_llm import Message


async def seed(root: Path, count: int) -> str:
    session_id, branch_id = new_id(), new_id()
    log = JsonlSessionStorage(root / f"{session_id}.jsonl", writer=True)
    try:
        log.create(SessionCreated(session_id=session_id, branch_id=branch_id, title="Benchmark").model_dump(mode="json"))
        records = []
        parent_id = None
        for index in range(count):
            entry = MessageEntry(
                session_id=session_id, branch_id=branch_id, parent_id=parent_id, sequence=index,
                commit_id=f"message:{index}",
                message={"role": ("assistant" if index % 2 else "user"), "content": f"A short message {index}."},
            )
            parent_id = entry.entry_id
            records.append(entry.model_dump(mode="json"))
        await log.append_batch(records)
    finally:
        await log.close()
    return session_id


def summary(samples: list[float]) -> dict[str, float]:
    ordered = sorted(samples)
    return {
        "p50_ms": round(statistics.median(ordered) * 1000, 3),
        "p95_ms": round(ordered[math.ceil(len(ordered) * 0.95) - 1] * 1000, 3),
    }


async def measure(session, manager: ContextManager, rounds: int, memory: bool) -> dict:
    initial = await session.get_history()
    history = [Message.model_validate(entry.message) for entry in initial.messages]

    def request(snapshot) -> ContextRequest:
        return ContextRequest(
            model="benchmark", context_window=4_000_000, max_output_tokens=100,
            session_id=session.session_id, branch_id=snapshot.branch.branch_id,
            head_entry_id=snapshot.branch.head_entry_id, messages=[item.model_dump(mode="json") for item in history],
        )

    async def prepare():
        snapshot = await session.get_history()
        view = await manager.prepare(request(snapshot), session=session, snapshot=snapshot)
        return [Message.model_validate(item) for item in view.messages]

    await prepare()
    totals = []
    for _ in range(rounds):
        start = perf_counter()
        view = await prepare()
        totals.append(perf_counter() - start)

    # 以下为分项测量，独立计时，避免改变总耗时的执行路径。
    stage_names = ("history_path", "snapshot", "serialize_request", "bind", "tool_groups", "budget_and_view")
    stages = {stage: [] for stage in stage_names}
    for _ in range(rounds):
        start = perf_counter()
        session._tree.path(initial.branch.head_entry_id)
        stages["history_path"].append(perf_counter() - start)

        start = perf_counter()
        snapshot = await session.get_history()
        stages["snapshot"].append(perf_counter() - start)

        start = perf_counter()
        query = request(snapshot)
        stages["serialize_request"].append(perf_counter() - start)

        start = perf_counter()
        bound = bind_history(query, snapshot)
        stages["bind"].append(perf_counter() - start)

        start = perf_counter()
        visible, _ = complete_exchanges(bound.messages)
        stages["tool_groups"].append(perf_counter() - start)

        start = perf_counter()
        prefix = [summary_message(bound.compaction.summary)] if bound.compaction else []
        rendered = [*prefix, *(item.message for item in visible)]
        manager.budget.resolve(query)
        manager.estimator.estimate(query, rendered)
        [Message.model_validate(item) for item in deepcopy(rendered)]
        stages["budget_and_view"].append(perf_counter() - start)

    report = {
        "model_messages": len(view), "prepare": summary(totals),
        "stages": {name: summary(samples) for name, samples in stages.items()},
    }
    if memory:
        tracemalloc.start()
        try:
            await prepare()
            report["peak_allocated_mib"] = round(tracemalloc.get_traced_memory()[1] / (1024 * 1024), 2)
        finally:
            tracemalloc.stop()
    return report


async def benchmark(counts: list[int], rounds: int, memory: bool) -> list[dict]:
    reports = []
    for count in counts:
        with tempfile.TemporaryDirectory(prefix="mcode-context-") as temp:
            root = Path(temp)
            session_id = await seed(root, count)
            async with await SessionStore(root).open(session_id) as session:
                manager = ContextManager()
                before = await measure(session, manager, rounds, memory)
                snapshot = await session.get_history()
                messages = snapshot.messages
                retain = min(100, count - 1)
                cut = count - retain
                await session.append_compaction(CompactionData(
                    source_head_entry_id=messages[-1].entry_id, covered_through_entry_id=messages[cut - 1].entry_id,
                    retained_tail_entry_ids=tuple(entry.entry_id for entry in messages[cut:]),
                    summary={field: "Benchmark summary." for field in SUMMARY_FIELDS}, model="benchmark",
                    prompt_version="benchmark", estimator_version=manager.estimator.version,
                    input_tokens_before=count * 10, input_tokens_after=retain * 10,
                ))
                after = await measure(session, manager, rounds, memory)
            reports.append({"history_messages": count, "before": before, "after": after})
    return reports


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--messages", type=int, nargs="+", default=[10_000, 50_000])
    parser.add_argument("--rounds", type=int, default=7)
    parser.add_argument("--memory", action="store_true")
    args = parser.parse_args()
    if min(args.messages) < 2 or args.rounds < 1:
        parser.error("Benchmark requires at least two messages and one round")
    print(json.dumps(asyncio.run(benchmark(args.messages, args.rounds, args.memory)), indent=2))


if __name__ == "__main__":
    main()
