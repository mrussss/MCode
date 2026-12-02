"""Preserve complete tool exchanges and choose cuts at user-turn boundaries."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace


@dataclass(frozen=True, slots=True)
class ContextMessage:
    message: dict
    entry_id: str | None = None
    run_id: str | None = None


def _tool_calls(message: dict) -> list:
    return (message.get("metadata") or {}).get("tool_calls") or []


def complete_exchanges(history: Sequence[ContextMessage]) -> tuple[list[ContextMessage], bool]:
    """Exclude orphan results and entire incomplete exchanges from a model view."""
    visible = []
    skipped = False
    index = 0
    while index < len(history):
        item = history[index]
        index += 1
        role = item.message.get("role")
        if role == "tool":
            skipped = True
            continue
        calls = _tool_calls(item.message) if role == "assistant" else []
        if not calls:
            visible.append(item)
            continue

        ids = [call.get("id") if isinstance(call, dict) else None for call in calls]
        results = []
        while (index < len(history) and len(results) < len(ids)
               and history[index].message.get("role") == "tool"):
            results.append(history[index])
            index += 1
        result_ids = [(result.message.get("metadata") or {}).get("tool_call_id") for result in results]
        if (all(isinstance(key, str) and key for key in ids) and len(set(ids)) == len(ids)
                and all(isinstance(key, str) and key for key in result_ids)
                and len(ids) == len(result_ids) and set(ids) == set(result_ids)):
            visible.extend([item, *results])
        else:
            skipped = True
    return visible, skipped


def turn_starts(history: Sequence[ContextMessage]) -> list[int]:
    return [
        0, *(i for i, item in enumerate(history) if i and item.message.get("role") == "user"
             and (history[i - 1].message.get("role") != "user" or history[i - 1].run_id != item.run_id)),
    ]


_TRUNCATED = "\n[Tool output truncated for the model context]"


def fit_tool_outputs(
    history: list[ContextMessage], budget: int, estimate: Callable[[list[ContextMessage]], int],
) -> list[ContextMessage]:
    """Reduce large tool text only when the complete request would exceed the hard limit."""
    def capped(limit: int) -> list[ContextMessage]:
        result = []
        for item in history:
            content = item.message.get("content")
            if item.message.get("role") != "tool":
                result.append(item)
                continue
            if isinstance(content, str) and len(content) > limit + len(_TRUNCATED):
                content = content[:limit] + _TRUNCATED
            elif isinstance(content, list):
                content = [
                    {**part, "text": part["text"][:limit] + _TRUNCATED}
                    if part.get("type") == "text" and len(part["text"]) > limit + len(_TRUNCATED)
                    else part for part in content
                ]
            result.append(replace(item, message={**item.message, "content": content}))
        return result

    def text_lengths(content: str | list) -> list[int]:
        if isinstance(content, str):
            return [len(content)]
        return [len(part["text"]) for part in content if part.get("type") == "text"]

    largest = max(
        (length for item in history if item.message.get("role") == "tool"
         for length in text_lengths(item.message["content"])),
        default=0,
    )
    candidate = capped(0)
    if largest <= len(_TRUNCATED) or estimate(candidate) > budget:
        return history

    low, high = 0, largest
    while low + 1 < high:
        middle = (low + high) // 2
        trial = capped(middle)
        if estimate(trial) <= budget:
            low, candidate = middle, trial
        else:
            high = middle
    return candidate
