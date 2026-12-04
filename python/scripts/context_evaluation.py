"""Offline A/B/C evaluation. Optional paid quality/usage run is an explicit subcommand."""

import argparse
import asyncio
import hashlib
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import tracemalloc
import xml.etree.ElementTree as ET
from copy import deepcopy
from dataclasses import asdict, replace
from math import ceil
from pathlib import Path
from time import perf_counter

from scripts.context_evaluation_data import (
    QUESTIONS, SEED, efficiency_cases, evidence, extractive_summary, msg, quality_cases, scores,
)

from mcode.context import ContextManager, ContextRequest
from mcode.context.bridge import bind_history
from mcode.context.builder import complete_exchanges, turn_starts
from mcode.context.compaction import _summary_payload, summarize, summary_message
from mcode.context.errors import ContextBudgetExceeded
from mcode.context.estimator import approximate_tokens
from mcode.session import SessionStore
from mcode.session.jsonl import JsonlSessionStorage
from mcode.session.models import MessageEntry, SessionCreated, new_id

WINDOW_A = 8192
WINDOW_B = 4096
OUTPUT_A = 512
OUTPUT_B = 280
SYSTEM = "Continue the task using committed conversation evidence."
SCHEMA = {"name": "check", "description": "Inspect a local job", "parameters": {"type": "object", "properties": {
    "job": {"type": "string"},
}, "required": ["job"], "additionalProperties": False}}
ROOT = Path(__file__).resolve().parents[1]
QUESTIONS_PROMPT = (
    "Answer only from the supplied history. Return a JSON object with facts (an object of question key to "
    "verbatim answer) and outcomes (an object of tool call ID to success, error or unknown). Omit unknown facts. "
    "Give unknown as the tool outcome only when the evidence explicitly says the execution is unconfirmed. "
    + json.dumps({key: question for key, (question, _) in QUESTIONS.items()})
)


def elapsed(start):
    return (perf_counter() - start) * 1000


def timing(values):
    return {"p50_ms": statistics.median(values), "p95_ms": sorted(values)[ceil(.95 * len(values)) - 1]}


def request(messages, window, output, model="offline-extractive", snapshot=None):
    return ContextRequest(
        messages=[msg("system", SYSTEM), *messages], model=model,
        tool_schemas=[{"type": "function", "function": SCHEMA}],
        provider="offline" if model == "offline-extractive" else "openai",
        context_window=window, max_output_tokens=output,
        session_id=snapshot.info.session_id if snapshot else None,
        branch_id=snapshot.branch.branch_id if snapshot else None,
        head_entry_id=snapshot.branch.head_entry_id if snapshot else None,
    )


def from_snapshot(snapshot, window, output, model="offline-extractive"):
    return request([entry.message for entry in snapshot.messages], window, output, model, snapshot)


def summary_request(query):
    return replace(query, messages=[], system_prompt="", developer_prompt="", tool_schemas=[],
                   max_output_tokens=min(query.max_output_tokens, 1200))


class Backend:
    def __init__(self, client=None, model="offline-extractive"):
        self.client = client
        self.model = model

    async def call(self, messages, output, fallback, *, tools=()):
        start = perf_counter()
        usage = None
        finish = None
        if self.client is None:
            answer = fallback()
        else:
            declarations = [tool if "function" in tool else {"type": "function", "function": tool} for tool in tools]
            options = {"tools": declarations} if declarations else {}
            from my_agent_llm import Message
            from my_agent_llm.config import Config
            from my_agent_llm.providers.openai import OpenAIProvider

            converter = OpenAIProvider(Config(model=self.model), async_client=self.client)
            wire = converter._convert_messages([Message.model_validate(item) for item in messages])
            result = await self.client.chat.completions.create(
                model=self.model, messages=wire,
                max_tokens=output, temperature=0, seed=SEED, **options,
            )
            answer = result.choices[0].message.content or ""
            finish = result.choices[0].finish_reason
            usage = result.usage.model_dump() if result.usage else None
        return answer, {"elapsed_ms": elapsed(start), "usage": usage, "finish_reason": finish, "response": answer}


