import asyncio

import pytest

from mcode.context.budget import BudgetPolicy
from mcode.context.builder import ContextMessage, complete_exchanges, fit_tool_outputs, turn_starts
from mcode.context.errors import ContextBudgetExceeded
from mcode.context.estimator import TokenEstimator
from mcode.context.manager import ContextManager
from mcode.context.models import ContextRequest


def test_wire_input_and_fixed_budget():
    import json

    messages = [
        {"role": "user", "content": "运行说明"},
        {"role": "assistant", "content": "", "metadata": {
            "reasoning_content": "retained reasoning",
            "tool_calls": [{"id": "call-1", "name": "read", "args": {"path": "a.py"}}],
            "usage": {"prompt_tokens": 999999},
        }},
    ]
    from my_agent_llm import Message
    from my_agent_llm.providers.deepseek import DeepSeekProvider

    tools = [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}]
    request = ContextRequest(model="one", provider="deepseek", messages=messages, max_output_tokens=200,
                             context_window=1000, system_prompt="系统", developer_prompt="developer",
                             tool_schemas=tools)
    wire = DeepSeekProvider.model_input([
        Message(role="system", content="系统"), Message(role="developer", content="developer"),
        *(Message.model_validate(item) for item in messages),
    ], tools)
    serialized = json.dumps(wire, ensure_ascii=False, separators=(",", ":"))
    assert "999999" not in serialized
    assert json.loads(wire["messages"][3]["tool_calls"][0]["function"]["arguments"]) == {"path": "a.py"}
    estimator = TokenEstimator()
    assert estimator.count_chars(request, messages) == len(serialized)
    assert estimator.estimate(request, messages) == len(serialized) // 4
    budget, warnings = BudgetPolicy().resolve(request)
    assert (budget.input_budget, budget.reserved_output_tokens, budget.safety_margin_tokens,
            budget.soft_limit_tokens, budget.target_tokens_after_compaction) == (750, 200, 50, 600, 487)
    assert not warnings
    with pytest.raises(ContextBudgetExceeded):
        BudgetPolicy().resolve(ContextRequest(model="x", messages=[], context_window=10))


def test_latest_valid_usage_replaces_ratio_and_isolated_models_keep_their_own():
    from dataclasses import replace

    estimator = TokenEstimator()
    one = ContextRequest(model="one", provider="deepseek", messages=[])
    two = replace(one, model="two")
    other = replace(one, provider="openai")
    for request in (one, two, other):
        assert estimator.adjusted(request, 1000) == 250
    estimator.calibrate(one, {"prompt_tokens": 100, "cache_read_tokens": 200}, 1000)
    estimator.calibrate(two, {"input_tokens": 400, "cache_read_tokens": 100}, 1000)
    assert estimator.adjusted(one, 2000) == 600
    assert estimator.adjusted(two, 1000) == 400
    assert estimator.adjusted(other, 1000) == 250
    estimator.calibrate(one, {"prompt_tokens": 600, "prompt_cache_hit_tokens": 300,
                             "cache_read_tokens": 300}, 1000)
    assert estimator.adjusted(one, 1000) == 600
    assert estimator.adjusted(two, 1000) == 400
    estimator.calibrate(one, {"prompt_tokens": 1}, 1000)
    assert estimator.adjusted(one, 1000) == 100
    estimator.calibrate(one, {"prompt_tokens": 10000}, 1000)
    assert estimator.adjusted(one, 1000) == 2500


@pytest.mark.parametrize("usage", [None, {}, {"prompt_tokens": 0}, {"prompt_tokens": True},
                                  {"prompt_tokens": "20"}, {"prompt_tokens": -1},
                                  {"prompt_tokens": 20, "cache_read_tokens": float("nan")}])
def test_invalid_usage_preserves_last_ratio(usage):
    request = ContextRequest(model="one", provider="anthropic", messages=[])
    estimator = TokenEstimator()
    estimator.calibrate(request, {"input_tokens": 100, "cache_read_input_tokens": 200,
                                  "cache_creation_input_tokens": 150}, 1000)
    estimator.calibrate(request, usage, 1000)
    estimator.calibrate(request, {"input_tokens": 200}, 0)
    assert estimator.adjusted(request, 1000) == 450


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


@pytest.mark.parametrize("provider", ["openai", "deepseek", "anthropic", "antigravity"])
def test_image_attachment_uses_equivalent_chars_in_each_wire_format(provider):
    estimator = TokenEstimator()
    request = ContextRequest(model="test", provider=provider, messages=[])
    block = {"type": "image", "mime_type": "image/png", "data": "AX" * 200_000}
    images = [{"role": "user", "content": [block, block]}]
    chars = estimator.count_chars(request, images)
    assert 9600 < chars < 10000
    assert estimator.count_chars(request, [{"role": "user", "content": [{**block, "data": "AX"}] * 2}]) == chars
    assert len(block["data"]) == 400_000


def test_normal_model_view_measures_input_once(monkeypatch):
    estimator = TokenEstimator()
    count = estimator.count_chars
    calls = []

    def measure(request, messages):
        calls.append(messages)
        return count(request, messages)

    monkeypatch.setattr(estimator, "count_chars", measure)
    manager = ContextManager(estimator=estimator)
    request = ContextRequest(
        model="model", provider="openai", system_prompt="instruction",
        messages=[{"role": "user", "content": "hello"}],
    )
    view = asyncio.run(manager.prepare(request))
    assert len(calls) == 1
    assert view.estimated_tokens == view.request_chars // 4


def test_archive_calibration_only_uses_completed_requests(tmp_path):
    import json

    from scripts.replay_token_estimator import replay

    messages = [{"role": "user", "content": "x" * 500}]
    request = ContextRequest(provider="deepseek", model="model", messages=messages)
    chars = TokenEstimator().count_chars(request, messages)
    row = {
        "purpose": "continuation", "case": "order", "model": "model", "max_output_tokens": 128,
        "input_estimate_raw": 250, "input_estimate_calibrated": 250,
    }
    batch = {"provider": "deepseek", "experimental_context_window": 8192, "calls": [
        {**row, "call": 1, "start_utc": "2026-12-04T00:00:00+00:00", "end_utc": "2026-12-04T00:00:02+00:00",
         "usage": {"prompt_tokens": chars // 2}},
        {**row, "call": 2, "start_utc": "2026-12-04T00:00:01+00:00", "end_utc": "2026-12-04T00:00:05+00:00",
         "usage": {"prompt_tokens": chars}},
        {**row, "call": 3, "start_utc": "2026-12-04T00:00:03+00:00", "end_utc": "2026-12-04T00:00:04+00:00"},
    ]}
    archive = tmp_path / "archive.json"
    archive.write_text(json.dumps({"batches": [batch]}))
    bodies = [{"batch": 0, "call": index, "messages": messages, "schemas": []} for index in range(1, 4)]
    result = replay(archive, {"requests": bodies, "notes": []})
    assert [item["new_tokens"] for item in result["rows"]] == [chars // 4, chars // 4, chars // 2]
    assert result["rows"][-1]["missing"] == "invalid or incomplete API Usage"
