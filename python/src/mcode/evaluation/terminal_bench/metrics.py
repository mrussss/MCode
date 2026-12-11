"""校验现有 RunTracer 事件流并汇总实际观测结果。"""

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
        and len(opened) == len(set(opened))
        and Counter(opened) == Counter(closed)
    )


def _usage(rows: list[dict], requests: int | None, retries: int | None, complete: bool) -> dict:
    totals = Counter()
    observed = 0
    partial = 0
    for row in rows:
        usage = row.get("usage")
        partial += int(row.get("usage_status") == "partial")
        if not isinstance(usage, dict):
            continue
        prompt = usage.get("prompt_tokens")
        output = usage.get("completion_tokens")
        total = usage.get("total_tokens")
        cache = usage.get("cache_read_tokens", 0)
        if not all(type(value) is int and value >= 0 for value in (prompt, output, total, cache)):
            continue
        if prompt + cache + output != total:
            continue
        totals.update(
            {
                "prompt_tokens_non_cached": prompt,
                "cache_read_tokens": cache,
                "input_tokens_total": prompt + cache,
                "completion_tokens": output,
                "total_tokens": total,
            }
        )
        observed += 1
    missing = max(0, requests - observed) if requests is not None else None
    return {
        **{
            key: totals[key] if observed else None
            for key in (
                "prompt_tokens_non_cached",
                "cache_read_tokens",
                "input_tokens_total",
                "completion_tokens",
                "total_tokens",
            )
        },
        "requests": requests,
        "retries": retries,
        "usage_missing_attempts": missing,
        "usage_partial_attempts": partial,
        "usage_complete": complete and missing == 0 and not partial and observed <= requests,
    }


def _provider_failures(rows: list[dict], complete: bool) -> dict:
    """汇总 Provider 失败。

    complete 表示 Trace 校验通过，且每条失败尝试都带有可识别的 failure_stage。
    retryable 表示错误是否符合重试策略，不代表本次实际执行了重试。
    message_commit 等非 Provider 阶段的失败只计入 excluded_failures。
    """
    unknown = {
        "requests": None,
        "retryable": None,
        "non_retryable": None,
        "unknown_retryability": None,
        "by_error_type": None,
        "by_status_code": None,
        "by_provider_code": None,
        "unknown_status_code": None,
        "excluded_failures": None,
        "complete": False,
    }
    if not rows:
        return unknown
    failed = [row for row in rows if row["event"] == "model_attempt_ended" and row.get("stop_reason") == "error"]
    stages = {row.get("failure_stage") for row in failed}
    diagnostics_complete = (
        complete
        and stages <= {"provider_request", "message_commit"}
        and all(
            isinstance(row.get("error_type"), str) for row in failed if row.get("failure_stage") == "provider_request"
        )
    )
    if not diagnostics_complete:
        return unknown

    provider_rows = [row for row in failed if row.get("failure_stage") == "provider_request"]
    retryable = sum(row.get("retryable") is True for row in provider_rows)
    non_retryable = sum(row.get("retryable") is False for row in provider_rows)
    statuses = [row.get("status_code") for row in provider_rows]
    return {
        "requests": len(provider_rows),
        "retryable": retryable,
        "non_retryable": non_retryable,
        "unknown_retryability": len(provider_rows) - retryable - non_retryable,
        "by_error_type": dict(Counter(row["error_type"] for row in provider_rows)),
        "by_provider_code": dict(
            Counter(row["provider_code"] for row in provider_rows if isinstance(row.get("provider_code"), str))
        ),
        "by_status_code": dict(Counter(str(status) for status in statuses if type(status) is int)),
        "unknown_status_code": sum(type(status) is not int for status in statuses),
        "excluded_failures": len(failed) - len(provider_rows),
        "complete": True,
    }


def collect_metrics(
    root: Path,
    *,
    task_id: str,
    model: str | None,
    state: RunState | None,
    session_id: str | None,
    adapter_error: str | None,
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
                    if (
                        not isinstance(row, dict)
                        or row.get("seq") != seq
                        or row.get("run_id") != state.run_id
                        or not isinstance(row.get("event"), str)
                    ):
                        break
                    rows.append(row)
                else:
                    valid = True
        except OSError, UnicodeError, ValueError:
            pass

    summary = rows[-1] if rows and rows[-1]["event"] == "run_summary" else {}
    finished = rows[-2] if len(rows) >= 2 and rows[-2]["event"] == "run_finished" else {}
    attempts = sum(row["event"] == "model_attempt_started" for row in rows)
    tools = sum(row["event"] == "tool_call_started" for row in rows)
    statuses = Counter(
        row["status"] for row in rows if row["event"] == "tool_call_ended" and isinstance(row.get("status"), str)
    )
    complete = (
        bool(finished and summary)
        and valid
        and rows[0]["event"] == "run_started"
        and _paired(rows, "model_attempt", "attempt_id")
        and _paired(rows, "tool_call", "tool_call_id")
        and summary.get("model_attempts") == attempts
        and summary.get("tool_calls") == tools == sum(statuses.values())
        and summary.get("tool_statuses") == statuses
    )

    main_rows = [row for row in rows if row["event"] == "model_attempt_ended"]
    compaction_rows = [row for row in rows if row["event"] == "compaction_request_ended"]
    compaction_attempts = sum(row["event"] == "compaction_request_started" for row in rows)
    instrumentation_present = "compaction_requests" in summary or bool(compaction_attempts)
    compaction_complete = (
        complete
        and summary.get("compaction_requests") == compaction_attempts
        and _paired(rows, "compaction_request", "attempt_id")
    )
    main = _usage(main_rows, attempts if rows else None, summary.get("retries"), complete)
    compaction = _usage(
        compaction_rows,
        compaction_attempts if instrumentation_present else None,
        summary.get("compaction_retries"),
        compaction_complete,
    )
    total = _usage(
        main_rows + compaction_rows,
        attempts + compaction_attempts if instrumentation_present else None,
        summary["retries"] + summary["compaction_retries"]
        if "retries" in summary and "compaction_retries" in summary
        else None,
        complete and compaction_complete,
    )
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
        "main_agent_usage": main,
        "compaction_usage": compaction,
        "total_usage": total,
        "usage_missing_attempts": total["usage_missing_attempts"]
        if instrumentation_present
        else main["usage_missing_attempts"],
        "usage_complete": total["usage_complete"] and bool(total["requests"]),
        "compaction_usage_included": instrumentation_present,
        "tools": {"tool_calls": tools if rows else None, "tool_statuses": dict(statuses)},
        "retries": summary.get("retries"),
        "provider_failures": _provider_failures(rows, complete),
        "compactions": summary.get("compactions"),
        "compaction_token_delta": summary.get("compaction_token_delta"),
        "trace_complete": complete and (not instrumentation_present or compaction_complete),
        "trace": {
            "path": trace.as_posix() if trace_path and trace_path.is_file() else None,
            "complete": complete and (not instrumentation_present or compaction_complete),
        },
        "api_cost": None,
        "adapter_error": adapter_error,
    }


def populate_usage(context: AgentContext, metrics: dict) -> None:
    # Harbor 聚合字段无法区分部分 Usage 与完整 Usage。
    if metrics["usage_complete"]:
        usage = metrics["total_usage"] if "total_usage" in metrics else metrics["main_agent_usage"]
        context.n_input_tokens = usage["input_tokens_total"]
        context.n_output_tokens = usage["completion_tokens"]
        context.n_cache_tokens = usage["cache_read_tokens"]
