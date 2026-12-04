import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest

pytest.importorskip("harbor")
from harbor.models.agent.context import AgentContext
from mcode.evaluation.terminal_bench.metrics import collect_metrics, populate_usage
from mcode.harness.run import RunState, RunStatus


def _write_trace(tmp_path, run_id, rows):
    trace = tmp_path / "traces"
    trace.mkdir(exist_ok=True)
    (trace / f"{run_id}.jsonl").write_text("\n".join(
        json.dumps({**row, "seq": seq, "run_id": run_id}) for seq, row in enumerate(rows, 1)
    ))


def test_provider_failure_statistics_are_summarized(tmp_path):
    run_id = str(uuid4())
    state = RunState(run_id, RunStatus.FAILED, datetime.now(UTC))
    rows = [
        {"event": "run_started"},
        {"event": "model_attempt_started", "attempt_id": 1},
        {"event": "model_attempt_ended", "attempt_id": 1, "status": "discarded", "stop_reason": "error",
         "error_type": "RateLimitError", "status_code": 429, "provider_code": "rate_limit_exceeded",
         "retryable": True, "failure_stage": "provider_request"},
        {"event": "model_attempt_started", "attempt_id": 2},
        {"event": "model_attempt_ended", "attempt_id": 2, "status": "discarded", "stop_reason": "error",
         "error_type": "APITimeoutError", "status_code": None, "retryable": True,
         "failure_stage": "provider_request"},
        {"event": "model_attempt_started", "attempt_id": 3},
        {"event": "model_attempt_ended", "attempt_id": 3, "status": "committed", "stop_reason": "completed"},
        {"event": "run_finished", "duration_ms": 1000, "error": "rate limited", "error_type": "ProviderError"},
        {"event": "run_summary", "model_attempts": 3, "tool_calls": 0, "tool_statuses": {}, "retries": 2},
    ]
    _write_trace(tmp_path, run_id, rows)
    metrics = collect_metrics(
        tmp_path, task_id="t", model="m", state=state, session_id=None, adapter_error=None,
    )
    failures = metrics["provider_failures"]
    assert metrics["trace_complete"]
    assert failures == {
        "requests": 2, "retryable": 2, "non_retryable": 0, "unknown_retryability": 0,
        "by_error_type": {"RateLimitError": 1, "APITimeoutError": 1},
        "by_provider_code": {"rate_limit_exceeded": 1}, "by_status_code": {"429": 1}, "unknown_status_code": 1,
        "excluded_failures": 0, "complete": True,
    }


def test_message_commit_failure_is_not_counted_as_provider_failure(tmp_path):
    run_id = str(uuid4())
    state = RunState(run_id, RunStatus.FAILED, datetime.now(UTC))
    rows = [
        {"event": "run_started"},
        {"event": "model_attempt_started", "attempt_id": 1},
        {"event": "model_attempt_ended", "attempt_id": 1, "status": "discarded", "stop_reason": "error",
         "error_type": "SessionPersistenceError", "retryable": False,
         "failure_stage": "message_commit"},
        {"event": "run_finished", "duration_ms": 1000},
        {"event": "run_summary", "model_attempts": 1, "tool_calls": 0, "tool_statuses": {}, "retries": 0},
    ]
    _write_trace(tmp_path, run_id, rows)
    metrics = collect_metrics(
        tmp_path, task_id="t", model="m", state=state, session_id=None, adapter_error=None,
    )
    failures = metrics["provider_failures"]
    assert failures["requests"] == 0
    assert failures["by_error_type"] == {}
    assert failures["excluded_failures"] == 1
    assert failures["complete"] is True


def test_incomplete_trace_does_not_fake_provider_statistics(tmp_path):
    run_id = str(uuid4())
    state = RunState(run_id, RunStatus.FAILED, datetime.now(UTC))
    rows = [
        {"event": "run_started"},
        {"event": "model_attempt_started", "attempt_id": 1},
        {"event": "model_attempt_ended", "attempt_id": 1, "status": "discarded", "stop_reason": "error"},
        {"event": "run_finished", "duration_ms": 1000},
        {"event": "run_summary", "model_attempts": 1, "tool_calls": 0, "tool_statuses": {}, "retries": 1},
    ]
    _write_trace(tmp_path, run_id, rows)
    metrics = collect_metrics(
        tmp_path, task_id="t", model="m", state=state, session_id=None, adapter_error=None,
    )
    failures = metrics["provider_failures"]
    assert not failures["complete"]
    assert failures["requests"] is None and failures["retryable"] is None
    assert failures["by_error_type"] is None and failures["by_status_code"] is None


def test_partial_usage_and_unmatched_tool_are_visible(tmp_path):
    run_id = str(uuid4())
    state = RunState(run_id, RunStatus.FAILED, datetime.now(UTC))
    trace = tmp_path / "traces"
    trace.mkdir()
    rows = [
        {"event": "run_started"},
        {"event": "model_attempt_started", "attempt_id": 1},
        {"event": "model_attempt_ended", "attempt_id": 1,
         "usage": {"prompt_tokens": 5, "cache_read_tokens": 2, "completion_tokens": 3, "total_tokens": 10}},
        {"event": "model_attempt_started", "attempt_id": 2},
        {"event": "model_attempt_ended", "attempt_id": 2, "usage": {}},
        {"event": "tool_call_started", "tool_call_id": "only-start"},
        {"event": "run_finished", "duration_ms": 1000},
        {"event": "run_summary", "model_attempts": 2, "tool_calls": 1, "tool_statuses": {}, "retries": 1},
    ]
    (trace / f"{run_id}.jsonl").write_text("\n".join(
        json.dumps({**row, "seq": seq, "run_id": run_id}) for seq, row in enumerate(rows, 1)
    ))
    metrics = collect_metrics(
        tmp_path, task_id="t", model="m", state=state, session_id=None, adapter_error=None,
    )
    context = AgentContext()
    populate_usage(context, metrics)
    assert context.is_empty()
    assert metrics["main_agent_usage"]["input_tokens_total"] == 7
    assert metrics["usage_missing_attempts"] == 1 and metrics["retries"] == 1
    assert not metrics["trace_complete"] and not metrics["usage_complete"]
    assert metrics["tools"] == {"tool_calls": 1, "tool_statuses": {}}
    assert metrics["provider_failures"]["complete"] is False
    assert metrics["provider_failures"]["requests"] is None
