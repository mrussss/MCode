"""用现有运行事件记录独立、按需启用的 JSONL 诊断。"""

import json
import logging
import os
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import TextIO
from uuid import UUID

from mcode.core.cancellation import RUN_DEADLINE
from mcode.core.events import (
    AgentEnd,
    AgentStart,
    AutoRetryEnd,
    AutoRetryStart,
    CompactionRequest,
    ContextCompacted,
    Event,
    MessageEnd,
    MessageStart,
    ToolCallEnd,
    ToolCallStart,
    ToolCallUpdate,
)
from mcode.session.jsonl import private_directory
from my_agent_llm.events import sanitize_error_message
from my_agent_llm.models import TurnOutcome

logger = logging.getLogger(__name__)

_RECORDED_EVENTS = (
    AgentStart,
    AgentEnd,
    MessageStart,
    MessageEnd,
    ToolCallStart,
    ToolCallEnd,
    ToolCallUpdate,
    ContextCompacted,
    CompactionRequest,
    AutoRetryStart,
    AutoRetryEnd,
)
_STOP_REASONS = {reason.value for reason in TurnOutcome} | {
    "blocked",
    "cancelled",
    "error",
    "tool_terminated",
    RUN_DEADLINE,
}


def _elapsed(start: float | None, end: float) -> float | None:
    return round((end - start) * 1000, 3) if start is not None else None


def _stop_reason(reason: str) -> str:
    return reason if reason in _STOP_REASONS else "unknown"


