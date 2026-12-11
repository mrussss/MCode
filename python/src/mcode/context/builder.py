"""保留完整的工具交互，并在用户轮次之间选择裁剪位置。"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace


@dataclass(frozen=True, slots=True)
class ContextMessage:
    message: dict
    entry_id: str | None = None
    run_id: str | None = None
    unknown_tool: bool = False


def _tool_calls(message: dict) -> list:
    return (message.get("metadata") or {}).get("tool_calls") or []


def complete_exchanges(history: Sequence[ContextMessage]) -> tuple[list[ContextMessage], bool]:
    """保留真实工具结果，为缺失结果生成仅供模型使用的占位消息。"""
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
        results = {}
        allowed_ids = {key for key in ids if isinstance(key, str) and key}
        valid_ids = len(allowed_ids) == len(ids)
        while index < len(history) and history[index].message.get("role") == "tool":
            result = history[index]
            index += 1
            key = (result.message.get("metadata") or {}).get("tool_call_id")
            if valid_ids and isinstance(key, str) and key in allowed_ids and key not in results:
                results[key] = result
            else:
                skipped = True
        if not valid_ids:
            skipped = True
            continue
        visible.append(item)
        if len(results) == len(ids):
            visible.extend(results.values())
            continue
        skipped = True
        for key, call in zip(ids, calls, strict=True):
            if key in results:
                visible.append(results[key])
                continue
            visible.append(
                ContextMessage(
                    {
                        "role": "tool",
                        "content": "UNKNOWN: The tool execution outcome is unconfirmed. Inspect external state before retrying.",
                        "metadata": {"tool_call_id": key, "tool_name": call.get("name"), "outcome": "unknown"},
                    },
                    run_id=item.run_id,
                    unknown_tool=True,
                )
            )
    return visible, skipped


def turn_starts(history: Sequence[ContextMessage]) -> list[int]:
    return [
        0,
        *(
            i
            for i, item in enumerate(history)
            if i
            and item.message.get("role") == "user"
            and (history[i - 1].message.get("role") != "user" or history[i - 1].run_id != item.run_id)
        ),
    ]


_TRUNCATED = "\n[Tool output truncated for the model context]"


def fit_tool_outputs(
    history: list[ContextMessage],
    budget: int,
    estimate: Callable[[list[ContextMessage]], int],
) -> list[ContextMessage]:
    """仅在完整请求超过预算硬上限时截断过长的工具输出。"""

    def capped(limit: int) -> list[ContextMessage]:
        result = []
        for item in history:
            content = item.message.get("content")
            if item.message.get("role") != "tool" or item.unknown_tool:
                result.append(item)
                continue
            if isinstance(content, str) and len(content) > limit + len(_TRUNCATED):
                content = content[:limit] + _TRUNCATED
            elif isinstance(content, list):
                content = [
                    {**part, "text": part["text"][:limit] + _TRUNCATED}
                    if part.get("type") == "text" and len(part["text"]) > limit + len(_TRUNCATED)
                    else part
                    for part in content
                ]
            result.append(replace(item, message={**item.message, "content": content}))
        return result

    def text_lengths(content: str | list) -> list[int]:
        if isinstance(content, str):
            return [len(content)]
        return [len(part["text"]) for part in content if part.get("type") == "text"]

    largest = max(
        (
            length
            for item in history
            if item.message.get("role") == "tool" and not item.unknown_tool
            for length in text_lengths(item.message["content"])
        ),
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
