"""Track files read and modified through explicit tool calls.

The footprint is stored inside the existing ``critical_context`` summary
field as two small XML blocks, so no summary schema changes are required.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from dataclasses import dataclass

from .builder import ContextMessage, _tool_calls

_READ_TOOLS = frozenset({"read", "read_file", "view", "cat", "read_symbol"})
_WRITE_TOOLS = frozenset({"write", "edit", "write_file", "edit_file", "patch", "modify"})
_PATH_KEYS = ("path", "file_path", "filename", "file")
_BLOCKS = ("read-files", "modified-files")


@dataclass(frozen=True, slots=True)
class FileOperations:
    read: tuple[str, ...] = ()
    modified: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.read or self.modified)


def _clean_path(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return os.path.normpath(value.strip())


def _arguments(call: dict) -> dict:
    args = call.get("args")
    if args is None and isinstance(call.get("function"), dict):
        args = call["function"].get("arguments")
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return {}
    return args if isinstance(args, dict) else {}


def _call_name(call: dict) -> str | None:
    name = call.get("name")
    if name is None and isinstance(call.get("function"), dict):
        name = call["function"].get("name")
    return name if isinstance(name, str) else None


def extract_file_operations(
    history: Sequence[ContextMessage], previous: dict[str, str] | None = None,
) -> FileOperations:
    """Collect deduplicated read/modified paths from explicit file tool calls."""
    read = list(_parse_blocks((previous or {}).get("critical_context", "")).get("read-files", ()))
    modified = list(_parse_blocks((previous or {}).get("critical_context", "")).get("modified-files", ()))
    seen_read, seen_modified = set(read), set(modified)
    for item in history:
        if item.message.get("role") != "assistant":
            continue
        for call in _tool_calls(item.message):
            if not isinstance(call, dict):
                continue
            name = _call_name(call)
            if name not in _READ_TOOLS and name not in _WRITE_TOOLS:
                continue
            args = _arguments(call)
            path = next((value for key in _PATH_KEYS if (value := _clean_path(args.get(key)))), None)
            if path is None:
                continue
            if name in _READ_TOOLS and path not in seen_read:
                seen_read.add(path)
                read.append(path)
            elif name in _WRITE_TOOLS and path not in seen_modified:
                seen_modified.add(path)
                modified.append(path)
    return FileOperations(tuple(read), tuple(modified))


def _parse_blocks(text: str) -> dict[str, list[str]]:
    blocks = {name: [] for name in _BLOCKS}
    current: str | None = None
    for line in text.splitlines():
        stripped = line.strip()
        opened = next((name for name in _BLOCKS if stripped == f"<{name}>"), None)
        if opened:
            current = opened
            continue
        if stripped in (f"</{name}>" for name in _BLOCKS):
            current = None
            continue
        if current and stripped:
            path = _clean_path(stripped)
            if path and path not in blocks[current]:
                blocks[current].append(path)
    return blocks


def _strip_blocks(text: str) -> str:
    kept, current = [], None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped in (f"<{name}>" for name in _BLOCKS):
            current = stripped
            continue
        if current is not None:
            if stripped == f"</{current[1:-1]}>":
                current = None
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def format_file_operations(operations: FileOperations) -> str:
    lines = []
    for name, paths in (("read-files", operations.read), ("modified-files", operations.modified)):
        if paths:
            lines.extend([f"<{name}>", *paths, f"</{name}>"])
    return "\n".join(lines)


def merge_file_operations(summary: dict[str, str], operations: FileOperations) -> dict[str, str]:
    """Replace footprint blocks in ``critical_context`` with the canonical set."""
    body = _strip_blocks(summary["critical_context"])
    blocks = format_file_operations(operations)
    critical = "\n".join(part for part in (body, blocks) if part)
    if critical == summary["critical_context"]:
        return summary
    return {**summary, "critical_context": critical}