@dataclass(slots=True)
class _Run:
    file: TextIO
    run_id: str
    session_id: str | None
    branch_id: str | None
    seq: int = 0
    started: float | None = None
    attempts: dict[int, float] = field(default_factory=dict)
    compaction_attempts: dict[int, float] = field(default_factory=dict)
    compaction_requests: int = 0
    tools: dict[str, float] = field(default_factory=dict)
    approvals: dict[str, float] = field(default_factory=dict)
    usage: Counter[str] = field(default_factory=Counter)
    attempt_statuses: Counter[str] = field(default_factory=Counter)
    tool_statuses: Counter[str] = field(default_factory=Counter)
    model_attempts: int = 0
    usage_statuses: Counter[str] = field(default_factory=Counter)
    tool_calls: int = 0
    retries: int = 0
    compactions: int = 0
    compaction_token_delta: int = 0

    def write(self, name: str, **fields: object) -> None:
        self.seq += 1
        self.file.write(
            json.dumps(
                {
                    "schema_version": 1,
                    "seq": self.seq,
                    "event": name,
                    "timestamp": datetime.now(UTC).isoformat(),
                    "run_id": self.run_id,
                    "session_id": self.session_id,
                    "branch_id": self.branch_id,
                    **fields,
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )
            + "\n"
        )


class RunTracer:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._run: _Run | None = None
        self._failed = False

    @staticmethod
    def _open(path: str, flags: int) -> int:
        return os.open(path, flags, 0o600)

    def observe(
        self,
        event: Event,
        *,
        run_id: str,
        session_id: str | None = None,
        branch_id: str | None = None,
    ) -> None:
        if self._failed or not isinstance(event, _RECORDED_EVENTS):
            return
        if isinstance(event, ToolCallUpdate) and event.phase == "progress":
            return

        try:
            if self._run is None or self._run.run_id != run_id:
                self.close()
                if self._failed:
                    return
                if str(UUID(run_id)) != run_id:
                    raise ValueError("Invalid run ID")
                private_directory(self.root, tighten=True)
                file = open(self.root / f"{run_id}.jsonl", "x", encoding="utf-8", opener=self._open)
                self._run = _Run(file, run_id, session_id, branch_id)
            self._record(self._run, event, perf_counter())
            if isinstance(event, AgentEnd):
                self.close()
        except Exception as error:
            self._disable(error)
            self.close()

    @staticmethod
    def _record(run: _Run, event: Event, now: float) -> None:
        match event:
            case AgentStart():
                run.started = now
                run.write("run_started")
            case AgentEnd():
                duration = _elapsed(run.started, now)
                run.write(
                    "run_finished",
                    duration_ms=duration,
                    iterations=event.iterations,
                    stop_reason=_stop_reason(event.stop_reason),
                    error_code=event.error_code,
                    error_type=event.error_code,
                    error=sanitize_error_message(event.error) if event.error else None,
                )
                run.write(
                    "run_summary",
                    duration_ms=duration,
                    iterations=event.iterations,
                    model_attempts=run.model_attempts,
                    attempt_statuses=dict(run.attempt_statuses),
                    usage=dict(run.usage),
                    usage_statuses=dict(run.usage_statuses),
                    tool_calls=run.tool_calls,
                    tool_statuses=dict(run.tool_statuses),
                    retries=run.retries,
                    compactions=run.compactions,
                    compaction_token_delta=run.compaction_token_delta,
                    compaction_requests=run.compaction_requests,
                    compaction_retries=0,
                )
            case MessageStart():
                run.attempts[event.attempt_id] = now
                run.model_attempts += 1
                run.write("model_attempt_started", attempt_id=event.attempt_id)
            case MessageEnd():
                usage = {key: count for key, count in event.usage if isinstance(key, str) and type(count) is int}
                usage_status = "unknown" if not usage else "partial" if event.usage_partial else "reported"
                run.usage_statuses[usage_status] += 1
                run.usage.update(usage)
                run.attempt_statuses[event.status] += 1
                failure = event.failure
                diagnostics = (
                    {}
                    if failure is None
                    else {
                        "error_type": failure.error_type,
                        "cause_type": failure.cause_type,
                        "status_code": failure.status_code,
                        "provider_code": failure.provider_code,
                        "retryable": failure.retryable,
                        "error_summary": failure.message,
                        "failure_stage": failure.stage,
                    }
                )
                run.write(
                    "model_attempt_ended",
                    attempt_id=event.attempt_id,
                    status=event.status,
                    stop_reason=_stop_reason(event.stop_reason),
                    attempt_elapsed_ms=_elapsed(run.attempts.pop(event.attempt_id, None), now),
                    usage=usage,
                    usage_status=usage_status,
                    retry_delay_ms=event.retry_delay_ms,
                    **diagnostics,
                )
            case ToolCallStart():
                run.tools[event.tool_call_id] = now
                run.tool_calls += 1
                run.write("tool_call_started", tool_call_id=event.tool_call_id, tool_name=event.tool_name)
            case ToolCallUpdate(phase="awaiting_permission"):
                run.approvals[event.tool_call_id] = now
            case ToolCallUpdate(phase="running"):
                if (started := run.approvals.pop(event.tool_call_id, None)) is not None:
                    run.write(
                        "tool_approval_ended", tool_call_id=event.tool_call_id, approval_wait_ms=_elapsed(started, now)
                    )
            case ToolCallEnd():
                run.approvals.pop(event.tool_call_id, None)
                run.tool_statuses[event.status] += 1
                run.write(
                    "tool_call_ended",
                    tool_call_id=event.tool_call_id,
                    tool_name=event.tool_name,
                    status=event.status,
                    error_code=event.error_code,
                    tool_call_elapsed_ms=_elapsed(run.tools.pop(event.tool_call_id, None), now),
                    approval_wait_ms=event.approval_ms,
                    execution_ms=event.execution_ms,
                    diagnostics=dict(event.diagnostics),
                )
            case CompactionRequest(status="started"):
                run.compaction_attempts[event.attempt_id] = now
                run.compaction_requests += 1
                run.write("compaction_request_started", attempt_id=event.attempt_id)
            case CompactionRequest():
                run.write(
                    "compaction_request_ended",
                    attempt_id=event.attempt_id,
                    status=event.status,
                    attempt_elapsed_ms=_elapsed(run.compaction_attempts.pop(event.attempt_id, None), now),
                    usage={key: count for key, count in event.usage if isinstance(key, str) and type(count) is int},
                )
            case ContextCompacted():
                run.compactions += 1
                run.compaction_token_delta += event.tokens_after - event.tokens_before
                run.write(
                    "context_compacted",
                    compaction_entry_id=event.entry_id,
                    tokens_before=event.tokens_before,
                    tokens_after=event.tokens_after,
                    input_budget=event.input_budget,
                )
            case AutoRetryStart():
                run.write(
                    "retry_started",
                    attempt=event.attempt,
                    max_attempts=event.max_attempts,
                    delay_ms=event.delay_ms,
                    error_message=sanitize_error_message(event.error_message),
                )
            case AutoRetryEnd():
                run.retries += event.attempt
                run.write(
                    "retry_ended",
                    attempt=event.attempt,
                    success=event.success,
                    failed=not event.success,
                    final_error=sanitize_error_message(event.final_error) if event.final_error else None,
                )

    def _disable(self, error: Exception) -> None:
        if not self._failed:
            self._failed = True
            logger.warning("Run trace disabled after %s", type(error).__name__)

    def close(self) -> None:
        run, self._run = self._run, None
        if run is not None:
            try:
                # 文件关闭时刷新缓冲区。
                run.file.close()
            except Exception as error:
                self._disable(error)
