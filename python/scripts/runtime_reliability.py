"""Run the fixed Runtime reliability matrix in fresh pytest processes."""

import argparse
import json
import os
import platform
import subprocess
import sys
import tempfile
from datetime import datetime
from importlib.metadata import version
from pathlib import Path
from time import monotonic
from xml.etree import ElementTree

PROJECT = Path(__file__).resolve().parents[1]
RUN = "tests/core/test_run.py"
PERMISSION = "tests/core/test_permission_tasks.py"
E2E = "tests/core/test_runtime_end_to_end.py"
CRASH = f"{E2E}::test_process_exits_in_real_tool_and_recovers_without_replay"
SCENARIOS = {
    "A01": [f"{RUN}::test_parallel_execution_and_ordered_results_with_isolated_failure"],
    "A02": [f"{RUN}::test_mixed_batch_is_serial_and_async_timeout_joins_cleanup"],
    "A03": [
        f"{RUN}::test_gate_checks_revalidated_parameters_and_fails_closed",
        f"{PERMISSION}::test_approval_failure_closes_without_executing",
    ],
    "B01": [f"{RUN}::test_provider_close_on_abort_and_retry_wait_cancellation"],
    "B02": [
        f"{RUN}::test_approval_wait_is_cancelled_and_joined",
        f"{PERMISSION}::test_parallel_approvals_are_bound_to_run_and_call",
    ],
    "B03": [
        f"{RUN}::test_abort_joins_runtime_process_and_preserves_all_tool_results",
        "tests/coding/test_tools.py::test_bash_timeout_progress_exit_and_group_cleanup",
        "tests/coding/test_background.py::test_background_reaps_children_without_changing_leader_exit",
        "tests/coding/test_rpc.py::test_background_jobs_survive_completion_and_are_reaped_on_abort_rebind_and_shutdown",
    ],
    "C01": [f"{CRASH}[before_execute]"],
    "C02": [f"{CRASH}[after_effect]"],
    "C03": [f"{CRASH}[after_result]"],
    "D01": [
        f"{RUN}::test_start_wide_block_and_fatal_failure_are_terminal",
        f"{RUN}::test_stream_retry_discards_text_and_provisional_tools",
        f"{RUN}::test_exhausted_retries_produce_one_closed_lifecycle",
        f"{RUN}::test_forced_end_seals_message_queue_before_terminal_event[cancelled]",
    ],
    "D02": [
        f"{E2E}::test_terminal_is_durable_before_blocking_message_observer",
        f"{RUN}::test_abort_rejects_completed_core_while_terminal_observer_waits",
        "tests/core/test_harness_session.py::test_durable_message_order_and_failed_commit[None]",
    ],
    "D03": [
        f"{E2E}::test_restarts_after_torn_tail_and_recovers_once",
        "tests/core/test_session_store.py::test_complete_invalid_tail_is_quarantined_and_duplicate_entry_rejected",
    ],
}


def environment():
    system = {"platform": platform.platform(), "os_cpus": os.cpu_count(), "cpu": platform.processor()}
    # /proc reports what is visible to the Linux/WSL test process.
    if sys.platform.startswith("linux"):
        cpu = Path("/proc/cpuinfo").read_text().splitlines()
        system["cpu"] = next((line.split(":", 1)[1].strip() for line in cpu if line.startswith("model name")), "")
        system["visible_memory_kib"] = int(Path("/proc/meminfo").read_text().splitlines()[0].split()[1])
        system["affinity_cpus"] = len(os.sched_getaffinity(0))
    return {
        **system, "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "production_commit": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=PROJECT, text=True).strip(),
        "python": platform.python_version(),
        "dependencies": {package: version(package) for package in
                         ("pytest", "anyio", "pydantic", "filelock", "httpx", "openai", "anthropic")},
    }


def read_cases(path):
    cases = []
    if not path.exists():
        return cases
    for item in ElementTree.parse(path).iter("testcase"):
        status = "passed"
        for tag in ("failure", "error", "skipped"):
            if item.find(tag) is not None:
                status = "skipped" if tag == "skipped" else "failed"
                break
        evidence = []
        for prop in item.findall("properties/property"):
            evidence.append({"metric": prop.attrib["name"], **json.loads(prop.attrib["value"])})
        cases.append({
            "name": f'{item.attrib.get("classname", "")}::{item.attrib["name"]}',
            "status": status, "evidence": evidence,
        })
    return cases


def run_round(scenario, round_number, env):
    result = {"scenario": scenario, "round": round_number, "status": "not_run", "cases": []}
    started = monotonic()
    with tempfile.TemporaryDirectory(prefix=f"mcode-reliability-{scenario}-") as tmp:
        junit = Path(tmp) / "result.xml"
        cmd = [
            sys.executable, "-m", "pytest", "-q", "--tb=short", "-p", "anyio.pytest_plugin",
            "-o", "junit_family=xunit1", "--junitxml", str(junit), "--basetemp", str(Path(tmp) / "scratch"),
            *SCENARIOS[scenario],
        ]
        try:
            process = subprocess.run(cmd, cwd=PROJECT, env=env, capture_output=True, text=True, timeout=45)
        except subprocess.TimeoutExpired as error:
            result.update(status="timeout", output=(error.stdout or b"").decode(errors="replace")
                          + (error.stderr or b"").decode(errors="replace"))
        else:
            result["exit_code"] = process.returncode
            result["cases"] = read_cases(junit)
            statuses = {case["status"] for case in result["cases"]}
            if process.returncode == 0 and statuses == {"passed"}:
                result["status"] = "passed"
            elif "failed" in statuses:
                result["status"] = "failed"
            elif process.returncode == 0 and "skipped" in statuses:
                result["status"] = "skipped"
            if result["status"] != "passed":
                result["output"] = process.stdout + process.stderr
    result["elapsed_s"] = round(monotonic() - started, 3)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--scenario", choices=SCENARIOS, action="append")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    selected = list(dict.fromkeys(args.scenario or SCENARIOS))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    env = {key: value for key, value in os.environ.items() if not key.startswith(("MCODE_", "PYTEST_"))}
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    with args.output.open("x", encoding="utf-8") as output:
        output.write(json.dumps({
            "kind": "environment", **environment(), "rounds": args.rounds,
            "scenarios": {key: SCENARIOS[key] for key in selected},
        }) + "\n")
        output.flush()
        failed = False
        for round_number in range(1, args.rounds + 1):
            for scenario in selected:
                result = run_round(scenario, round_number, env)
                output.write(json.dumps({"kind": "round", **result}) + "\n")
                output.flush()
                print(f"{scenario} {round_number}/{args.rounds} {result['status']}", flush=True)
                failed |= result["status"] != "passed"
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
