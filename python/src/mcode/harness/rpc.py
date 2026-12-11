"""为终端客户端提供按行分隔的 JSON-RPC 适配。"""

import asyncio
import json
import logging
import math
import os
import re
import sys
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from threading import Thread
from typing import Any, TextIO, cast, get_args
from uuid import uuid4

from pydantic import BaseModel

from mcode.coding.agent import CodingAgent
from mcode.coding.skills import SkillManager
from mcode.coding.workspace import Workspace
from mcode.context import ContextManager
from mcode.context.errors import ContextError
from mcode.context.estimator import TokenEstimator
from mcode.core.cancellation import RUN_DEADLINE, CancellationToken
from mcode.core.events import AgentEnd, AutoRetryEnd, AutoRetryStart, Event, MessageEnd, MessageStart, ToolCallEnd
from mcode.core.tools.catalog import ToolExecutionContext, ToolRegistry, ToolSpec
from mcode.core.tools.dispatcher import PermissionDecision
from mcode.session import CompactionEntry, Session, SessionStore
from mcode.session.errors import SessionError, SessionNotFoundError
from my_agent_llm import LLM, Config, Message, MessageContent
from my_agent_llm.config import DEFAULT_REQUEST_DEADLINE_SECONDS, ReasoningEffort
from my_agent_llm.providers.registry import PROVIDER_REGISTRY

from .errors import HarnessError, RunAlreadyActiveError
from .permissions import PermissionPrompt, ToolPolicy
from .run import Harness
from .tasks import TaskInput, task_tool
from .trace import RunTracer

logger = logging.getLogger(__name__)

_ERROR_MESSAGES = {
    "RunDeadlineExceeded": "The run reached its time limit.",
    "RequestDeadline": "The model request reached its time limit.",
    "RetryBudget": "The model retry budget was exhausted.",
    "SessionNotFoundError": "Session does not exist.",
    "SessionBusyError": "Session is in use.",
    "SessionCorruptionError": "The session log is damaged.",
    "SessionSchemaVersionError": "The session log uses an unsupported schema version.",
    "SessionPersistenceError": "The session log could not be updated.",
    "EntryNotFoundError": "The history entry does not exist.",
    "InvalidBranchOperationError": "The branch operation is invalid for the current session.",
    "RunAlreadyActiveError": "A run is already active.",
    "ContextBudgetExceeded": "The conversation exceeds the model input budget.",
    "ContextEstimationError": "The model input could not be estimated.",
    "ContextHistoryError": "The model view could not be built from this branch.",
    "CompactionError": "The conversation could not be compacted.",
    "CompactionValidationError": "The summary model returned an invalid result.",
    "MessageCommitError": "A conversation message could not be saved.",
    "ProviderError": "The model request failed.",
}
_EVENT_TYPES = {
    "agent_start": "run_started",
    "message_update": "assistant_delta",
    "tool_call_start": "tool_started",
    "tool_call_end": "tool_completed",
}
_EVENT_NAME = re.compile(r"(?<!^)(?=[A-Z])")


