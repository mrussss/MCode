"""Fixed synthetic cases and deterministic evidence scoring."""

import json
import random
import re
from dataclasses import dataclass

from mcode.context.compaction import SUMMARY_FIELDS

SEED = 7419
QUESTIONS = {
    "Goal": ("What did the user originally ask for?", "goal"),
    "Policy": ("What is the non-negotiable constraint?", "constraints_and_preferences"),
    "Preference": ("What does the user prefer?", "constraints_and_preferences"),
    "Modified path": ("Which file has already changed?", "critical_context"),
    "Decision": ("Which design was chosen and why?", "key_decisions"),
    "Completed": ("What has been completed?", "progress"),
    "Pending": ("What remains pending?", "progress"),
    "Test error": ("Which test failed and why?", "critical_context"),
    "Next action": ("What should happen next?", "next_steps"),
    "Handoff": ("What is the latest handoff condition?", "next_steps"),
}
LINE = re.compile(r"^(" + "|".join(QUESTIONS) + r"): (.+)$", re.M)
CONTINUATION = ("Goal", "Policy", "Modified path", "Pending", "Next action", "Handoff")
PROJECTS = (
    ("invoices", "rounding ledger", "decimal arithmetic", "binary rounding drifts", "half-cent subtotal"),
    ("catalog", "inventory export", "streaming rows", "inventory may exceed memory", "an empty SKU"),
    ("scheduler", "calendar migration", "UTC normalization", "local times overlap", "a DST fallback"),
    ("reports", "weekly reporting", "atomic rename", "readers need whole files", "a partial header"),
    ("imports", "account import", "idempotent inserts", "jobs can restart", "a duplicate account"),
    ("notifications", "digest delivery", "a dry-run queue", "staging must stay quiet", "a stale recipient"),
)


@dataclass
class Case:
    name: str
    turns: list[list[dict]]
    truth: dict[str, str]
    outcomes: dict[str, str]
    checkpoints: tuple[int, ...] = ()


def msg(role, content, **metadata):
    return {"role": role, "content": content, **({"metadata": metadata} if metadata else {})}


def padding(rng, words):
    vocabulary = "record batch report cache request index audit local pipeline timeline".split()
    return " ".join(rng.choices(vocabulary, k=words))


def tool_exchange(call_id, outcome, content):
    call = msg("assistant", "", tool_calls=[{"id": call_id, "name": "check", "args": {"job": call_id}}])
    if outcome == "unknown":
        return [call]
    return [call, msg("tool", f"Outcome: {outcome}.\n{content}", tool_call_id=call_id, tool_name="check", outcome=outcome)]