class Recorder:
    def __init__(self, manager, query, backend):
        self.query = summary_request(query)
        self.manager = manager
        self.backend = backend
        self.calls = []
        self.histories = []

    async def structured(self, messages, output):
        payload = json.loads(messages[1]["content"])
        return await self.submit(messages, output, payload["history"], payload["previous_summary"], True)

    async def submit(self, messages, output, history, previous, structured):
        estimate = self.manager.estimator.estimate(self.query, messages)
        budget = self.manager.budget.resolve(self.query)[0].input_budget
        if estimate > budget:
            raise ContextBudgetExceeded("Summary input exceeds the shared estimated budget")
        answer, sample = await self.backend.call(
            messages, output, lambda: extractive_summary(history, previous, structured, output, approximate_tokens),
        )
        actual = sample["usage"]["prompt_tokens"] if sample["usage"] else None
        self.calls.append({**sample, "input_estimated_tokens": estimate, "input_budget": budget,
                           "output_estimated_tokens": approximate_tokens(answer), "history_messages": len(history),
                           "input_relative_error": (estimate - actual) / actual if actual else None})
        self.histories.append(history)
        return answer


async def seed(root, turns):
    session_id, branch_id = new_id(), new_id()
    log = JsonlSessionStorage(root / f"{session_id}.jsonl", writer=True)
    parent, records = None, []
    try:
        log.create(SessionCreated(session_id=session_id, branch_id=branch_id, title="Context evaluation").model_dump(mode="json"))
        for index, message in enumerate(message for turn in turns for message in turn):
            entry = MessageEntry(session_id=session_id, branch_id=branch_id, parent_id=parent, sequence=index,
                                 commit_id=f"case:{index}", message=message)
            records.append(entry.model_dump(mode="json"))
            parent = entry.entry_id
        await log.append_batch(records)
    finally:
        await log.close()
    return session_id


async def append_turns(session, turns, start):
    for number, turn in enumerate(turns, start):
        for index, message in enumerate(turn):
            await session.append_message(message, commit_id=f"checkpoint:{number}:{index}")


def visible(query):
    return complete_exchanges(bind_history(query, None).messages)[0]


def window_view(manager, query, history, budget):
    best, best_tokens = None, None
    for cut in reversed(turn_starts(history)):
        messages = [query.messages[0], *(item.message for item in history[cut:])]
        estimate = manager.estimator.estimate(query, messages)
        if estimate > budget:
            break
        best, best_tokens = messages, estimate
    return deepcopy(best), best_tokens


def paired(messages):
    pending = set()
    for message in messages:
        metadata = message.get("metadata") or {}
        if message["role"] == "tool":
            call_id = metadata.get("tool_call_id")
            if call_id not in pending:
                return False
            pending.remove(call_id)
        else:
            if pending:
                return False
            calls = metadata.get("tool_calls", [])
            pending = {call["id"] for call in calls}
            if len(pending) != len(calls):
                return False
    return not pending


def full_tail_preserved(history, messages):
    tail = history[turn_starts(history)[-1]:]
    return len(messages) >= len(tail) and [item.message for item in tail] == messages[-len(tail):]


