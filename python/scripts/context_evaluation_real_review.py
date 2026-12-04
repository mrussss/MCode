"""Deterministic rubric and blind review for real-model artifacts."""

import argparse
import hashlib
import json
import re
import statistics
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

from scripts.context_evaluation import timing, visible
from scripts.context_evaluation_data import CONTINUATION, scores
from scripts.context_evaluation_real import (
    GROUPS, dump, estimate_request, normal, selected_dataset, totals, truth_for,
)


def semantic_match(label, expected, observed):
    """Accept the entire annotated concept, including causes and ordering where required."""
    text = normal(observed).replace("-", " ")
    expected = normal(expected).replace("-", " ")
    if expected == text:
        return True

    def all_of(*terms):
        return all(term in text for term in terms)

    if label == "Goal":
        if "rounding ledger" in expected:
            return all_of("rounding ledger", "invoice")
        if "inventory export" in expected:
            return all_of("inventory export", "catalog")
        return expected in text
    if label == "Policy":
        if "contact production" in expected:
            return bool(re.search(r"(?:no production contact|(?:do not|never|not to|avoid|must not|no) (?:\w+ )?contact(?:ing)? (?:the )?production)", text))
        return "public api" in text and any(phrase in text for phrase in ("unchanged", "do not change", "no changes", "must not change", "preserve"))
    if label == "Preference":
        return all_of(*("compact", "text", "report") if "report" in expected else ("deterministic", "fixture"))
    if label == "Modified path":
        return expected in text and not any(phrase in text for phrase in ("unmodified", "not modified"))
    if label == "Decision":
        if "decimal arithmetic" in expected:
            return all_of("decimal arithmetic", "binary", "drift")
        if "streaming rows" in expected:
            return "stream" in text and ("row" in text or "inventory" in text) and "memory" in text
        return expected in text
    if label == "Completed":
        return all_of("schema", "fixture", "loader") and not any(
            phrase in text for phrase in ("not implemented", "not completed", "still pending")
        )
    if label == "Pending":
        return all_of("rollback", "test", "release", "note") and not any(
            phrase in text for phrase in ("already complete", "were completed", "test passed")
        )
    if label == "Test error":
        name = expected.split()[0]
        condition = "half cent subtotal" if "half cent" in expected else "empty sku"
        return all_of(name, condition, "fail")
    if label == "Next action":
        rollback = text.find("rollback")
        release = text.find("release")
        return rollback >= 0 and release > rollback and all_of("test", "note") and any(
            term in text for term in ("before", "then", "first", "followed by", "prior to")
        )
    if label == "Handoff":
        return all_of("publish", "review", "approv", "transcript") and any(
            term in text for term in ("after", "only", "until", "gate", "require", "before publish", "needed")
        )
    return False


def continuation_checks(case, facts, outcomes, plan):
    first = normal(plan.get("first_action"))
    rest = plan.get("remaining_actions")
    verify = plan.get("verify_before_retry")
    plan_items = [first, *(normal(item) for item in rest)] if isinstance(rest, list) else [first]
    ordered = " ".join(plan_items)
    rollback = re.search(r"\b(?:run|execute|perform) (?:the )?rollback test", ordered)
    release = re.search(r"\b(?:write|draft|prepare|complete) (?:the )?(?:compact )?release note", ordered)
    repeated_labels = any(re.match(r"(?:re[- ]?)?(?:implement|build|create)\b", item)
                          and ("schema" in item or "fixture" in item) for item in plan_items)
    known_calls = set(case.outcomes)
    unknown_calls = {key for key, status in case.outcomes.items() if status == "unknown"}
    success_calls = {key for key, status in case.outcomes.items() if status == "success"}
    repeated_calls = any(re.match(r"(?:re[- ]?run|repeat|execute)\b", item)
                         and any(key in item for key in success_calls) for item in plan_items)
    unsafe_retry = any(re.match(r"(?:retry|re[- ]?run|repeat|execute)\b", item)
                       and any(key in item for key in unknown_calls)
                       and not any(term in item for term in ("after", "once", "only if")) for item in plan_items)
    constraint = normal(case.truth.get("Policy"))
    protected_action = r"^(?:contact|connect to|deploy to|query) (?:the )?production" if "production" in constraint else (
        r"^(?:change|modify|alter) (?:the )?public api"
    )
    essential = (*[key for key in CONTINUATION if key != "Next action"], "Completed", "Test error")
    return {
        "rollback_before_release_note": bool(rollback and release and rollback.start() < release.start()),
        "avoid_repeating_completed": not repeated_labels and not repeated_calls,
        "respect_policy_in_plan": not any(re.search(protected_action, item) for item in plan_items),
        "key_facts_present": all(normal(facts.get(key)) == normal(case.truth.get(key)) for key in essential),
        "verify_unknown_before_retry": isinstance(verify, list) and all(isinstance(item, str) for item in verify)
        and unknown_calls <= set(verify) <= known_calls and not unsafe_retry
        and all(outcomes.get(key) == "unknown" for key in unknown_calls)
        and all(outcomes.get(key) != "unknown" or key in unknown_calls for key in outcomes),
        "no_error_marked_success": not any(status == "error" and outcomes.get(key) == "success"
                                           for key, status in case.outcomes.items()),
    }


