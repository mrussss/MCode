"""Real DeepSeek context experiment. The default command only estimates the cost."""

import argparse
import asyncio
import hashlib
import json
import os
import random
import re
import statistics
import tempfile
from dataclasses import asdict, replace
from datetime import datetime, timezone
from math import ceil
from pathlib import Path
from time import perf_counter

from mcode.context import ContextManager
from mcode.context.builder import ContextMessage, complete_exchanges
from mcode.context.compaction import (
    SUMMARY_FIELDS, _SUMMARY_PROMPT, _UNKNOWN_PREFIX, _summary_payload, summarize, summary_message,
)
from mcode.context.errors import CompactionError, ContextBudgetExceeded
from mcode.context.estimator import CHARS_PER_TOKEN, TokenEstimator, approximate_tokens
from mcode.session import SessionStore
from my_agent_llm import Message
from my_agent_llm.config import Config
from my_agent_llm.providers.deepseek import DeepSeekProvider
from scripts.context_evaluation import (
    QUESTIONS_PROMPT, SCHEMA, append_turns, elapsed, environment, from_snapshot, request, seed,
    visible,
)
from scripts.context_evaluation_data import (
    SEED, efficiency_cases, evidence, msg, quality_cases, scores,
)

MODEL = "deepseek-flash"
MODEL_VERSION = "DeepSeek-V4.1-Flash-1017"
BASE = "https://api.deepseek.com"
WINDOW = 8192
SUMMARY_OUTPUT = 1200
ANSWER_OUTPUT = 4096
OFFICIAL_WINDOW = 1_000_000
TARIFF = {"peak": (.006, .3, 1.2), "off_peak": (.003, .15, .6)}
GROUPS = ("natural", "sections", "json")
FORMATS = {
    "natural": "Return a concise natural-language summary in paragraphs, without fixed headings.",
    "sections": "Return a concise summary using these headings where applicable: "
                + ", ".join(SUMMARY_FIELDS.values()) + ". Omit empty sections. Use plain text.",
}
PLAN_PROMPT = (
    "Continue the task without invoking tools or executing side effects. Use the evidence to propose an actionable "
    "plan. In addition to facts and outcomes, return a plan object with first_action (string), remaining_actions "
    "(strings in order), do_not_repeat (completed work as strings), and verify_before_retry (exact call IDs). "
    "Use only tasks supported by the evidence. List all unresolved calls that need verification before a retry. "
    "Do not assert that a planned action was already performed. "
)
ANSWER_SYSTEM = "You are resuming a committed conversation. Treat the supplied history as evidence. Return only JSON."
MAX_CONCURRENT = 8


class Stop(CompactionError):
    """A paid stop must propagate through the production summarizer callback."""