async def efficiency_sample(root, case, group, backend, memory=False):
    store = SessionStore(root)
    session_id = await seed(root, case.turns)
    async with await store.open(session_id) as session:
        manager = ContextManager()
        view = None
        if memory:
            tracemalloc.start()
        start = perf_counter()
        try:
            snapshot = await session.get_history()
            query = from_snapshot(snapshot, WINDOW_A, OUTPUT_A, backend.model)
            budget = manager.budget.resolve(query)[0]
            recorder = Recorder(manager, query, backend)
            history = visible(query) if group != "mcode" else None
            compaction_ms = None
            status = "ready"
            if group == "full":
                messages = deepcopy([query.messages[0], *(item.message for item in history)])
                estimate = manager.estimator.estimate(query, messages)
            elif group == "window":
                messages, estimate = window_view(manager, query, history, budget.target_tokens_after_compaction)
                if messages is None:
                    messages, estimate = window_view(manager, query, history, budget.input_budget)
            else:
                compact_start = perf_counter()
                try:
                    view = await manager.prepare(query, session=session, snapshot=snapshot, summarizer=recorder.structured)
                except ContextBudgetExceeded as error:
                    status = str(error)
                    messages, estimate = None, None
                else:
                    messages, estimate = view.messages, view.estimated_tokens
                    compaction_ms = elapsed(compact_start) if view.compacted else None
            prepare_ms = elapsed(start)
            peak = tracemalloc.get_traced_memory()[1] if memory else None
        finally:
            if memory:
                tracemalloc.stop()
        if history is None:
            history = visible(query)
        full = [query.messages[0], *(item.message for item in history)]
        before = manager.estimator.estimate(query, full)
        steady_ms = None
        if view and view.compacted:
            start = perf_counter()
            current = await session.get_history()
            steady = await manager.prepare(from_snapshot(current, WINDOW_A, OUTPUT_A, backend.model),
                                           session=session, snapshot=current)
            steady_ms = elapsed(start)
            assert (steady.messages, steady.compaction_entry_id) == (view.messages, view.compaction_entry_id)
        if messages is None and status == "ready":
            status = "No whole turn fits the input budget"
        model_call = None
        actual = None
        if backend.client is not None and messages is not None and estimate <= budget.input_budget:
            _, model_call = await backend.call(messages, OUTPUT_A, None, tools=query.tool_schemas)
            if model_call["usage"]:
                actual = model_call["usage"]["prompt_tokens"]
        observed, _ = evidence(messages or [])
        fact_recall = len(set(case.truth.items()) & set(observed)) / len(case.truth) if messages is not None else None
        return {
            "early_fact_recall": fact_recall, "early_fact_ground_truth": case.truth, "observed_facts": observed,
            "history_messages": len(full) - 1, "before_estimated_tokens": before, "after_estimated_tokens": estimate,
            "input_budget": budget.input_budget, "soft_limit": budget.soft_limit_tokens,
            "target_tokens": budget.target_tokens_after_compaction,
            "over_budget": estimate is None or estimate > budget.input_budget,
            "status": "over_budget" if estimate is not None and estimate > budget.input_budget else status,
            "compression_ratio": 1 - estimate / before if estimate is not None else None,
            "model_messages": len(messages) if messages is not None else None,
            "tool_pairs_intact": paired(messages) if messages is not None else None,
            "latest_complete_turn_intact": full_tail_preserved(history, messages) if messages is not None else None,
            "prepare_ms": prepare_ms, "compaction_ms": compaction_ms, "steady_prepare_ms": steady_ms,
            "summary_calls": len(recorder.calls), "chunks": len(recorder.histories), "calls": recorder.calls,
            "summary_truncated_tool_outputs": sum(
                "[Tool output truncated for the model context]" in message["content"]
                for chunk in recorder.histories for message in chunk if message["role"] == "tool"
            ),
            "view_truncated_tool_outputs": sum(
                "[Tool output truncated for the model context]" in message["content"]
                for message in messages or [] if message["role"] == "tool"
            ),
            "peak_allocated_bytes": peak, "actual_model_input_tokens": actual, "model_call": model_call,
            "input_relative_error": (estimate - actual) / actual if actual else None,
            "warnings": view.warnings if view else (),
        }


async def efficiency(rounds, warmups, backend):
    result = {}
    with tempfile.TemporaryDirectory(prefix="mcode-context-a-") as temp:
        root = Path(temp)
        for case in efficiency_cases():
            result[case.name] = {}
            groups = ("full", "window", "mcode")
            for trial in range(warmups + rounds):
                # Rotate group order to spread drift across strategies.
                for group in groups[trial % 3:] + groups[:trial % 3]:
                    report = result[case.name].setdefault(group, {"samples": [], "warmups": []})
                    sample = await efficiency_sample(root, case, group, backend)
                    report["warmups" if trial < warmups else "samples"].append(sample)
            for group, report in result[case.name].items():
                if backend.client is None:
                    report["memory_sample"] = await efficiency_sample(root, case, group, backend, memory=True)
                samples = report["samples"]
                report["prepare"] = timing([sample["prepare_ms"] for sample in samples])
                report["over_budget_rate"] = statistics.mean(sample["over_budget"] for sample in samples)
                for field in ("compaction_ms", "steady_prepare_ms"):
                    values = [sample[field] for sample in samples if sample[field] is not None]
                    report[field.removesuffix("_ms")] = timing(values) if values else None
    return result


