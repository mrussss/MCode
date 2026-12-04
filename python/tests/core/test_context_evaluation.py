import asyncio

from scripts.context_evaluation import (
    OUTPUT_B, WINDOW_B, Backend, paired, quality_case, request, summary_comparison, visible,
)
from scripts.context_evaluation_data import evidence, msg, quality_cases, scores


def test_ground_truth_matches_complete_source_and_scores_wrong_claims():
    cases = list(quality_cases())
    assert cases == list(quality_cases())
    assert len(cases) == len({case.name for case in cases}) == 24
    for case in cases:
        messages = [message for turn in case.turns for message in turn]
        normalized = [item.message for item in visible(request(messages, WINDOW_B, OUTPUT_B))]
        facts, outcomes = evidence(normalized)
        assert paired(normalized)
        assert dict(facts) == case.truth and outcomes == case.outcomes
        assert scores(case, facts, outcomes)["continuation_success"]
        broken = [item for item in facts if item[0] != "Policy"] + [("Policy", "A fabricated permission.")]
        result = scores(case, broken, outcomes)
        assert result["fact_recall"] == result["fact_precision"] == 0.9
        assert result["constraint_retention"] == 0.5
        assert not result["continuation_success"]


def test_pairing_rejects_wrong_or_missing_results():
    call = msg("assistant", "", tool_calls=[{"id": "check-1"}])
    result = msg("tool", "done", tool_call_id="check-1")
    assert paired([call, result])
    assert not paired([result])
    assert not paired([call, msg("tool", "wrong", tool_call_id="check-2")])
    assert not paired([call, msg("user", "next")])


def test_multi_stage_keeps_unknown_and_shared_tail(tmp_path):
    case = next(item for item in quality_cases() if item.name == "interrupted-1")
    report = asyncio.run(quality_case(tmp_path, case, Backend()))
    assert len(report["stages"]) == 2
    for stage in report["stages"]:
        assert stage["mcode_compacted"] and stage["mcode_latest_complete_turn_intact"]
        assert len(stage["structured_calls"]) == len(stage["rolling_calls"]) >= 1
        assert [row["history_messages"] for row in stage["structured_calls"]] == [
            row["history_messages"] for row in stage["rolling_calls"]
        ]
        assert stage["mcode"]["scores"]["unknown_recall"] == 1
        assert stage["mcode"]["tool_pairs_intact"] and stage["rolling"]["tool_pairs_intact"]
    last = report["stages"][-1]
    assert last["full"]["scores"]["fact_recall"] == 1 and last["full"]["over_budget"]


def test_one_shot_boundary_uses_the_same_untruncated_input_when_it_fits():
    rows = asyncio.run(summary_comparison(Backend()))
    assert any(row["groups"]["single"]["status"] == "exceeds_budget" for row in rows)
    for row in rows:
        groups = row["groups"]
        if row["mode"] == "shared_prefix":
            assert groups["single"]["summary"] == groups["batch"]["summary"]
            assert len(groups["single"]["calls"]) == len(groups["batch"]["calls"]) == 1
            assert len(groups["incremental"]["calls"]) == 2
        elif groups["single"]["status"] == "exceeds_budget":
            assert row["single_estimated_input_tokens"] > row["summary_input_budget"]
            assert groups["single"] == {"status": "exceeds_budget", "calls": []}
            assert len(groups["batch"]["calls"]) > 1
        assert all(call["input_estimated_tokens"] <= call["input_budget"]
                   for group in groups.values() for call in group["calls"])


def test_api_backend_preserves_tool_pair_and_records_raw_usage():
    from types import SimpleNamespace

    from scripts.context_evaluation import SCHEMA
    from scripts.context_evaluation_data import tool_exchange

    async def complete(**kwargs):
        assistant, tool = kwargs["messages"]
        assert assistant["tool_calls"][0]["id"] == tool["tool_call_id"] == "check-1"
        assert kwargs["tools"] == [{"type": "function", "function": SCHEMA}]
        assert kwargs["temperature"] == 0
        choice = SimpleNamespace(message=SimpleNamespace(content="raw reply"), finish_reason="stop")
        usage = SimpleNamespace(model_dump=lambda: {"prompt_tokens": 91})
        return SimpleNamespace(choices=[choice], usage=usage)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=complete)))
    answer, result = asyncio.run(Backend(client, "fixed-test-model").call(
        tool_exchange("check-1", "success", "done"), OUTPUT_B, None, tools=(SCHEMA,),
    ))
    assert result["response"] == answer == "raw reply"
    assert result["usage"] == {"prompt_tokens": 91}
