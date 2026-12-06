#!/usr/bin/env python3
"""Recompute the archived TB2.1 results and compare them with this bundle."""
from __future__ import annotations

import csv
import json
from math import isclose
import re
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
FORMAL = ROOT / "trials"
BASE_CONFIG = ROOT / "config/terminal-bench-2.1.yaml"
START_FALLBACKS = json.loads((ROOT / "trial_start_fallbacks.json").read_text(encoding="utf-8"))

# RMB catalogue snapshot used by the existing runner estimate.
USD_CACHED_PER_M = 0.006
USD_INPUT_PER_M = 0.283
USD_OUTPUT_PER_M = 1.131
CNY_CACHED_PER_M = 0.04
CNY_INPUT_PER_M = 2.0
CNY_OUTPUT_PER_M = 8.0
CNY_PER_USD = 7.07
PRICE_AS_OF = "2026-12-05"

FIRST_PREFIX = "tb21-bailian-"
RECOVERY_PREFIXES = ("tb21-recover-", "tb21-recoverfix-", "tb21-e-fix-", "tb21-b-", "tb21-envfix-")


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_ts(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except Exception:
        return None


def read_json(path: Path):
    try:
        if path.stat().st_size == 0:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def task_names() -> list[str]:
    cfg = yaml.safe_load(BASE_CONFIG.read_text(encoding="utf-8"))
    names = []
    for ds in cfg.get("datasets", []):
        for name in ds.get("task_names", []) or []:
            names.append(name.split("/", 1)[-1])
    return names


def trial_info(trial: Path) -> dict | None:
    name = trial.name
    m = re.match(r"(.+)__[A-Za-z0-9]+$", name)
    if not m:
        return None
    task = m.group(1)
    result = read_json(trial / "result.json")
    exception = None
    exc_path = trial / "exception.txt"
    if exc_path.exists():
        try:
            exception = exc_path.read_text(encoding="utf-8", errors="replace")[:4000]
        except Exception:
            exception = "unreadable exception.txt"
    metrics = read_json(trial / "agent" / "mcode" / "metrics.json")
    reward = None
    rewards = None
    started = finished = None
    if result:
        vr = result.get("verifier_result") or {}
        rewards = vr.get("rewards")
        if isinstance(rewards, dict):
            reward = rewards.get("reward")
            if reward is None and rewards:
                vals = [v for v in rewards.values() if isinstance(v, (int, float))]
                reward = sum(vals) / len(vals) if vals else None
        started = parse_ts(result.get("started_at"))
        finished = parse_ts(result.get("finished_at"))
    if started is None:
        timestamp = START_FALLBACKS[trial.relative_to(ROOT).as_posix()]
        started = datetime.fromtimestamp(timestamp, tz=timezone.utc)
    if finished is None:
        finished = started
    meaningful = bool(result or exception or metrics)
    return {
        "task": task,
        "trial": trial,
        "result": result,
        "exception": exception,
        "metrics": metrics,
        "reward": reward,
        "rewards": rewards,
        "started": started,
        "finished": finished,
        "meaningful": meaningful,
        "terminal": bool(result or exception),
    }


def collect_jobs(prefixes: tuple[str, ...]) -> list[Path]:
    jobs = []
    for p in FORMAL.iterdir():
        if not p.is_dir():
            continue
        if any(p.name.startswith(pre) for pre in prefixes):
            # tb21-bailian-* is the first-attempt family.  recovery prefixes are
            # deliberately distinct.
            jobs.append(p)
    return sorted(jobs)


def choose_first(infos: list[dict]) -> dict | None:
    """Earliest meaningful trial; empty/corrupt Job A dirs are skipped."""
    good = [x for x in infos if x["terminal"]]
    good.sort(key=lambda x: (x["started"], x["trial"].name))
    return good[0] if good else None


def choose_latest(infos: list[dict]) -> dict | None:
    good = [x for x in infos if x["terminal"]]
    good.sort(key=lambda x: (x["finished"], x["started"], x["trial"].name))
    return good[-1] if good else None


def outcome(info: dict | None) -> dict:
    if info is None:
        return {"status": "unevaluated", "reward": None, "reason": "no evidence"}
    reward = info["reward"]
    exc = info["exception"] or ""
    if reward is not None:
        if reward >= 0.999999:
            status = "pass"
        elif reward > 0:
            status = "partial"
        else:
            status = "fail"
        reason = "verifier_reward"
    elif "VerifierTimeoutError" in exc and "AgentTimeoutError" in exc:
        status, reason = "invalid", "agent_and_verifier_timeout"
    elif "VerifierTimeoutError" in exc:
        status, reason = "invalid", "verifier_timeout"
    elif "AgentTimeoutError" in exc:
        status, reason = "fail", "agent_timeout"
    elif "ValueError" in exc or "pinned Terminal-Bench" in exc:
        status, reason = "fail", "mcode_adapter_defect"
    elif exc:
        status, reason = "invalid", "exception"
    else:
        status, reason = "invalid", "no_reward_no_exception"
    return {"status": status, "reward": reward, "reason": reason, "exception": exc}


def sum_metrics(infos: list[dict]) -> dict:
    out = {
        "trials": 0,
        "usage_complete_trials": 0,
        "usage_incomplete_trials": 0,
        "missing_usage_attempts": 0,
        "noncached_input": 0,
        "cached_input": 0,
        "input_total": 0,
        "output": 0,
        "requests": 0,
        "retries": 0,
        "tool_calls": 0,
        "tool_success": 0,
        "tool_error": 0,
        "tool_timed_out": 0,
        "provider_failure_requests": 0,
    }
    for info in infos:
        m = info.get("metrics")
        if not m:
            continue
        out["trials"] += 1
        usage = m.get("total_usage") or {}
        complete = bool(m.get("usage_complete", usage.get("usage_complete")))
        if complete:
            out["usage_complete_trials"] += 1
        else:
            out["usage_incomplete_trials"] += 1
        out["missing_usage_attempts"] += int(m.get("usage_missing_attempts") or 0)
        out["noncached_input"] += int(usage.get("prompt_tokens_non_cached") or 0)
        out["cached_input"] += int(usage.get("cache_read_tokens") or 0)
        out["input_total"] += int(usage.get("input_tokens_total") or 0)
        out["output"] += int(usage.get("completion_tokens") or 0)
        out["requests"] += int(usage.get("requests") or 0)
        out["retries"] += int(m.get("retries") or usage.get("retries") or 0)
        tools = m.get("tools") or {}
        out["tool_calls"] += int(tools.get("tool_calls") or 0)
        st = tools.get("tool_statuses") or {}
        out["tool_success"] += int(st.get("success") or 0)
        out["tool_error"] += int(st.get("error") or 0)
        out["tool_timed_out"] += int(st.get("timed_out") or 0)
        pf = m.get("provider_failures") or {}
        out["provider_failure_requests"] += int(pf.get("requests") or 0)
    out["usd"] = (
        out["cached_input"] * USD_CACHED_PER_M
        + out["noncached_input"] * USD_INPUT_PER_M
        + out["output"] * USD_OUTPUT_PER_M
    ) / 1_000_000
    out["cny"] = (
        out["cached_input"] * CNY_CACHED_PER_M
        + out["noncached_input"] * CNY_INPUT_PER_M
        + out["output"] * CNY_OUTPUT_PER_M
    ) / 1_000_000
    out["cost_complete"] = out["usage_incomplete_trials"] == 0 and out["missing_usage_attempts"] == 0
    return out


def apply_environment_adjustments(rows, bundle):
    policy = json.loads((bundle / "pass_at_1_policy.json").read_text(encoding="utf-8"))
    decisions = policy["environment_exclusions"]
    if set(decisions) - {row["task"] for row in rows}:
        raise SystemExit("Pass@1 policy names an unknown task")

    adjusted_rows = []
    counts = dict.fromkeys(("pass", "partial", "fail", "invalid", "unevaluated"), 0)
    for row in rows:
        task = row["task"]
        decision = decisions.get(task)
        status = row["first_status"]
        reward = row["first_reward"]
        trial = row["first_trial"]
        reason = "original_attempt"
        if decision:
            trial = decision["replacement_trial"]
            if row["first_status"] not in {"fail", "invalid"} or decision["original_trial"] != row["first_trial"]:
                raise SystemExit(f"Invalid exclusion for {task}")
            if not decision["first_evidence"] or not all(
                (bundle / path).is_file() for path in decision["first_evidence"] + decision["repair_evidence"]
            ):
                raise SystemExit(f"Missing evidence for {task}")
            path = bundle / trial
            result = read_json(path / "result.json")
            metrics = read_json(path / "agent/mcode/metrics.json")
            ctrf = read_json(path / "verifier/ctrf.json")
            if (
                not result or result["trial_name"] != path.name or result["task_name"].split("/")[-1] != task
                or path.parent.name.startswith(FIRST_PREFIX) or trial == row["first_trial"]
                or result.get("exception_info") or (path / "exception.txt").exists()
                or not (result.get("agent_execution") or {}).get("finished_at")
                or not (result.get("verifier") or {}).get("finished_at")
                or not metrics or metrics.get("run_status") != "completed"
                or not result.get("reward_valid") or not ctrf
            ):
                raise SystemExit(f"Replacement did not finish with a valid Verifier result: {task}")
            reward = (result.get("verifier_result") or {}).get("rewards", {}).get("reward")
            if reward not in (0, 1) or float((path / "verifier/reward.txt").read_text()) != reward:
                raise SystemExit(f"Replacement reward mismatch for {task}")
            test_summary = ctrf["results"]["summary"]
            limits = decision["original_time_limits_sec"]
            agent = result["agent_execution"]
            agent_seconds = (parse_ts(agent["finished_at"]) - parse_ts(agent["started_at"])).total_seconds()
            if not 0 <= agent_seconds <= limits["agent"]:
                raise SystemExit(f"Replacement exceeded original Agent time limit: {task}")
            if reward == 1 and (test_summary["passed"] < 1 or test_summary["failed"] != 0):
                raise SystemExit(f"Replacement Verifier did not pass for {task}")
            status = "pass" if reward == 1 else "fail"
            reason = decision["category"]

        counts[status] += 1
        adjusted_rows.append({
            **row, "pass_at_1_status": status, "pass_at_1_reward": reward,
            "pass_at_1_trial": trial, "pass_at_1_reason": reason,
        })

    return adjusted_rows, {
        "counts": counts, "denominator": len(rows), "passed": counts["pass"],
        "environment_exclusions": len(decisions), "pass_at_1": counts["pass"] / len(rows),
    }


def report_task_metrics(rows, infos):
    """Return per-task report metrics from the original trial records."""
    by_task = {row["task"]: [] for row in rows}
    by_path = {}
    for info in infos:
        if info["meaningful"]:
            by_task[info["task"]].append(info)
            by_path[info["trial"].relative_to(ROOT).as_posix()] = info

    def stage_seconds(info, stage):
        span = (info["result"] or {}).get(stage) or {}
        start = parse_ts(span.get("started_at"))
        end = parse_ts(span.get("finished_at"))
        return round((end - start).total_seconds(), 3) if start and end else None

    data = []
    for row in rows:
        task_infos = by_task[row["task"]]
        item = {**row, "trials": len(task_infos)}
        for phase in ("first", "pass_at_1", "final"):
            info = by_path[row[f"{phase}_trial"]]
            item[f"{phase}_agent_seconds"] = stage_seconds(info, "agent_execution")
            item[f"{phase}_verifier_seconds"] = stage_seconds(info, "verifier")
            exception = ((info["result"] or {}).get("exception_info") or {}).get("exception_type")
            if not exception and info["exception"]:
                match = re.search(r"harbor\.trial\.errors\.(\w+)", info["exception"])
                exception = match[1] if match else "exception"
            item[f"{phase}_exception"] = exception
        spans = [info for info in task_infos if (info["result"] or {}).get("started_at") and (info["result"] or {}).get("finished_at")]
        item["timed_trials"] = len(spans)
        item["trial_seconds"] = round(sum(max(0.0, (info["finished"] - info["started"]).total_seconds()) for info in spans), 3)
        for phase in ("first", "recovery", "all"):
            selected = task_infos if phase == "all" else [info for info in task_infos if info["phase"] == phase]
            usage = sum_metrics(selected)
            item.update({f"{phase}_usage_{key}": value for key, value in usage.items()})
            item[f"{phase}_usage_unrecorded_trials"] = len(selected) - usage["trials"]
            item[f"{phase}_usage_cache_hit_fraction"] = (
                round(usage["cached_input"] / usage["input_total"], 9) if usage["input_total"] else None
            )
        cost_trial = row["pass_at_1_trial"] if row["pass_at_1_status"] == "pass" else row["first_trial"]
        cost = sum_metrics([by_path[cost_trial]])
        item.update({
            "one_trial_cost_trial": cost_trial,
            "one_trial_cost_usd": cost["usd"],
            "one_trial_cost_cny": cost["cny"],
            "one_trial_cost_usage_complete": bool(cost["trials"]) and cost["cost_complete"],
        })
        data.append(item)
    return data


def verify_task_report(rows, infos, bundle):
    with (bundle / "task_report_metrics.csv").open(newline="", encoding="utf-8") as stream:
        records = list(csv.DictReader(stream))
    metrics = report_task_metrics(rows, infos)
    if len(records) != len(metrics):
        raise SystemExit("Task report does not cover every task")
    metadata_fields = {"category", "description", "original_agent_limit_seconds", "original_verifier_limit_seconds"}
    policy = json.loads((bundle / "pass_at_1_policy.json").read_text(encoding="utf-8"))
    for record, expected in zip(records, metrics, strict=True):
        numeric_and_result_fields = {key: value for key, value in record.items() if key not in metadata_fields}
        expected_text = {key: "" if value is None else str(value) for key, value in expected.items()}
        if not record["category"] or not record["description"] or numeric_and_result_fields != expected_text:
            raise SystemExit(f"Task report evidence mismatch: {expected['task']}")
        limits = {stage: int(record[f"original_{stage}_limit_seconds"]) for stage in ("agent", "verifier")}
        decision = policy["environment_exclusions"].get(record["task"])
        if min(limits.values()) <= 0 or (decision and limits != decision["original_time_limits_sec"]):
            raise SystemExit(f"Task report time limit mismatch: {expected['task']}")


def main() -> int:
    tasks = task_names()
    first_jobs = collect_jobs((FIRST_PREFIX,))
    recovery_jobs = collect_jobs(RECOVERY_PREFIXES)

    first_by_task: dict[str, list[dict]] = {t: [] for t in tasks}
    recovery_by_task: dict[str, list[dict]] = {t: [] for t in tasks}
    all_infos: list[dict] = []
    for job in first_jobs + recovery_jobs:
        for trial in job.iterdir():
            if not trial.is_dir():
                continue
            info = trial_info(trial)
            if info is None:
                continue
            info["job"] = job.name
            info["phase"] = "first" if job in first_jobs else "recovery"
            all_infos.append(info)
            target = first_by_task if info["phase"] == "first" else recovery_by_task
            if info["task"] in target:
                target[info["task"]].append(info)

    rows = []
    for task in tasks:
        first = choose_first(first_by_task[task])
        latest = choose_latest(recovery_by_task[task])
        first_o = outcome(first)
        final_info = latest if latest is not None else first
        final_o = outcome(final_info)
        rows.append({
            "task": task,
            "first_status": first_o["status"],
            "first_reward": first_o["reward"],
            "first_reason": first_o["reason"],
            "first_trial": first["trial"].relative_to(ROOT).as_posix() if first else "",
            "first_job": first["job"] if first else "",
            "final_status": final_o["status"],
            "final_reward": final_o["reward"],
            "final_reason": final_o["reason"],
            "final_trial": final_info["trial"].relative_to(ROOT).as_posix() if final_info else "",
            "final_job": final_info["job"] if final_info else "",
        })

    first_counts = {k: 0 for k in ("pass", "partial", "fail", "invalid", "unevaluated")}
    final_counts = dict(first_counts)
    first_reward_sum = 0.0
    final_reward_sum = 0.0
    for r in rows:
        first_counts[r["first_status"]] += 1
        final_counts[r["final_status"]] += 1
        if r["first_reward"] is not None:
            first_reward_sum += float(r["first_reward"])
        if r["final_reward"] is not None:
            final_reward_sum += float(r["final_reward"])

    # Runtime: wall from earliest start to latest finish; task elapsed sums are
    # kept separately so the report can distinguish wall-clock from billed work.
    starts = [x["started"] for x in all_infos if x["meaningful"]]
    finishes = [x["finished"] for x in all_infos if x["meaningful"]]
    wall_start = min(starts) if starts else None
    wall_end = max(finishes) if finishes else None
    wall_hours = ((wall_end - wall_start).total_seconds() / 3600) if wall_start and wall_end else None
    elapsed_seconds = sum(
        max(0.0, (x["finished"] - x["started"]).total_seconds())
        for x in all_infos if x["meaningful"]
    )

    totals = sum_metrics([x for x in all_infos if x["meaningful"]])
    first_totals = sum_metrics([x for x in all_infos if x["phase"] == "first" and x["meaningful"]])
    recovery_totals = sum_metrics([x for x in all_infos if x["phase"] == "recovery" and x["meaningful"]])

    summary = {
        "generated_at": utcnow(),
        "dataset_total": len(tasks),
        "first_attempt": {
            "counts": first_counts,
            "reward_sum": first_reward_sum,
            "pass_at_1": first_reward_sum / len(tasks) if tasks else None,
            "denominator": len(tasks),
        },
        "final_with_recovery": {
            "counts": final_counts,
            "reward_sum": final_reward_sum,
            "pass_at_1": final_reward_sum / len(tasks) if tasks else None,
            "denominator": len(tasks),
        },
        "runtime": {
            "wall_start": wall_start.isoformat() if wall_start else None,
            "wall_end": wall_end.isoformat() if wall_end else None,
            "wall_hours": wall_hours,
            "trial_elapsed_hours_sum": elapsed_seconds / 3600,
            "meaningful_trials": sum(1 for x in all_infos if x["meaningful"]),
        },
        "cost": {
            "pricing_usd_per_million": {
                "cached_input": USD_CACHED_PER_M,
                "noncached_input": USD_INPUT_PER_M,
                "output": USD_OUTPUT_PER_M,
            },
            "pricing_cny_per_million": {
                "cached_input": CNY_CACHED_PER_M,
                "noncached_input": CNY_INPUT_PER_M,
                "output": CNY_OUTPUT_PER_M,
            },
            "cny_per_usd": CNY_PER_USD,
            "as_of": PRICE_AS_OF,
            "all_trials": totals,
            "first_attempt_trials": first_totals,
            "recovery_trials": recovery_totals,
            "caveat": "Estimate from Usage; not an actual provider bill. Missing Usage is not zero; see usage_incomplete_trials/missing_usage_attempts.",
        },
    }

    rows, adjusted = apply_environment_adjustments(rows, ROOT)
    summary["environment_adjusted_pass_at_1"] = adjusted

    expected = json.loads((ROOT / "final_aggregate.json").read_text(encoding="utf-8"))
    summary.pop("generated_at")
    expected["summary"].pop("generated_at")
    actual_runtime = summary["runtime"].copy()
    expected_runtime = expected["summary"]["runtime"].copy()
    elapsed_key = "trial_elapsed_hours_sum"
    if not isclose(actual_runtime.pop(elapsed_key), expected_runtime.pop(elapsed_key), rel_tol=0, abs_tol=1e-9):
        raise SystemExit("Aggregate mismatch: trial elapsed hours")
    if actual_runtime != expected_runtime:
        raise SystemExit("Aggregate mismatch: runtime")
    for key in ("dataset_total", "first_attempt", "final_with_recovery", "environment_adjusted_pass_at_1", "cost"):
        actual = summary[key]
        if actual != expected["summary"][key]:
            raise SystemExit(f"Aggregate mismatch: {key}")
    if rows != expected["tasks"]:
        raise SystemExit("Per-task aggregate mismatch")
    with (ROOT / "task_results.csv").open(newline="", encoding="utf-8") as fh:
        csv_rows = list(csv.DictReader(fh))
    text_rows = [{key: "" if value is None else str(value) for key, value in row.items()} for row in rows]
    if csv_rows != text_rows:
        raise SystemExit("Per-task CSV mismatch")
    cost = json.loads((ROOT / "cost_summary.json").read_text(encoding="utf-8"))
    if cost != summary["cost"]:
        raise SystemExit("Cost summary mismatch")
    manifest = json.loads((ROOT / "run_manifest.json").read_text(encoding="utf-8"))
    for key in ("first_attempt", "final_with_recovery"):
        if manifest["counts"][key] != summary[key]:
            raise SystemExit(f"Manifest mismatch: {key}")
        result = summary[key]
        print(f"{key}: {result['reward_sum']:g}/{result['denominator']} = {result['pass_at_1']:.2%}")
    if manifest["counts"]["environment_adjusted_pass_at_1"] != adjusted:
        raise SystemExit("Manifest mismatch: environment-adjusted Pass@1")
    print(f"environment_adjusted_pass_at_1: {adjusted['passed']}/{adjusted['denominator']} = {adjusted['pass_at_1']:.2%}")
    verify_task_report(rows, all_infos, ROOT)
    print(f"Verified {len(rows)} tasks and {summary['runtime']['meaningful_trials']} trials including runtime and Usage.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