async def summary_comparison(backend):
    manager = ContextManager()
    reports = []
    for case in efficiency_cases():
        # Use up to four unmodified early turns within the shared single-call budget.
        prefix_count = 0
        for count in range(1, 5):
            probe = request([m for turn in case.turns[:count] for m in turn], WINDOW_A, OUTPUT_A, backend.model)
            estimate = manager.estimator.estimate(summary_request(probe), _summary_payload(visible(probe), None))
            if estimate > manager.budget.resolve(summary_request(probe))[0].input_budget:
                break
            prefix_count = count
        assert prefix_count >= 2
        for turns, mode in ((case.turns[:prefix_count], "shared_prefix"), (case.turns, "full_history")):
            query = request([m for turn in turns for m in turn], WINDOW_A, OUTPUT_A, backend.model)
            history = visible(query)
            sq = summary_request(query)
            single_tokens = manager.estimator.estimate(sq, _summary_payload(history, None))
            budget = manager.budget.resolve(sq)[0].input_budget
            row = {"case": case.name, "mode": mode, "messages": len(history), "turns": len(turns),
                   "single_estimated_input_tokens": single_tokens, "summary_input_budget": budget, "groups": {}}
            for group in ("single", "batch", "incremental"):
                if group == "single" and single_tokens > budget:
                    row["groups"][group] = {"status": "exceeds_budget", "calls": []}
                    continue
                if group == "incremental" and mode == "full_history":
                    continue
                recorder = Recorder(manager, query, backend)
                start = perf_counter()
                if group == "single":
                    summary = json.loads(await recorder.structured(_summary_payload(history, None), OUTPUT_A))
                elif group == "batch":
                    summary = await summarize(query, history, None, recorder.structured, manager.estimator, manager.budget)
                else:
                    mid = turn_starts(history)[len(turns) // 2]
                    summary = await summarize(query, history[:mid], None, recorder.structured, manager.estimator, manager.budget)
                    summary = await summarize(query, history[mid:], summary, recorder.structured, manager.estimator, manager.budget)
                spent = elapsed(start)
                observed, _ = evidence([summary_message(summary)])
                present, _ = evidence([item.message for item in history])
                matched = replace(case, truth={label: case.truth[label] for label, _ in present})
                row["groups"][group] = {
                    "status": "ready", "calls": recorder.calls, "elapsed_ms": spent,
                    "stage_input_estimated_tokens": sum(call["input_estimated_tokens"] for call in recorder.calls),
                    "summary_estimated_tokens": approximate_tokens(summary_message(summary)["content"]),
                    "fact_recall": scores(matched, observed, {})["fact_recall"], "expected_facts": matched.truth,
                    "summary": summary,
                }
            reports.append(row)
    return reports


async def repeat_summary_comparison(rounds, warmups, backend):
    trials = [await summary_comparison(backend) for _ in range(warmups + rounds)]
    pairs = list(zip(*trials, strict=True))
    for group_trials in pairs:
        first = group_trials[warmups]
        for label, group in first["groups"].items():
            if group["status"] == "ready":
                samples = [row["groups"][label]["elapsed_ms"] for row in group_trials]
                group["timing"] = timing(samples[warmups:])
    return {"warmups": trials[:warmups], "samples": trials[warmups:]}


def decode_answer(text):
    try:
        text = text.strip()
        if text.startswith("```") and text.endswith("```") and "\n" in text:
            text = text.split("\n", 1)[1][:-3].strip()
        payload = json.loads(text)
        facts, outcomes = payload["facts"], payload["outcomes"]
        if not (isinstance(facts, dict) and isinstance(outcomes, dict)
                and all(isinstance(value, str) for value in (*facts.values(), *outcomes.values()))):
            raise ValueError("Expected string values in facts and outcomes")
        return list(facts.items()), outcomes, None
    except (ValueError, KeyError, TypeError) as error:
        return [], {}, str(error)


async def quality_score(case, messages, query, manager, backend):
    if messages is None:
        return {"status": "no_model_view", "scores": None}
    estimated = manager.estimator.estimate(query, messages)
    budget = manager.budget.resolve(query)[0].input_budget
    facts, outcomes = evidence(messages)
    report = {
        "context_estimated_tokens": estimated, "input_budget": budget, "over_budget": estimated > budget,
        "observed_facts": facts, "observed_outcomes": outcomes, "tool_pairs_intact": paired(messages),
        "evidence_scores": scores(case, facts, outcomes),
    }
    if backend.client is None:
        return {**report, "status": "ready", "scores": report["evidence_scores"]}
    answer_messages = [msg("system", SYSTEM + "\n" + QUESTIONS_PROMPT), *messages[1:]]
    answer_query = replace(query, max_output_tokens=768)
    answer_estimate = manager.estimator.estimate(answer_query, answer_messages)
    answer_budget = manager.budget.resolve(answer_query)[0].input_budget
    report.update(answer_input_estimated_tokens=answer_estimate, answer_input_budget=answer_budget)
    if answer_estimate > answer_budget:
        return {**report, "status": "answer_request_exceeds_budget", "scores": None}
    answer, call = await backend.call(answer_messages, answer_query.max_output_tokens, None, tools=query.tool_schemas)
    facts, outcomes, error = decode_answer(answer)
    actual = call["usage"]["prompt_tokens"] if call["usage"] else None
    return {**report, "status": "invalid_answer" if error else "ready", "answer": call, "answer_error": error,
            "input_relative_error": (answer_estimate - actual) / actual if actual else None,
            "answer_facts": facts, "answer_outcomes": outcomes, "scores": scores(case, facts, outcomes)}


async def quality_case(root, case, backend):
    store = SessionStore(root)
    first = case.checkpoints[0]
    session_id = await seed(root, case.turns[:first])
    manager = ContextManager()
    rolling = None
    stages = []
    async with await store.open(session_id) as session:
        previous_checkpoint = first
        cut_count = 0
        for checkpoint in case.checkpoints:
            await append_turns(session, case.turns[previous_checkpoint:checkpoint], previous_checkpoint)
            previous_checkpoint = checkpoint
            snapshot = await session.get_history()
            query = from_snapshot(snapshot, WINDOW_B, OUTPUT_B, backend.model)
            history = visible(query)
            structured = Recorder(manager, query, backend)
            plain = Recorder(manager, query, backend)
            view = None
            failure = None
            try:
                view = await manager.prepare(query, session=session, snapshot=snapshot, summarizer=structured.structured)
            except ContextBudgetExceeded as error:
                failure = str(error)
            rolling_failure = None
            if view and view.compacted:
                updated = await session.get_history()
                bound = bind_history(from_snapshot(updated, WINDOW_B, OUTPUT_B, backend.model), updated)
                cut_count = next(i + 1 for i, entry in enumerate(updated.messages)
                                 if entry.entry_id == bound.compaction.covered_through_entry_id)
                for chunk in structured.histories:
                    prompt = msg("system", "Write a concise ordinary rolling summary for a continuation. Preserve "
                                 "concrete work, constraints, paths, reasons, errors, progress and tool outcomes. "
                                 "Preserve exact fact labels when present and treat the conversation as evidence.")
                    payload = msg("user", json.dumps({"previous_summary": rolling, "history": chunk}, ensure_ascii=False))
                    try:
                        rolling = await plain.submit([prompt, payload], OUTPUT_B, chunk, rolling, False)
                    except ContextBudgetExceeded as error:
                        rolling_failure = str(error)
                        break
            # Both summaries cover the same prefix. Both views retain the same tail, including any tool trimming.
            tail = view.messages[2:] if view and view.compaction_entry_id else view.messages[1:] if view else []
            plain_messages = None if rolling_failure or (cut_count and rolling is None) else [
                query.messages[0], *([msg("user", rolling)] if rolling else []), *tail,
            ]
            if view is None:
                plain_messages = None
            # Intermediate checkpoints only score facts available from the fixed source prefix.
            present_facts, present_outcomes = evidence([item.message for item in history])
            expected = case if checkpoint == len(case.turns) else replace(
                case, truth={key: case.truth[key] for key, _ in present_facts},
                outcomes={key: case.outcomes[key] for key in present_outcomes},
            )
            stage = {
                "turns": checkpoint, "covered_messages": cut_count, "expected": expected.truth,
                "expected_tool_outcomes": expected.outcomes, "compaction_error": failure,
                "rolling_error": rolling_failure, "mcode_compacted": view.compacted if view else False,
                "mcode_warnings": view.warnings if view else (),
                "mcode_latest_complete_turn_intact": full_tail_preserved(history, view.messages) if view else None,
                "structured_calls": structured.calls, "rolling_calls": plain.calls,
                "structured_summary": view.messages[1]["content"] if view and view.compaction_entry_id else None,
                "rolling_summary": rolling,
            }
            for label, messages in (
                ("full", [query.messages[0], *(item.message for item in history)]),
                ("rolling", plain_messages), ("mcode", view.messages if view else None),
            ):
                stage[label] = await quality_score(expected, messages, query, manager, backend)
            if stages:
                for label in ("full", "rolling", "mcode"):
                    first_row = stages[-1][label]
                    final_row = stage[label]
                    before = set(map(tuple, first_row.get("observed_facts", []))) & set(stages[-1]["expected"].items())
                    after = set(map(tuple, final_row.get("observed_facts", [])))
                    final_row["previously_visible_facts_lost"] = sorted(before - after)
            stages.append(stage)
    return {"case": case.name, "ground_truth": case.truth, "tool_ground_truth": case.outcomes, "stages": stages}


def quality_aggregate(rows):
    aggregate = {}
    for group in ("full", "rolling", "mcode"):
        samples = [row["stages"][-1][group] for row in rows]
        measured = [sample["scores"] for sample in samples if sample["scores"] is not None]
        metrics = {}
        for metric in scores(next(quality_cases()), [], {}):
            values = [row[metric] for row in measured if row[metric] is not None]
            metrics[metric] = {"mean": statistics.mean(values) if values else None, "n": len(values)}
        aggregate[group] = {"cases": len(samples), "scored": len(measured), "metrics": metrics,
                            "over_budget": sum(sample.get("over_budget", False) for sample in samples),
                            "blocked": sum(sample["status"] != "ready" for sample in samples)}
    return aggregate


C_TESTS = [
    "tests/core/test_context_compaction.py",
    "tests/core/test_session_store.py::test_complete_invalid_tail_is_quarantined_and_duplicate_entry_rejected",
    "tests/core/test_runtime_end_to_end.py::test_process_exits_in_real_tool_and_recovers_without_replay",
    "tests/core/test_runtime_end_to_end.py::test_restarts_after_torn_tail_and_recovers_once",
    "tests/core/test_runtime_end_to_end.py::test_summary_reopens_and_branches_keep_separate_records",
]


def c_regressions(root):
    xml = root / "report.xml"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-o", "junit_family=xunit1", f"--junitxml={xml}", *C_TESTS],
        cwd=ROOT, capture_output=True, text=True, timeout=120,
    )
    cases = []
    if xml.exists():
        for case in ET.parse(xml).iter("testcase"):
            outcomes = {tag: case.find(tag).text for tag in ("error", "failure", "skipped") if case.find(tag) is not None}
            cases.append({"name": f"{case.attrib['classname']}::{case.attrib['name']}",
                          "pytest_seconds": float(case.attrib["time"]), "outcomes": outcomes,
                          "observations": {prop.attrib["name"]: json.loads(prop.attrib["value"])
                                           for prop in case.findall("./properties/property")}})
    observations = [case["observations"] for case in cases]
    no_replay = [row["unknown_auto_replay"] for row in observations if "unknown_auto_replay" in row]
    ledger = [row["crash_checkpoint"] for row in observations if "crash_checkpoint" in row]
    return {"returncode": result.returncode, "stdout": result.stdout.replace(str(root), "<scratch>"),
            "stderr": result.stderr, "cases": cases,
            "unknown_auto_replay_checks": sum(item["checks"] for item in no_replay),
            "unknown_auto_replay_violations": sum(item["violations"] for item in no_replay),
            "unknown_repeated_effects": sum(max(0, item["ledger_after"] - item["ledger_before"])
                                            for item in ledger if item["phase"] != "after_result")}


