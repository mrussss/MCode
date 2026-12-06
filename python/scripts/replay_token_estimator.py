"""Reconstruct archived requests offline and compare estimators in API time order."""

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
from collections import defaultdict, deque
from dataclasses import asdict
from datetime import datetime
from math import ceil
from pathlib import Path
from statistics import mean, median
from tempfile import TemporaryDirectory

BASELINE = "4d0cea7f23f732aa8e9c0ded489caf63552bf399"
ROOT = Path(__file__).resolve().parents[2]
ARCHIVE = ROOT / "docs/archive/context-management/evidence/context-evaluation-real-model.json"


async def recover(archive, destination):
    # This function runs with only the historical harness and source on PYTHONPATH.
    from scripts import context_evaluation_real as historical
    from mcode.context.errors import ContextBudgetExceeded

    batches = json.loads(archive.read_text())["batches"]
    recovered = []
    notes = []

    class RecordedLedger:
        def __init__(self, index, batch):
            self.index = index
            self.record = {"cases": [], "single_vs_incremental": []}
            self.summary_output = batch["summary_max_tokens"]
            self.answer_output = batch["answer_max_tokens"]
            self.submission_budget = batch.get("shared_submission_input_budget", historical.input_budget())
            self.calls = defaultdict(deque)
            for row in batch["calls"]:
                self.calls[row["case"], row["checkpoint"], row["group"], row["purpose"]].append(row)

        def save(self):
            pass

        async def call(self, case, stage, group, purpose, messages, output, *, stream=False, schemas=()):
            raw = historical.est(messages, schemas)
            if raw > self.submission_budget:
                raise ContextBudgetExceeded("Recorded submission budget exceeded")
            matches = self.calls[case, stage, group, purpose]
            if not matches:
                raise historical.Stop(f"Missing recorded call for {case}/{stage}/{group}/{purpose}")
            row = matches[0]
            if (raw, output, stream, self.submission_budget) != (
                row["input_estimate_raw"], row["max_output_tokens"], row["stream"], row["input_budget"],
            ):
                raise historical.Stop(f"Request metadata mismatch at call {row['call']}")
            matches.popleft()
            recovered.append({"batch": self.index, "call": row["call"], "messages": messages, "schemas": schemas})
            return row["response"], row

    for index, batch in enumerate(batches):
        ledger = RecordedLedger(index, batch)
        mode = batch["preflight"]["batch"]
        dataset = historical.selected_dataset(mode)
        digest = hashlib.sha256(json.dumps([asdict(case) for case in dataset], sort_keys=True).encode()).hexdigest()
        if digest != batch["dataset_sha256"]:
            raise ValueError(f"Archive dataset mismatch in batch {index}")
        with TemporaryDirectory(prefix="mcode-token-replay-sessions-") as temp:
            for case in dataset:
                try:
                    await historical.scenario(ledger, Path(temp), case, stress=mode == "stress")
                except historical.Stop as error:
                    notes.append({"batch": index, "reason": str(error)})
            for row in batch["single_vs_incremental"]:
                case = next(case for case in dataset if case.name == row["case"])
                try:
                    await historical.single_experiment(ledger, case)
                except historical.Stop as error:
                    notes.append({"batch": index, "reason": str(error)})
    destination.write_text(json.dumps({"requests": recovered, "notes": notes}, ensure_ascii=False))


def metrics(pairs):
    if not pairs:
        return None
    errors = [estimated - actual for estimated, actual in pairs]
    absolute = sorted(map(abs, errors))
    relative = [error / actual for error, (_, actual) in zip(errors, pairs, strict=True)]
    run = longest = 0
    for error in errors:
        run = run + 1 if error < 0 else 0
        longest = max(longest, run)
    return {
        "n": len(pairs), "mae": mean(absolute), "median_absolute_error": median(absolute),
        "p95_absolute_error": absolute[ceil(len(absolute) * 0.95) - 1],
        "mean_relative_error": mean(relative), "median_relative_error": median(relative),
        "mean_absolute_percentage_error": mean(map(abs, relative)),
        "maximum_underestimate_tokens": max(0, -min(errors)),
        "maximum_underestimate_fraction": max(0, -min(relative)),
        "underestimate_fraction": mean(error < 0 for error in relative),
        "underestimate_over_10pct": mean(error < -0.1 for error in relative),
        "underestimate_over_20pct": mean(error < -0.2 for error in relative),
        "longest_consecutive_underestimates": longest,
    }


