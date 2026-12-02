"""对照同一模拟运行在启用和禁用 Trace 时的本机耗时。"""

import argparse
import asyncio
import json
import math
import statistics
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from mcode.core.tools.dispatcher import PermissionDecision
from mcode.harness.run import Harness, RunStatus
from mcode.harness.trace import RunTracer
from my_agent_llm import Message, StreamDoneEvent, TextDeltaEvent


class Provider:
    async def astream_events(self, messages, *, tools=None, signal=None):
        message = Message(role="assistant", content="complete")
        for _ in range(100):
            yield TextDeltaEvent("x", message)
        yield StreamDoneEvent(message, usage={"prompt_tokens": 10, "completion_tokens": 100})


class Gate:
    async def authorize(self, tool, args, context, *, on_waiting):
        return PermissionDecision("deny")


async def benchmark(root: Path, runs: int) -> dict:
    tracer = RunTracer(root)
    active = False

    def on_event(event) -> None:
        if active:
            tracer.observe(event, run_id=harness.state.run_id)

    harness = Harness(Provider(), permission_gate=Gate(), observers=(on_event,))
    samples = {False: [], True: []}
    for index in range(runs + 2):
        for active in (bool(index % 2), not bool(index % 2)):
            start = perf_counter()
            outcome = await harness.run("benchmark")
            elapsed = (perf_counter() - start) * 1000
            assert outcome.state.status == RunStatus.COMPLETED
            if index >= 2:
                samples[active].append(elapsed)
    tracer.close()

    def stats(values: list[float]) -> dict:
        return {
            "p50": round(statistics.median(values), 3),
            "p95": round(sorted(values)[math.ceil(len(values) * 0.95) - 1], 3),
        }

    return {"runs_per_mode": runs, "stream_deltas_per_run": 100,
            "disabled_ms": stats(samples[False]), "enabled_ms": stats(samples[True])}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=100)
    options = parser.parse_args()
    if options.runs < 1:
        parser.error("--runs must be positive")
    with TemporaryDirectory(prefix="mcode-trace-benchmark-") as temp:
        print(json.dumps(asyncio.run(benchmark(Path(temp), options.runs)), indent=2))


if __name__ == "__main__":
    main()