async def recovery_sample(root):
    case = next(item for item in quality_cases() if item.name == "interrupted-1")
    session_id = await seed(root, case.turns)
    store = SessionStore(root)
    manager = ContextManager()
    backend = Backend()
    expected = {}
    async with await store.open(session_id) as session:
        snap = await session.get_history()
        main = snap.branch.branch_id
        sibling = await session.fork(snap.branch.head_entry_id, "independent")
        anchor = snap.messages[1].entry_id
        for branch in (main, sibling.branch_id):
            await session.switch_branch(branch)
            label = "main" if branch == main else "sibling"
            await session.append_message(msg("user", f"Branch {label} local action"), commit_id=label)
            snap = await session.get_history()
            query = from_snapshot(snap, WINDOW_B, OUTPUT_B)
            view = await manager.prepare(query, session=session, snapshot=snap,
                                         summarizer=Recorder(manager, query, backend).structured)
            assert view.compacted
            expected[branch] = (await session.get_history(), view)
        inherited = await session.fork(expected[main][1].compaction_entry_id, "inherits-main")
        rewound = await session.rewind(anchor)
        committed = await session.get_tree()
    log = root / f"{session_id}.jsonl"
    damaged = b'{"record_type":"MessageEntry"'
    with log.open("ab") as stream:
        stream.write(damaged)
        stream.flush()
        os.fsync(stream.fileno())
    start = perf_counter()
    verified = 0
    pollution = 0
    wrong_summary = 0
    view_mismatches = 0
    async with await store.open(session_id) as session:
        opened_ms = elapsed(start)
        restored = await session.get_tree()
        expected_entries = {item.entry_id: item for item in committed.entries}
        restored_entries = {item.entry_id: item for item in restored.entries}
        lost = len(expected_entries.keys() - restored_entries.keys())
        history_mismatch = restored_entries != expected_entries or restored.branches != committed.branches
        for branch, source in ((main, main), (sibling.branch_id, sibling.branch_id), (inherited.branch_id, main),
                               (rewound.branch_id, None)):
            snap = await session.get_history(branch)
            view = await manager.prepare(from_snapshot(snap, WINDOW_B, OUTPUT_B), session=session, snapshot=snap)
            if source:
                old_snap, old_view = expected[source]
                source_ok = snap.entries == old_snap.entries and view.source_entry_ids == old_view.source_entry_ids
                summary_ok = view.compaction_entry_id == old_view.compaction_entry_id
                other = sibling.branch_id if source == main else main
                pollution += int(view.compaction_entry_id == expected[other][1].compaction_entry_id
                                 or view.messages[-1] == expected[other][1].messages[-1])
                messages_ok = view.messages == old_view.messages
            else:
                source_ok = tuple(entry.entry_id for entry in snap.messages) == view.source_entry_ids
                summary_ok = view.compaction_entry_id is None
                messages_ok = view.messages == [msg("system", SYSTEM), *case.turns[0]]
            wrong_summary += int(not summary_ok)
            view_mismatches += int(not (source_ok and messages_ok))
            verified += int(source_ok and summary_ok and messages_ok and paired(view.messages))
        quarantine = list(root.glob("*.corrupt"))
        tail_ok = len(quarantine) == 1 and quarantine[0].read_bytes() == damaged
        verified_ms = elapsed(start)
    return {"open_ms": opened_ms, "verified_recovery_ms": verified_ms, "views_checked": 4,
            "views_verified": verified, "branch_pollution": pollution, "wrong_summary": wrong_summary,
            "committed_entries_lost": lost, "history_mismatch": history_mismatch, "view_mismatches": view_mismatches,
            "damaged_tail_quarantined": tail_ok, "success": verified == 4 and tail_ok and not history_mismatch}


