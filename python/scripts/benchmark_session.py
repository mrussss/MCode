"""Measure a 10,000-message conversation on the local filesystem."""

import argparse
import asyncio
import json
import statistics
import tempfile
from pathlib import Path
from time import perf_counter

from mcode.session import SessionStore
from mcode.session.jsonl import JsonlSessionStorage
from mcode.session.store import decode_records
from mcode.session.tree import SessionTree


def milliseconds(seconds: float) -> float:
    return round(seconds * 1000, 3)


async def benchmark(root: Path, count: int) -> dict:
    store = SessionStore(root / "individual")
    samples = []
    async with await store.create("Benchmark") as session:
        session_id = session.session_id
        for index in range(count):
            message = {"role": "user" if index % 2 == 0 else "assistant", "content": f"message {index}"}
            start = perf_counter()
            await session.append_message(message, commit_id=f"message:{index}", sequence=index)
            samples.append(perf_counter() - start)

    storage = JsonlSessionStorage(store.root / f"{session_id}.jsonl")
    raw = await storage.read_all()
    await storage.close()

    alternate = SessionStore(root / "batch")
    batch_storage = JsonlSessionStorage(alternate.root / f"{session_id}.jsonl", writer=True)
    try:
        batch_storage.create(raw[0])
        start = perf_counter()
        await batch_storage.append_batch(raw[1:])
        batch_elapsed = perf_counter() - start
    finally:
        await batch_storage.close()

    decoded = decode_records(raw)
    start = perf_counter()
    tree = SessionTree(session_id, decoded)
    tree_elapsed = perf_counter() - start
    assert len(tree.entries) == count

    start = perf_counter()
    async with await alternate.open(session_id) as loaded:
        load_elapsed = perf_counter() - start
        assert len((await loaded.get_history()).messages) == count

    return {
        "messages": count,
        "individual_append_median_ms": milliseconds(statistics.median(samples)),
        "individual_append_p95_ms": milliseconds(sorted(samples)[int((count - 1) * 0.95)]),
        "individual_append_total_ms": milliseconds(sum(samples)),
        "batch_append_total_ms": milliseconds(batch_elapsed),
        "full_writable_open_ms": milliseconds(load_elapsed),
        "tree_replay_ms": milliseconds(tree_elapsed),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--messages", type=int, default=10000)
    args = parser.parse_args()
    if args.messages < 1:
        parser.error("--messages must be positive")
    with tempfile.TemporaryDirectory(prefix="mcode-session-benchmark-") as temp:
        print(json.dumps(asyncio.run(benchmark(Path(temp), args.messages)), indent=2))


if __name__ == "__main__":
    main()
