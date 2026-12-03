import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest

pytest.importorskip("harbor")
from harbor.models.agent.context import AgentContext
from mcode.evaluation.terminal_bench.metrics import collect_metrics, populate_usage
from mcode.harness.run import RunState, RunStatus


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
