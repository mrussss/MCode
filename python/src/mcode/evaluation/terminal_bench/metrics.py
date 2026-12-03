"""Validate one existing RunTracer stream and summarize its observed measurements."""

import json
from collections import Counter
from pathlib import Path

from harbor.models.agent.context import AgentContext

from mcode.harness.run import RunState


def _paired(rows: list[dict], name: str, key: str) -> bool:
    opened = [row.get(key) for row in rows if row["event"] == f"{name}_started"]
    closed = [row.get(key) for row in rows if row["event"] == f"{name}_ended"]
    return (
        all(isinstance(item, (str, int)) for item in (*opened, *closed))
        and len(opened) == len(set(opened)) and Counter(opened) == Counter(closed)
    )


def collect_metrics(
    root: Path, *, task_id: str, model: str | None, state: RunState | None,
    session_id: str | None, adapter_error: str | None,
) -> dict:
    trace = Path("traces") / f"{state.run_id}.jsonl" if state else None
    trace_path = root / trace if trace else None
    rows = []
    valid = False
    if trace_path and trace_path.is_file():
        try:
            with trace_path.open(encoding="utf-8") as stream:
                for seq, line in enumerate(stream, 1):
                    row = json.loads(line)
                    if (not isinstance(row, dict) or row.get("seq") != seq or row.get("run_id") != state.run_id
                            or not isinstance(row.get("event"), str)):
                        break
                    rows.append(row)
                else:
                    valid = True
        except (OSError, UnicodeError, ValueError):
            pass

    summary = rows[-1] if rows and rows[-1]["event"] == "run_summary" else {}
    finished = rows[-2] if len(rows) >= 2 and rows[-2]["event"] == "run_finished" else {}
    attempts = sum(row["event"] == "model_attempt_started" for row in rows)
    tools = sum(row["event"] == "tool_call_started" for row in rows)
    statuses = Counter(
        row["status"] for row in rows if row["event"] == "tool_call_ended" and isinstance(row.get("status"), str)
    )
    complete = (
        bool(finished and summary) and valid and rows[0]["event"] == "run_started"
        and _paired(rows, "model_attempt", "attempt_id") and _paired(rows, "tool_call", "tool_call_id")
        and summary.get("model_attempts") == attempts
        and summary.get("tool_calls") == tools == sum(statuses.values())
        and summary.get("tool_statuses") == statuses
    )

    observed = []
    for row in rows:
        usage = row.get("usage")
        if row["event"] != "model_attempt_ended" or not isinstance(usage, dict):
            continue
        if all(type(usage.get(key)) is int and usage[key] >= 0
               for key in ("prompt_tokens", "completion_tokens", "total_tokens")):
            cache = usage.get("cache_read_tokens", 0)  # OpenAI-compatible provider omits a confirmed zero.
            if type(cache) is int and cache >= 0:
                observed.append((usage["prompt_tokens"], cache, usage["completion_tokens"], usage["total_tokens"]))
    prompt, cache, output, total = map(sum, zip(*observed)) if observed else (None, None, None, None)
    missing = attempts - len(observed) if rows else None
    usage_complete = complete and missing == 0 and attempts > 0
    return {
        "schema_version": 1,
        "benchmark": "terminal-bench-2.1",
        "task_id": task_id,
        "run_id": state.run_id if state else None,
        "session_id": session_id,
        "model": model,
        "run_status": state.status.value if state else None,
        "run_error_code": state.error_code if state else None,
        "stop_reason": state.stop_reason if state else None,
        "duration_ms": finished.get("duration_ms"),
        "model_attempts": attempts if rows else None,
        "main_agent_usage": {
            "prompt_tokens_non_cached": prompt, "cache_read_tokens": cache,
            "input_tokens_total": prompt + cache if observed else None,
            "completion_tokens": output, "total_tokens": total,
        },
        "usage_missing_attempts": missing,
        "usage_complete": usage_complete,
        "compaction_usage_included": False,
        "tools": {"tool_calls": tools if rows else None, "tool_statuses": dict(statuses)},
        "retries": summary.get("retries"),
        "compactions": summary.get("compactions"),
        "compaction_token_delta": summary.get("compaction_token_delta"),
        "trace_complete": complete,
        "trace": {"path": trace.as_posix() if trace_path and trace_path.is_file() else None, "complete": complete},
        "api_cost": None,
        "adapter_error": adapter_error,
    }


def populate_usage(context: AgentContext, metrics: dict) -> None:
    # Harbor's aggregate fields have no way to distinguish a partial sum from a complete one.
    if metrics["usage_complete"]:
        usage = metrics["main_agent_usage"]
        context.n_input_tokens = usage["input_tokens_total"]
        context.n_output_tokens = usage["completion_tokens"]
        context.n_cache_tokens = usage["cache_read_tokens"]