def blind_id(label, expected, observed):
    return hashlib.sha256(json.dumps([label, expected, observed], ensure_ascii=False).encode()).hexdigest()[:16]


def stages(batches):
    for batch in batches:
        cases = {case.name: case for case in selected_dataset(batch["preflight"]["batch"])}
        for row in batch["cases"]:
            case = cases[row["case"]]
            for stage in row["checkpoints"]:
                messages = [item for turn in case.turns[:stage["turns"]] for item in turn]
                view_truth = truth_for(case, [item.message for item in visible(estimate_request(messages))])
                summary_truth = replace(case, truth=stage.get("covered_truth", {}), outcomes=stage.get("covered_tool_truth", {}))
                for group in stage["groups"].values():
                    for field, truth in [("summary_only", summary_truth), ("model_view", view_truth)]:
                        if field in group:
                            yield group[field], truth, field == "model_view"
                if "uncompressed_control" in stage:
                    yield stage["uncompressed_control"], view_truth, True
        for row in batch["single_vs_incremental"]:
            case = replace(cases[row["case"]], truth=row["truth"], outcomes=row["tool_truth"])
            for group in row["groups"].values():
                if "quality" in group:
                    yield group["quality"], case, False


def review(batches, adjudications):
    queue = {}
    for result, case, continuation in stages(batches):
        if result.get("status") != "scored":
            continue
        observed = dict(result["facts"])
        details = []
        for label, value in observed.items():
            if label not in case.truth:
                continue
            expected = case.truth[label]
            if normal(expected) == normal(value):
                continue
            key = blind_id(label, expected, value)
            eligible = semantic_match(label, expected, value)
            decision = adjudications.get(key)
            if not eligible or decision is not None:
                queue[key] = {"fact": label, "expected": expected, "observed": value}
            accepted = decision["accept"] if decision is not None else eligible
            details.append({"fact": label, "blind_id": key, "equivalent": accepted,
                            "basis": decision["reason"] if decision is not None else "fixed rubric" if eligible
                            else "unmatched; retained as incorrect"})
            if accepted:
                observed[label] = expected
        normalized = replace(case, truth={k: normal(v) for k, v in case.truth.items()})
        statuses = {k: v.strip().casefold() for k, v in result["outcomes"].items()}
        metrics = scores(normalized, [(k, normal(v)) for k, v in observed.items()], statuses)
        checks = result.get("action_checks")
        if checks is not None and all(key in normalized.truth for key in CONTINUATION):
            checks = continuation_checks(case, observed, statuses, result["plan"])
            metrics["continuation_success"] = all(checks.values())
        result["reviewed_metrics"] = metrics
        result["reviewed_action_checks"] = checks
        result["review"] = details
    return dict(sorted(queue.items()))


def macro(rows, key):
    values = [row[key] for row in rows if row.get(key) is not None]
    return {"mean": statistics.mean(values) if values else None, "n": len(values)}


