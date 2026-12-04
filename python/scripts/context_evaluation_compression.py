"""Offline, reproducible context-compression and tool-offload measurement.

All token values come from MCode's TokenEstimator; no provider API is called.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import platform
import random
import statistics
import sys
import tempfile
from collections import defaultdict
from dataclasses import asdict
from pathlib import Path

from scripts.context_evaluation_data import SEED, efficiency_cases, extractive_summary

from mcode.context import ContextManager, ContextRequest
from mcode.context.estimator import approximate_tokens
from mcode.session import SessionStore

ROOT = Path(__file__).resolve().parents[1]
SYSTEM = "Continue the task using committed conversation evidence."
SCHEMA = {"name": "read", "description": "Read a local file", "parameters": {
    "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"],
}}


def msg(role, content, **metadata):
    return {"role": role, "content": content, **({"metadata": metadata} if metadata else {})}


def tool_call(call_id, path):
    return msg("assistant", "", tool_calls=[{"id": call_id, "name": "read", "args": {"path": path}}])


def tool_result(call_id, path, content):
    return msg(
        "tool", content, tool_call_id=call_id, tool_name="read", path=path, outcome="success",
    )


def request(messages, *, window=8192, output=512):
    return ContextRequest(
        model="offline-estimator", provider="offline", messages=messages, system_prompt=SYSTEM,
        tool_schemas=[{"type": "function", "function": SCHEMA}], context_window=window,
        max_output_tokens=output,
    )


def snapshot_request(snapshot, *, window=8192, output=512):
    return ContextRequest(
        model="offline-estimator", provider="offline",
        messages=[entry.message for entry in snapshot.messages], system_prompt=SYSTEM,
        tool_schemas=[{"type": "function", "function": SCHEMA}], context_window=window,
        max_output_tokens=output, session_id=snapshot.info.session_id,
        branch_id=snapshot.branch.branch_id, head_entry_id=snapshot.branch.head_entry_id,
    )


def summarizer():
    async def summarize(messages):
        payload = json.loads(messages[1]["content"])
        return extractive_summary(
            payload["history"], payload["previous_summary"], True, 600, approximate_tokens,
        )
    return summarize


async def seed_session(root, turns):
    store = SessionStore(root)
    session = await store.create()
    for turn_index, turn in enumerate(turns):
        for message_index, message in enumerate(turn):
            await session.append_message(message, commit_id=f"{turn_index}:{message_index}")
    return session


def full_stats(manager, snapshot):
    messages = [entry.message for entry in snapshot.messages]
    query = request(messages)
    chars = manager.estimator.count_chars(query, messages)
    return {"chars": chars, "tokens": manager.estimator.estimate(query, messages)}


def ratios(raw_tokens, baseline_tokens, after_tokens):
    return {
        "raw_tokens": raw_tokens,
        "summary_before_tokens": baseline_tokens,
        "after_tokens": after_tokens,
        "summary_ratio": 1 - after_tokens / baseline_tokens if baseline_tokens else None,
        "combined_ratio": 1 - after_tokens / raw_tokens if raw_tokens else None,
        "summary_saved_tokens": baseline_tokens - after_tokens,
        "combined_saved_tokens": raw_tokens - after_tokens,
    }


async def single_case(manager, work, name, category, turns, *, window=8192):
    session = await seed_session(work, turns)
    try:
        snapshot = await session.get_history()
        query = snapshot_request(snapshot, window=window)
        view = await manager.prepare(query, session=session, snapshot=snapshot)
        raw = full_stats(manager, snapshot)
        offloaded_tokens = view.offloaded_estimated_tokens
        baseline = offloaded_tokens if offloaded_tokens is not None else raw["tokens"]
        stats = ratios(raw["tokens"], baseline, view.estimated_tokens)
        offload_chars_saved = view.offloaded_chars_before - view.offloaded_chars_after
        record = {
            "name": name, "category": category, "turns": len(turns),
            "messages": len(snapshot.messages), "window": window,
            "raw_chars": raw["chars"], "raw_tokens": raw["tokens"],
            "compactions": int(view.compacted),
            "after_chars": view.request_chars, "after_tokens": view.estimated_tokens,
            **stats,
            "fits_budget": view.estimated_tokens <= view.budget.input_budget,
            "offload": {
                "files": len(view.offloaded_outputs),
                "tool_chars_before": view.offloaded_chars_before,
                "tool_chars_after": view.offloaded_chars_after,
                "tool_chars_saved": offload_chars_saved,
                "tool_ratio": 1 - view.offloaded_chars_after / view.offloaded_chars_before
                if view.offloaded_chars_before else None,
                "context_chars_saved": offload_chars_saved,
                "context_char_ratio": offload_chars_saved / raw["chars"] if raw["chars"] else None,
                "tokens_after_offload": offloaded_tokens,
                "tokens_saved": raw["tokens"] - offloaded_tokens if offloaded_tokens is not None else None,
                "token_ratio": 1 - offloaded_tokens / raw["tokens"] if offloaded_tokens is not None else None,
            },
            "warnings": list(view.warnings),
            "summary": None,
        }
        if view.compaction_entry_id:
            entry = next(entry for entry in (await session.get_history()).entries
                         if entry.entry_id == view.compaction_entry_id)
            record["summary"] = entry.summary
        return record
    finally:
        await session.close()


async def multi_compaction_case(manager, work, name, turns, *, window=2000):
    session = await seed_session(work, turns[:2])
    events = []
    try:
        for index, turn in enumerate(turns[2:], 2):
            for message_index, message in enumerate(turn):
                await session.append_message(message, commit_id=f"{index}:{message_index}")
            snapshot = await session.get_history()
            query = snapshot_request(snapshot, window=window)
            view = await manager.prepare(query, session=session, snapshot=snapshot)
            if view.compacted:
                events.append({
                    "at_turn": index + 1, "tokens_before": view.tokens_before_compaction,
                    "tokens_after": view.estimated_tokens,
                    "ratio": 1 - view.estimated_tokens / view.tokens_before_compaction,
                    "summary_chars": len(view.messages[0]["content"]),
                })
        snapshot = await session.get_history()
        raw = full_stats(manager, snapshot)
        query = snapshot_request(snapshot, window=window)
        view = await manager.prepare(query, session=session, snapshot=snapshot)
        stats = ratios(raw["tokens"], raw["tokens"], view.estimated_tokens)
        return {
            "name": name, "category": "multi-compaction", "turns": len(turns),
            "messages": len(snapshot.messages), "window": window,
            "raw_chars": raw["chars"], "raw_tokens": raw["tokens"],
            "compactions": len(events), "compaction_events": events,
            "after_chars": view.request_chars, "after_tokens": view.estimated_tokens,
            **stats, "fits_budget": view.estimated_tokens <= view.budget.input_budget,
            "offload": {"files": 0}, "warnings": list(view.warnings), "summary": None,
        }
    finally:
        await session.close()


async def continuation_case(manager, work, name, turns, *, window=2400):
    session = await seed_session(work, turns)
    try:
        snapshot = await session.get_history()
        first = await manager.prepare(
            snapshot_request(snapshot, window=window),
            session=session, snapshot=snapshot,
        )
        assert first.compacted
        extra = [
            [msg("user", "Continue with the next verification after compaction."),
             tool_call("post-read", "logs/after-compaction.log"),
             tool_result("post-read", "logs/after-compaction.log", "verification line\n" * 2500),
             msg("assistant", "The next verification is complete."),
             ],
            [msg("user", "Summarize the continuation."), msg("assistant", "Continuation succeeded.")],
        ]
        for turn_index, turn in enumerate(extra):
            for message_index, message in enumerate(turn):
                await session.append_message(message, commit_id=f"post:{turn_index}:{message_index}")
        snapshot = await session.get_history()
        second = await manager.prepare(
            snapshot_request(snapshot, window=window),
            session=session, snapshot=snapshot,
        )
        raw = full_stats(manager, snapshot)
        return {
            "name": name, "category": "post-compaction-continuation",
            "turns": len(turns) + len(extra), "messages": len(snapshot.messages), "window": window,
            "raw_chars": raw["chars"], "raw_tokens": raw["tokens"],
            "compactions": int(first.compacted) + int(second.compacted),
            "after_chars": second.request_chars, "after_tokens": second.estimated_tokens,
            **ratios(raw["tokens"], raw["tokens"], second.estimated_tokens),
            "fits_budget": second.estimated_tokens <= second.budget.input_budget,
            "offload": {"files": len(second.offloaded_outputs)},
            "continuation_succeeded": True, "continuation_compacted": second.compacted,
            "warnings": list(second.warnings), "summary": None,
        }
    finally:
        await session.close()


def large_tool_turns(count=4, size=30_000):
    rng = random.Random(SEED + 900)
    turns = []
    for index in range(count):
        path = f"logs/worker-{index}.log"
        body = "\n".join(f"line {line}: " + "x" * 80 for line in range(size // 85))
        turns.append([
            msg("user", f"Inspect worker log {index}."),
            tool_call(f"read-{index}", path),
            tool_result(f"read-{index}", path, body),
            msg("assistant", f"Worker {index} log reviewed; retry the failing batch."),
        ])
    for index in range(6):
        turns.append([msg("user", f"Continue step {index}. " + " ".join(rng.choices("a b c d".split(), k=120))),
                      msg("assistant", "Progress recorded.")])
    return turns


def multi_turns(count=36):
    turns = []
    for index in range(count):
        turns.append([msg("user", f"checkpoint {index} " + "step " * 180),
                      msg("assistant", "completed " + "done " * 30)])
    return turns


def aggregate(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row["category"]].append(row)
    result = {}
    for category, items in sorted(groups.items()):
        result[category] = {
            "cases": len(items),
            "raw_tokens": sum(item["raw_tokens"] for item in items),
            "after_tokens": sum(item["after_tokens"] for item in items),
            "summary_before_tokens": sum(item["summary_before_tokens"] for item in items),
            "mean_summary_ratio": statistics.mean(item["summary_ratio"] for item in items),
            "mean_combined_ratio": statistics.mean(item["combined_ratio"] for item in items),
            "offload_saved_tokens": sum(item["offload"].get("tokens_saved") or 0 for item in items),
            "compactions": sum(item["compactions"] for item in items),
        }
        result[category]["aggregate_summary_ratio"] = (
            1 - result[category]["after_tokens"] / result[category]["summary_before_tokens"]
            if result[category]["summary_before_tokens"] else None
        )
        result[category]["aggregate_combined_ratio"] = (
            1 - result[category]["after_tokens"] / result[category]["raw_tokens"]
            if result[category]["raw_tokens"] else None
        )
    return result


async def run(output):
    with tempfile.TemporaryDirectory(prefix="mcode-compression-") as temp:
        root = Path(temp)
        manager = ContextManager(summarizer=summarizer())
        rows = []
        for index, case in enumerate(efficiency_cases()):
            category = "normal-dialogue" if case.name == "10k-dialogue" else (
                "long-text" if case.name == "50k-text" else "tool-heavy")
            rows.append(await single_case(manager, root / f"single-{index}", case.name, category, case.turns))
        rows.append(await single_case(
            manager, root / "large-tools", "large-tool-results", "large-tool-results", large_tool_turns(),
        ))
        rows.append(await multi_compaction_case(manager, root / "multi", "multi-compaction", multi_turns()))
        rows.append(await continuation_case(
            manager, root / "continuation", "post-compaction-continuation", multi_turns(10)[:10],
        ))
        report = {
            "schema_version": 1,
            "dataset_sha256": hashlib.sha256(json.dumps(
                {"seed": SEED, "large": large_tool_turns(), "multi": multi_turns(),
                 "continuation": multi_turns(10)[:10]}, sort_keys=True,
            ).encode()).hexdigest(),
            "source": "MCode TokenEstimator (serialized-chars-v1, calibrated offline); deterministic extractive summarizer",
            "provider_usage": None,
            "environment": {"python": sys.version, "platform": platform.platform()},
            "config": {"system": SYSTEM, "tool_schema": SCHEMA, "summary_max_tokens": 600},
            "cases": rows,
            "aggregate": aggregate(rows),
        }
        output.parent.mkdir(parents=True, exist_ok=True)
        pending = output.with_suffix(".tmp")
        pending.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        pending.replace(output)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = asyncio.run(run(args.output))
    print(json.dumps({"aggregate": report["aggregate"], "cases": [
        {"name": row["name"], "category": row["category"], "raw_tokens": row["raw_tokens"],
         "after_tokens": row["after_tokens"], "summary_ratio": row["summary_ratio"],
         "combined_ratio": row["combined_ratio"], "compactions": row["compactions"],
         "offload_saved_tokens": row["offload"].get("tokens_saved")}
        for row in report["cases"]
    ]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()