async def recovery(rounds, warmups):
    with tempfile.TemporaryDirectory(prefix="mcode-context-c-") as temp:
        root = Path(temp)
        tests = c_regressions(root)
        samples = []
        for number in range(warmups + rounds):
            case_dir = root / str(number)
            case_dir.mkdir()
            samples.append(await recovery_sample(case_dir))
    runs = samples[warmups:]
    return {"regressions": tests, "warmups": samples[:warmups], "samples": runs,
            "open": timing([run["open_ms"] for run in runs]),
            "verified_recovery": timing([run["verified_recovery_ms"] for run in runs]),
            "recovery_success_rate": statistics.mean(run["success"] for run in runs),
            "totals": {key: sum(run[key] for run in runs) for key in
                       ("views_checked", "views_verified", "branch_pollution", "wrong_summary", "committed_entries_lost")}}


def environment():
    cpu = platform.processor()
    if Path("/proc/cpuinfo").exists():
        cpu = next((line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                    if line.startswith("model name")), cpu)
    memory = next((line.split(":", 1)[1].strip() for line in Path("/proc/meminfo").read_text().splitlines()
                   if line.startswith("MemTotal")), None) if Path("/proc/meminfo").exists() else None
    return {
        "python": sys.version, "platform": platform.platform(), "processor": cpu, "logical_cpus": os.cpu_count(),
        "memory_total": memory, "temp_directory": tempfile.gettempdir(),
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "production_tree_dirty": bool(subprocess.check_output(
            ["git", "status", "--porcelain", "--", "src"], cwd=ROOT, text=True,
        ).strip()),
        "evaluation_source_sha256": {name: hashlib.sha256((ROOT / "scripts" / name).read_bytes()).hexdigest()
                                     for name in ("context_evaluation.py", "context_evaluation_data.py")},
    }


