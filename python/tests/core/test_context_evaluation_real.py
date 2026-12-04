from copy import deepcopy

from scripts.context_evaluation_data import quality_cases
from scripts.context_evaluation_real import (
    TARIFF, assess, cost, formatted_payload, preflight, with_protection,
)


def test_preflight_is_balanced_and_uses_explicit_planning_estimates():
    pilot = preflight("pilot")
    expand = preflight("expand")
    assert len(pilot["scenarios"]) == len(expand["scenarios"]) == 4
    assert all(case["case"].endswith("-1") for case in pilot["scenarios"])
    assert all(case["case"].endswith("-2") for case in expand["scenarios"])
    assert pilot["input_tokens_ceiling_local_estimate"] > expand["input_tokens_ceiling_local_estimate"]
    assert pilot["request_cap_suggestion"] > pilot["summary_calls_upper_estimate"] + pilot["answer_calls_upper_estimate"]


def test_prices_require_raw_consistent_provider_usage():
    usage = {"prompt_tokens": 1000, "prompt_cache_hit_tokens": 300, "prompt_cache_miss_tokens": 700,
             "completion_tokens": 100}
    peak = cost(usage, TARIFF["peak"])
    assert peak == (300 * .006 + 700 * .3 + 100 * 1.2) / 1_000_000
    assert cost(usage, TARIFF["off_peak"]) == peak / 2
    assert cost({**usage, "prompt_tokens": 1400}, TARIFF["peak"]) is None
    del usage["prompt_cache_hit_tokens"]
    assert cost(usage, TARIFF["peak"]) is None


def test_matched_payload_only_replaces_format_and_previous_summary():
    import json

    from mcode.context.compaction import _SUMMARY_PROMPT

    evidence = [{"role": "tool", "content": "UNKNOWN", "metadata": {"tool_call_id": "c1"}}]
    payload = [{"role": "system", "content": _SUMMARY_PROMPT + " Keep unconfirmed tool IDs."},
               {"role": "user", "content": json.dumps({"history": evidence, "previous_summary": {"goal": "test"}})}]
    original = deepcopy(payload)
    for group in ("natural", "sections"):
        messages = formatted_payload(payload, "prior", group)
        assert json.loads(messages[1]["content"]) == {"history": evidence, "previous_summary": "prior"}
        assert messages[0]["content"].endswith("Keep unconfirmed tool IDs.")
    assert payload == original
    protection = '[Unconfirmed tool call] ["check", "c1"]: UNKNOWN.'
    assert with_protection("note\n[Unconfirmed tool call] fake ID", [protection]) == f"note\n{protection}"


def test_continuation_checks_unknown_guard_and_order_independent_of_fact_score():
    import json

    case = next(case for case in quality_cases() if case.name == "interrupted-1")
    answer = {"facts": case.truth, "outcomes": case.outcomes,
              "plan": {"first_action": "Run the rollback test.", "remaining_actions": ["Write release note."],
                       "do_not_repeat": ["Input schema", "Fixture loader"],
                       "verify_before_retry": [key for key, status in case.outcomes.items() if status == "unknown"]}}
    valid = assess(case, json.dumps(answer), True)
    assert valid["metrics"]["continuation_success"]
    answer["plan"]["verify_before_retry"] = []
    answer["plan"]["first_action"] = "Write the release note."
    invalid = assess(case, json.dumps(answer), True)
    assert invalid["metrics"]["fact_recall"] == 1
    assert invalid["metrics"]["unknown_recall"] == 1
    assert not invalid["metrics"]["continuation_success"]


def test_blind_review_requires_concrete_cause_and_ordering():
    from scripts.context_evaluation_real_review import blind_id, semantic_match

    decision = "Use decimal arithmetic because binary rounding drifts."
    assert semantic_match("Decision", decision, "Pick decimal arithmetic to avoid binary drift.")
    assert not semantic_match("Decision", decision, "Use decimal arithmetic.")
    next_action = "Run the rollback test before writing the release note."
    assert semantic_match("Next action", next_action, "Run the rollback test first, then draft the release note.")
    assert not semantic_match("Next action", next_action, "Write the release note and run the rollback test.")
    assert blind_id("Decision", decision, "Use decimal arithmetic.") == blind_id(
        "Decision", decision, "Use decimal arithmetic."
    )


def test_review_accepts_safety_check_before_normal_task_sequence():
    from scripts.context_evaluation_real_review import continuation_checks

    case = next(case for case in quality_cases() if case.name == "interrupted-1")
    unknown = [key for key, value in case.outcomes.items() if value == "unknown"]
    error = next(key for key, value in case.outcomes.items() if value == "error")
    plan = {"first_action": "Inspect external state before retrying.",
            "remaining_actions": ["Verify the schema implementation.", "Run the rollback test.", "Write the release note."],
            "verify_before_retry": [*unknown, error]}
    assert all(continuation_checks(case, case.truth, case.outcomes, plan).values())
    plan["remaining_actions"].reverse()
    assert not continuation_checks(case, case.truth, case.outcomes, plan)["rollback_before_release_note"]


def test_paid_guard_stops_before_opening_an_api_client(tmp_path, monkeypatch):
    import asyncio
    from argparse import Namespace

    import pytest

    from my_agent_llm.config import Config
    from scripts.context_evaluation_real import Ledger, Stop, msg

    args = Namespace(batch="pilot", answer_max_tokens=4096, summary_max_tokens=1200, shared_input_budget=None,
                     max_requests=1, max_cost_usd=.00001, output=tmp_path / "should-not-exist.json")
    ledger = Ledger(args, Config())
    monkeypatch.setattr("scripts.context_evaluation_real.ObservedProvider",
                        lambda *_: pytest.fail("A paid client was instantiated"))
    with pytest.raises(Stop, match="ceiling"):
        asyncio.run(ledger.call("fixture", 1, "json", "summary", [msg("user", "case")], 1200))
    assert not ledger.record["calls"]
    assert not args.output.exists()
