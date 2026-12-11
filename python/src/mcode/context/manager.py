"""构建符合预算的模型视图，并持久化成功的压缩结果。"""

from copy import deepcopy
from dataclasses import replace

from mcode.session import CompactionData, CompactionEntry, Session, SessionSnapshot

from .bridge import bind_history, instruction
from .budget import BudgetPolicy, guarded_input_tokens
from .builder import ContextMessage, complete_exchanges, fit_tool_outputs, turn_starts
from .compaction import PROMPT_VERSION, Summarizer, summarize, summary_message, validate_summary
from .errors import CompactionError, ContextBudgetExceeded, ContextHistoryError
from .estimator import TokenEstimator
from .models import ContextRequest, ContextView
from .offload import OffloadPolicy, offload_tool_outputs


class ContextManager:
    def __init__(
        self,
        *,
        budget: BudgetPolicy | None = None,
        estimator: TokenEstimator | None = None,
        summarizer: Summarizer | None = None,
        offload: OffloadPolicy | None = None,
        tool_results_dir: str | None = None,
    ) -> None:
        self.budget = budget or BudgetPolicy()
        self.estimator = estimator or TokenEstimator()
        self.summarizer = summarizer
        self.offload = offload or OffloadPolicy()
        self.tool_results_dir = tool_results_dir

    async def estimate(self, request: ContextRequest) -> int:
        return self.estimator.estimate(request, request.messages)

    @staticmethod
    def _instructions(request: ContextRequest) -> list[dict]:
        return [
            *(
                {"role": role, "content": text}
                for role, text in (
                    ("system", request.system_prompt),
                    ("developer", request.developer_prompt),
                )
                if text
            ),
            *(message for message in request.messages if instruction(message)),
        ]

    async def prepare(
        self,
        request: ContextRequest,
        *,
        session: Session | None = None,
        snapshot: SessionSnapshot | None = None,
        run_id: str | None = None,
        summarizer: Summarizer | None = None,
    ) -> ContextView:
        return await self._prepare(request, session, snapshot, run_id, summarizer, force=False)

    async def compact(
        self,
        request: ContextRequest,
        *,
        session: Session,
        snapshot: SessionSnapshot | None = None,
        run_id: str | None = None,
        summarizer: Summarizer | None = None,
    ) -> ContextView:
        return await self._prepare(request, session, snapshot, run_id, summarizer, force=True)

    async def _prepare(
        self,
        request: ContextRequest,
        session: Session | None,
        snapshot: SessionSnapshot | None,
        run_id: str | None,
        summarizer: Summarizer | None,
        *,
        force: bool,
    ) -> ContextView:
        budget, initial_warnings = self.budget.resolve(request)
        warnings = list(initial_warnings)
        if session is not None and snapshot is None:
            snapshot = await session.get_history(request.branch_id)
        if snapshot is not None and (session is None or session.session_id != snapshot.info.session_id):
            raise ContextHistoryError("Context snapshot belongs to a different session")
        history = bind_history(request, snapshot)
        visible, skipped = complete_exchanges(history.messages)
        if skipped:
            warnings.append("Tool history is incomplete or invalid; missing results are marked UNKNOWN where possible")
        compaction = history.compaction
        try:
            summary = validate_summary(compaction.summary) if compaction else None
        except CompactionError as error:
            raise ContextHistoryError("The saved compaction summary is invalid") from error
        instructions = self._instructions(request)
        rendered_request = replace(request, system_prompt="", developer_prompt="")

        def render(items: list[ContextMessage], current_summary: dict[str, str] | None) -> list[dict]:
            prefix = [summary_message(current_summary)] if current_summary else []
            return [*instructions, *prefix, *(item.message for item in items)]

        def measure(items: list[ContextMessage], current_summary: dict[str, str] | None) -> tuple[int, int]:
            chars = self.estimator.count_chars(rendered_request, render(items, current_summary))
            return chars, self.estimator.adjusted(rendered_request, chars)

        def estimate(items: list[ContextMessage], current_summary: dict[str, str] | None) -> int:
            return guarded_input_tokens(measure(items, current_summary)[1])

        directory = self.tool_results_dir
        managed_directory = directory is None and session is not None
        if managed_directory:
            assert session is not None
            directory = session.tool_results_dir
        oversized = self.offload.enabled and any(
            item.message.get("role") == "tool"
            and isinstance(item.message.get("content"), str)
            and len(item.message["content"]) > self.offload.max_chars
            for item in visible
        )
        raw_chars = raw_tokens = None
        if oversized and directory is not None:
            raw_chars, raw_tokens = measure(visible, summary)
        offload = offload_tool_outputs(visible, directory, self.offload, managed=managed_directory)
        visible = offload.history
        chars, tokens = measure(visible, summary)
        if raw_chars is None:
            raw_chars, raw_tokens = chars, tokens
        offloaded_tokens = tokens if offload.outputs else None
        before_chars, before = chars, tokens
        compacted = False
        active_summarizer = summarizer or self.summarizer
        if force or guarded_input_tokens(before) >= budget.soft_limit_tokens:
            if not force:
                warnings.append("Context reached the soft budget limit")
            starts = turn_starts(visible)
            if session is not None and active_summarizer is not None and len(starts) > 1:
                assert snapshot is not None
                recent_budget = int(budget.target_tokens_after_compaction * self.budget.recent_ratio)
                cut = starts[-1]
                for start in reversed(starts[1:-1]):
                    if estimate(visible[start:], None) > recent_budget:
                        break
                    cut = start
                try:
                    next_summary = await summarize(
                        request,
                        visible[:cut],
                        summary,
                        active_summarizer,
                        self.estimator,
                        self.budget,
                    )
                    tail = visible[cut:]
                    next_chars, after = measure(tail, next_summary)
                    if guarded_input_tokens(after) > budget.input_budget:
                        tail = fit_tool_outputs(tail, budget.input_budget, lambda items: estimate(items, next_summary))
                        next_chars, after = measure(tail, next_summary)
                    if (
                        after >= self.estimator.adjusted(rendered_request, before_chars)
                        or guarded_input_tokens(after) > budget.input_budget
                    ):
                        raise CompactionError("The summary and retained exchange do not reduce input enough")
                except (CompactionError, ContextBudgetExceeded) as error:
                    if force:
                        raise
                    warnings.append(str(error))
                else:
                    compaction = await self._commit(
                        session,
                        snapshot,
                        request,
                        run_id,
                        next(item.entry_id for item in reversed(visible[:cut]) if item.entry_id is not None),
                        next_summary,
                        before,
                        after,
                    )
                    visible, summary, compacted = tail, next_summary, True
                    chars, tokens = next_chars, after
            elif force:
                raise CompactionError("Compaction requires a summarizer and at least two complete turns")

        if guarded_input_tokens(tokens) > budget.input_budget:
            visible = fit_tool_outputs(visible, budget.input_budget, lambda items: estimate(items, summary))
            chars, tokens = measure(visible, summary)
        if guarded_input_tokens(tokens) > budget.input_budget:
            raise ContextBudgetExceeded(
                f"Model input needs a guarded estimate of {guarded_input_tokens(tokens)} tokens "
                f"with a budget of {budget.input_budget}"
            )
        return ContextView(
            messages=deepcopy(render(visible, summary)),
            estimated_tokens=tokens,
            budget=budget,
            source_entry_ids=tuple(item.entry_id for item in visible if item.entry_id is not None),
            compaction_entry_id=compaction.entry_id if compaction else None,
            compacted=compacted,
            warnings=tuple(warnings),
            tokens_before_compaction=before if compacted else None,
            request_chars=chars,
            raw_request_chars=raw_chars,
            raw_estimated_tokens=raw_tokens,
            offloaded_outputs=offload.outputs,
            offloaded_chars_before=offload.chars_before,
            offloaded_chars_after=offload.chars_after,
            offloaded_estimated_tokens=offloaded_tokens,
        )

    async def _commit(
        self,
        session: Session,
        snapshot: SessionSnapshot,
        request: ContextRequest,
        run_id: str | None,
        covered: str | None,
        summary: dict[str, str],
        before: int,
        after: int,
    ) -> CompactionEntry:
        assert covered is not None and request.head_entry_id is not None
        ids = [entry.entry_id for entry in snapshot.messages]
        return await session.append_compaction(
            CompactionData(
                source_head_entry_id=request.head_entry_id,
                covered_through_entry_id=covered,
                retained_tail_entry_ids=tuple(ids[ids.index(covered) + 1 :]),
                summary=summary,
                model=request.model,
                prompt_version=PROMPT_VERSION,
                estimator_version=self.estimator.version,
                input_tokens_before=before,
                input_tokens_after=after,
            ),
            run_id=run_id,
            branch_id=request.branch_id,
        )