class RpcKernel:
    def __init__(
        self,
        output: TextIO,
        *,
        store: SessionStore | None = None,
        tools: ToolRegistry | None = None,
        permission_policy: ToolPolicy | None = None,
        approval_timeout_s: float = 60.0,
        tracer: RunTracer | None = None,
    ) -> None:
        if not math.isfinite(approval_timeout_s) or approval_timeout_s <= 0:
            raise ValueError("Approval timeout must be finite and positive")
        self._output = output
        self._workspace = Workspace()
        self._coding: CodingAgent | None = None
        self._provider = os.environ.get("MCODE_PROVIDER", "openai")
        self._model = os.environ.get("MCODE_MODEL", "")
        self._thinking: ReasoningEffort | None = None
        self._harness: Harness | None = None
        self._token_estimator = TokenEstimator()
        self._prompt_task: asyncio.Task[None] | None = None
        self._store = store if store is not None else SessionStore(os.environ.get("MCODE_SESSION_DIR"))
        self._session: Session | None = None
        self._ephemeral = False
        self._ephemeral_history: tuple[Message, ...] = ()
        self._context_window: int | None = None
        self._max_output_tokens: int | None = None
        self._tools = tools
        self._tasks_enabled = os.environ.get("MCODE_TASKS") == "1"
        self._permission_policy = permission_policy
        self._approval_timeout_s = approval_timeout_s
        self._approvals: dict[tuple[str, str], tuple[asyncio.Future[PermissionDecision], CancellationToken]] = {}
        self._tracer = tracer
        if self._tracer is None and os.environ.get("MCODE_TRACE") == "1":
            self._tracer = RunTracer(Path.home() / ".mcode" / "logs")

    async def authorize(
        self,
        tool: ToolSpec,
        args: BaseModel,
        context: ToolExecutionContext,
        *,
        on_waiting: Callable[[], None],
    ) -> PermissionDecision:
        if self._tools is not None and self._permission_policy is not None:
            decision = self._permission_policy(tool, args)
        elif (
            self._tasks_enabled and self._session is not None and tool.name == "todo" and tool.input_model is TaskInput
        ):
            assert isinstance(args, TaskInput)
            if self._permission_policy is not None:
                decision = self._permission_policy(tool, args)
            else:
                decision = (
                    PermissionDecision("allow")
                    if args.action == "list"
                    else PermissionPrompt(f"Task list operation: {args.action}", str(args.id) if args.id else None)
                )
        elif self._tools is None and self._coding is not None:
            decision = self._coding.policy.authorize(tool, args, context, self._permission_policy)
        else:
            decision = PermissionDecision("deny", "No tool permission policy configured")
        if isinstance(decision, PermissionDecision):
            return decision
        state = self._harness.state if self._harness else None
        token = context.cancellation_token
        if not isinstance(decision, PermissionPrompt) or state is None or token.is_cancelled():
            return PermissionDecision("deny", "Approval could not be requested")
        key = (state.run_id, context.tool_call_id)
        if key in self._approvals:
            return PermissionDecision("deny", "Approval is already pending")
        future = asyncio.get_running_loop().create_future()
        self._approvals[key] = (future, token)
        try:
            on_waiting()
            self._publish(
                "permission_requested",
                {
                    "tool_call_id": context.tool_call_id,
                    "tool_name": tool.name,
                    "summary": decision.summary,
                    "target": decision.target,
                },
                run_id=state.run_id,
                session_id=state.session_id,
                branch_id=state.branch_id,
            )
            async with asyncio.timeout(self._approval_timeout_s):
                return await future
        except TimeoutError:
            return PermissionDecision("deny", "Tool approval timed out")
        finally:
            self._approvals.pop(key, None)

    def _resolve_permission(self, params: dict) -> bool:
        run_id = self._string(params.get("run_id"), "run_id")
        call_id = self._string(params.get("tool_call_id"), "tool_call_id")
        decision = params.get("decision")
        if decision not in ("allow", "deny"):
            raise ValueError("Expected an allow or deny decision")
        pending = self._approvals.get((run_id, call_id))
        if pending is None:
            return False
        future, token = pending
        if future.done() or token.is_cancelled():
            return False
        future.set_result(PermissionDecision(decision))
        return True

    def _write(self, record: dict) -> None:
        print(json.dumps({"jsonrpc": "2.0", **record}, ensure_ascii=False), file=self._output, flush=True)

    def _reply(self, request_id: int | str | None, result: dict) -> None:
        self._write({"id": request_id, "request_id": request_id, "success": True, "result": result})

    def _error(self, request_id: int | str | None, code: int, kind: str, message: str) -> None:
        self._write(
            {
                "id": request_id,
                "request_id": request_id,
                "success": False,
                "error": {"code": code, "message": message, "data": {"kind": kind}},
            }
        )

    def _publish(
        self,
        name: str,
        payload: dict,
        *,
        event_type: str | None = None,
        run_id: str | None = None,
        session_id: str | None = None,
        branch_id: str | None = None,
    ) -> None:
        self._write(
            {
                "method": "event",
                "params": {
                    **payload,
                    "type": name,
                    "event_type": event_type or name,
                    "event_id": str(uuid4()),
                    "timestamp": datetime.now(UTC).isoformat(),
                    "run_id": run_id,
                    "session_id": session_id,
                    "branch_id": branch_id,
                    "payload": payload,
                },
            }
        )

    def _event(self, event: Event) -> Awaitable[None] | None:
        state = self._harness.state if self._harness else None
        if self._tracer is not None and state is not None:
            self._tracer.observe(event, run_id=state.run_id, session_id=state.session_id, branch_id=state.branch_id)
        name = _EVENT_NAME.sub("_", type(event).__name__).lower()
        payload = asdict(event)
        if isinstance(event, ToolCallEnd):
            payload.pop("diagnostics")
            payload.pop("approval_ms")
            payload.pop("execution_ms")
        event_type = _EVENT_TYPES.get(name)
        if isinstance(event, MessageStart):
            payload["message"] = {"role": "assistant", "content": ""}
        if isinstance(event, MessageEnd):
            if event.status == "committed":
                event_type = "assistant_message_committed"
            payload.pop("failure", None)
            payload.pop("retry_delay_ms", None)
            payload.pop("usage_partial", None)
            payload["message"] = {"role": "assistant", "content": event.text}
            payload["usage"] = dict(event.usage)
        if isinstance(event, AgentEnd):
            event_type = {
                "error": "run_failed",
                "cancelled": "run_cancelled",
                "blocked": "run_blocked",
                RUN_DEADLINE: "run_cancelled",
            }.get(event.stop_reason, "run_completed")
            if event.error:
                payload["error"] = _ERROR_MESSAGES.get(event.error_code, "The run could not complete.")
        if isinstance(event, AutoRetryStart):
            payload["error_message"] = "The model request will be retried."
        if isinstance(event, AutoRetryEnd) and event.final_error:
            payload["final_error"] = "The model retry did not succeed."
        self._publish(
            name,
            payload,
            event_type=event_type,
            run_id=state.run_id if state else None,
            session_id=state.session_id if state else None,
            branch_id=state.branch_id if state else None,
        )
        if isinstance(event, AgentEnd) and self._coding is not None:
            return self._coding.background.finish_run()
        return None

    def _get_harness(self) -> Harness:
        if self._harness is None:
            provider = self._provider
            prefix = provider.upper()
            if not self._model:
                raise ValueError("Configure a model with MCODE_MODEL or the client model option")
            llm = LLM(
                Config(
                    provider=provider,
                    model=self._model,
                    api_key=os.environ.get("MCODE_API_KEY") or os.environ.get(f"{prefix}_API_KEY"),
                    base_url=os.environ.get("MCODE_BASE_URL") or os.environ.get(f"{prefix}_BASE_URL"),
                    reasoning_effort=self._thinking if provider == "deepseek" else None,
                    request_deadline_s=self._positive_int(
                        os.environ.get("MCODE_REQUEST_DEADLINE_SECONDS"),
                        "MCODE_REQUEST_DEADLINE_SECONDS",
                    )
                    or DEFAULT_REQUEST_DEADLINE_SECONDS,
                    max_retries=0,
                )
            )
            if self._coding is None:
                self._coding = self._assemble_coding(self._workspace, "review")
            tools = self._coding.tools
            if self._tasks_enabled and self._session is not None:
                tools = ToolRegistry()
                for tool in self._coding.tools.list():
                    tools.register(tool)
                tools.register(task_tool(self._store.task_path(self._session.session_id)))
            self._harness = Harness(
                llm,
                permission_gate=self,
                tools=tools,
                observers=(self._event,),
                context=ContextManager(estimator=self._token_estimator),
                context_window=self._context_window or self._positive_int(os.environ.get("MCODE_CONTEXT_WINDOW")),
                max_output_tokens=self._max_output_tokens
                or self._positive_int(os.environ.get("MCODE_MAX_OUTPUT_TOKENS")),
                run_deadline_s=self._positive_int(
                    os.environ.get("MCODE_RUN_DEADLINE_SECONDS"), "MCODE_RUN_DEADLINE_SECONDS"
                ),
            )
        return self._harness

    @staticmethod
    def _content(value: Any) -> MessageContent:
        return Message(role="user", content=value).content

    @staticmethod
    def _positive_int(value: Any, setting: str = "Context settings") -> int | None:
        if value is None:
            return None
        if isinstance(value, str) and value.isascii() and value.isdecimal():
            value = int(value)
        if type(value) is not int or value <= 0:
            raise ValueError(f"{setting} must be a positive integer")
        return value

    @staticmethod
    def _parse_thinking(value: Any) -> ReasoningEffort:
        if not isinstance(value, str):
            raise ValueError("Thinking level must be off, low, high, or max.")
        normalized = value.strip().lower()
        if normalized == "off":
            normalized = "none"
        if normalized not in get_args(ReasoningEffort):
            raise ValueError("Thinking level must be off, low, high, or max.")
        return cast(ReasoningEffort, normalized)

    def _thinking_level(self) -> ReasoningEffort | None:
        return (self._thinking or "high") if self._provider == "deepseek" else None

    def _set_thinking(self, value: Any) -> None:
        if self._provider != "deepseek":
            raise ValueError("Thinking level is configurable for the DeepSeek provider.")
        level = self._parse_thinking(value)
        if level != self._thinking:
            self._thinking = level
            self._harness = None

    @staticmethod
    def _string(value: Any, field: str, *, optional: bool = False) -> str | None:
        if value is None and optional:
            return None
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{field} must be a nonempty string")
        return value

    def _selected(self) -> Session:
        if self._session is None:
            raise SessionNotFoundError("No session is selected")
        return self._session

    async def _history(self, branch_id: str | None = None) -> dict:
        if self._session is None:
            if branch_id is not None:
                raise SessionNotFoundError("No session is selected")
            return {"messages": [message.model_dump(mode="json") for message in self._ephemeral_history], "entries": []}
        return await self._session_history(self._session, branch_id)

    @staticmethod
    async def _session_history(session: Session, branch_id: str | None = None) -> dict:
        snapshot = await session.get_history(branch_id)
        return {
            "session_id": snapshot.info.session_id,
            "session_name": snapshot.info.title,
            "session": snapshot.info.model_dump(mode="json"),
            "branch": snapshot.branch.model_dump(mode="json"),
            "messages": [entry.message for entry in snapshot.messages],
            "entries": [entry.model_dump(mode="json") for entry in snapshot.entries],
            "interrupted_runs": [run.model_dump(mode="json") for run in snapshot.interrupted_runs],
        }

    async def _select(self, session: Session | None) -> dict:
        previous = self._session
        try:
            history = await self._session_history(session) if session is not None else {"messages": [], "entries": []}
            if previous is not None and previous is not session:
                await previous.close()
        except BaseException:
            if session is not None and session is not previous:
                await session.close()
            raise
        self._session = session
        if self._tasks_enabled:
            self._harness = None
        self._ephemeral = session is None
        self._ephemeral_history = ()
        branch = history.get("branch", {})
        self._publish(
            "session_changed",
            {"session": history.get("session"), "branch": branch or None},
            session_id=history.get("session_id"),
            branch_id=branch.get("branch_id"),
        )
        return history

    async def _ensure_session(self) -> None:
        if self._session is None and not self._ephemeral:
            await self._select(await self._store.create())

    async def _resume(self, session_id: str) -> dict:
        if self._session is not None and self._session.session_id == session_id:
            # 重新打开当前会话时走 JSONL 恢复流程，先释放该会话自己的写锁。
            await self._session.close()
            self._session = None
            self._harness = None
        return await self._select(await self._store.open(session_id))

    async def _initialize(self, params: dict) -> dict:
        model = params.get("model", self._model)
        if not isinstance(model, str):
            raise ValueError("Model must be a string")
        thinking = self._thinking
        if self._provider == "deepseek":
            requested_thinking = params.get("thinking")
            if requested_thinking is None and thinking is None:
                requested_thinking = os.environ.get("MCODE_THINKING") or None
            if requested_thinking is not None:
                thinking = self._parse_thinking(requested_thinking)
        elif params.get("thinking") is not None:
            raise ValueError("Thinking level is configurable for the DeepSeek provider.")
        context_window = self._positive_int(params.get("context_window", self._context_window))
        max_output_tokens = self._positive_int(params.get("max_output_tokens", self._max_output_tokens))
        tasks_enabled = params.get("enable_tasks", self._tasks_enabled)
        if type(tasks_enabled) is not bool:
            raise ValueError("enable_tasks must be a boolean")
        resume = params.get("resume")
        title = self._string(params.get("name"), "name", optional=True)
        raw_workspace = self._string(params.get("workspace"), "workspace", optional=True)
        workspace = Workspace(raw_workspace) if raw_workspace is not None else self._workspace
        previous_mode = self._coding.policy.mode if self._coding is not None else "review"
        mode = params.get("mode", previous_mode)
        if resume is not None and type(resume) not in (str, bool):
            raise ValueError("resume must be a session ID or a boolean")
        rebind = self._coding is None or workspace != self._workspace or mode != previous_mode
        coding = self._assemble_coding(workspace, mode) if rebind else self._coding
        assert coding is not None
        try:
            if not rebind:
                coding.discover_skills()
            history = await self._initialize_session(params, resume, title)
        except BaseException:
            if rebind:
                await coding.close()
            raise
        previous = self._coding
        self._workspace, self._coding = workspace, coding
        if rebind or (model, context_window, max_output_tokens, tasks_enabled, thinking) != (
            self._model,
            self._context_window,
            self._max_output_tokens,
            self._tasks_enabled,
            self._thinking,
        ):
            self._harness = None
        self._tasks_enabled = tasks_enabled
        self._model, self._context_window, self._max_output_tokens = model, context_window, max_output_tokens
        self._thinking = thinking
        if rebind and previous is not None:
            try:
                await previous.close()
            except Exception:
                logger.exception("Could not fully close the previous Coding Runtime")
        result = {
            "status": "ok",
            "workspace": str(workspace.root),
            "model": model,
            "mode": mode,
            "provider": self._provider,
            "thinking_level": self._thinking_level(),
            **history,
        }
        if mode == "autonomous" and self._tools is None:
            warning = "Autonomous mode runs Bash with your account permissions and without OS isolation."
            logger.warning("%s", warning)
            result["permission_warning"] = warning
        return result

    async def _initialize_session(self, params: dict, resume: str | bool | None, title: str | None) -> dict:
        if params.get("no_session"):
            return await self._select(None)
        elif isinstance(resume, str):
            return await self._resume(resume)
        elif params.get("new_session"):
            return await self._select(await self._store.create(title))
        elif resume or params.get("continue_session"):
            sessions = await self._store.list()
            return (
                await self._resume(sessions[0].session_id)
                if sessions
                else await self._select(
                    await self._store.create(title),
                )
            )
        elif self._session is None and not self._ephemeral:
            return await self._select(await self._store.create(title))
        return await self._history()

    def _assemble_coding(self, workspace: Workspace, mode: str) -> CodingAgent:
        user_root = os.environ.get("MCODE_USER_SKILLS_DIR")
        return CodingAgent(
            workspace,
            mode,
            tools=self._tools,
            user_skills=Path(user_root) if user_root else None,
            extra_instructions=os.environ.get("MCODE_SYSTEM_PROMPT", ""),
            session_directory=lambda: self._session.tool_results_dir if self._session is not None else None,
        )

    @property
    def _skills(self) -> SkillManager | None:
        return self._coding.skills if self._coding is not None else None

    async def _prompt(self, request_id: int | str, content: MessageContent) -> None:
        try:
            await self._ensure_session()
            harness = self._get_harness()
            coding = self._coding
            assert coding is not None
            result = await harness.run(
                content,
                session=self._session,
                messages=self._ephemeral_history,
                system_prompt=lambda: coding.system_prompt(harness.tools),
            )
            if self._session is None:
                self._ephemeral_history = result.messages
            error_kind = result.state.error_code
            error = _ERROR_MESSAGES.get(error_kind, "The run could not complete.") if result.state.error else None
            self._reply(
                request_id,
                {
                    "run_id": result.state.run_id,
                    "session_id": result.state.session_id,
                    "branch_id": result.state.branch_id,
                    "status": result.state.status,
                    "stop_reason": result.state.stop_reason,
                    "error": error,
                    "error_kind": error_kind,
                    "final_text": result.final_text,
                },
            )
        except TypeError, ValueError:
            self._error(request_id, -32602, "InvalidParameters", "Check the provider, model and context settings.")
        except Exception as error:
            self._operation_error(request_id, error)
        finally:
            if self._tracer is not None:
                self._tracer.close()

    def _operation_error(self, request_id: int | str, error: Exception) -> None:
        kind = type(error).__name__
        if isinstance(error, (SessionError, ContextError, HarnessError)):
            self._error(request_id, -32000, kind, _ERROR_MESSAGES.get(kind, "The operation could not complete."))
        else:
            logger.debug("RPC operation failed", exc_info=error)
            self._error(request_id, -32603, "InternalError", "The kernel could not complete the operation.")

    async def _shutdown(self) -> None:
        try:
            if self._harness:
                self._harness.abort("shutdown")
            if self._prompt_task is not None:
                await self._prompt_task
            if self._session is not None:
                await self._session.close()
                self._session = None
        finally:
            try:
                if self._coding is not None:
                    await self._coding.close()
            finally:
                if self._tracer is not None:
                    self._tracer.close()

    async def _branch_changed(self) -> dict:
        history = await self._history()
        self._publish(
            "branch_changed",
            {"branch": history["branch"]},
            session_id=history["session_id"],
            branch_id=history["branch"]["branch_id"],
        )
        return history

    async def _session_operation(self, method: str, params: dict) -> dict:
        match method:
            case "session_new":
                title = self._string(params.get("title", params.get("name")), "title", optional=True)
                return await self._select(await self._store.create(title))
            case "session_list":
                return {"sessions": [info.model_dump(mode="json") for info in await self._store.list()]}
            case "session_resume":
                return await self._resume(self._string(params.get("session_id"), "session_id"))
            case "session_history":
                return await self._history(self._string(params.get("branch_id"), "branch_id", optional=True))
            case "session_tree":
                return (await self._selected().get_tree()).model_dump(mode="json")
            case "session_stats":
                snapshot = await self._selected().get_history()
                return {
                    "messages": len(snapshot.messages),
                    "entries": len(snapshot.entries),
                    "compactions": sum(isinstance(entry, CompactionEntry) for entry in snapshot.entries),
                }
            case "session_branch":
                session = self._selected()
                branch_id = self._string(params.get("branch_id"), "branch_id", optional=True)
                target_id = self._string(params.get("target_id", params.get("node_id")), "target_id", optional=True)
                if branch_id is not None:
                    if target_id is not None:
                        raise ValueError("Specify one branch or rewind target")
                    await session.switch_branch(branch_id)
                    return await self._branch_changed()
                if target_id is not None:
                    await session.rewind(target_id)
                    return await self._branch_changed()
                branches = await session.list_branches()
                return {
                    "branches": [branch.model_dump(mode="json") for branch in branches],
                    "active_branch_id": (await session.get_history()).branch.branch_id,
                }
            case "session_fork":
                target = self._string(params.get("from_entry_id"), "from_entry_id")
                name = self._string(params.get("name"), "name", optional=True)
                branch = await self._selected().fork(target, name)
                return {"branch": branch.model_dump(mode="json")}
            case "session_rewind":
                target = self._string(params.get("to_entry_id"), "to_entry_id")
                await self._selected().rewind(target)
                return await self._branch_changed()
            case "session_delete":
                session_id = self._string(params.get("session_id"), "session_id")
                if self._session is not None and self._session.session_id == session_id:
                    await self._session.close()
                    self._session = None
                    if self._tasks_enabled:
                        self._harness = None
                    try:
                        await self._store.delete(session_id)
                    except SessionError:
                        try:
                            self._session = await self._store.open(session_id)
                        except SessionError:
                            pass
                        raise
                    self._publish("session_changed", {"session": None, "branch": None})
                else:
                    await self._store.delete(session_id)
                return {"deleted": True}

    async def handle(self, line: str) -> bool:
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            self._error(None, -32700, "ParseError", "Invalid JSON")
            return True
        if not isinstance(request, dict):
            self._error(None, -32600, "InvalidRequest", "Expected a request object")
            return True
        request_id = request.get("request_id", request.get("id"))
        method = request.get("method")
        params = request.get("params", {})
        if (
            request.get("jsonrpc", "2.0") != "2.0"
            or not isinstance(method, str)
            or not isinstance(params, dict)
            or type(request_id) not in (int, str)
        ):
            self._error(None, -32600, "InvalidRequest", "Invalid RPC request")
            return True

        busy = self._prompt_task is not None and not self._prompt_task.done()
        try:
            if busy and (
                method
                in {
                    "initialize",
                    "session_new",
                    "session_resume",
                    "session_delete",
                    "session_fork",
                    "session_rewind",
                    "model_switch",
                }
                or method == "session_branch"
                and params.keys() & {"branch_id", "target_id", "node_id"}
                or method == "thinking_set"
                and "level" in params
            ):
                raise RunAlreadyActiveError("A run is already active")
            match method:
                case "initialize":
                    result = await self._initialize(params)
                case "prompt":
                    content = self._content(params.get("message", params.get("text")))
                    if busy:
                        behavior = params.get("streamingBehavior")
                        if behavior not in ("steer", "followUp"):
                            raise RunAlreadyActiveError("A run is already active")
                        result = {"queued": self._enqueue(content, behavior == "steer")}
                    else:
                        self._prompt_task = asyncio.create_task(self._prompt(request_id, content))
                        await asyncio.sleep(0)
                        return True
                case "steer" | "followup":
                    result = {"queued": self._enqueue(self._content(params.get("message")), method == "steer")}
                case "abort":
                    result = {"aborted": self._harness.abort() if self._harness else False}
                case "permission_reply":
                    result = {"accepted": self._resolve_permission(params)}
                case "clear_queue":
                    if self._harness:
                        self._harness.clear_queue()
                    result = {}
                case (
                    "session_new"
                    | "session_list"
                    | "session_resume"
                    | "session_history"
                    | "session_tree"
                    | "session_stats"
                    | "session_branch"
                    | "session_fork"
                    | "session_rewind"
                    | "session_delete"
                ):
                    result = await self._session_operation(method, params)
                case "model_switch":
                    model = self._string(params.get("model"), "model")
                    provider = self._string(params.get("provider", self._provider), "provider")
                    if provider not in PROVIDER_REGISTRY:
                        raise ValueError("Unknown provider")
                    self._model, self._provider, self._harness = model, provider, None
                    result = {"model": model, "provider": provider, "thinking_level": self._thinking_level()}
                case "thinking_set":
                    if "level" in params:
                        self._set_thinking(params["level"])
                    result = {"thinking_level": self._thinking_level()}
                case "shutdown":
                    await self._shutdown()
                    result = {}
                case _:
                    self._error(request_id, -32601, "MethodNotFound", "Unknown RPC method")
                    return True
        except (ValueError, TypeError) as error:
            message = str(error) if method in {"initialize", "thinking_set"} else "Check the RPC method parameters."
            self._error(request_id, -32602, "InvalidParameters", message)
            return True
        except Exception as error:
            self._operation_error(request_id, error)
            return True

        self._reply(request_id, result)
        return method != "shutdown"

    def _enqueue(self, content: MessageContent, steering: bool) -> bool:
        if self._harness is None:
            return False
        return self._harness.steer(content) if steering else self._harness.followup(content)

    async def serve(self, source: TextIO) -> None:
        loop = asyncio.get_running_loop()
        lines: asyncio.Queue[str | None] = asyncio.Queue()

        def read() -> None:
            try:
                remainder = b""
                while chunk := os.read(source.fileno(), 8192):
                    *complete, remainder = (remainder + chunk).split(b"\n")
                    for line in complete:
                        loop.call_soon_threadsafe(lines.put_nowait, line.decode("utf-8", errors="replace"))
                if remainder:
                    loop.call_soon_threadsafe(lines.put_nowait, remainder.decode("utf-8", errors="replace"))
            except OSError, RuntimeError:
                pass
            finally:
                try:
                    loop.call_soon_threadsafe(lines.put_nowait, None)
                except RuntimeError:
                    pass

        # Windows 上的 asyncio 无法注册标准输入管道。
        Thread(target=read, daemon=True, name="mcode-rpc-stdin").start()
        try:
            while (line := await lines.get()) is not None:
                if not await self.handle(line):
                    break
        finally:
            await self._shutdown()


if __name__ == "__main__":
    asyncio.run(RpcKernel(sys.stdout).serve(sys.stdin))
