"""Exercise production budget decisions with deterministic mock Usage, without network access."""

import asyncio
import json
from dataclasses import replace
from math import ceil

import pytest

from mcode.context import ContextManager, ContextRequest
from mcode.context.compaction import SUMMARY_FIELDS
from mcode.context.errors import ContextBudgetExceeded
from mcode.session import SessionStore

# 2/7 models a denser request after a text-only calibration at 1/5.
# The actual/estimated gap is approximately 30% of actual input.
ACTUAL_RATE = 2 / 7
OBSERVED_TEXT_RATE = 1 / 5
WINDOW = 10_000
OUTPUT = 1_500
HARD = 8_000
SOFT = 6_400
TARGET = 5_200


def request(messages, tools=()):
    return ContextRequest(provider="openai", model="mock", messages=messages,
                          context_window=WINDOW, max_output_tokens=OUTPUT, tool_schemas=list(tools))


def text(role, content):
    return {"role": role, "content": content}


def warm(estimator, query, rate=OBSERVED_TEXT_RATE):
    plain_text = [text("user", "abc " * 100)]
    plain_query = replace(query, messages=plain_text, tool_schemas=[])
    # Make the calibration ratio exact for these rational fixture densities.
    chars = estimator.count_chars(plain_query, plain_text)
    plain_text[0]["content"] += "x" * (-chars % 35)
    chars = estimator.count_chars(plain_query, plain_text)
    estimator.calibrate(plain_query, {"prompt_tokens": round(chars * rate)}, chars)


def usage(estimator, query, messages, rate=ACTUAL_RATE):
    return round(estimator.count_chars(query, messages) * rate)


def sized_text(manager, target, *, role="user", rate=ACTUAL_RATE):
    base = text(role, "")
    chars = manager.estimator.count_chars(request([base]), [base])
    return "x" * (ceil(target / rate) - chars)


@pytest.mark.parametrize(("actual", "rate", "compacted"), [
    (6100, ACTUAL_RATE, False),
    (SOFT, ACTUAL_RATE, True),
    (SOFT + 200, ACTUAL_RATE, True),
    (WINDOW - OUTPUT + 1, ACTUAL_RATE, True),
    (4479, OBSERVED_TEXT_RATE, False),
    (4480, OBSERVED_TEXT_RATE, True),
])
def test_soft_boundary_and_post_compaction_target(tmp_path, actual, rate, compacted):
    history = [text("user", ""), text("assistant", "complete"), text("user", "next step")]
    calls = []

    async def summarize(messages, output):
        calls.append((messages, output))
        return json.dumps(dict.fromkeys(SUMMARY_FIELDS, "Prior decisions preserved."))

    async def exercise():
        manager = ContextManager(summarizer=summarize)
        # Distribute the history over messages so previous evidence fits in the summary budget.
        empty = manager.estimator.count_chars(request(history), history)
        filler = ceil(actual / rate) - empty
        history[0]["content"] = "x" * (filler // 2)
        history[1]["content"] += "y" * (filler - filler // 2)
        query = request(history)
        warm(manager.estimator, query)
        assert usage(manager.estimator, query, history, rate) == actual
        async with await SessionStore(tmp_path).create() as session:
            for index, message in enumerate(history):
                await session.append_message(message, commit_id=str(index))
            snapshot = await session.get_history()
            view = await manager.prepare(replace(query, session_id=session.session_id,
                                                 branch_id=snapshot.branch.branch_id,
                                                 head_entry_id=snapshot.branch.head_entry_id), session=session)
        assert (view.budget.soft_limit_tokens, view.budget.target_tokens_after_compaction) == (SOFT, TARGET)
        assert view.compacted == compacted
        assert bool(calls) == view.compacted
        if calls:
            assert usage(manager.estimator, query, view.messages, rate) <= TARGET
            for messages, output in calls:
                assert usage(manager.estimator, request(messages), messages, rate) + output + 500 <= WINDOW

    asyncio.run(exercise())


@pytest.mark.parametrize("actual", [HARD - 1, HARD, HARD + 1, WINDOW - OUTPUT + 1])
def test_hard_boundary_blocks_unshrinkable_input(actual):
    manager = ContextManager()
    query = request([text("user", sized_text(manager, actual))])
    warm(manager.estimator, query)
    assert usage(manager.estimator, query, query.messages) == actual
    if actual > HARD:
        with pytest.raises(ContextBudgetExceeded):
            asyncio.run(manager.prepare(query))
    else:
        view = asyncio.run(manager.prepare(query))
        assert (view.budget.input_budget, view.budget.reserved_output_tokens,
                view.budget.safety_margin_tokens) == (HARD, OUTPUT, 500)
        assert usage(manager.estimator, query, view.messages) + OUTPUT + 500 <= WINDOW


@pytest.mark.parametrize("mutation", ["schemas", "tool_results", "long_text", "images"])
def test_request_type_change_preserves_budget_at_first_request(mutation):
    manager = ContextManager()
    history = [text("user", "now handle this")]
    tools = []
    if mutation == "schemas":
        tools = [{"type": "function", "function": {"name": f"tool{i}", "description": "d" * 790,
                  "parameters": {"type": "object"}}} for i in range(35)]
    elif mutation == "tool_results":
        batch = [{"id": f"call{i}", "name": "inspect", "args": {}} for i in range(8)]
        history.append({**text("assistant", ""), "metadata": {"tool_calls": batch}})
        history.extend({**text("tool", "r" * 3800), "metadata": {"tool_call_id": call["id"]}} for call in batch)
    elif mutation == "long_text":
        history[-1]["content"] = sized_text(manager, 8501)
    else:
        image = {"type": "image", "mime_type": "image/png", "data": "YWJj" * 20_000}
        history[-1]["content"] = [image] * 6

    query = request(history, tools)
    warm(manager.estimator, query)
    actual = usage(manager.estimator, query, history)
    assert actual > HARD
    assert manager.estimator.estimate(query, history) < HARD
    if mutation != "tool_results":
        with pytest.raises(ContextBudgetExceeded):
            asyncio.run(manager.prepare(query))
    else:
        view = asyncio.run(manager.prepare(query))
        assert usage(manager.estimator, query, view.messages) <= HARD
        assert len(view.messages) == len(history)
        assert [m["metadata"]["tool_call_id"] for m in view.messages[2:]] == [call["id"] for call in batch]
        assert all("truncated" in message["content"] for message in view.messages[2:])



def test_exact_calibration_shows_conservative_hard_rejection():
    manager = ContextManager()
    payload = [text("user", sized_text(manager, 5601, rate=OBSERVED_TEXT_RATE))]
    query = request(payload)
    warm(manager.estimator, query)
    assert usage(manager.estimator, query, payload, OBSERVED_TEXT_RATE) == 5601
    assert manager.estimator.estimate(query, payload) == 5601
    with pytest.raises(ContextBudgetExceeded):
        asyncio.run(manager.prepare(query))