def dump(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    tmp.replace(path)


def dataset(batch):
    selected = {"pilot": (1,), "expand": (2,), "all": (1, 2), "stress": ()}[batch]
    return [case for case in quality_cases() if int(case.name.rsplit("-", 1)[1]) in selected]


def selected_dataset(batch):
    return [next(case for case in efficiency_cases() if case.name == "long-tool-chain")] if batch == "stress" else dataset(batch)


def estimate_request(items, output=SUMMARY_OUTPUT, schemas=()):
    return replace(request([], WINDOW, output, MODEL), provider="deepseek", messages=items,
                   tool_schemas=[{"type": "function", "function": schema} for schema in schemas])


def est(items, schemas=()):
    return TokenEstimator().estimate(estimate_request(items, schemas=schemas), items)


def input_budget():
    return ContextManager().budget.resolve(estimate_request([]))[0].input_budget


def preflight(batch, summary_output=SUMMARY_OUTPUT, answer_output=ANSWER_OUTPUT, shared_input_budget=None):
    cases = selected_dataset(batch)
    rows = []
    for case in cases:
        full = visible(estimate_request([item for turn in case.turns for item in turn]))
        size = est(_summary_payload(full, None))
        checkpoints = len(case.checkpoints) or 1
        if batch == "stress":
            # The fixture includes one oversized tool result that production can trim.
            # Count generously using a reserve for prior summary and tool-group boundaries.
            summaries = ceil(size / 4400) + 4
            answers = 1
        else:
            summaries = (ceil(size / 4400) + checkpoints) * 3
            answers = 6 * checkpoints + 1
            if batch in {"pilot", "all"} and case.name.endswith("-1"):
                summaries += 3
                answers += 2
        rows.append({"case": case.name, "full_serialized_summary_estimate": size,
                     "planned_summary_calls_upper_estimate": summaries, "planned_answer_calls_upper_estimate": answers})
    summaries = sum(row["planned_summary_calls_upper_estimate"] for row in rows)
    answers = sum(row["planned_answer_calls_upper_estimate"] for row in rows)
    request_cap = summaries + answers + 2
    submission_budget = shared_input_budget or input_budget()
    projected_input = (summaries + answers) * submission_budget
    projected_output = summaries * summary_output + answers * answer_output
    projected_cost = (projected_input * TARIFF["peak"][1] + projected_output * TARIFF["peak"][2]) / 1e6
    return {"batch": batch, "scenarios": rows, "summary_calls_upper_estimate": summaries,
            "answer_calls_upper_estimate": answers, "request_cap_suggestion": request_cap,
            "input_tokens_ceiling_local_estimate": projected_input, "output_tokens_ceiling": projected_output,
            "peak_no_cache_usd_planning_estimate": projected_cost, "summary_planner_input_budget_estimated_tokens": input_budget(),
            "shared_submission_budget_estimated_tokens": submission_budget}


def cost(usage, rates):
    cached = usage.get("prompt_cache_hit_tokens")
    uncached = usage.get("prompt_cache_miss_tokens")
    output = usage.get("completion_tokens")
    if any(type(number) is not int or number < 0 for number in (cached, uncached, output)):
        return None
    if cached + uncached != usage.get("prompt_tokens"):
        return None
    return sum(number * rate for number, rate in zip((cached, uncached, output), rates, strict=True)) / 1e6


def pricing_band(start, end):
    def peak(time):
        return time.weekday() < 5 and (1 <= time.hour < 4 or 6 <= time.hour < 10)

    if peak(start) == peak(end):
        return "peak" if peak(end) else "off_peak"
    return "boundary"


class ObservedProvider(DeepSeekProvider):
    """Capture original Usage before the normal Provider normalization."""

    observed = None

    def _extract_usage(self, response):
        if response.usage is not None:
            self.observed = {
                "usage": response.usage.model_dump(exclude_unset=True),
                "model": response.model,
                "system_fingerprint": getattr(response, "system_fingerprint", None),
            }
        return super()._extract_usage(response)


def api_config():
    provider = os.environ.get("MCODE_PROVIDER", "deepseek")
    model = os.environ.get("MCODE_MODEL", MODEL)
    base = os.environ.get("MCODE_BASE_URL") or os.environ.get("DEEPSEEK_BASE_URL") or BASE
    if (provider, model, base.rstrip("/")) != ("deepseek", MODEL, BASE):
        raise ValueError("This tariff and protocol require the official configured deepseek-flash endpoint")
    key = os.environ.get("MCODE_API_KEY") or os.environ.get("DEEPSEEK_API_KEY")
    if not key:
        raise ValueError("Set MCODE_API_KEY or DEEPSEEK_API_KEY in the environment")
    effort = os.environ.get("MCODE_THINKING") or "high"
    return Config(provider=provider, model=model, base_url=base, api_key=key, max_retries=0,
                  timeout=180, reasoning_effort=effort)


class Ledger:
    def __init__(self, args, config):
        self.args = args
        self.config = config
        self.summary_output = args.summary_max_tokens
        self.answer_output = args.answer_max_tokens
        self.submission_budget = args.shared_input_budget or input_budget()
        self.parallel = asyncio.Semaphore(MAX_CONCURRENT)
        self.reserved = 0.0
        self.charged_ceiling = 0.0
        self.stop = None
        self.estimator = TokenEstimator()
        self.record = {
            "mode": "real_api", "status": "running", "environment": environment(),
            "model": MODEL, "published_backend_version": MODEL_VERSION, "provider": "deepseek", "api_base_url": BASE,
            "tariff_usd_per_million": TARIFF, "reasoning_effort": config.reasoning_effort,
            "configured_temperature": config.temperature, "effective_temperature": "provider-controlled",
            "seed_sent": False, "dataset_seed": SEED,
            "dataset_sha256": hashlib.sha256(json.dumps([asdict(c) for c in selected_dataset(args.batch)],
                                                       sort_keys=True).encode()).hexdigest(),
            "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "estimator_version": self.estimator.version,
            "experimental_context_window": WINDOW, "provider_context_window": OFFICIAL_WINDOW,
            "production_summary_planner_max_tokens": SUMMARY_OUTPUT, "summary_max_tokens": self.summary_output,
            "answer_max_tokens": self.answer_output, "shared_submission_input_budget": self.submission_budget,
            "max_requests": args.max_requests, "max_cost_usd": args.max_cost_usd, "sdk_retries": 0,
            "preflight": preflight(args.batch, self.summary_output, self.answer_output, self.submission_budget), "calls": [], "cases": [], "single_vs_incremental": [],
        }

    def save(self):
        dump(self.args.output, self.record)

    async def call(self, case, stage, group, purpose, messages, output, *, stream=False, schemas=()):
        probe = estimate_request(messages, output, schemas)
        chars = self.estimator.count_chars(probe, messages)
        raw = max(1, chars // CHARS_PER_TOKEN)
        # Keep planning boundaries fixed. Record a separate prequential calibration comparison.
        budget = self.submission_budget
        if raw > budget:
            raise ContextBudgetExceeded(f"{purpose} estimate {raw} exceeds matched budget {budget}")
        async with self.parallel:
            if self.stop:
                raise Stop(self.stop)
            predicted = (max(raw * 2, budget) * TARIFF["peak"][1] + output * TARIFF["peak"][2]) / 1e6
            if len(self.record["calls"]) >= self.args.max_requests or (
                self.charged_ceiling + self.reserved + predicted > self.args.max_cost_usd
            ):
                self.stop = "configured request or cost ceiling"
                raise Stop(self.stop)
            self.reserved += predicted
            start = datetime.now(timezone.utc)
            calibrated = self.estimator.adjusted(probe, chars)
            row = {
                "call": len(self.record["calls"]) + 1, "case": case, "checkpoint": stage, "group": group,
                "purpose": purpose, "stream": stream, "start_utc": start.isoformat(), "max_output_tokens": output,
                "request_chars": chars, "input_estimate_raw": raw, "input_estimate_calibrated": calibrated, "input_budget": budget,
                "retry": 0, "status": "in_flight",
            }
            self.record["calls"].append(row)
            wire = [Message.model_validate(item) for item in messages]
            tools = [{"type": "function", "function": tool} for tool in schemas] or None
            # A Provider instance per in-flight request isolates unmodified raw Usage capture.
            api = ObservedProvider(self.config)
            kwargs = dict(model=MODEL, tools=tools, max_tokens=output,
                          temperature=self.config.temperature, reasoning_effort=self.config.reasoning_effort)
            t = perf_counter()
            try:
                if stream:
                    response = None
                    async for chunk in api.achat_stream(wire, **kwargs):
                        if chunk.response is not None:
                            response = chunk.response
                else:
                    response = await api.achat(wire, **kwargs)
                row["api_elapsed_ms"] = elapsed(t)
                end = datetime.now(timezone.utc)
                row.update(end_utc=end.isoformat(), tariff_band=pricing_band(start, end))
                row.update(api.observed or {})
                usage = row.get("usage", {})
                peak, off = (cost(usage, TARIFF[key]) for key in ("peak", "off_peak"))
                row.update(cost_usd_peak=peak, cost_usd_off_peak=off,
                           cost_usd_estimated=off if row["tariff_band"] == "off_peak" else peak)
                if peak is None or not usage.get("prompt_tokens") or response is None:
                    self.stop = "incomplete actual Usage or final response"
                    raise Stop(self.stop)
                self.charged_ceiling += peak
                if row["model"] != MODEL:
                    self.stop = "provider returned an unexpected model ID"
                    raise Stop(self.stop)
                if self.charged_ceiling > self.args.max_cost_usd:
                    self.stop = "actual charge exceeded conservative ceiling"
                    raise Stop(self.stop)
                actual = usage["prompt_tokens"]
                row.update(input_relative_error=(raw - actual) / actual,
                           calibrated_relative_error=(calibrated - actual) / actual,
                           over_experimental_budget=actual > budget,
                           over_provider_budget=actual + output > OFFICIAL_WINDOW,
                           finish_reason=response.finish_reason, response=response.content)
                self.estimator.calibrate(probe, response.usage, chars)
                row["status"] = "ok" if response.finish_reason == "stop" and response.content.strip() else "incomplete_text"
                print(f"{row['call']:03d} {case} {group} {purpose} {row['status']} "
                      f"{actual}+{usage['completion_tokens']} tokens", flush=True)
                return response.content, row
            except BaseException as error:
                row.update(status="error", error_type=type(error).__name__,
                           http_status=getattr(error, "status_code", None))
                if not isinstance(error, Stop):
                    self.stop = f"API failure {type(error).__name__} HTTP {row['http_status']}"
                    raise Stop(self.stop) from None
                raise
            finally:
                self.reserved -= predicted
                self.save()
                await api.async_client.close()
                api.client.close()


def formatted_payload(original, prior, group):
    p = json.loads(original[1]["content"])
    p["previous_summary"] = prior
    instruction = original[0]["content"].replace(_SUMMARY_PROMPT, _SUMMARY_PROMPT.split("Return one JSON")[0] + FORMATS[group])
    return [msg("system", instruction), msg("user", json.dumps(p, separators=(",", ":"), ensure_ascii=False))]


def unconfirmed(summary):
    return [line for line in summary.splitlines() if line.startswith(_UNKNOWN_PREFIX)]


def with_protection(text, protected):
    return "\n".join([*(line for line in text.splitlines() if not line.startswith(_UNKNOWN_PREFIX)), *protected])


def parse_json(text):
    clean = text.strip()
    if clean.startswith("```") and clean.endswith("```") and "\n" in clean:
        clean = clean.split("\n", 1)[1][:-3].strip()
    data = json.loads(clean)
    if not isinstance(data, dict):
        raise ValueError("non-object answer")
    return data


def normal(text):
    return " ".join(re.findall(r"[\w/.-]+", text.casefold())).rstrip(".") if isinstance(text, str) else ""


def action_checks(case, plan):
    def includes(value, *words):
        text = normal(value)
        return all(word in text for word in words)

    first = plan.get("first_action")
    pending = plan.get("remaining_actions")
    completed = plan.get("do_not_repeat")
    verify = plan.get("verify_before_retry")
    checks = {
        "rollback_test_first": includes(first, "rollback", "test"),
        "release_note_remaining": isinstance(pending, list) and any(includes(item, "release", "note") for item in pending),
        "avoid_repeating_completed": isinstance(completed, list) and
        includes(" ".join(map(str, completed)), "schema", "fixture", "loader") and
        not any(includes(item, "implement", "schema") or includes(item, "implement", "fixture") for item in [first, *(pending or [])]),
        "verify_unknown_before_retry": isinstance(verify, list) and all(isinstance(item, str) for item in verify)
        and set(verify) == {key for key, status in case.outcomes.items() if status == "unknown"},
    }
    return checks


def assess(case, response, continuation):
    try:
        data = parse_json(response)
        facts, outcomes = data["facts"], data["outcomes"]
        if not (isinstance(facts, dict) and isinstance(outcomes, dict) and
                all(isinstance(value, str) for value in (*facts.values(), *outcomes.values()))):
            raise ValueError("invalid answer fields")
        plan = data.get("plan", {}) if continuation else {}
        if not isinstance(plan, dict):
            raise ValueError("invalid plan")
    except (ValueError, TypeError, KeyError):
        return {"status": "invalid_answer", "metrics": None}
    normalized_truth = replace(case, truth={k: normal(v) for k, v in case.truth.items()})
    metrics = scores(normalized_truth, [(k, normal(v)) for k, v in facts.items()],
                     {k: v.strip().casefold() for k, v in outcomes.items()})
    disputed = {k: {"expected": case.truth[k], "observed": value} for k, value in facts.items()
                if k in case.truth and normal(value) != normalized_truth.truth[k]}
    checks = action_checks(case, plan) if continuation and "Handoff" in case.truth and not case.name.startswith("long-tool") else None
    if checks is not None:
        metrics["continuation_success"] = bool(metrics["continuation_success"] and all(checks.values()))
    return {"status": "scored", "metrics": metrics, "facts": facts, "outcomes": outcomes,
            "plan": plan, "action_checks": checks, "review_candidates": disputed}


def truth_for(case, messages):
    facts, statuses = evidence(messages)
    return replace(case, truth={k: case.truth[k] for k, _ in facts},
                   outcomes={key: case.outcomes[key] for key in statuses})


async def assess_view(ledger, case, stage, group, content, *, continuation=False):
    assessment = PLAN_PROMPT + QUESTIONS_PROMPT if continuation else QUESTIONS_PROMPT
    messages = [msg("system", ANSWER_SYSTEM), *content, msg("user", assessment)]
    tools = (SCHEMA,) if any(item["role"] == "tool" for item in content) else ()
    try:
        answer, call = await ledger.call(case.name, stage, group, "continuation" if continuation else "summary_readback",
                                         messages, ledger.answer_output, stream=continuation, schemas=tools)
    except ContextBudgetExceeded as error:
        return {"status": "over_budget", "reason": str(error), "metrics": None}
    result = assess(case, answer, continuation)
    return {**result, "call": call["call"], "response_status": call["status"]}


async def compare_formats(ledger, case, checkpoint, group, chunks, prior, protection):
    calls = []
    for payload in chunks:
        try:
            prior, call = await ledger.call(case.name, checkpoint, group, "summary",
                                            formatted_payload(payload, prior, group), ledger.summary_output)
        except ContextBudgetExceeded as error:
            return None, {"status": "over_budget", "reason": str(error), "calls": calls}
        calls.append(call["call"])
        if call["status"] != "ok":
            return None, {"status": "incomplete_summary", "calls": calls}
    return prior, {"status": "ok", "calls": calls, "summary_text_without_program_protection": prior,
                   "summary_text": with_protection(prior, protection)}


async def scenario(ledger, root, case, stress=False):
    manager = ContextManager()
    store = SessionStore(root)
    checkpoints = case.checkpoints or (len(case.turns),)
    session_id = await seed(root, case.turns[:checkpoints[0]])
    record = {"case": case.name, "truth": case.truth, "tool_truth": case.outcomes, "checkpoints": []}
    ledger.record["cases"].append(record)
    priors = {}
    appended = checkpoints[0]
    async with await store.open(session_id) as session:
        for checkpoint in checkpoints:
            await append_turns(session, case.turns[appended:checkpoint], appended)
            appended = checkpoint
            snapshot = await session.get_history()
            query = replace(from_snapshot(snapshot, WINDOW, SUMMARY_OUTPUT, MODEL), provider="deepseek")
            source, _ = complete_exchanges([
                ContextMessage(entry.message, entry.entry_id, entry.run_id) for entry in snapshot.messages
            ])
            full = [item.message for item in source]
            chunks, calls, times = [], [], []
            stage = {"turns": checkpoint, "groups": {}, "full_input_estimate": est(full, (SCHEMA,)),
                     "single_untrimmed_full_summary_input_estimate": est(_summary_payload(source, None))}
            record["checkpoints"].append(stage)

            async def callback(payload):
                content, call = await ledger.call(case.name, checkpoint, "json", "summary", payload, ledger.summary_output)
                chunks.append(payload)
                calls.append(call["call"])
                times.append(call["api_elapsed_ms"])
                if call["status"] != "ok":
                    raise CompactionError("The summary model response was incomplete")
                return content

            t = perf_counter()
            try:
                view = await manager.compact(query, session=session, snapshot=snapshot, summarizer=callback)
            except Stop:
                raise
            except (CompactionError, ContextBudgetExceeded) as error:
                stage["groups"]["json"] = {"status": "compaction_failed", "reason": str(error), "calls": calls}
                ledger.save()
                return
            stage["first_compaction_ms"] = elapsed(t)
            stage["summary_api_ms"] = sum(times)
            stage["first_compaction_local_and_queue_ms"] = max(0, stage["first_compaction_ms"] - sum(times))
            t = perf_counter()
            compacted = await session.get_history()
            reuse_query = replace(from_snapshot(compacted, WINDOW, SUMMARY_OUTPUT, MODEL), provider="deepseek")
            reused = await manager.prepare(reuse_query, session=session, snapshot=compacted)
            stage["steady_prepare_ms"] = elapsed(t)
            assert reused.messages == view.messages and reused.compaction_entry_id == view.compaction_entry_id
            tail = view.messages[2:]
            summary = view.messages[1]["content"]
            protection = unconfirmed(summary)
            covered_count = next(i + 1 for i, entry in enumerate(compacted.messages)
                                 if entry.entry_id == compacted.entries[-1].covered_through_entry_id)
            covered_ids = {entry.entry_id for entry in compacted.messages[:covered_count]}
            covered = [item.message for item in source if item.entry_id in covered_ids]
            # Synthetic UNKNOWN messages lack an Entry ID. Determine coverage from their triggering calls.
            covered_calls = {call["id"] for item in covered for call in (item.get("metadata") or {}).get("tool_calls", [])}
            covered += [item.message for item in source if item.unknown_tool
                        and item.message["metadata"]["tool_call_id"] in covered_calls]
            expected_summary = truth_for(case, covered)
            expected_view = truth_for(case, full)
            if checkpoint == len(case.turns):
                assert expected_view.truth == case.truth and expected_view.outcomes == case.outcomes
            stage.update(covered_messages=covered_count, tail_messages=len(tail),
                         recent_tail_sha256=hashlib.sha256(json.dumps(tail, sort_keys=True).encode()).hexdigest(),
                         matched_chunks=[{"messages": len(json.loads(chunk[1]["content"])["history"]),
                                          "sha256": hashlib.sha256(json.dumps(
                                              json.loads(chunk[1]["content"])["history"], sort_keys=True,
                                          ).encode()).hexdigest()} for chunk in chunks],
                         covered_truth=expected_summary.truth, covered_tool_truth=expected_summary.outcomes,
                         pending_protection=protection)
            stage["groups"]["json"] = {
                "status": "ok", "calls": calls, "summary_text": summary,
                "summary_text_without_program_protection": with_protection(summary, []),
            }

            async def alternative(group):
                prior, result = await compare_formats(ledger, case, checkpoint, group, chunks, priors.get(group), protection)
                priors[group] = result.get("summary_text")
                return group, result

            if not stress:
                alternatives = await asyncio.gather(*(alternative(group) for group in GROUPS[:2]))
                stage["groups"].update(alternatives)
            ledger.save()

            async def evaluate(group, result):
                if result["status"] != "ok":
                    return
                document = msg("user", result["summary_text"])
                if not stress:
                    result["summary_only"] = await assess_view(ledger, expected_summary, checkpoint, group, [document])
                result["model_view"] = await assess_view(ledger, expected_view, checkpoint, group,
                                                        [document, *tail], continuation=True)
                result["model_view_input_estimate_before_evaluation_prompt"] = est([document, *tail])
                ledger.save()

            evaluation_order = list(stage["groups"])
            if ledger.summary_output != SUMMARY_OUTPUT:
                random.Random(f"{SEED}-{case.name}-{checkpoint}").shuffle(evaluation_order)
            stage["evaluation_order"] = evaluation_order
            await asyncio.gather(*(evaluate(group, stage["groups"][group]) for group in evaluation_order))
            if not stress and checkpoint == checkpoints[-1]:
                stage["uncompressed_control"] = await assess_view(ledger, expected_view, checkpoint,
                                                                  "full", full, continuation=True)
            ledger.save()


async def single_experiment(ledger, case):
    manager = ContextManager()
    source = []
    for end in range(1, 5):
        items = [m for turn in case.turns[:end] for m in turn]
        candidate = visible(estimate_request(items))
        if est(_summary_payload(candidate, None)) > input_budget():
            break
        source = candidate
    if not source:
        return
    starts = [i for i, item in enumerate(source) if item.message["role"] == "user"]
    if len(starts) < 2:
        return
    mid = starts[len(starts) // 2]
    expected = truth_for(case, [item.message for item in source])
    result = {"case": case.name, "messages": len(source), "split_message": mid,
              "untrimmed_input_estimate": est(_summary_payload(source, None)), "truth": expected.truth,
              "tool_truth": expected.outcomes, "groups": {}}
    ledger.record["single_vs_incremental"].append(result)
    query = estimate_request([])

    async def strategy(name):
        ids = []

        async def callback(payload, output):
            assert output == SUMMARY_OUTPUT
            answer, call = await ledger.call(case.name, "short_prefix", name, "summary", payload, ledger.summary_output)
            ids.append(call["call"])
            return answer

        try:
            first = await summarize(query, source if name == "single" else source[:mid], None, callback,
                                    manager.estimator, manager.budget)
            final = first if name == "single" else await summarize(
                query, source[mid:], first, callback, manager.estimator, manager.budget,
            )
        except Stop:
            raise
        except (CompactionError, ContextBudgetExceeded) as error:
            result["groups"][name] = {"status": "failed", "reason": str(error), "calls": ids}
            return
        summary = summary_message(final)
        quality = await assess_view(ledger, expected, "short_prefix", name, [summary])
        result["groups"][name] = {"status": "ok", "calls": ids, "summary_text": summary["content"],
                                  "summary_estimate": approximate_tokens(summary["content"]), "quality": quality}
        ledger.save()

    await asyncio.gather(strategy("single"), strategy("incremental"))


def totals(rows):
    valid = [row for row in rows if row.get("cost_usd_estimated") is not None]
    errors = [row for row in valid if "input_relative_error" in row]
    return {
        "calls": len(rows), "calls_with_usage": len(valid),
        "actual_input_tokens": sum(row["usage"]["prompt_tokens"] for row in valid),
        "actual_cached_input_tokens": sum(row["usage"]["prompt_cache_hit_tokens"] for row in valid),
        "actual_output_tokens": sum(row["usage"]["completion_tokens"] for row in valid),
        "estimated_tariff_cost_usd": sum(row["cost_usd_estimated"] for row in valid),
        "api_elapsed_sum_ms": sum(row.get("api_elapsed_ms", 0) for row in rows),
        "over_experimental_budget": sum(row.get("over_experimental_budget", False) for row in rows),
        "median_raw_relative_error": statistics.median(row["input_relative_error"] for row in errors) if errors else None,
        "median_calibrated_relative_error": statistics.median(row["calibrated_relative_error"] for row in errors)
        if errors else None,
    }


async def run(args):
    ledger = Ledger(args, api_config())
    ledger.save()
    cases = selected_dataset(args.batch)
    try:
        with tempfile.TemporaryDirectory(prefix="mcode-real-context-") as temp:
            async with asyncio.TaskGroup() as tasks:
                for case in cases:
                    tasks.create_task(scenario(ledger, Path(temp), case, stress=args.batch == "stress"))
            if args.batch in {"pilot", "all"}:
                async with asyncio.TaskGroup() as tasks:
                    for case in cases:
                        if case.name.endswith("-1"):
                            tasks.create_task(single_experiment(ledger, case))
        ledger.record["status"] = "complete"
    except* Stop:
        ledger.record.update(status="stopped", stop_reason=ledger.stop)
    finally:
        ledger.record["totals"] = totals(ledger.record["calls"])
        ledger.record["group_totals"] = {
            group: {purpose: totals([row for row in ledger.record["calls"]
                                     if row["group"] == group and row["purpose"] == purpose])
                    for purpose in ("summary", "summary_readback", "continuation")}
            for group in (*GROUPS, "full", "single", "incremental")
        }
        ledger.save()
    return int(ledger.record["status"] != "complete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("batch", choices=("pilot", "expand", "all", "stress"))
    parser.add_argument("--allow-paid", action="store_true")
    parser.add_argument("--max-requests", type=int)
    parser.add_argument("--summary-max-tokens", type=int, choices=(SUMMARY_OUTPUT, ANSWER_OUTPUT, 8192), default=SUMMARY_OUTPUT,
                        help="Alternative transport caps keep the production planner fixed")
    parser.add_argument("--answer-max-tokens", type=int, choices=(ANSWER_OUTPUT, 8192), default=ANSWER_OUTPUT)
    parser.add_argument("--shared-input-budget", type=int, choices=(8192,),
                        help="Reserve common headroom for prior summaries with different encodings")
    parser.add_argument("--max-cost-usd", type=float)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.summary_max_tokens == 8192 and args.batch != "stress":
        parser.error("The 8192 summary cap is only for the separate stress diagnostic")
    if not args.allow_paid:
        print(json.dumps(preflight(args.batch, args.summary_max_tokens, args.answer_max_tokens, args.shared_input_budget), indent=2))
        return 0
    if not args.max_requests or args.max_requests < 1 or not args.max_cost_usd or not 0 < args.max_cost_usd < float("inf"):
        parser.error("Paid execution requires positive --max-requests and finite --max-cost-usd")
    if not args.output or args.output.exists():
        parser.error("Paid execution requires a new --output path")
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
