import asyncio

import pytest

from mcode.context.budget import BudgetPolicy
from mcode.context.builder import ContextMessage, complete_exchanges, fit_tool_outputs, turn_starts
from mcode.context.errors import ContextBudgetExceeded
from mcode.context.estimator import TokenEstimator
from mcode.context.manager import ContextManager
from mcode.context.models import ContextRequest


def test_request_overhead_and_calibration_are_model_specific():
    estimator = TokenEstimator(alpha=1)
    baseline = ContextRequest(model="one", provider="a", messages=[], max_output_tokens=200)
    request = ContextRequest(
        model="one", provider="a", messages=[], max_output_tokens=200, context_window=1000,
        system_prompt="运行说明", developer_prompt="开发者指令", tool_schemas=[{"name": "read", "parameters": {}}],
    )
    policy = BudgetPolicy(unknown_context_window=2000)
    budget, warnings = policy.resolve(request)
    assert budget.input_budget == 750
    assert not warnings
    assert policy.resolve(baseline)[1]
    assert estimator.estimate(request, []) > estimator.estimate(baseline, [])
    raw = estimator.raw(request, [])
    estimator.calibrate(request, {"prompt_tokens": raw, "cache_read_tokens": raw}, raw)
    assert estimator.estimate(request, []) == 2 * raw
    assert estimator.estimate(ContextRequest(model="one", provider="b", messages=[]), []) == estimator.raw(baseline, [])
    estimator.calibrate(request, {"prompt_tokens": 99999}, raw)
    assert estimator.estimate(request, []) == 2 * raw
    with pytest.raises(ContextBudgetExceeded):
        policy.resolve(ContextRequest(model="x", messages=[], context_window=10))


def test_complete_parallel_exchanges_and_truncation():
    user = ContextMessage({"role": "user", "content": "task"})
    calls = ContextMessage({"role": "assistant", "content": "", "metadata": {"tool_calls": [{"id": "a"}, {"id": "b"}]}})
    a = ContextMessage({"role": "tool", "content": "a" * 1000, "metadata": {"tool_call_id": "a"}})
    b = ContextMessage({"role": "tool", "content": "ok", "metadata": {"tool_call_id": "b"}})
    incomplete, warned = complete_exchanges([user, calls, a, user, b])
    assert warned
    assert incomplete[:3] == [user, calls, a]
    assert incomplete[3].unknown_tool and incomplete[3].entry_id is None
    assert incomplete[3].message["metadata"]["tool_call_id"] == "b"
    assert "UNKNOWN" in incomplete[3].message["content"]
    assert incomplete[4:] == [user]
    history, skipped = complete_exchanges([user, calls, b, a, user])
    assert not skipped
    assert turn_starts(history) == [0, 4]
    fitted = fit_tool_outputs(history, 110, lambda items: sum(len(item.message["content"]) for item in items))
    assert fitted[:3] == [user, calls, b]
    assert "truncated" in fitted[3].message["content"]
    assert fitted[3].message["metadata"] == a.message["metadata"]
    assert len(a.message["content"]) == 1000


def test_image_attachment_uses_a_vision_budget_instead_of_base64_text():
    estimator = TokenEstimator(unknown_image_tokens=2000)
    request = ContextRequest(model="test", messages=[])
    block = {"type": "image", "mime_type": "image/png", "data": "AX" * 200_000}
    messages = [{"role": "user", "content": [block]}]
    count = estimator.raw(request, messages)
    assert 2000 <= count < 2300
    assert estimator.raw(request, [{"role": "user", "content": [{**block, "data": "AX"}]}]) == count
    assert len(block["data"]) == 400_000


def test_normal_model_view_measures_input_once():
    calls = []

    def tokenize(payload):
        calls.append(payload)
        return 100

    manager = ContextManager(estimator=TokenEstimator({("test", "model"): tokenize}))
    request = ContextRequest(
        model="model", provider="test", system_prompt="instruction",
        messages=[{"role": "user", "content": "hello"}],
    )
    view = asyncio.run(manager.prepare(request))
    assert len(calls) == 1
    assert view.raw_estimated_tokens == view.estimated_tokens == 116