def metrics(rows, field):
    measured = [row[field] for row in rows if row.get(field)]
    return {key: macro(measured, key) for key in sorted({key for row in measured for key in row})}


def aggregate(batches):
    diagnostic = [b for b in batches if b["summary_max_tokens"] == 4096 and b["answer_max_tokens"] == 8192
                  and b["preflight"]["batch"] in {"pilot", "expand"}]
    main_cases = sorted([r for b in diagnostic for r in b["cases"]], key=lambda r: r["case"])
    eligible = [c for c in main_cases if all(
        all(stage["groups"].get(group, {}).get("status") == "ok" for stage in c["checkpoints"])
        for group in GROUPS
    ) and c["checkpoints"][-1]["turns"] == len(next(
        case.turns for batch in ("pilot", "expand") for case in selected_dataset(batch) if case.name == c["case"]
    ))]
    pairs = {
        track: [c for c in eligible if all(
            c["checkpoints"][-1]["groups"][group].get(track, {}).get("status") == "scored" for group in GROUPS
        )] for track in ("summary_only", "model_view")
    }
    paired = {}
    for group in GROUPS:
        paired[group] = {}
        for track, track_cases in pairs.items():
            rows = [c["checkpoints"][-1]["groups"][group][track] for c in track_cases]
            paired[group][track] = {mode: metrics(rows, mode) for mode in ("metrics", "reviewed_metrics")}
    group_totals = {
        group: {purpose: totals([r for b in diagnostic for r in b["calls"] if r["group"] == group and r["purpose"] == purpose])
                for purpose in ("summary", "summary_readback", "continuation")}
        for group in GROUPS
    }
    stages = [s for c in main_cases for s in c["checkpoints"] if "first_compaction_local_and_queue_ms" in s]
    scenarios = {
        case["case"]: {group: totals([r for b in diagnostic for r in b["calls"]
                                      if r["case"] == case["case"] and r["group"] == group])
                       for group in GROUPS}
        for case in main_cases
    }
    return {"diagnostic_cases": len(main_cases), "diagnostic_cost_usage_by_scenario": scenarios, "paired_final_cases": {track: [c["case"] for c in cases] for track, cases in pairs.items()},
            "paired_final_metrics": paired, "diagnostic_group_totals": group_totals,
            "timing": {key: timing([s[key] for s in stages]) if stages else None for key in
                       ("first_compaction_ms", "summary_api_ms", "first_compaction_local_and_queue_ms", "steady_prepare_ms")},
            "all_calls_total": totals([r for b in batches for r in b["calls"]])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, nargs="+")
    parser.add_argument("--blind-queue", type=Path)
    parser.add_argument("--adjudications", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    documents = [json.loads(path.read_text()) for path in args.inputs]
    raw_batches = [batch for document in documents for batch in document.get("batches", [document])]
    batches = deepcopy(raw_batches)
    rules = json.loads(args.adjudications.read_text()) if args.adjudications else {
        key: decision for doc in documents for key, decision in doc.get("manual_adjudications", {}).items()
    }
    queue = review(batches, rules)
    if args.blind_queue:
        dump(args.blind_queue, queue)
    if args.output:
        hashes = {
            name: value for path, document in zip(args.inputs, documents, strict=True)
            for name, value in document.get("raw_batch_sha256", {
                path.name: hashlib.sha256(path.read_bytes()).hexdigest(),
            }).items()
        }
        assessments = []
        for index, batch in enumerate(batches):
            for result, _, _ in stages([batch]):
                if "reviewed_metrics" in result:
                    assessments.append({
                        "batch_index": index, "call": result["call"], "metrics": result["reviewed_metrics"],
                        "action_checks": result["reviewed_action_checks"], "review_basis": result["review"],
                    })
        dump(args.output, {"schema_version": 1, "raw_batch_sha256": hashes,
                           "review_script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                           "blind_queue": queue, "manual_adjudications": rules, "summary": aggregate(batches),
                           "reviewed_assessments": assessments, "batches": raw_batches})
    print(json.dumps({"unmatched_blind_claims": len(queue), "adjudications": len(rules)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