def replay(archive, payloads):
    from mcode.context.budget import BudgetPolicy
    from mcode.context.estimator import TokenEstimator
    from mcode.context.models import ContextRequest

    bodies = {(row["batch"], row["call"]): row for row in payloads["requests"]}
    batches = json.loads(archive.read_text())["batches"]
    calls = sorted(((
        datetime.fromisoformat(row["start_utc"]), index, row["call"], row, batch
    ) for index, batch in enumerate(batches) for row in batch["calls"]))
    estimator = TokenEstimator()
    pending = []
    old_factors = {}
    rows = []
    for start, index, _, row, batch in calls:
        completed = [item for item in pending if item[0] <= start]
        for _, request, usage, chars, raw in sorted(completed, key=lambda item: item[0]):
            if chars is not None:
                estimator.calibrate(request, usage, chars)
            ratio = usage["input_tokens"] / raw
            if 0.25 <= ratio <= 4:
                key = request.provider, request.model
                old = old_factors.get(key, 1.0)
                old_factors[key] = min(2.0, max(0.75, old + 0.20 * (ratio - old)))
        pending = [item for item in pending if item[0] > start]

        request = ContextRequest(provider=batch["provider"], model=row["model"], messages=[],
                                 context_window=batch["experimental_context_window"],
                                 max_output_tokens=batch.get("production_summary_planner_max_tokens", 1200))
        planner_budget, _ = BudgetPolicy().resolve(request)
        usage = row.get("usage")
        actual = usage.get("prompt_tokens") if isinstance(usage, dict) else None
        result = {
            "batch": index, "call": row["call"], "purpose": row["purpose"], "case": row["case"],
            "start_utc": row["start_utc"], "end_utc": row.get("end_utc"),
            "actual_input_tokens": actual, "old_raw_tokens": row["input_estimate_raw"],
            "old_recorded_tokens": row["input_estimate_calibrated"],
            "old_chronological_tokens": ceil(row["input_estimate_raw"] *
                                             old_factors.get((request.provider, request.model), 1.0)),
            "input_budget": planner_budget.input_budget, "soft_limit": planner_budget.soft_limit_tokens,
        }
        rows.append(result)
        valid_usage = type(actual) is int and actual > 0 and bool(result["end_utc"])
        body = bodies.get((index, row["call"]))
        if body is None:
            if valid_usage:
                pending.append((datetime.fromisoformat(result["end_utc"]), request,
                                {"input_tokens": actual}, None, row["input_estimate_raw"]))
            result["missing"] = "request could not be reconstructed and verified"
            continue
        messages = body["messages"]
        request = ContextRequest(provider=request.provider, model=request.model, messages=messages,
                                 tool_schemas=[{"type": "function", "function": schema} for schema in body["schemas"]])
        chars = estimator.count_chars(request, messages)
        result.update(request_chars=chars, new_tokens=estimator.adjusted(request, chars))
        if not valid_usage:
            result["missing"] = "invalid or incomplete API Usage"
            continue
        # Archived API prompt_tokens includes cache. Never feed its cache breakdown back as extra input.
        pending.append((datetime.fromisoformat(result["end_utc"]), request, {"input_tokens": actual}, chars, row["input_estimate_raw"]))

    paired = [row for row in rows if "missing" not in row]
    continuations = [row for row in paired if row["purpose"] == "continuation"]
    keys = ("old_raw_tokens", "old_recorded_tokens", "old_chronological_tokens", "new_tokens")

    def compare(sample):
        return {key: metrics([(row[key], row["actual_input_tokens"]) for row in sample]) for key in keys}

    def triggers(sample):
        return {
            key: {
                "triggered": [[r["batch"], r["call"]] for r in sample if r[key] >= r["soft_limit"]],
                "premature": [[r["batch"], r["call"]] for r in sample
                              if r[key] >= r["soft_limit"] > r["actual_input_tokens"]],
                "missed": [[r["batch"], r["call"]] for r in sample
                           if r["actual_input_tokens"] >= r["soft_limit"] > r[key]],
            } for key in (*keys, "actual_input_tokens")
        }

    return {
        "baseline_commit": BASELINE, "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "archived_calls": len(rows), "paired_calls": len(paired),
        "reconstruction_notes": payloads["notes"], "paired_metrics": compare(paired),
        "historical_metrics_all_calls": {
            key: metrics([(r[key], r["actual_input_tokens"]) for r in rows
                          if type(r["actual_input_tokens"]) is int and r["actual_input_tokens"] > 0])
            for key in keys[:2]
        },
        "by_purpose": {purpose: compare([r for r in paired if r["purpose"] == purpose])
                       for purpose in sorted({r["purpose"] for r in paired})},
        "soft_threshold_counterfactual_all": triggers(paired),
        "soft_threshold_counterfactual_continuation": triggers(continuations),
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, default=ARCHIVE)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--recover", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.recover:
        asyncio.run(recover(args.archive, args.output))
        return
    with TemporaryDirectory(prefix="mcode-token-replay-") as temp:
        work = Path(temp)
        with (work / "baseline.tar").open("wb") as tar:
            subprocess.run(["git", "archive", BASELINE, "python/src", "python/scripts"], cwd=ROOT, stdout=tar, check=True)
        subprocess.run(["tar", "-xf", "baseline.tar"], cwd=work, check=True)
        historical = work / "python"
        requests = work / "requests.json"
        subprocess.run([sys.executable, str(Path(__file__).resolve()), "--recover", "--archive", str(args.archive.resolve()),
                        "--output", str(requests)], cwd=historical,
                       env={**os.environ, "PYTHONPATH": os.pathsep.join(map(str, (historical, historical / "src")))}, check=True)
        result = replay(args.archive, json.loads(requests.read_text()))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