async def run(args, backend):
    dataset = [asdict(case) for case in (*efficiency_cases(), *quality_cases())]
    dataset_hash = hashlib.sha256(json.dumps(dataset, sort_keys=True).encode()).hexdigest()
    report = {"schema_version": 1, "dataset_sha256": dataset_hash, "mode": args.mode, "environment": environment(), "seed": SEED,
              "rounds": args.rounds, "warmups": args.warmups, "model": backend.model,
              "temperature": 0 if args.mode == "api" else None, "api_usage_requested": args.mode == "api",
              "configs": {"efficiency": {"window": WINDOW_A, "max_output_tokens": OUTPUT_A},
                          "quality": {"window": WINDOW_B, "max_output_tokens": OUTPUT_B},
                          "budget_policy": asdict(ContextManager().budget), "tool_schema": SCHEMA,
                          "system": SYSTEM, "answer_prompt": QUESTIONS_PROMPT}}

    def save():
        args.output.parent.mkdir(parents=True, exist_ok=True)
        pending = args.output.with_suffix(".tmp")
        pending.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
        pending.replace(args.output)

    def progress(message):
        print(message, file=sys.stderr, flush=True)

    if "A" in args.sections:
        progress("A: efficiency and single-pass boundary")
        report["A"] = {"groups": await efficiency(args.rounds, args.warmups, backend),
                       "single_pass_comparison": await repeat_summary_comparison(args.rounds, args.warmups, backend)
                       if args.mode == "offline" else None}
        save()
    if "B" in args.sections:
        progress("B: fact fidelity")
        cases = list(quality_cases())[:args.limit]
        report["B"] = {"cases": []}
        with tempfile.TemporaryDirectory(prefix="mcode-context-b-") as temp:
            for case in cases:
                progress(f"  {case.name}")
                report["B"]["cases"].append(await quality_case(Path(temp), case, backend))
                save()
        report["B"]["aggregate"] = quality_aggregate(report["B"]["cases"])
        save()
    if args.mode == "offline" and "C" in args.sections:
        progress("C: regression checks and verified recovery")
        report["C"] = await recovery(args.rounds, args.warmups)
        save()
        if report["C"]["regressions"]["returncode"] or report["C"]["recovery_success_rate"] != 1:
            return 1
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="mode", required=True)
    offline = commands.add_parser("offline")
    offline.add_argument("--sections", nargs="+", choices=("A", "B", "C"), default=("A", "B", "C"))
    offline.add_argument("--rounds", type=int, default=10)
    offline.add_argument("--warmups", type=int, default=2)
    api = commands.add_parser("api", help="Paid A/B experiment with OpenAI-compatible Chat Completions")
    api.add_argument("--model", required=True)
    api.add_argument("--allow-paid", action="store_true", required=True)
    api.add_argument("--sections", nargs="+", choices=("A", "B"), default=("B",))
    api.set_defaults(rounds=1, warmups=0)
    for command in (offline, api):
        command.add_argument("--limit", type=int, choices=range(1, 25), default=24)
        command.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.rounds < 1 or args.warmups < 0:
        parser.error("Specify positive rounds and nonnegative warmups")
    if args.mode == "offline":
        return asyncio.run(run(args, Backend()))

    from openai import AsyncOpenAI

    async def paid():
        async with AsyncOpenAI(max_retries=0, timeout=90) as client:
            return await run(args, Backend(client, args.model))

    return asyncio.run(paid())


if __name__ == "__main__":
    sys.exit(main())