def quality_cases():
    for index in range(24):
        profile, variant = divmod(index, 6)
        project, goal, decision, reason, error = PROJECTS[variant]
        rng = random.Random(SEED + index)
        truth = {
            "Goal": f"Deliver the {goal} for {project}.",
            "Policy": ("Do not contact production." if profile % 2 == 0 else "Keep the public API unchanged."),
            "Preference": ("Prefer a compact text report." if variant % 2 == 0 else "Prefer deterministic fixtures."),
            "Modified path": f"src/{project}/worker.py",
            "Decision": f"Use {decision} because {reason}.",
            "Completed": "The input schema and fixture loader are implemented.",
            "Pending": "The rollback test and release note are pending.",
            "Test error": f"test_{project}_edge failed on {error}.",
            "Next action": "Run the rollback test before writing the release note.",
            "Handoff": "Publish only after the reviewer approves the local transcript.",
        }
        count, words, stride = ((9, 150, 0), (12, 125, 2), (24, 225, 2), (18, 175, 3))[profile]
        # Spread independent annotations across old, middle and recent turns.
        positions = (0, 0, 1, 2, 3, 4, count // 2 - 1, count // 2, count - 4, count - 1)
        turns, outcomes = [], {}
        for turn in range(count):
            notes = "\n".join(f"{key}: {truth[key]}" for key, position in zip(truth, positions) if turn == position)
            messages = [msg("user", f"Continue work on {project}, checkpoint {turn}.")]
            if stride and turn % stride == 1:
                call_id = f"check-{index:02d}-{turn:02d}"
                outcome = "unknown" if profile == 3 and turn in (1, 16) else ("error" if turn % 4 == 3 else "success")
                outcomes[call_id] = outcome
                exchange = tool_exchange(call_id, outcome, padding(rng, words * (4 if turn == 5 else 1)))
                if variant % 2 == 0 and turn == 1 and profile != 3:
                    extra_id = f"{call_id}-audit"
                    outcomes[extra_id] = "success"
                    extra_call, extra_result = tool_exchange(extra_id, "success", "Audit completed locally.")
                    exchange[0]["metadata"]["tool_calls"].extend(extra_call["metadata"]["tool_calls"])
                    exchange.append(extra_result)
                messages.extend(exchange)
                if outcome == "unknown":
                    turns.append([msg("user", f"Inspect the run interrupted at checkpoint {turn}."), *messages[1:]])
                    messages = [msg("user", f"Resume checkpoint {turn} without guessing the outcome.")]
            messages.append(msg("assistant", f"{notes}\n{padding(rng, words)}"))
            turns.append(messages)
        yield Case(f"{('dialogue', 'tool_dense', 'multi_chunk', 'interrupted')[profile]}-{variant + 1}", turns,
                   truth, outcomes, (len(turns) // 2, len(turns)) if profile >= 2 else (len(turns),))


def efficiency_cases():
    for index, (name, turns, words, stride) in enumerate((
        ("10k-dialogue", 20, 140, 0), ("50k-text", 35, 420, 0), ("long-tool-chain", 58, 340, 2),
    )):
        rng = random.Random(SEED + 100 + index)
        truth = {"Goal": f"Review the {name} migration.", "Policy": "Preserve all committed records.",
                 "Modified path": "src/migration/worker.py", "Next action": "Run the migration audit."}
        history, outcomes = [], {}
        for turn in range(turns):
            notes = "\n".join(f"{key}: {value}" for key, value in truth.items() if turn == list(truth).index(key))
            messages = [msg("user", f"Migration checkpoint {turn}.")]
            if stride and turn % stride == 1:
                call_id = f"migration-{turn:02d}"
                outcomes[call_id] = "success"
                messages.extend(tool_exchange(call_id, "success", padding(rng, words * (40 if turn == 3 else 2 if turn == 1 else 4))))
            messages.append(msg("assistant", f"{notes}\n{padding(rng, words)}"))
            history.append(messages)
        yield Case(name, history, truth, outcomes)


def facts_from_text(text):
    return [(match[1], match[2].strip()) for match in LINE.finditer(text)]


def evidence(messages):
    facts = []
    outcomes = {}
    for message in messages:
        content = message["content"]
        metadata = message.get("metadata") or {}
        if message["role"] == "tool":
            outcomes[metadata["tool_call_id"]] = metadata["outcome"]
        facts.extend(facts_from_text(content))
        for call_id, outcome in re.findall(r"^Tool outcome: ([\w-]+) (success|error|unknown)$", content, re.M):
            outcomes[call_id] = outcome
        for line in content.splitlines():
            if line.startswith('[Unconfirmed tool call] '):
                _, call_id = json.JSONDecoder().raw_decode(line.removeprefix('[Unconfirmed tool call] '))[0]
                outcomes[call_id] = "unknown"
    return facts, outcomes


def scores(case, facts, outcomes):
    expected = set(case.truth.items())
    predicted = set(map(tuple, facts))
    correct = expected & predicted
    expected_outcomes = set(case.outcomes.items())
    correct_outcomes = expected_outcomes & set(outcomes.items())

    def subset(*keys):
        applicable = [key for key in keys if key in case.truth]
        return sum((key, case.truth[key]) in correct for key in applicable) / len(applicable) if applicable else None

    return {
        "fact_recall": len(correct) / len(expected),
        "fact_precision": len(correct) / len(predicted) if predicted else None,
        "constraint_retention": subset("Policy", "Preference"),
        "progress_accuracy": subset("Completed", "Pending"),
        "file_path_recall": subset("Modified path"),
        "tool_outcome_integrity": len(correct_outcomes) / len(expected_outcomes) if expected_outcomes else None,
        "tool_outcome_precision": len(correct_outcomes) / len(outcomes) if outcomes else None,
        "unknown_recall": subset_outcomes(case.outcomes, outcomes, "unknown"),
        "continuation_success": None if any(key not in case.truth for key in CONTINUATION) else subset(*CONTINUATION) == 1 and all(
            outcomes.get(key) == value for key, value in case.outcomes.items() if value == "unknown"
        ) and all(outcomes.get(key) != "unknown" or case.outcomes.get(key) == "unknown" for key in outcomes),
    }


def subset_outcomes(expected, observed, status):
    ids = [key for key, value in expected.items() if value == status]
    return sum(observed.get(key) == status for key in ids) / len(ids) if ids else None


def extractive_summary(history, previous, structured, max_tokens, token_count):
    """Use the same fact extractor, ordering and size limit for both formats."""
    prior = "\n".join(previous.values()) if isinstance(previous, dict) else previous or ""
    facts, outcomes = evidence([msg("user", prior), *history])
    candidates = [(QUESTIONS[key][1], f"{key}: {value}") for key, value in facts]
    candidates += [("critical_context", f"Tool outcome: {key} {value}") for key, value in outcomes.items()]
    sections = dict.fromkeys(SUMMARY_FIELDS, "None recorded.")
    lines = []

    def render():
        return json.dumps(sections, ensure_ascii=False) if structured else "\n".join(lines) or "None recorded."

    for key, line in dict.fromkeys(reversed(candidates)):
        old = sections[key]
        sections[key] = line if old == "None recorded." else f"{line}\n{old}"
        lines.insert(0, line)
        if token_count(render()) > max_tokens:
            sections[key] = old
            lines.pop(0)
    return render()
