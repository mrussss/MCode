"""Persist oversized tool results outside the session log.

The view keeps a short preview and the absolute file path. The committed
Session history is never modified: callers only receive a transformed view.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

from .builder import ContextMessage

DEFAULT_MAX_CHARS = 20_000
DEFAULT_PREVIEW_CHARS = 2_000
_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")


@dataclass(frozen=True, slots=True)
class OffloadPolicy:
    """Thresholds for moving large tool output into an external file."""

    enabled: bool = True
    max_chars: int = DEFAULT_MAX_CHARS
    preview_chars: int = DEFAULT_PREVIEW_CHARS

    def __post_init__(self) -> None:
        if self.max_chars < 1 or self.preview_chars < 0 or self.preview_chars > self.max_chars:
            raise ValueError("Invalid tool output offload thresholds")


@dataclass(frozen=True, slots=True)
class OffloadedOutput:
    tool_call_id: str
    path: str
    original_chars: int
    preview_chars: int


@dataclass(frozen=True, slots=True)
class OffloadResult:
    history: list[ContextMessage]
    outputs: tuple[OffloadedOutput, ...] = ()
    chars_before: int = 0
    chars_after: int = 0


def _call_id(item: ContextMessage, index: int) -> str:
    metadata = item.message.get("metadata") or {}
    value = metadata.get("tool_call_id")
    return str(value) if value not in (None, "") else f"tool-{index}"


def _filename(tool_call_id: str, content: str) -> str:
    readable = _UNSAFE.sub("_", tool_call_id).strip("._")[:80] or "tool"
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:12]
    return f"{readable}-{digest}.txt"


def _preview(path: Path, content: str, limit: int) -> str:
    return (
        "[Tool output persisted outside the session log]\n"
        f"Path: {path}\n"
        f"Preview ({min(limit, len(content))} of {len(content)} characters):\n"
        f"{content[:limit]}\n"
        "[End of preview. Read the path above for the complete result.]"
    )


def _write(path: Path, content: str) -> None:
    """Write atomically and skip identical content to keep rebuilds idempotent."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            if path.read_text(encoding="utf-8") == content:
                return
        except OSError:
            pass
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False,
        ) as file:
            temporary = Path(file.name)
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def offload_tool_outputs(
    history: Sequence[ContextMessage], directory: Path | str | None,
    policy: OffloadPolicy | None = None,
) -> OffloadResult:
    """Replace oversized tool text with a file reference plus preview.

    Missing directory, permission errors and I/O failures keep the original
    content, so callers can always continue with a valid view.
    """
    policy = policy or OffloadPolicy()
    items = list(history)
    if not policy.enabled or directory is None:
        return OffloadResult(items)

    root = Path(directory)
    outputs: list[OffloadedOutput] = []
    chars_before = chars_after = 0
    for index, item in enumerate(items):
        message = item.message
        content = message.get("content")
        if message.get("role") != "tool" or not isinstance(content, str) or len(content) <= policy.max_chars:
            continue
        tool_call_id = _call_id(item, index)
        path = root / _filename(tool_call_id, content)
        try:
            _write(path, content)
        except OSError:
            continue  # Safe degradation: keep the full result in the view.
        replacement = _preview(path, content, policy.preview_chars)
        items[index] = replace(item, message={**message, "content": replacement})
        outputs.append(OffloadedOutput(tool_call_id, str(path), len(content), len(replacement)))
        chars_before += len(content)
        chars_after += len(replacement)
    return OffloadResult(items, tuple(outputs), chars_before, chars_after)